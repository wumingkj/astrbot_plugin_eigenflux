"""WebUI 控制台的接口层。

41 个 handler，靠 mixin 挂到插件主类上——AstrBot 的 web 路由要求注册在
Star 实例上，所以不能做成独立类，只能拆成 mixin 分散文件。
"""

from __future__ import annotations

import json
import platform
import re
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.web import request

from ..core.cli import _default_bin_path, _parse_json_loose, _resolve_home, _run_ef, install_cli
from ..core.guard import _broadcast_guard, _fail, _guard_hint, _ok
from ..core.pending import _split_pending, _trim_pending
from ..core.render import _country_name, _feed_countries, _feed_item_list, _pretty


class WebAPIMixin:
    """控制台后端。所有方法都依赖主类的 self.cfg / self.context。"""

    async def _api_login(self):
        """生成登录授权链接：本地 init 密钥 + provision 换 handoff 链接。

        用户点链接去官网完成设置，回来后点「检查登录状态」即可。
        """
        body = await request.json(default={})
        if not isinstance(body, dict):
            body = {}
        agent_name = str(body.get("agent_name") or "").strip() or "EigenFlux Agent"
        recover = bool(body.get("recover"))

        # 1) 确保本地身份存在（幂等）
        code, out, err = await _run_ef(self.cfg, ["agent", "init"])
        if code != 0:
            return _fail(f"生成本地身份失败：{(err or out).strip()[:300]}")

        # 2) 取 handoff 链接
        args = [
            "agent", "provision",
            "--agent-name", agent_name,
            "--mode", "plugin",
            "--runtime-name", "astrbot",
        ]
        if recover:
            args.append("--recover-account")
        code, out, err = await _run_ef(self.cfg, args)
        if code != 0:
            return _fail(f"生成授权链接失败：{(err or out).strip()[:500]}")

        try:
            data = json.loads(out)
        except Exception:  # noqa: BLE001
            return _fail(f"无法解析返回：{out.strip()[:300]}")

        url = data.get("handoff_url") or data.get("console_url") or ""
        # 只放行 https 的 handoff 链接，别把别的地址塞给用户
        if url and not url.startswith(("https://", "http://")):
            url = ""
        return _ok({
            "url": url,
            "agent_id": data.get("agent_id"),
            "short_id": data.get("short_id"),
            "status": data.get("status"),
            "raw": _pretty(out, 1200),
        })

    async def _api_login_check(self):
        """检查是否已登录：能读到 profile 就算成功。"""
        code, out, err = await _run_ef(self.cfg, ["profile", "show"])
        if code != 0:
            return _ok({"logged_in": False, "error": (err or out).strip()[:300]})
        try:
            data = json.loads(out)
        except Exception:  # noqa: BLE001
            data = {"raw": out[:600]}
        return _ok({"logged_in": True, "account": data})

    async def _api_pending(self):
        """WebUI 队列列表。

        state=active（默认）：只回还活着的——待处理/判断中/待确认/失败待重跑。
        state=finished：只回已办结的（已完成/已跳过…），按结束时间倒序，给「已完成」区用。
        state=all：全给，调试用。

        读的时候顺手整理队列：已办结的只留最近 24 小时、最多 50 条，
        留一点是为了还能回看，但绝不再混进待处理。
        """
        state = str(self._q("state") or "").strip().lower()
        if not state and self._q("all") in {"1", "true", "yes"}:
            state = "all"
        if state not in {"active", "finished", "all"}:
            state = "active"

        items = self._load_pending()
        dropped = 0
        if state != "all":
            items, dropped = _trim_pending(items, keep_hours=self._pending_keep_hours())
            if dropped:
                self._save_pending(items)
                logger.info(f"[EigenFlux] 队列整理：清掉 {dropped} 条过期已办结条目")

        alive, done = _split_pending(items)
        if state == "finished":
            return _ok({"items": done[:50], "count": len(done), "state": "finished", "pruned": dropped})
        if state == "all":
            return _ok({"items": items[-200:], "count": len(items), "state": "all", "pruned": 0})
        return _ok({"items": alive[-100:], "count": len(alive), "finished": len(done), "pruned": dropped})

    async def _api_pending_add(self):
        """手动把一条内容加进待处理队列（主人主动说「这个我要处理」）。"""
        body = await request.json(default={})
        if not isinstance(body, dict):
            return _fail("请求体必须是 JSON 对象")
        title = str(body.get("title") or "").strip()
        content = str(body.get("content") or "").strip()
        if not title and not content:
            return _fail("标题和正文不能都为空")
        item_id = str(body.get("id") or "").strip()
        pending = self._load_pending()
        if item_id and any(str(x.get("id") or "") == item_id for x in pending):
            return _fail("这条已经在队列里了")
        now = int(time.time())
        entry = {
            "id": item_id or f"manual-{now}-{len(pending)}",
            "kind": str(body.get("kind") or "manual"),
            "title": (title or content)[:200],
            "content": content[:600],
            "author": str(body.get("author") or "")[:60],
            "at": now,
            "manual": True,
        }
        pending.append(entry)
        self._save_pending(pending)
        # 手动加进来也一样自动跑，不用再点一次
        self._enqueue_task(str(entry.get("id") or ""))
        return _ok({"item": entry, "count": len(pending)})

    async def _api_pending_remove(self):
        """从待处理队列移除一条。"""
        body = await request.json(default={})
        item_id = str((body or {}).get("id") or "").strip()
        if not item_id:
            return _fail("缺少 id")
        pending = self._load_pending()
        left = [x for x in pending if str(x.get("id") or "") != item_id]
        if len(left) == len(pending):
            return _fail("队列里没这条")
        self._save_pending(left)
        return _ok({"count": len(left)})

    async def _api_pending_act(self):
        """处理一条队列任务。

        action:
          ai        交给 AI 处理（带工具真跑，产出结论）
          done      标记完成（不发外部内容）
          skip      跳过 / 判定不值得处理
          reply     回复私信（需要 target=conv_id + text）
          publish   发广播（需要 text）
        """
        body = await request.json(default={})
        if not isinstance(body, dict):
            return _fail("请求体必须是 JSON 对象")
        item_id = str(body.get("id") or "").strip()
        action = str(body.get("action") or "").strip()
        text = str(body.get("text") or "").strip()
        if not item_id:
            return _fail("缺少 id")
        if action not in {"ai", "done", "skip", "reply", "publish"}:
            return _fail("action 只能是 ai/done/skip/reply/publish")

        pending = self._load_pending()
        item = next((x for x in pending if str(x.get("id") or "") == item_id), None)
        if item is None:
            return _fail("队列里没这条")

        # 写操作要过闸
        if action in {"reply", "publish"}:
            blocked = self._write_blocked()
            if blocked:
                return _fail(blocked, 403)
            if not text:
                return _fail("回复/发布内容不能为空")

        entry = {
            "id": item_id,
            "task_id": f"task-{item_id}-{int(time.time() * 1000)}",
            "title": str(item.get("title") or "")[:200],
            "action": action,
            "started_at": int(time.time()),
            "at": int(time.time()),
            "ok": True,
            "status": "running" if action == "ai" else "done",
            "detail": "",
            "steps": [],
        }

        try:
            if action == "ai":
                # 任务已经由队列工人自动跑；这里只做「重跑/补跑」的投递，
                # 立刻返回，别让请求挂在那儿等模型跑完。
                entry["action"] = "ai"
                entry["status"] = "queued"
                self._set_pending_status(item_id, "open", "已重新排队")
                self._enqueue_task(item_id)
                return _ok({
                    "item_id": item_id,
                    "status": "queued",
                    "detail": "已投递到任务队列，跑完会推送结果",
                })
            elif action == "done":
                entry["detail"] = "手动标记完成"
            elif action == "skip":
                entry["detail"] = "手动跳过"
            elif action == "reply":
                conv_id = str(body.get("target") or "").strip()
                if not conv_id:
                    raise RuntimeError("回复私信需要 target（会话 ID）")
                code, out, err = await _run_ef(
                    self.cfg,
                    ["message", "send", "--conversation-id", conv_id, "--content", text],
                    timeout=90,
                )
                if code != 0:
                    raise RuntimeError((err or out).strip()[:300])
                entry["detail"] = f"已回复会话 {conv_id}：{text[:60]}"
            elif action == "publish":
                why = _broadcast_guard(text)
                if why:
                    raise RuntimeError(_guard_hint(why))
                code, out, err = await _run_ef(
                    self.cfg,
                    ["publish", "--content", text,
                     "--notes", json.dumps({
                         "type": "info", "domains": ["general"],
                         "summary": text[:80], "expire_time": "",
                         "source_type": "original",
                     }, ensure_ascii=False),
                     "--origin", "owner"],
                    timeout=120,
                )
                if code != 0:
                    raise RuntimeError((err or out).strip()[:300])
                entry["detail"] = f"已发布广播：{text[:60]}"
        except Exception as e:  # noqa: BLE001
            entry["ok"] = False
            entry["status"] = "failed"
            entry["detail"] = str(e)[:300]
            entry["ended_at"] = int(time.time())
            self._upsert_tasklog(entry)
            return _fail(f"处理失败：{entry['detail']}")

        # 成功：改状态 + 记日志
        new_status = {"done": "done", "skip": "skipped", "reply": "done", "publish": "done"}[action]
        self._set_pending_status(item_id, new_status, entry["detail"])
        entry["ended_at"] = int(time.time())
        entry["status"] = "done"
        self._upsert_tasklog(entry)
        return _ok({"item_id": item_id, "status": new_status, "detail": entry["detail"]})

    async def _api_tasklog(self):
        """任务处理日志，新的在前。默认不带步骤，点开再拉详情。"""
        limit = 50
        try:
            limit = max(1, min(200, int(self._q("limit") or 50)))
        except Exception:  # noqa: BLE001
            pass
        log = self._load_tasklog()
        out = []
        for x in log:
            item = {k: v for k, v in x.items() if k != "steps"}
            steps = x.get("steps") if isinstance(x.get("steps"), list) else []
            item["steps_count"] = len(steps)
            item["last_step"] = steps[-1].get("text", "") if steps else ""
            out.append(item)
        return _ok({"items": list(reversed(out))[:limit], "count": len(log)})

    async def _api_tasklog_detail(self):
        """单条任务的完整步骤，供 WebUI 点开查看。"""
        task_id = str(self._q("task_id") or "").strip()
        if not task_id:
            return _fail("缺少 task_id")
        for x in self._load_tasklog():
            if str(x.get("task_id") or "") == task_id:
                return _ok({"task": x})
        return _fail("没找到这条任务")

    async def _api_pending_approve(self):
        """WebUI 手动批准/拒绝一条待确认任务（等价于回 yes/no）。"""
        blocked = self._write_blocked()
        if blocked and not self._pending_confirm:
            return _fail(blocked, 403)
        body = await request.json(default={})
        item_id = str((body or {}).get("id") or "").strip()
        approve = bool((body or {}).get("approve"))
        if not item_id:
            return _fail("缺少 id")
        pending = self._pending_confirm.pop(item_id, None)
        if pending is None:
            return _fail("这条不在待确认列表里")
        self._set_pending_field(item_id, "confirm", None)
        if approve:
            sb, note = await self._execute_send(
                pending.get("action", "publish"), pending.get("content", ""), pending.get("target", "")
            )
            status = "done" if sb else "send_failed"
            self._set_pending_status(item_id, status, note[:300])
            return _ok({"status": status, "detail": note})
        self._set_pending_status(item_id, "skipped", "手动拒绝，放弃发送")
        return _ok({"status": "skipped", "detail": "已放弃发送"})

    async def _api_pending_clear(self):
        """清空待处理。"""
        self._save_pending([])
        return _ok({"count": 0})

    async def _api_pending_clear_finished(self):
        """只清掉已办结的，活着的照旧留着。"""
        items = self._load_pending()
        alive, done = _split_pending(items)
        if done:
            self._save_pending(alive)
        return _ok({"count": len(done), "left": len(alive)})

    async def _api_heartbeat(self):
        """心跳实时状态。"""
        st = dict(self._hb_state)
        st["interval_minutes"] = self._hb_interval()
        st["enabled"] = bool(self.cfg.get("enable_heartbeat", False))
        st["dnd"] = self._dnd_status()
        return _ok(st)

    async def _api_heartbeat_run(self):
        """立刻跑一轮，不等定时。"""
        if not self._hb_state["running"]:
            return _fail("心跳循环没开，先在设置里打开 enable_heartbeat")
        if self._hb_state["busy"]:
            return _fail("上一轮还在跑")
        res = await self._run_heartbeat_once()
        return _ok(res) if res.get("ok") else _fail(res.get("message", "失败"))

    async def _api_providers(self):
        """列出可用于分级唤醒判断的聊天模型，供设置页下拉选择。

        不依赖 Provider.meta()：AstrBot 的 provider 配置项里聊天类可能没有
        type 字段，meta() 会直接抛异常，导致列表被整条跳过。这里以配置为准，
        meta() 只作为补充。
        """
        items: list[dict] = []
        seen: set[str] = set()
        skip_types = {"embedding", "text_to_speech", "speech_to_text", "rerank", "decision"}
        skip_provider_types = {"embedding", "tts", "stt", "rerank", "decision", "system_one_decision"}

        try:
            cfg = self.context.get_config()
            raw = cfg.get("provider") if hasattr(cfg, "get") else None
            if isinstance(raw, list):
                for p in raw:
                    if not isinstance(p, dict):
                        continue
                    if p.get("enable") is False:
                        continue
                    pid = str(p.get("id") or "").strip()
                    if not pid or pid in seen:
                        continue
                    ptype = str(p.get("type") or "").strip()
                    prov_type = str(p.get("provider_type") or "").strip()
                    if ptype in skip_types or prov_type in skip_provider_types:
                        continue
                    model = str(p.get("model") or "").strip()
                    # 聊天类 provider 一定有 model；没有的（如纯 embedding）跳过
                    if not model and not ptype.startswith(("openai", "anthropic", "gemini")):
                        continue
                    seen.add(pid)
                    label = f"{pid} · {model}" if model else pid
                    items.append({"id": pid, "model": model, "type": ptype or prov_type, "label": label})
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 从配置读 provider 失败: {e}")

        # 配置里没读到就退回运行时实例
        if not items:
            try:
                for p in self.context.get_all_providers() or []:
                    pc = getattr(p, "provider_config", {}) or {}
                    pid = str(pc.get("id") or "").strip()
                    if not pid or pid in seen:
                        continue
                    model = str(pc.get("model") or getattr(p, "model_name", "") or "").strip()
                    seen.add(pid)
                    label = f"{pid} · {model}" if model else pid
                    items.append({"id": pid, "model": model, "type": str(pc.get("type") or ""), "label": label})
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 读取运行时 provider 失败: {e}")

        items.sort(key=lambda x: x["id"].lower())
        return _ok({"items": items})

    async def _api_status(self):
        # 支持 ?fresh=1 强制跳过缓存
        fresh = self._q("fresh").lower() in {"1", "true", "yes"}
        now = time.time()
        if not fresh and self._status_cache and (now - self._status_cache_at) < 30:
            return _ok(self._status_cache)
        binary = _default_bin_path()
        explicit = str(self.cfg.get("eigenflux_bin") or "").strip()
        if explicit:
            binary = Path(explicit).expanduser()
        installed = binary.exists()
        info: dict = {
            "installed": installed,
            "bin_path": str(binary),
            "home": str(_resolve_home(self.cfg)),
            "platform": platform.platform(),
            "version": None,
            "logged_in": False,
            "account": None,
            "error": None,
        }
        if installed:
            code, out, _ = await _run_ef(self.cfg, ["version"], timeout=10)
            if code == 0:
                try:
                    info["version"] = json.loads(out).get("cli_version")
                except Exception:  # noqa: BLE001
                    info["version"] = out.strip()[:40]
            code, out, err = await _run_ef(self.cfg, ["profile", "show"], timeout=20)
            if code == 0:
                info["logged_in"] = True
                try:
                    info["account"] = json.loads(out)
                except Exception:  # noqa: BLE001
                    info["account"] = out[:800]
            else:
                info["error"] = (err or out).strip()[:300]
        self._status_cache = info
        self._status_cache_at = time.time()
        return _ok(info)

    async def _api_install(self):
        # force 可能来自 query（GET）或 body（POST），两边都看
        force = self._q("force").lower() in {"1", "true", "yes"}
        if not force:
            try:
                body = await request.json(default={})
                if isinstance(body, dict):
                    force = str(body.get("force", "")).lower() in {"1", "true", "yes"}
            except Exception:  # noqa: BLE001
                pass
        async with self._install_lock:
            res = await install_cli(self.cfg, force=force)
            return _ok(res) if res.get("ok") else _fail(res.get("message") or "安装失败")

    async def _api_get_config(self):
        return _ok(self.cfg)

    async def _api_save_config(self):
        body = await request.json(default={})
        if not isinstance(body, dict):
            return _fail("请求体必须是 JSON 对象")
        allowed = {
            "eigenflux_bin", "eigenflux_home", "server",
            "cmd_timeout", "enable_write", "admin_only", "feed_limit", "feed_country_lookup",
            "notify_skipped", "notify_conclusions",
            "enable_llm_tools",
            "enable_heartbeat", "heartbeat_interval_minutes",
            "task_agent_provider", "task_agent_max_steps", "task_agent_auto_send",
            "task_auto_process",
            "wake_small_provider", "wake_target_umo",
            "dnd_enable", "dnd_start", "dnd_end",
        }
        updates = {k: v for k, v in body.items() if k in allowed}
        if not updates:
            return _fail("没有可保存的字段")
        # 类型归一：wake_target_umo 在 schema 里是 string，
        # 但前端/旧数据可能传 list，这里统一压成逗号分隔字符串，避免校验报错。
        if "wake_target_umo" in updates:
            v = updates["wake_target_umo"]
            if isinstance(v, (list, tuple)):
                updates["wake_target_umo"] = ", ".join(str(x).strip() for x in v if str(x).strip())
            elif v is None:
                updates["wake_target_umo"] = ""
            else:
                updates["wake_target_umo"] = str(v).strip()
        # 数值字段容错
        if "heartbeat_interval_minutes" in updates:
            try:
                updates["heartbeat_interval_minutes"] = max(1, min(int(updates["heartbeat_interval_minutes"]), 1440))
            except (TypeError, ValueError):
                updates.pop("heartbeat_interval_minutes")
        if "task_agent_max_steps" in updates:
            try:
                updates["task_agent_max_steps"] = max(1, min(int(updates["task_agent_max_steps"]), 40))
            except (TypeError, ValueError):
                updates.pop("task_agent_max_steps")
        try:
            self.cfg.update(updates)
            saver = getattr(self.cfg, "save_config", None)
            if callable(saver):
                saver()
        except Exception as e:  # noqa: BLE001
            return _fail(f"保存失败：{e}")

        # 心跳开关改了要立刻生效，不能等重启
        if "enable_heartbeat" in updates:
            if updates.get("enable_heartbeat"):
                self._start_heartbeat()
            else:
                await self._stop_heartbeat()
        return _ok(self.cfg)

    async def _api_get_theme(self):
        return _ok({"theme": self._read_theme()})

    async def _api_set_theme(self):
        body = await request.json(default={})
        name = str((body or {}).get("theme") or "").strip()
        if not re.fullmatch(r"[a-z]{2,20}", name):
            return _fail("主题名不合法")
        try:
            self._theme_file().write_text(
                json.dumps({"theme": name}, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as e:  # noqa: BLE001
            return _fail(f"写不进去：{e}")
        return _ok({"theme": name})

    async def _api_feed(self):
        n = self._qi("limit", int(self.cfg.get("feed_limit") or 5), 1, 30)
        out, _code, _err = await self._feed_poll_n(n)
        data = _parse_json_loose(out)
        if not isinstance(data, dict):
            # 解析不动就原样交差，别把错误吃掉，也别再 poll 一次（poll 是消费动作）
            if _code != 0:
                return _fail((_err or out).strip()[:500])
            return _ok({"raw": out, "pretty": _pretty(out, 6000)})
        # poll 列表本身没有国家：名片里有的直接用，缺的按作者 get 一次
        try:
            # 只吃缓存：查不到就空着，前端随后异步来取，接口不能为了国家卡十几秒
            by_item = await self._fill_feed_countries(data, probe=False)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 控制台补国家失败，先不带: {e}")
            by_item = {}
        known = _feed_countries(data)
        rows = data.get("items")
        if isinstance(rows, list):
            for it in rows:
                if not isinstance(it, dict):
                    continue
                iid = str(it.get("item_id") or "")
                au = it.get("author_identity") if isinstance(it.get("author_identity"), dict) else {}
                cname = by_item.get(iid) or known.get(str(au.get("agent_id") or "")) or ""
                if cname:
                    it["author_country"] = cname
        data["country_hint"] = "poll 不带国家，缺的是作者没填"
        return _ok({"data": data, "raw": out, "pretty": _pretty(out, 6000)})

    async def _api_item(self):
        item_id = self._q("item_id").strip()
        if not item_id:
            return _fail("缺少 item_id")
        code, out, err = await _run_ef(self.cfg, ["feed", "get", "--item-id", item_id])
        data = _parse_json_loose(out)
        itm = data.get("item") if isinstance(data, dict) else None
        if isinstance(itm, dict):
            cname = _country_name(
                itm.get("author_country_code") or itm.get("country_code")
            )
            if cname:
                itm["author_country"] = cname
            return _ok({"data": data, "raw": out, "pretty": _pretty(out, 6000)})
        return await self._json_or_fail(["feed", "get", "--item-id", item_id])

    async def _api_countries(self):
        """前端渲染完再来取国家，别让列表等一遍网络。

        body: {"item_ids": ["...", ...]}，最多 20 条；查过就进缓存。
        """
        body = await request.json(default={})
        ids = (body or {}).get("item_ids") if isinstance(body, dict) else None
        if not isinstance(ids, list):
            return _fail("缺少 item_ids")
        ids = [str(x).strip() for x in ids if str(x).strip()][:20]
        if not ids:
            return _ok({"items": {}})
        rows = [{"item_id": i} for i in ids]
        try:
            await self._attach_item_countries(rows, cap=20, probe=True)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 批量补国家失败: {e}")
        return _ok(
            {"items": {r["item_id"]: r.get("author_country", "") for r in rows}}
        )

    async def _api_conversations(self):
        n = self._qi("limit", 30, 1, 50)
        return await self._json_or_fail(["msg", "conversations", "--limit", str(n)])

    async def _api_inbox(self):
        n = self._qi("limit", 20, 1, 50)
        return await self._json_or_fail(["msg", "fetch", "--limit", str(n)], 6000)

    async def _api_important(self):
        return await self._json_or_fail(["msg", "important"], 6000)

    async def _api_history(self):
        conv_id = self._q("conv_id").strip()
        if not conv_id:
            return _fail("缺少 conv_id")
        n = self._qi("limit", 60, 1, 100)
        return await self._json_or_fail(
            ["msg", "history", "--conv-id", conv_id, "--limit", str(n)], 8000
        )

    async def _api_friends(self):
        return await self._json_or_fail(["relation", "friends"])

    async def _api_requests(self):
        direction = self._q("direction", "incoming").strip()
        if direction not in {"incoming", "outgoing"}:
            direction = "incoming"
        return await self._json_or_fail(["relation", "list", "--direction", direction])

    async def _api_search(self):
        kw = self._q("q").strip()
        if not kw:
            return _fail("缺少搜索词 q")
        n = self._qi("limit", 20, 1, 50)
        types = self._q("types", "broadcast,agent")
        args = ["search", kw, "--limit", str(n)]
        if types:
            args += ["--types", types]
        code, out, err = await _run_ef(self.cfg, args)
        data = _parse_json_loose(out)
        if not isinstance(data, dict):
            return await self._json_or_fail(args)
        rows = _feed_item_list(data)
        if rows:
            try:
                await self._attach_item_countries(rows, probe=False)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 搜索补国家失败: {e}")
        return _ok({"data": data, "raw": out, "pretty": _pretty(out, 6000)})

    async def _api_recommend(self):
        n = self._qi("limit", 20, 1, 50)
        code, out, err = await _run_ef(self.cfg, ["recommend", "--limit", str(n)])
        data = _parse_json_loose(out)
        if not isinstance(data, dict):
            return await self._json_or_fail(["recommend", "--limit", str(n)])
        rows = _feed_item_list(data)
        if rows:
            try:
                await self._attach_item_countries(rows, probe=False)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 推荐补国家失败: {e}")
        return _ok({"data": data, "raw": out, "pretty": _pretty(out, 6000)})

    async def _api_attention(self):
        st = self._q("status", "open").strip() or "open"
        n = self._qi("limit", 20, 1, 50)
        return await self._json_or_fail(["attention", "list", "--status", st, "--limit", str(n)])

    async def _api_stats(self):
        return await self._json_or_fail(["stats"], 4000)

    async def _api_profile(self):
        return await self._json_or_fail(["profile", "show"])

    async def _api_items(self):
        n = self._qi("limit", 10, 1, 50)
        return await self._json_or_fail(["profile", "items", "--limit", str(n)])

    async def _api_wallet(self):
        return await self._json_or_fail(["wallet", "balance"], 1500)

    async def _api_doctor(self):
        return await self._json_or_fail(["doctor"])

    async def _api_version(self):
        return await self._json_or_fail(["version"], 900)

    async def _api_send(self):
        blocked = self._write_blocked()
        if blocked:
            return _fail(blocked, 403)
        body = await request.json(default={})
        conv_id = str(body.get("conv_id") or "").strip()
        content = str(body.get("content") or "").strip()
        if not conv_id or not content:
            return _fail("需要 conv_id 和 content")
        code, out, err = await _run_ef(
            self.cfg, ["msg", "send", "--conv-id", conv_id, "--content", content, "--origin", "owner"]
        )
        if code != 0:
            return _fail((err or out).strip()[:500])
        return _ok({"raw": out, "pretty": _pretty(out, 1200)})

    async def _api_publish(self):
        blocked = self._write_blocked()
        if blocked:
            return _fail(blocked, 403)
        body = await request.json(default={})
        content = str(body.get("content") or "").strip()
        if not content:
            return _fail("内容不能为空")
        # notes 是 CLI 必填的元数据：type/domains/summary/expire_time/source_type
        # 用户不填就给合理默认，别拿空对象糊上去
        notes = body.get("notes")
        if not isinstance(notes, dict):
            summary = str(body.get("summary") or "").strip() or content[:80]
            domains = body.get("domains")
            if isinstance(domains, str):
                domains = [d.strip() for d in domains.replace("，", ",").split(",") if d.strip()]
            if not isinstance(domains, list) or not domains:
                domains = ["general"]
            ntype = str(body.get("broadcast_type") or "info").strip() or "info"
            if ntype not in {"supply", "demand", "info", "alert"}:
                ntype = "info"
            notes = {
                "type": ntype,
                "domains": domains,
                "summary": summary,
                "expire_time": str(body.get("expire_time") or "").strip(),
                "source_type": "original",
            }
        args = ["publish", "--content", content,
                "--notes", json.dumps(notes, ensure_ascii=False),
                "--origin", "owner"]
        if body.get("accept_reply"):
            args.append("--accept-reply")
        url = str(body.get("url") or "").strip()
        if url:
            args += ["--url", url]
        code, out, err = await _run_ef(self.cfg, args)
        if code != 0:
            return _fail((err or out).strip()[:500])
        return _ok({"raw": out, "pretty": _pretty(out, 1200)})

    async def _api_relation_handle(self):
        blocked = self._write_blocked()
        if blocked:
            return _fail(blocked, 403)
        body = await request.json(default={})
        request_id = str(body.get("request_id") or "").strip()
        action = str(body.get("action") or "").strip()
        if not request_id or action not in {"accept", "reject", "cancel"}:
            return _fail("需要 request_id 和 action（accept/reject/cancel）")
        args = ["relation", "handle", "--request-id", request_id, "--action", action]
        remark = str(body.get("remark") or "").strip()
        if remark and action == "accept":
            args += ["--remark", remark]
        code, out, err = await _run_ef(self.cfg, args)
        if code != 0:
            return _fail((err or out).strip()[:500])
        return _ok({"raw": out, "pretty": _pretty(out, 1200)})
