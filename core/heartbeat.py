"""心跳：定时拉一次 Feed，有新东西就推。"""

from __future__ import annotations

import asyncio
import time

from astrbot.api import logger

from .cli import _parse_json_loose, _run_ef


class HeartbeatMixin:

    def _hb_interval(self) -> int:
        try:
            v = int(self.cfg.get("heartbeat_interval_minutes", 5))
        except (TypeError, ValueError):
            v = 5
        return max(1, min(v, 1440))

    def _start_heartbeat(self):
        if self._hb_task and not self._hb_task.done():
            return
        self._hb_stop.clear()
        self._hb_state["running"] = True
        self._hb_task = asyncio.create_task(self._heartbeat_loop())
        logger.info(f"[EigenFlux] 心跳循环已启动，间隔 {self._hb_interval()} 分钟")

    async def _stop_heartbeat(self):
        self._hb_stop.set()
        self._hb_state["running"] = False
        task = self._hb_task
        self._hb_task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        logger.info("[EigenFlux] 心跳循环已停止")

    async def _heartbeat_loop(self):
        """常驻循环：定时跑一轮 plan，不另起调度器。"""
        # 启动后先等一会，别和宿主抢启动资源；也避免每次重载插件都立刻
        # 拉一次 Feed 并推送给主人（重载频繁时会变成刷屏）。给 60 秒暖机期。
        try:
            await asyncio.wait_for(self._hb_stop.wait(), timeout=60)
            return
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            return

        while not self._hb_stop.is_set():
            # 免打扰：时段内不接新任务，直接跳过本轮。
            # 注意：这里只在「新一轮开始前」判断；正在执行的那一轮（await 中）
            # 不会被中断，会自然做完并提交，满足「做完再下线」。
            if self._in_dnd_window():
                if not self._hb_state.get("dnd_offline"):
                    self._hb_state["dnd_offline"] = True
                    self._hb_state["last_summary"] = "免打扰时段，已下线"
                    logger.info("[EigenFlux] 进入免打扰时段，暂停接新任务")
                # 短间隔轮询，出时段能及时自动上线
                try:
                    await asyncio.wait_for(self._hb_stop.wait(), timeout=60)
                    break
                except asyncio.TimeoutError:
                    continue
                except asyncio.CancelledError:
                    break
            if self._hb_state.get("dnd_offline"):
                self._hb_state["dnd_offline"] = False
                self._hb_state["last_summary"] = "免打扰结束，已上线"
                logger.info("[EigenFlux] 免打扰结束，恢复上线")

            try:
                await self._run_heartbeat_once()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                logger.error(f"[EigenFlux] 心跳循环异常: {e}", exc_info=True)
                self._hb_state["last_error"] = str(e)[:300]
                self._hb_state["failures"] += 1
                self._hb_state["consecutive_failures"] += 1

            interval = self._hb_interval() * 60
            # 连续失败时退避，最多 4 倍
            backoff = min(4, 2 ** max(0, self._hb_state["consecutive_failures"] - 1))
            wait = interval * backoff if self._hb_state["consecutive_failures"] else interval
            self._hb_state["next_run_at"] = int(time.time() + wait)
            try:
                await asyncio.wait_for(self._hb_stop.wait(), timeout=wait)
                break
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

    async def _run_heartbeat_once(self) -> dict:
        """跑一轮心跳：plan → 执行必要阶段 → 回报。"""
        if self._hb_state["busy"]:
            return {"ok": False, "message": "上一轮还在跑"}
        self._hb_state["busy"] = True
        started = time.time()
        self._hb_state["last_run_at"] = int(started)
        try:
            # 1) 拿计划。用 JSON 格式才拿得到 cycle_id / agent_prompt；
            #    --format agent 输出的是纯文本，解析不出结构化字段。
            code, out, err = await _run_ef(self.cfg, [
                "heartbeat", "plan", "--shell", "posix",
            ], timeout=120)
            if code != 0:
                raise RuntimeError((err or out).strip()[:300] or "heartbeat plan 失败")

            plan = _parse_json_loose(out) or {}
            cycle_id = str(plan.get("cycle_id") or "").strip()
            prompt = str(plan.get("agent_prompt") or "").strip()
            self._hb_state["last_cycle_id"] = cycle_id

            if not prompt:
                raise RuntimeError(f"计划里没有 agent_prompt（cycle={cycle_id or '空'}）")

            # 2) 按计划跑确定性阶段（不依赖模型判断，避免只吐文本、也不烧 token）
            summary = await self._execute_plan(cycle_id, plan)
            self._hb_state["last_ok_at"] = int(time.time())
            self._hb_state["last_summary"] = summary[:300]
            self._hb_state["cycles"] += 1
            self._hb_state["consecutive_failures"] = 0
            logger.info(f"[EigenFlux] 心跳完成 cycle={cycle_id} {summary[:120]}")
            return {"ok": True, "message": summary, "cycle_id": cycle_id}
        except Exception as e:  # noqa: BLE001
            self._hb_state["last_error"] = str(e)[:300]
            self._hb_state["failures"] += 1
            self._hb_state["consecutive_failures"] += 1
            logger.warning(f"[EigenFlux] 心跳失败: {e}")
            return {"ok": False, "message": str(e)[:300]}
        finally:
            self._hb_state["busy"] = False
