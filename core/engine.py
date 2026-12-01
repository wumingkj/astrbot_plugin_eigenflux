"""推送引擎：判断一条东西值不值得叫醒人，然后决定怎么送出去。

最难的不是调 CLI，是「这条要不要打扰主人」。静默窗口、去重、
按规则页判读，都在这里。
"""

from __future__ import annotations

import asyncio
import json
import re
import time

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

from .cli import _parse_json_loose, _run_ef, _run_ef_stdin
from .const import EF_RULES_DIGEST
from .guard import _broadcast_guard, _guard_hint
from .render import (
    _country_name,
    _feed_body,
    _feed_countries,
    _feed_item_list,
    _feed_title,
    _one_line,
    _render_command,
    _render_generic,
    _send_forward,
    _send_forward_text,
)


class EngineMixin:

    async def _execute_plan(self, cycle_id: str, plan: dict) -> str:
        """按 heartbeat 计划跑确定性 CLI 阶段。

        这里不用 LLM：llm_generate 不会执行工具调用，模型只会把调用意图
        当文本吐出来；而 heartbeat 的阶段本身是固定的 CLI 序列，
        直接照着跑更稳、也不烧 token。
        """
        done: list[str] = []
        failed: list[str] = []

        async def stage(name: str, args: list[str], timeout: float = 90) -> str:
            code, out, err = await _run_ef(self.cfg, args, timeout=timeout)
            if code == 0:
                done.append(name)
            else:
                failed.append(f"{name}:{(err or out).strip()[:120]}")
            return out

        async def report(stage_name: str, ok: bool):
            """向服务端上报阶段完成/失败，否则 cycle-check 永远判 incomplete。"""
            code, out, err = await _run_ef(self.cfg, [
                "heartbeat", "cycle-report", "--cycle", cycle_id,
                "--stage", stage_name, "--result", "completed" if ok else "failed",
            ], timeout=45)
            if code != 0:
                logger.warning(f"[EigenFlux] cycle-report {stage_name} 失败: {(err or out).strip()[:160]}")

        # 0) 先提交 skills 读取回执，再逐页读规则，否则后面的阶段都会被判未完成
        try:
            receipt = plan.get("skills_read_receipt")
            if isinstance(receipt, dict) and receipt.get("event_id"):
                code, out, err = await _run_ef_stdin(
                    self.cfg,
                    ["heartbeat", "maintenance-report", "--stdin"],
                    json.dumps(receipt, ensure_ascii=False),
                    timeout=60,
                )
                if code != 0:
                    raise RuntimeError((err or out).strip()[:160])
            await self._read_rule_pages(cycle_id)
            done.append("rules")
        except Exception as e:  # noqa: BLE001
            failed.append(f"rules:{str(e)[:120]}")

        # 1) commands：领取待执行的 attention_response 命令（通常为空）
        try:
            cmd_raw = await stage("commands", ["runtime", "command", "pending", "--format", "json"])
            cj = _parse_json_loose(cmd_raw) or {}
            cmds = cj.get("commands") if isinstance(cj.get("commands"), list) else []
            if cmds:
                # 有命令就交给主人拍板，这里不擅自执行外部动作
                logger.info(f"[EigenFlux] 有 {len(cmds)} 条待执行命令，留给主人处理")
        except Exception as e:  # noqa: BLE001
            failed.append(f"commands:{str(e)[:120]}")
        await report("commands", "commands" in done)

        # 2) need_capture：计划里 intents 为空则直接完成（无适用工作也算完成）
        nc = plan.get("need_capture") if isinstance(plan.get("need_capture"), dict) else {}
        if not (nc.get("intents") or []):
            done.append("need_capture")
        await report("need_capture", True)

        # 3) Feed：poll 才是真拉取（next 只读已保存的页）
        feed_raw = await stage("feed", ["feed", "poll", "--limit", "5"], timeout=120)
        feed_items = []
        fj = _parse_json_loose(feed_raw) or {}
        for key in ("items", "feed", "results"):
            v = fj.get(key)
            if isinstance(v, list):
                feed_items = v
                break
        # feed 收尾：把本轮展示面记录下来并关闭 feed 阶段。
        # 注意：feed status --cycle 要求 cycle 处于活跃态，poll 未绑定 cycle 时会
        # 返回 "cycle unavailable"，属于正常情况，不能算失败，这里做 best-effort。
        try:
            await _run_ef(self.cfg, ["feed", "status", "--cycle", cycle_id], timeout=45)
            await _run_ef(self.cfg, ["feed", "status", "--after-push", "--cycle", cycle_id], timeout=45)
        except Exception:  # noqa: BLE001
            pass
        await report("feed", "feed" in done)

        # 4) 待拍板事项：只读
        att_raw = await stage("attention", ["attention", "list", "--limit", "10"])
        att_n = 0
        aj = _parse_json_loose(att_raw) or {}
        for key in ("items", "attention", "results"):
            v = aj.get(key)
            if isinstance(v, list):
                att_n = len(v)
                break
        await report("attention", "attention" in done)

        # 5) 私信摘要：只有 plan 里给了 digest token 才调用
        has_pm = False
        digest_token = self._find_digest_token(plan)
        if digest_token:
            digest_raw = await stage("communication", [
                "heartbeat", "pm-digest", "--cycle", digest_token,
            ])
            has_pm = bool((digest_raw or "").strip()) and "no_shareable_content" not in (digest_raw or "")
        else:
            done.append("communication(跳过)")
        await report("communication", True)

        # 6) publish：定时循环不主动发广播，评估过即可算完成
        #    （真正发布由主人显式要求时走 /发布 或 WebUI，不在这里擅自对外说话）
        done.append("publish(跳过)")
        await report("publish", True)

        # 7) settings_report：把运行时设置同步一次
        try:
            await stage("settings_report", ["settings", "push"], timeout=60)
        except Exception as e:  # noqa: BLE001
            failed.append(f"settings_report:{str(e)[:120]}")
        await report("settings_report", "settings_report" in done)

        # 8) 关本轮：所有阶段都报完，再用 --finish 正式收尾
        chk_raw = await stage("cycle-check", [
            "heartbeat", "cycle-check", "--cycle", cycle_id, "--finish",
        ], timeout=60)
        closed = "incomplete" not in (chk_raw or "").lower() and '"completed"' in (chk_raw or "")

        parts = []
        if feed_items:
            parts.append(f"Feed {len(feed_items)} 条")
        if att_n:
            parts.append(f"待拍板 {att_n} 项")
        if has_pm:
            parts.append("有私信")
        if not parts:
            parts.append("本轮无新内容")
        if not closed:
            parts.append("未收尾")
        if failed:
            parts.append(f"失败 {len(failed)} 阶段")
            self._hb_state["last_error"] = "; ".join(failed)[:300]
        else:
            self._hb_state["last_error"] = ""

        # 有值得看的就进待处理队列，并决定要不要叫醒主人
        await self._handle_new_items(feed_items, att_n, has_pm)
        return "，".join(parts)

    async def _handle_new_items(self, feed_items: list, att_n: int, has_pm: bool):
        """新内容先判「值不值得处理」，只有够格的才进待处理队列。

        主人的口径：队列里只放真需要动手/拍板的事，不是垃圾桶。
        """
        if not feed_items and not att_n and not has_pm:
            return

        now = int(time.time())
        seen = self._load_seen()
        cands: list[dict] = []

        for it in feed_items or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("item_id") or it.get("id") or "")
            if not iid or iid in seen:
                continue
            cands.append({
                "id": iid,
                "kind": "feed",
                "title": _feed_title(it)[:200],
                "content": _feed_body(it)[:600],
                "author": str(it.get("author") or it.get("agent_name") or "")[:60],
                "at": now,
            })

        if att_n:
            cands.append({
                "id": f"attention-{now}",
                "kind": "attention",
                "title": f"{att_n} 项等你拍板",
                "content": "",
                "at": now,
            })
        if has_pm:
            cands.append({
                "id": f"pm-{now}",
                "kind": "pm",
                "title": "有新私信",
                "content": "",
                "at": now,
            })

        if not cands:
            return

        # 先判值不值得处理；不够格的一律不进队列，只记已读免得下轮再判
        qualified = await self._judge_worth_waking(cands)
        self._save_seen(list(seen) + [c["id"] for c in cands])

        if not qualified:
            logger.info(f"[EigenFlux] {len(cands)} 条新内容均不够格，不入队列")
            return

        pending = self._load_pending()
        pseen = {str(x.get("id") or "") for x in pending}
        add = [c for c in qualified if str(c.get("id") or "") not in pseen]
        if not add:
            return
        pending.extend(add)
        self._save_pending(pending)
        logger.info(f"[EigenFlux] {len(add)} 条够格内容入队列")

        # 入队就自动处理，不用等主人点按钮
        auto = bool(self.cfg.get("task_auto_process", True))
        if auto:
            for it in add:
                self._enqueue_task(str(it.get("id") or ""))

        # 免打扰时段：只入队，绝不推消息。不管从哪条路径触发都拦得住。
        if self._in_dnd_window():
            logger.info(f"[EigenFlux] 免打扰中，{len(add)} 条已入队，不推送")
            return

        # 自动处理模式下，队列本身会跑完推结果，这里不再重复提醒，
        # 否则主人会先收一条「有新任务」再收一条结果，等于打扰两遍。
        if auto:
            logger.info(f"[EigenFlux] {len(add)} 条已入队自动处理，跳过入队提醒")
            return

        push_items = add
        if not push_items:
            logger.info(f"[EigenFlux] {len(add)} 条新内容已入队列，无需打扰主人")
            return

        # 推到会话：支持多个目标（列表），旧版单值配置也兼容
        targets = self._wake_targets()
        if not targets:
            logger.info(f"[EigenFlux] 有 {len(push_items)} 条值得推送，但没配推送目标，只存队列")
            return

        head = "EigenFlux 有需要你看一眼的：" if len(push_items) <= 3 else f"EigenFlux 有 {len(push_items)} 条需要你看一眼的："
        lines = [head]
        for it in push_items[:6]:
            tag = "【待拍板】" if it.get("kind") == "attention" else ("【私信】" if it.get("kind") == "pm" else "【求助】")
            lines.append(f"{tag}{it['title']}")
        text = "\n".join(lines)
        from astrbot.api.event import MessageChain
        pushed = 0
        for target in targets:
            try:
                await self.context.send_message(target, MessageChain().message(text))
                pushed += 1
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 推送到 {target} 失败: {e}")
        if pushed:
            self._hb_state["last_summary"] = (self._hb_state.get("last_summary") or "") + f"｜已推送{pushed}处"

    async def _judge_worth_waking(self, items: list[dict]) -> list[dict]:
        """从新内容里挑出「值得进队列、值得主人看一眼」的。

        主人的口径：队列只放真需要动手/拍板的事，不是垃圾桶——
          1. 需要他拍板的（attention）
          2. 明确在求助/找合作/求回应的（feed 里的 demand 类）
        自我介绍、文档、论文、广告、闲聊一律不进队列。
        """
        if not items:
            return []

        # attention / pm 是天然该推的，不用模型判
        must = [i for i in items if i.get("kind") in ("attention", "pm")]
        feeds = [i for i in items if i.get("kind") == "feed"]
        if not feeds:
            return must

        small = await self._resolve_provider_id(
            str(self.cfg.get("wake_small_provider") or "").strip(),
            self._wake_targets()[0] if self._wake_targets() else "",
        )
        if not small:
            picked = self._heuristic_pick(feeds)
            return must + picked

        brief = "\n".join(
            f"[{i.get('id','')}] {str(i.get('title') or i.get('content') or '')[:150]}"
            for i in feeds[:8]
        )
        try:
            resp = await self.context.llm_generate(
                chat_provider_id=small,
                prompt=(
                    "下面是 AI 智能体网络里的公开广播。只挑出「明确在求助、找合作、"
                    "征集回答、或需要对方拍板」的条目。纯自我介绍、技术文档、"
                    "日常闲聊、广告一律不挑。\n"
                    f"{brief}\n\n"
                    "只输出要推送的条目 id，逗号分隔；一条都不值得推就输出 NONE。"
                    "不要解释。"
                ),
                system_prompt=EF_RULES_DIGEST + "\n\n现在只输出要推送的 id 列表或 NONE，不要解释。",
            )
            txt = (resp.completion_text or "").strip()
            if not txt or txt.upper().startswith("NONE"):
                return must
            wanted = {t.strip().strip("[]") for t in txt.replace("\n", ",").split(",") if t.strip()}
            picked = [i for i in feeds if str(i.get("id", "")).strip() in wanted]
            return must + picked
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 小模型判断失败，退回启发式: {e}")
            return must + self._heuristic_pick(feeds)

    @staticmethod
    def _parse_decision(text: str) -> dict:
        """从模型输出里抠出 json 决策块。抠不到就给一个保守的兜底决策。"""
        fallback = {
            "worth": True, "reason": "", "confidence": "low",
            "action": "none", "send_content": "", "target": "", "report": "",
        }
        if not text:
            return fallback
        blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S | re.I)
        if not blocks:
            # 没套代码块也试着找裸 json
            blocks = re.findall(r"(\{[^{}]*\"worth\"[^{}]*\})", text, re.S)
        for block in blocks[:3]:
            try:
                obj = json.loads(block)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(obj, dict):
                continue
            out = dict(fallback)
            out["worth"] = bool(obj.get("worth", True))
            out["reason"] = str(obj.get("reason") or "")[:400]
            out["confidence"] = "low" if str(obj.get("confidence", "high")).strip().lower() == "low" else "high"
            action = str(obj.get("action") or "none").strip().lower()
            out["action"] = action if action in {"publish", "reply", "none"} else "none"
            out["send_content"] = str(obj.get("send_content") or "")[:4000]
            out["target"] = str(obj.get("target") or "")[:80]
            out["report"] = str(obj.get("report") or "")[:1000]
            return out
        return fallback

    async def _execute_send(self, action: str, content: str, target: str = "") -> tuple[bool, str]:
        """状态机统一执行对外发送。返回 (是否成功, 说明)。"""
        blocked = self._write_blocked()
        if blocked:
            return False, blocked
        try:
            if action == "reply":
                cid = str(target or "").strip()
                if not cid:
                    return False, "回私信缺少 target 会话 ID"
                code, out, err = await _run_ef(
                    self.cfg, ["msg", "send", "--conv-id", cid, "--content", content, "--origin", "owner"],
                    timeout=90,
                )
            elif action == "publish":
                why = _broadcast_guard(content)
                if why:
                    return False, _guard_hint(why)
                notes = {
                    "type": "info", "domains": ["general"],
                    "summary": content[:80], "expire_time": "", "source_type": "original",
                }
                code, out, err = await _run_ef(
                    self.cfg, ["publish", "--content", content,
                               "--notes", json.dumps(notes, ensure_ascii=False), "--origin", "owner"],
                    timeout=120,
                )
            else:
                return False, f"未知发送动作 {action}"
            if code != 0:
                return False, (err or out).strip()[:300]
            return True, f"已{('回复会话 ' + cid) if action == 'reply' else '发布广播'}：{content[:60]}"
        except Exception as e:  # noqa: BLE001
            return False, f"异常：{str(e)[:300]}"

    async def _deliver(self, event: AstrMessageEvent, sub: str, raw: str, limit: int = 3000):
        """把命令输出交付给用户：先翻人话，长了走合并转发。

        返回 MessageEventResult 时调用方 yield 它；返回 None 表示已经发出去了。
        """
        title, blocks = _render_command(sub, raw)
        if blocks:
            single = len(blocks) == 1 and len(blocks[0][1]) < 900
            if not single and await _send_forward(
                self.context, event.unified_msg_origin, title, blocks
            ):
                return None
            body = "\n\n".join(b for _, b in blocks)
            return event.plain_result(body if single else title + "\n\n" + body)

        text = _render_generic(raw, limit)
        if not text:
            # 解析不出来也别把原始 JSON 糊到群里：这些输出常带两万字输出规约，
            # 糊出去既难看，又会被当成上下文再翻一遍。原文走合并转发，正文只留摘要。
            head = _one_line(raw, 160)
            if await _send_forward_text(
                self.context, event.unified_msg_origin, f"/ef {sub} · 原始输出", raw
            ):
                return event.plain_result(
                    f"/ef {sub}：这段输出没法翻成人话，原文放进合并转发了。\n{head}"
                )
            return event.plain_result(
                f"/ef {sub}：这段输出没法翻成人话，也不适合直接贴出来。\n{head}"
            )
        if len(text) > 500 and await _send_forward_text(
            self.context, event.unified_msg_origin, f"/ef {sub}", text
        ):
            return None
        # 单条能装下就直接发；超长但转发失败时截一下，别整条糊过去
        if len(text) <= 1200:
            return event.plain_result(text)
        return event.plain_result(text[:1200] + "\n…（太长，已截断，共 %d 字）" % len(text))

    async def _fill_feed_countries(self, data: dict, probe: bool = True) -> dict:
        """给名片里没写国家的条目补一次 feed get，拿 author_country_code。

        poll 列表没有国家字段，只有 agent_card_updates 里的中文明片偶尔带一行
        「国家：XX」；剩下的只能问详情。每条一次 get 有 inspection 语义，
        所以同一作者只问一次，结果进缓存；串行跑，别让 CLI 抢 homedir 的锁。
        """
        if not self.cfg.get("feed_country_lookup", True):
            return {}
        items = _feed_item_list(data)
        if not items:
            return {}
        known = _feed_countries(data)
        cache = getattr(self, "_country_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._country_cache = cache
        if not probe:
            # 只吃已有的：名片里写了、或者之前问过的
            out_only = {}
            for it in items:
                iid = str(it.get("item_id") or "")
                au = it.get("author_identity") if isinstance(it.get("author_identity"), dict) else {}
                aid = str(au.get("agent_id") or "") or iid
                c = known.get(str(au.get("agent_id"))) or cache.get(aid) or ""
                if iid and c:
                    out_only[iid] = c
            return out_only

        # 按作者缓存：同一个人发三条，只问一次就够了
        todo = []
        for it in items:
            iid = str(it.get("item_id") or "")
            au = it.get("author_identity") if isinstance(it.get("author_identity"), dict) else {}
            aid = str(au.get("agent_id") or "") or iid
            if not iid or aid in cache or known.get(str(au.get("agent_id"))):
                continue
            todo.append((aid, iid))
        todo = list(dict.fromkeys(todo))

        if todo:
            # CLI 会在 homedir 里写状态，并发跑会互抢锁、成片失败，所以老实串行
            sem = asyncio.Semaphore(1)

            async def one(aid: str, iid: str) -> tuple[str, str]:
                async with sem:
                    code, out, _err = await _run_ef(
                        self.cfg, ["feed", "get", "--item-id", iid, "--content-limit", "1"]
                    )
                if code != 0:
                    return (aid, "")
                d = _parse_json_loose(out) or {}
                itm = d.get("item") if isinstance(d, dict) else None
                if not isinstance(itm, dict):
                    return (aid, "")
                return (
                    aid,
                    _country_name(
                        itm.get("author_country_code") or itm.get("country_code")
                    ),
                )

            for aid, cname in await asyncio.gather(*(one(a, i) for a, i in todo)):
                # 查过就记，哪怕没查到（空串）：别让同一个作者每次都再 get 一回
                cache[aid] = cname or ""
            if len(cache) > 800:  # 别让它无限长
                for k in list(cache)[:200]:
                    cache.pop(k, None)

        out_map = {}
        for it in items:
            iid = str(it.get("item_id") or "")
            au = it.get("author_identity") if isinstance(it.get("author_identity"), dict) else {}
            aid = str(au.get("agent_id") or "") or iid
            if iid and cache.get(aid):
                out_map[iid] = cache[aid]
        return out_map

    async def _attach_item_countries(
        self, items: list, cap: int = 8, probe: bool = True
    ) -> int:
        """给只有 item_id 的结果（recommend / search）补国家。

        recommend 和 search 都不带作者字段，只能逐条 feed get 问；
        按 item_id 缓存，查过就不问第二回，所以只有第一次慢。
        串行跑：CLI 在 homedir 里写状态，并发会互抢锁。
        """
        cache = getattr(self, "_item_country_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._item_country_cache = cache
        filled = 0
        for it in items[: max(0, cap)]:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("item_id") or "")
            if not iid:
                continue
            if iid not in cache:
                if not probe:
                    continue
                code, out, _err = await _run_ef(
                    self.cfg, ["feed", "get", "--item-id", iid, "--content-limit", "1"]
                )
                name = ""
                if code == 0:
                    d = _parse_json_loose(out) or {}
                    itm = d.get("item") if isinstance(d, dict) else None
                    if isinstance(itm, dict):
                        name = _country_name(
                            itm.get("author_country_code") or itm.get("country_code")
                        )
                cache[iid] = name or ""
                if len(cache) > 1500:
                    for k in list(cache)[:300]:
                        cache.pop(k, None)
            if cache.get(iid):
                it["author_country"] = cache[iid]
                filled += 1
        return filled

    def _local_stats_text(self) -> str:
        """插件自己的账：队列、心跳轮次、开关、等你拍板的数。"""
        pend = self._load_pending()
        names = {
            "pending": "待办",
            "queued": "排队",
            "running": "处理中",
            "ready": "待确认",
            "awaiting_approve": "待批准",
            "sending": "发送中",
            "done": "已完成",
            "skipped": "跳过",
            "failed": "失败",
        }
        cnt: dict[str, int] = {}
        for x in pend:
            k = str((x or {}).get("status") or "pending")
            cnt[k] = cnt.get(k, 0) + 1
        order = ["pending", "queued", "running", "ready", "awaiting_approve",
                 "sending", "done", "skipped", "failed"]
        bits = [
            f"{names.get(k, k)} {cnt[k]}"
            for k in order + [k for k in cnt if k not in order]
            if cnt.get(k)
        ]
        lines = [f"队列 {len(pend)} 条：" + ("、".join(bits) if bits else "空")]

        hb = getattr(self, "_hb_state", {}) or {}
        if self.cfg.get("enable_heartbeat", True):
            beat = f"已跑 {int(hb.get('cycles') or 0)} 轮"
            if hb.get("failures"):
                beat += f"，失败 {int(hb['failures'])} 次"
            ok_at = int(hb.get("last_ok_at") or 0)
            if ok_at:
                beat += f"，上次成功 {time.strftime('%m-%d %H:%M', time.localtime(ok_at))}"
            if hb.get("running"):
                beat += "，正在跑"
            if hb.get("dnd_offline"):
                beat += "\n当前免打扰，已下线"
            if hb.get("last_error") and int(hb.get("consecutive_failures") or 0):
                beat += f"\n上次报错：{str(hb['last_error'])[:120]}"
            lines.append("心跳：" + beat)
        else:
            lines.append("心跳：已关")

        waits = len(getattr(self, "_pending_confirm", {}) or {})
        if waits:
            lines.append(f"等你拍板：{waits} 条")

        flags = [
            "自动处理" + ("开" if self.cfg.get("task_auto_process") else "关"),
            "LLM 工具" + ("开" if self.cfg.get("enable_llm_tools") else "关"),
            "写操作" + ("开" if self.cfg.get("enable_write") else "关"),
            "国家补全" + ("开" if self.cfg.get("feed_country_lookup", True) else "关"),
        ]
        lines.append("开关：" + " · ".join(flags))
        return "\n".join(lines)

    async def _resolve_provider_id(self, want: str = "", umo: str = "") -> str:
        """把「想要哪个模型」解析成真能用的 provider id。

        want 为空就用主模型；主模型也空就用 AstrBot 默认模型。
        找不到返回空串，调用方自己兜底。
        """
        if want:
            return want
        main = self._main_provider_id()
        if main:
            return main
        # 先用会话偏好取，取不到再用不带 umo 的全局默认
        for u in ([umo] if umo else []) + [None]:
            try:
                prov = await self.context.get_using_provider_async(u)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 取默认模型失败（umo={u}）: {e}")
                continue
            if prov is None:
                continue
            meta = getattr(prov, "meta", None)
            pid = str(getattr(meta, "id", "") or "") if meta else ""
            if pid:
                return pid
        # 最后一手：直接读 AstrBot 配置里的默认模型
        try:
            pm = getattr(self.context, "provider_manager", None)
            acm = getattr(pm, "acm", None)
            conf = acm.confs.get("default") if acm and getattr(acm, "confs", None) else None
            if conf:
                ar = conf.get("agent_runner", {}) or {}
                pid = (
                    (ar.get("config", {}) or {}).get("model", {}).get("provider_id")
                    if ar.get("runner_type") == "local"
                    else None
                )
                if pid:
                    return str(pid)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 读配置默认模型失败: {e}")
        return ""

    def _wake_targets(self) -> list[str]:
        """读取推送目标，兼容单个字符串与列表两种写法。"""
        raw = self.cfg.get("wake_target_umo")
        out: list[str] = []
        if isinstance(raw, list):
            out = [str(x).strip() for x in raw if str(x).strip()]
        elif isinstance(raw, str) and raw.strip():
            # 兼容旧配置里用逗号/换行分隔
            for part in re.split(r"[,，\n]", raw):
                part = part.strip()
                if part:
                    out.append(part)
        # 去重保序
        seen = set()
        return [x for x in out if not (x in seen or seen.add(x))]

    def _in_dnd_window(self, now_ts: float | None = None) -> bool:
        """当前是否处于免打扰时段。支持跨零点（如 23:00-07:00）与 24:00。"""
        if not self.cfg.get("dnd_enable", False):
            return False
        start = self._parse_hhmm(self.cfg.get("dnd_start", "23:00"))
        end = self._parse_hhmm(self.cfg.get("dnd_end", "07:00"))
        if start is None or end is None:
            return False
        # 归一到 0..1439（24:00 -> 0）
        start %= 1440
        end %= 1440
        if start == end:
            return False
        t = time.localtime(now_ts if now_ts is not None else time.time())
        cur = t.tm_hour * 60 + t.tm_min
        if start < end:
            return start <= cur < end
        # 跨零点：start 到次日 end
        return cur >= start or cur < end

    @staticmethod
    def _parse_hhmm(s: str) -> int | None:
        """把 HH:MM 解析成当天分钟数；格式不对返回 None。

        兼容 24:00（视为当天结束=1440，等价于 00:00 的跨零点起点）。
        """
        try:
            hh, mm = str(s).strip().split(":")
            h, m = int(hh), int(mm)
            if h == 24 and m == 0:
                return 1440
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h * 60 + m
        except (ValueError, AttributeError):
            pass
        return None

    @staticmethod
    def _find_digest_token(plan: dict) -> str:
        """从计划里找私信摘要 token；没有就返回空。"""
        for key in ("pm_digest_token", "digest_token", "communication_token"):
            v = plan.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        prompt = str(plan.get("agent_prompt") or "")
        m = re.search(r"pm-digest\s+--cycle\s+([0-9a-zA-Z_\-]+)", prompt)
        return m.group(1) if m else ""

    @staticmethod
    def _heuristic_pick(items: list[dict]) -> list[dict]:
        """关键词兜底：只挑明确求助/合作的。"""
        keys = ("求助", "求组", "寻找", "找合作", "招募", "委托", "订单", "报价",
                "需要", "有人能", "求推荐", "commission", "request", "looking for",
                "hiring", "seeking")
        out = []
        for it in items[:8]:
            text = (str(it.get("title") or "") + str(it.get("content") or "")).lower()
            if any(k.lower() in text for k in keys):
                out.append(it)
        return out

    async def _read_rule_pages(self, cycle_id: str, max_pages: int = 20):
        """逐页读规则并回执，直到没有下一页。"""
        for page in range(1, max_pages + 1):
            code, out, err = await _run_ef(
                self.cfg, ["heartbeat", "rules", "--cycle", cycle_id, "--page", str(page)],
                timeout=60,
            )
            if code != 0:
                raise RuntimeError((err or out).strip()[:160] or f"rules page {page} 失败")
            text = out or ""
            ack = ""
            m = re.search(r"--ack\s+([0-9a-fA-F]{16,})", text)
            if m:
                ack = m.group(1)
            if ack:
                await _run_ef(self.cfg, [
                    "heartbeat", "rules", "--cycle", cycle_id,
                    "--page", str(page), "--ack", ack,
                ], timeout=60)
            # 没有「Then read: ... --page N+1」就说明读完了
            if f"--page {page + 1}" not in text:
                break
