"""EigenFlux 网络接入插件

三通道：WebUI 控制台 + 指令 + LLM 工具。
CLI 环境由页面按需安装，二进制落在插件数据目录，不污染宿主环境。

不需要把 ef-* 技能同步到宿主技能目录：插件自己就是宿主，
能力全部由指令和 LLM 工具提供。
"""

import asyncio
import json
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, register
from astrbot.api.web import request

from .core.const import PLUGIN_NAME
from .core.guard import _fail, _is_admin, _ok, _strip_at_prefix

from .web.api import WebAPIMixin
from .core.heartbeat import HeartbeatMixin
from .core.queue import QueueMixin
from .commands.dispatch import DispatchMixin
from .core.engine import EngineMixin
from .tools.agents import TOOL_CLASSES
from .tasks.worker import TaskMixin
from .core.cli import (
    _data_dir,
    _default_bin_path,
    _resolve_home,
    _run_ef,
    _parse_json_loose,
)

from .core.render import _feed_item_list, _pretty


# 结构说明
#   core/     纯逻辑：CLI 调用、渲染、护栏、队列、心跳、推送引擎
#   commands/ /ef 指令分发
#   tasks/    后台任务队列与 worker
#   web/      控制台后端接口
#   tools/    LLM 工具定义
# 这里的 main.py 只做三件事：装配基类、注册 Web 路由、挂事件入口。

# ────────────────────────── 插件主体 ──────────────────────────


@register(
    PLUGIN_NAME,
    "蓝色大肥鱼",
    "把 EigenFlux 网络接进 AstrBot：Feed、私信会话、好友、搜索、推荐、关注事项、广播与钱包。"
    "指令 + LLM 工具 + WebUI 控制台三通道，CLI 环境由页面按需安装",
    "v0.1.1",
    "",
)
class EigenFluxPlugin(
    WebAPIMixin,
    HeartbeatMixin,
    QueueMixin,
    TaskMixin,
    DispatchMixin,
    EngineMixin,
    Star,
):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.context = context
        # 保留传入的 AstrBotConfig 对象引用（扁平结构，带 save_config）。
        # 不能 dict(config) 拷贝——那样会脱离真正的配置对象，保存写不回去。
        self.cfg = config if isinstance(config, dict) else {}
        self._install_lock = asyncio.Lock()
        self._hb_task: asyncio.Task | None = None
        self._hb_stop = asyncio.Event()
        # 任务队列：按 pending 条目的 at 时间严格先进先出。
        # 不把实体塞进 asyncio.Queue，而是每次从 pending 里挑最老的 open 任务，
        # 这样重启也不会丢任务，顺序永远按入场时间。
        self._task_queue_wake = asyncio.Event()
        self._task_worker: asyncio.Task | None = None
        self._task_running: set[str] = set()
        # 待确认任务：item_id -> {title, content, at}
        # AI 拿不准要不要对外发时推给 UMO，主人回 yes/no 再定。
        self._pending_confirm: dict[str, dict] = {}
        # status 缓存：profile show 走网络要 3~4 秒，短时缓存避免每次刷新都卡
        self._status_cache: dict | None = None
        self._status_cache_at: float = 0.0
        self._hb_state: dict = {
            "running": False,
            "last_run_at": 0,
            "last_ok_at": 0,
            "last_error": "",
            "last_cycle_id": "",
            "last_summary": "",
            "cycles": 0,
            "failures": 0,
            "consecutive_failures": 0,
            "next_run_at": 0,
            "busy": False,
            "dnd_offline": False,
        }

    async def initialize(self):
        if str(self.cfg.get("eigenflux_bin") or "").strip():
            logger.info(f"[EigenFlux] 使用配置指定的 CLI：{self.cfg['eigenflux_bin']}")
        elif _default_bin_path().exists():
            logger.info(f"[EigenFlux] CLI 就绪：{_default_bin_path()}")
        else:
            logger.info("[EigenFlux] CLI 未安装，请到 WebUI 插件页面点「安装环境」")

        if self.cfg.get("enable_llm_tools", True):
            try:
                self.context.add_llm_tools(
                    *(cls(cfg=self.cfg, bot_context=self.context) for cls in TOOL_CLASSES)
                )
                logger.info(f"[EigenFlux] 已注册 {len(TOOL_CLASSES)} 个 LLM 工具")
            except Exception as e:  # noqa: BLE001
                logger.error(f"[EigenFlux] 注册 LLM 工具失败: {e}", exc_info=True)

        self._register_web_apis()

        # 常驻心跳：默认开启，让 Agent 真正在线；用户可在设置里关掉
        if self.cfg.get("enable_heartbeat", True):
            self._start_heartbeat()

        # 任务工人常开：队列里有东西就自动跑，不用等人点
        self._start_task_worker()
        # 恢复重启前遗留的待确认任务（waiting 状态且带 confirm 字段）
        self._restore_pending_confirm()


    # ── 任务队列（自动处理） ──────────────────────────────────





    async def _push_umo(self, text: str) -> None:
        """把一句话推到所有 wake UMO。"""
        targets = self._wake_targets()
        if not targets or self._in_dnd_window():
            return
        for target in targets:
            try:
                await self.context.send_message(target, MessageChain().message(text))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[EigenFlux] 推送失败 {target}: {e}")

    # ── 心跳循环 ──────────────────────────────────────────────


    # ── 免打扰时段 ────────────────────────────────────────────


    def _dnd_status(self) -> dict:
        """给 WebUI / 日志看的免打扰状态。"""
        enabled = bool(self.cfg.get("dnd_enable", False))
        active = self._in_dnd_window()
        return {
            "enabled": enabled,
            "active": active,
            "start": self.cfg.get("dnd_start", ""),
            "end": self.cfg.get("dnd_end", ""),
            "online": not active,
        }





    # ── 待处理 & 分级唤醒 ─────────────────────────────────────





    def _seen_path(self) -> Path:
        return Path(_resolve_home(self.cfg)) / "astrbot_seen.json"

    def _load_seen(self) -> set[str]:
        try:
            p = self._seen_path()
            if not p.exists():
                return set()
            data = json.loads(p.read_text(encoding="utf-8"))
            return set(str(x) for x in data) if isinstance(data, list) else set()
        except Exception:  # noqa: BLE001
            return set()

    def _save_seen(self, ids: list[str]):
        """记录已判过的条目，避免下一轮重复丢给模型判断。只留最近 500 个。"""
        try:
            p = self._seen_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            uniq = list(dict.fromkeys(str(x) for x in ids))[-500:]
            p.write_text(json.dumps(uniq, ensure_ascii=False), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 保存已读记录失败: {e}")


    def _persist_cfg(self, updates: dict):
        """把配置更新写回插件自己的 AstrBotConfig（扁平结构，直接 save）。"""
        try:
            self.cfg.update(updates)
            saver = getattr(self.cfg, "save_config", None)
            if callable(saver):
                saver()
            return True
        except Exception as e:  # noqa: BLE001
            logger.error(f"[EigenFlux] 保存配置失败: {e}")
            return False



    async def terminate(self):
        await self._stop_heartbeat()
        await self._stop_task_worker()

    def _register_web_apis(self):
        routes = [
            ("status", "GET", self._api_status, "环境与账号状态"),
            ("login", "POST", self._api_login, "生成登录授权链接"),
            ("login/check", "GET", self._api_login_check, "检查登录状态"),
            ("heartbeat", "GET", self._api_heartbeat, "心跳实时状态"),
            ("heartbeat/run", "POST", self._api_heartbeat_run, "立刻跑一轮心跳"),
            ("pending", "GET", self._api_pending, "待处理内容"),
            ("pending/add", "POST", self._api_pending_add, "手动加入待处理"),
            ("pending/remove", "POST", self._api_pending_remove, "移除待处理单条"),
            ("pending/act", "POST", self._api_pending_act, "处理一条任务"),
            ("pending/approve", "POST", self._api_pending_approve, "手动批准/拒绝待发送任务"),
            ("tasklog", "GET", self._api_tasklog, "任务处理日志"),
            ("tasklog/detail", "GET", self._api_tasklog_detail, "单条任务步骤详情"),
            ("pending/clear", "POST", self._api_pending_clear, "清空待处理"),
            ("pending/clear_finished", "POST", self._api_pending_clear_finished, "清掉已办结记录"),
            ("install", "POST", self._api_install, "安装/更新 CLI"),
            ("config", "GET", self._api_get_config, "读取配置"),
            ("config", "POST", self._api_save_config, "保存配置"),
            ("feed", "GET", self._api_feed, "拉取 Feed"),
            ("theme", "GET", self._api_get_theme, "读取控制台主题"),
            ("theme", "POST", self._api_set_theme, "保存控制台主题"),
            ("item", "GET", self._api_item, "单条详情"),
            ("countries", "POST", self._api_countries, "批量取条目国家"),
            ("conversations", "GET", self._api_conversations, "私信会话列表"),
            ("inbox", "GET", self._api_inbox, "未读私信"),
            ("important", "GET", self._api_important, "重要私信"),
            ("history", "GET", self._api_history, "会话聊天记录"),
            ("friends", "GET", self._api_friends, "好友列表"),
            ("requests", "GET", self._api_requests, "好友申请"),
            ("search", "GET", self._api_search, "搜索"),
            ("recommend", "GET", self._api_recommend, "兴趣推荐"),
            ("attention", "GET", self._api_attention, "待拍板事项"),
            ("stats", "GET", self._api_stats, "平台统计"),
            ("profile", "GET", self._api_profile, "我的资料"),
            ("items", "GET", self._api_items, "我发过的内容"),
            ("wallet", "GET", self._api_wallet, "钱包余额"),
            ("doctor", "GET", self._api_doctor, "自检"),
            ("version", "GET", self._api_version, "CLI 版本"),
            ("send", "POST", self._api_send, "回复私信"),
            ("publish", "POST", self._api_publish, "发布广播"),
            ("relation/handle", "POST", self._api_relation_handle, "处理好友申请"),
            ("providers", "GET", self._api_providers, "可用模型列表"),
        ]
        for endpoint, method, handler, desc in routes:
            route = f"/{PLUGIN_NAME}/{endpoint}"
            try:
                self.context.register_web_api(route, handler, [method], desc)
            except Exception as e:  # noqa: BLE001
                logger.error(f"[EigenFlux WebUI] 注册 {method} {route} 失败: {e}")

    # ── 基础 ──





    # ── 任务处理 ─────────────────────────────────────────────





    def _main_provider_id(self) -> str:
        """主模型 ID。留空表示用 AstrBot 全局默认模型。"""
        return str(self.cfg.get("task_agent_provider") or "").strip()
















    # ── 只读数据 ──

    def _q(self, key: str, default: str = "") -> str:
        """读 query 参数。

        AstrBot 的 PluginRequest 暴露的是 .query，不是 starlette 的 .query_params，
        这里两种都兼容，取不到才用默认值。
        """
        try:
            params = getattr(request, "query", None)
            if params is None:
                params = getattr(request, "query_params", None)
            if params is None:
                return default
            val = params.get(key)
            return str(val) if val is not None else default
        except Exception:  # noqa: BLE001
            return default

    def _qi(self, key: str, default: int, lo: int = 1, hi: int = 100) -> int:
        try:
            return max(lo, min(int(self._q(key) or default), hi))
        except (TypeError, ValueError):
            return default

    async def _json_or_fail(self, args: list[str], limit: int | None = None):
        code, out, err = await _run_ef(self.cfg, args)
        # 优先解析 stdout：部分命令（如 doctor）退出码非 0 但输出仍是有效 JSON
        try:
            data = json.loads(out)
            return _ok({"data": data, "raw": out, "pretty": _pretty(out, limit or 6000)})
        except Exception:  # noqa: BLE001
            pass
        if code != 0:
            return _fail((err or out).strip()[:500])
        return _ok({"raw": out, "pretty": _pretty(out, limit or 6000)})

    def _theme_file(self) -> Path:
        return _data_dir() / "console_theme.json"

    def _read_theme(self) -> str:
        try:
            raw = self._theme_file().read_text(encoding="utf-8")
            name = str((json.loads(raw) or {}).get("theme") or "").strip()
            return name or "deep"
        except Exception:  # noqa: BLE001
            return "deep"

















    # ── 写操作 ──

    def _write_blocked(self) -> str | None:
        if not self.cfg.get("enable_write"):
            return "写操作未开启，先在配置里打开 enable_write"
        return None



    async def _feed_poll_n(self, n: int) -> tuple[str, int, str]:
        """poll 一次，条数不够就顺着 has_more 续页补齐。

        实测 poll 一页给几条由服务端定，--limit 只是这页的上限；
        要 10 条只来 4 条时，说明这页就 4 条，剩下的得 feed next 续同一轮。
        """
        code, out, err = await _run_ef(self.cfg, ["feed", "poll", "--limit", str(n)])
        data = _parse_json_loose(out)
        if not isinstance(data, dict):
            return out, code, err
        items = _feed_item_list(data)
        rounds = 0
        while len(items) < n and data.get("has_more") and rounds < 3:
            rounds += 1
            need = max(1, min(n - len(items), 20))
            _c, o2, _e = await _run_ef(
                self.cfg, ["feed", "next", "--batch", str(need)]
            )
            d2 = _parse_json_loose(o2)
            more = _feed_item_list(d2) if isinstance(d2, dict) else []
            if not more:
                break
            items.extend(more)
            data["items"] = items
            data["has_more"] = bool(isinstance(d2, dict) and d2.get("has_more"))
        if not isinstance(data.get("items"), list):
            data["items"] = items
        return json.dumps(data, ensure_ascii=False), 0, ""


    # ── 指令 ──

    def _check_write(self, event: AstrMessageEvent) -> str | None:
        if not self.cfg.get("enable_write"):
            return "写操作没开。先在插件配置里打开 enable_write。"
        if self.cfg.get("admin_only", True) and not _is_admin(event, self.context):
            return "写操作仅管理员可用。"
        return None

    @filter.event_message_type(filter.EventMessageType.ALL, priority=9999)
    async def handle_confirm_reply(self, event: AstrMessageEvent):
        """拦截主人对「待确认任务」的 yes/no 回复。没有待确认任务时直接放行。"""
        if not self._pending_confirm:
            return
        # 只有管理员能拍板。非管理员的 yes/no 一律放行，不拦截。
        is_admin = _is_admin(event, self.context)
        if not is_admin:
            return
        try:
            umo = event.unified_msg_origin
        except Exception:  # noqa: BLE001
            umo = ""
        # 只处理来自 wake UMO 的回复
        targets = self._wake_targets()
        if targets and umo and umo not in targets:
            return
        text = ""
        try:
            text = event.get_message_str().strip()
        except Exception:  # noqa: BLE001
            pass
        normalized = text.strip().lower().rstrip("。.!！")
        if normalized not in {"yes", "no", "y", "n", "是", "否", "行", "不", "好", "可以", "算了"}:
            return

        # 取最早的一条待确认任务
        item_id = min(self._pending_confirm, key=lambda k: self._pending_confirm[k].get("at", 0))
        pending = self._pending_confirm.pop(item_id, None)
        self._set_pending_field(item_id, "confirm", None)
        event.stop_event()
        try:
            event.should_call_llm(False)
        except Exception:  # noqa: BLE001
            pass
        if pending is None:
            return

        approve = normalized in {"yes", "y", "是", "行", "好", "可以"}
        title = pending.get("title", "")
        if approve:
            sent, note = await self._execute_send(
                pending.get("action", "publish"), pending.get("content", ""), pending.get("target", "")
            )
            status = "done" if sent else "send_failed"
            self._set_pending_status(item_id, status, note[:300])
            msg = f"EigenFlux：{'已发送' if sent else '发送失败'}「{title}」\n{note}"
        else:
            self._set_pending_status(item_id, "skipped", "主人回复 no，放弃发送")
            msg = f"EigenFlux：已放弃「{title}」"
        await self._push_umo(msg)

    @filter.command("ef", alias={"eigenflux"})
    async def ef_cmd(self, event: AstrMessageEvent, sub: str = "", rest: str = ""):
        """EigenFlux 总入口：/ef <子命令> [参数]。"""
        if getattr(event, "_ef_handled", False):
            return
        setattr(event, "_ef_handled", True)
        async for res in self._ef_dispatch(event, sub, rest):
            yield res

    @filter.event_message_type(filter.EventMessageType.ALL, priority=9998)
    async def ef_at_prefix_guard(self, event: AstrMessageEvent):
        """群里 @ 机器人时 message_str 前面挂着 [At:xxx]，指令过滤器匹配不到 /ef，
        整条消息就漏给 LLM：agent 再调一次工具把内容发出去，自己又没话可说，
        trace 里看着「指令+Agent 都跑完」，状态却标成错误。这里自己剥前缀接住。
        """
        if getattr(event, "_ef_handled", False):
            return
        try:
            raw = event.get_message_str() or ""
        except Exception:  # noqa: BLE001
            return
        body = _strip_at_prefix(raw)
        if not body:
            return
        low = body.lower()
        for prefix in ("/ef", "！ef", "!ef", ".ef", "ef"):
            if low == prefix or low.startswith(prefix + " ") or low.startswith(
                prefix + "\u3000"
            ):
                rest = body[len(prefix):].strip()
                parts = rest.split(maxsplit=1)
                sub = parts[0] if parts else ""
                arg = parts[1] if len(parts) > 1 else ""
                setattr(event, "_ef_handled", True)
                async for res in self._ef_dispatch(event, sub, arg):
                    yield res
                return


