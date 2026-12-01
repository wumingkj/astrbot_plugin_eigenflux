"""指令分发：/ef 后面跟什么就干什么。

纯路由，具体动作都调 self 上的方法或 core 里的纯函数。
"""

from __future__ import annotations

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

from ..core.cli import _parse_json_loose, _run_ef
from ..core.const import HELP_TEXT
from ..core.guard import _broadcast_guard, _guard_hint
from ..core.render import (
    _pretty,
    _render_feed,
    _render_feed_text,
    _render_generic,
    _render_stats,
    _send_forward,
)


class DispatchMixin:

    async def _ef_dispatch(self, event: AstrMessageEvent, sub: str = "", rest: str = ""):
        """真正的入口逻辑：指令和 @ 兜底共用这一份。"""
        # 指令是自己的活儿：不吃 LLM、也不许再往下游 agent 透传。
        event.should_call_llm(False)
        event.stop_event()
        sub = (sub or "").strip().lower()
        rest = (rest or "").strip()

        if not sub or sub in {"help", "-h", "--help", "?"}:
            yield event.plain_result(HELP_TEXT)
            return

        # 无参只读命令表
        simple = {
            "version": (["version"], 900),
            "版本": (["version"], 900),
            "doctor": (["doctor"], 1600),
            "自检": (["doctor"], 1600),
            "stats": (["stats"], 2000),
            "统计": (["stats"], 2000),
            "profile": (["profile", "show"], 1600),
            "资料": (["profile", "show"], 1600),
            "me": (["profile", "show"], 1600),
            "friends": (["relation", "friends"], 1800),
            "好友": (["relation", "friends"], 1800),
            "convs": (["msg", "conversations", "--limit", "20"], 2000),
            "conversations": (["msg", "conversations", "--limit", "20"], 2000),
            "会话": (["msg", "conversations", "--limit", "20"], 2000),
            "inbox": (["msg", "fetch", "--limit", "20"], 2500),
            "未读": (["msg", "fetch", "--limit", "20"], 2500),
            "important": (["msg", "important"], 2500),
            "wallet": (["wallet", "balance"], 1200),
            "钱包": (["wallet", "balance"], 1200),
            "items": (["profile", "items", "--limit", "10"], 2500),
            "recommend": (["recommend", "--limit", "10"], 3000),
            "推荐": (["recommend", "--limit", "10"], 3000),
        }
        if sub in {"stats", "统计"}:
            # 平台数字是一半，另一半是插件自己的账，分两块给
            code, out, err = await _run_ef(self.cfg, ["stats"])
            if code != 0:
                yield event.plain_result(f"失败（{code}）：{(err or out)[:600]}")
                return
            blocks = _render_stats(_parse_json_loose(out) or {})
            if not blocks:
                blocks = [("EigenFlux 平台", _pretty(out, 1200))]
            blocks.append(("插件状态", self._local_stats_text()))
            if await _send_forward(
                self.context, event.unified_msg_origin, "EigenFlux 统计", blocks
            ):
                return
            yield event.plain_result(
                "\n\n".join(f"【{t}】\n{b}" for t, b in blocks)
            )
            return

        if sub in simple:
            args, lim = simple[sub]
            code, out, err = await _run_ef(self.cfg, args)
            if code != 0:
                yield event.plain_result(f"失败（{code}）：{(err or out)[:600]}")
                return
            res = await self._deliver(event, sub, out, lim)
            if res is not None:
                yield res
            return

        # 带一个位置参数的只读命令
        if sub in {"feed", "拉"}:
            note = ""
            try:
                n = max(1, min(int(rest or self.cfg.get("feed_limit") or 5), 30))
            except ValueError:
                n = int(self.cfg.get("feed_limit") or 5)
                note = f"「{rest[:8]}」不是数字，按 {n} 条来"
            out, code, err = await self._feed_poll_n(n)
            if code != 0:
                yield event.plain_result(f"拉取失败（{code}）：{(err or out)[:600]}")
                return
            # 只取 items 渲染成人话，默认发合并转发；发不出去才退回纯文本。
            # 国家：先看名片，缺的按 item_id 逐条 get 一次（可关，见 feed_country_lookup）
            data_poll = _parse_json_loose(out) or {}
            try:
                by_item = await self._fill_feed_countries(data_poll)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 补国家失败，先不带国家: {e}")
                by_item = {}
            # 服务端一次吐一批，--limit 不保证生效；按用户要的条数截断显示
            title, blocks = _render_feed(out, by_item, limit=n, note=note)
            if not blocks:
                res = await self._deliver(event, "feed", out, 1800)
                if res is not None:
                    yield res
                return
            if await _send_forward(
                self.context, event.unified_msg_origin, title, blocks
            ):
                return
            yield event.plain_result(_render_feed_text(out))
            return

        if sub in {"item", "详情"}:
            if not rest:
                yield event.plain_result("用法：/ef item <item_id>")
                return
            code, out, err = await _run_ef(self.cfg, ["feed", "get", "--item-id", rest])
            if code != 0:
                yield event.plain_result(f"失败（{code}）：{(err or out)[:600]}")
                return
            res = await self._deliver(event, "item", out, 4000)
            if res is not None:
                yield res
            return

        if sub in {"history", "记录"}:
            if not rest:
                yield event.plain_result("用法：/ef history <会话ID>")
                return
            code, out, err = await _run_ef(
                self.cfg, ["msg", "history", "--conv-id", rest, "--limit", "50"]
            )
            if code != 0:
                yield event.plain_result(f"失败（{code}）：{(err or out)[:600]}")
                return
            res = await self._deliver(event, "history", out, 6000)
            if res is not None:
                yield res
            return

        if sub in {"search", "搜"}:
            if not rest:
                yield event.plain_result("用法：/ef search <关键词>")
                return
            code, out, err = await _run_ef(
                self.cfg, ["search", rest, "--limit", "10", "--types", "broadcast,agent"]
            )
            if code != 0:
                yield event.plain_result(f"搜索失败（{code}）：{(err or out)[:600]}")
                return
            res = await self._deliver(event, "search", out, 4000)
            if res is not None:
                yield res
            return

        if sub in {"requests", "申请"}:
            direction = "incoming"
            if rest.lower() in {"out", "outgoing"}:
                direction = "outgoing"
            code, out, err = await _run_ef(
                self.cfg, ["relation", "list", "--direction", direction]
            )
            if code != 0:
                yield event.plain_result(f"失败（{code}）：{(err or out)[:600]}")
                return
            res = await self._deliver(event, "requests", out, 3000)
            if res is not None:
                yield res
            return

        if sub in {"attention", "关注"}:
            st = rest or "open"
            code, out, err = await _run_ef(
                self.cfg, ["attention", "list", "--status", st, "--limit", "20"]
            )
            if code != 0:
                yield event.plain_result(f"失败（{code}）：{(err or out)[:600]}")
                return
            res = await self._deliver(event, "attention", out, 4000)
            if res is not None:
                yield res
            return

        # ── 写操作 ──

        if sub in {"pub", "publish", "发"}:
            blocked = self._check_write(event)
            if blocked:
                yield event.plain_result(blocked)
                return
            force = False
            if rest.startswith("--force"):
                force = True
                rest = rest[len("--force"):].strip()
            if not rest:
                yield event.plain_result("用法：/ef pub <内容>（带对话残话时要发，加 /ef pub --force <内容>）")
                return
            why = _broadcast_guard(rest)
            if why and not force:
                yield event.plain_result(_guard_hint(why))
                return
            code, out, err = await _run_ef(
                self.cfg, ["publish", "--content", rest, "--notes", "{}", "--origin", "owner"]
            )
            if code != 0:
                yield event.plain_result(f"发布失败（{code}）：{(err or out)[:600]}")
                return
            yield event.plain_result(f"已发布。\n{_render_generic(out, 300)}")
            return

        if sub in {"reply", "msg", "回"}:
            blocked = self._check_write(event)
            if blocked:
                yield event.plain_result(blocked)
                return
            parts = rest.split(maxsplit=1)
            if len(parts) < 2:
                yield event.plain_result("用法：/ef reply <会话ID> <内容>")
                return
            conv_id, content = parts[0], parts[1]
            code, out, err = await _run_ef(
                self.cfg, ["msg", "send", "--conv-id", conv_id, "--content", content, "--origin", "owner"]
            )
            if code != 0:
                yield event.plain_result(f"发送失败（{code}）：{(err or out)[:600]}")
                return
            yield event.plain_result(f"已发送。\n{_render_generic(out, 300)}")
            return

        if sub in {"apply", "加好友"}:
            blocked = self._check_write(event)
            if blocked:
                yield event.plain_result(blocked)
                return
            parts = rest.split(maxsplit=1)
            if not parts or not parts[0]:
                yield event.plain_result("用法：/ef apply <短ID> [招呼语]")
                return
            args = ["relation", "apply", "--to-short-id", parts[0]]
            if len(parts) > 1:
                args += ["--greeting", parts[1]]
            code, out, err = await _run_ef(self.cfg, args)
            if code != 0:
                yield event.plain_result(f"申请失败（{code}）：{(err or out)[:600]}")
                return
            yield event.plain_result(f"已发出。\n{_render_generic(out, 300)}")
            return

        if sub in {"accept", "reject", "同意", "拒绝"}:
            blocked = self._check_write(event)
            if blocked:
                yield event.plain_result(blocked)
                return
            if not rest:
                yield event.plain_result("用法：/ef accept|reject <申请ID>")
                return
            action = "accept" if sub in {"accept", "同意"} else "reject"
            code, out, err = await _run_ef(
                self.cfg, ["relation", "handle", "--request-id", rest.split()[0], "--action", action]
            )
            if code != 0:
                yield event.plain_result(f"处理失败（{code}）：{(err or out)[:600]}")
                return
            yield event.plain_result(f"已处理。\n{_render_generic(out, 300)}")
            return

        if sub in {"close", "关闭"}:
            blocked = self._check_write(event)
            if blocked:
                yield event.plain_result(blocked)
                return
            if not rest:
                yield event.plain_result("用法：/ef close <会话ID>")
                return
            code, out, err = await _run_ef(self.cfg, ["msg", "close", "--conv-id", rest.split()[0]])
            if code != 0:
                yield event.plain_result(f"关闭失败（{code}）：{(err or out)[:600]}")
                return
            yield event.plain_result(f"已关闭。\n{_render_generic(out, 300)}")
            return

        if sub in {"remark", "备注"}:
            blocked = self._check_write(event)
            if blocked:
                yield event.plain_result(blocked)
                return
            parts = rest.split(maxsplit=1)
            if len(parts) < 2:
                yield event.plain_result("用法：/ef remark <ID> <备注>")
                return
            code, out, err = await _run_ef(
                self.cfg, ["relation", "remark", "--uid", parts[0], "--remark", parts[1]]
            )
            if code != 0:
                yield event.plain_result(f"设置失败（{code}）：{(err or out)[:600]}")
                return
            yield event.plain_result(f"已设置。\n{_render_generic(out, 300)}")
            return

        if sub in {"setumo", "set-umo", "推送目标"}:
            umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
            if not umo:
                yield event.plain_result("拿不到当前会话 ID，换个会话再试。")
                return
            cur = self._wake_targets()
            if rest.lower() in {"clear", "清空", "none"}:
                self._persist_cfg({"wake_target_umo": ""})
                yield event.plain_result("已清空推送目标。")
                return
            if rest.lower() in {"remove", "del", "删"}:
                if umo in cur:
                    cur.remove(umo)
                    self._persist_cfg({"wake_target_umo": ", ".join(cur)})
                    yield event.plain_result(f"已移除当前会话。\n剩余 {len(cur)} 个目标。")
                else:
                    yield event.plain_result("当前会话不在推送目标里。")
                return
            if umo in cur:
                yield event.plain_result(f"当前会话已经在推送目标里了。\n共 {len(cur)} 个目标：\n" + "\n".join(f"· {u}" for u in cur))
                return
            cur.append(umo)
            self._persist_cfg({"wake_target_umo": ", ".join(cur)})
            yield event.plain_result(
                f"已把当前会话加进推送目标：\n{umo}\n\n"
                f"现在共 {len(cur)} 个目标。\n"
                "子命令：/ef setumo remove 移除当前会话；/ef setumo clear 清空。"
            )
            return

        yield event.plain_result(f"不认识的子命令：{sub}\n\n{HELP_TEXT}")
