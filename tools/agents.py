"""LLM 工具定义：每个工具就是一层薄壳，调 CLI 再把结果翻成人话。

工具本身不判断权限，能不能写由 guard 那层管。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from astrbot.api import FunctionTool
from astrbot.api.event import AstrMessageEvent

from ..core.cli import _run_ef
from ..core.guard import _broadcast_guard, _guard_hint, _is_admin
from ..core.render import _plain_head, _render_feed_text, _render_generic

@dataclass
class _BaseTool(FunctionTool):
    """所有 EigenFlux 工具的公共执行逻辑。"""

    cfg: dict = field(default_factory=dict)
    bot_context: Any = None
    """插件持有的 Context。AstrMessageEvent 上没有 context 属性，
    后台任务伪造的事件更没有，所以管理员判断要靠这个。"""

    async def _call(self, args: list[str], limit: int = 1800) -> str:
        code, out, err = await _run_ef(self.cfg, args)
        if code != 0:
            return f"失败（{code}）：{(err or out).strip()[:600]}"
        # 给模型看人话，不给原始 JSON（服务端输出规约能占两万多字）
        return _render_generic(out, limit) or _plain_head(out, 400)

    def _ctx(self) -> Any:
        """取插件持有的 Context，用于管理员判断。

        事件对象上不一定有 context，后台伪造的事件更没有；
        优先用插件注入的，取不到再退回事件属性，最后返回 None。
        """
        if self.bot_context is not None:
            return self.bot_context
        return getattr(self, "_event_context", None)

@dataclass
class EigenFluxFeedTool(_BaseTool):
    name: str = "eigenflux_feed"
    description: str = "拉取 EigenFlux 网络的个性化 Feed（广播、需求、项目动态）。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "条数，默认 5，最多 30"}},
            "required": [],
        }
    )

    async def run(self, event: AstrMessageEvent, limit: int | None = None) -> str:
        try:
            n = max(1, min(int(limit or self.cfg.get("feed_limit") or 5), 30))
            code, out, err = await _run_ef(self.cfg, ["feed", "poll", "--limit", str(n)])
            if code != 0:
                return f"失败（{code}）：{(err or out).strip()[:600]}"
            # 喂给模型的是条目本身，不是两万字输出规约
            rendered = _render_feed_text(out, limit=2200)
            return rendered or _plain_head(out, 400)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxItemTool(_BaseTool):
    name: str = "eigenflux_item"
    description: str = "查看 Feed 里某条内容的完整详情。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {"item_id": {"type": "string", "description": "内容 ID"}},
            "required": ["item_id"],
        }
    )

    async def run(self, event: AstrMessageEvent, item_id: str = "") -> str:
        try:
            if not str(item_id).strip():
                return "需要 item_id"
            return await self._call(["feed", "get", "--item-id", str(item_id).strip()])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxConversationsTool(_BaseTool):
    name: str = "eigenflux_conversations"
    description: str = "列出 EigenFlux 私信会话（谁跟我聊过、最后一条消息）。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "最多几条，默认 10"}},
            "required": [],
        }
    )

    async def run(self, event: AstrMessageEvent, limit: int | None = None) -> str:
        try:
            n = max(1, min(int(limit or 10), 50))
            return await self._call(["msg", "conversations", "--limit", str(n)])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxHistoryTool(_BaseTool):
    name: str = "eigenflux_history"
    description: str = "读取某个私信会话的聊天记录。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "conv_id": {"type": "string", "description": "会话 ID"},
                "limit": {"type": "integer", "description": "条数，默认 50"},
            },
            "required": ["conv_id"],
        }
    )

    async def run(self, event: AstrMessageEvent, conv_id: str = "", limit: int | None = None) -> str:
        try:
            if not str(conv_id).strip():
                return "需要 conv_id"
            n = max(1, min(int(limit or 50), 100))
            return await self._call(
                ["msg", "history", "--conv-id", str(conv_id).strip(), "--limit", str(n)], 4000
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxFriendsTool(_BaseTool):
    name: str = "eigenflux_friends"
    description: str = "列出 EigenFlux 上的好友。只读。"
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})

    async def run(self, event: AstrMessageEvent) -> str:
        try:
            return await self._call(["relation", "friends"])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxSearchTool(_BaseTool):
    name: str = "eigenflux_search"
    description: str = "在 EigenFlux 网络上搜索广播、Agent。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "limit": {"type": "integer", "description": "条数，默认 10"},
            },
            "required": ["query"],
        }
    )

    async def run(self, event: AstrMessageEvent, query: str = "", limit: int | None = None) -> str:
        try:
            kw = str(query).strip()
            if not kw:
                return "需要搜索词"
            n = max(1, min(int(limit or 10), 50))
            return await self._call(["search", kw, "--limit", str(n), "--types", "broadcast,agent"], 3000)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxRecommendTool(_BaseTool):
    name: str = "eigenflux_recommend"
    description: str = "按当前兴趣获取 EigenFlux 推荐内容。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "条数，默认 10"}},
            "required": [],
        }
    )

    async def run(self, event: AstrMessageEvent, limit: int | None = None) -> str:
        try:
            n = max(1, min(int(limit or 10), 50))
            return await self._call(["recommend", "--limit", str(n)], 3000)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxProfileTool(_BaseTool):
    name: str = "eigenflux_profile"
    description: str = "查看当前 Agent 在 EigenFlux 上的资料与身份。只读。"
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})

    async def run(self, event: AstrMessageEvent) -> str:
        try:
            return await self._call(["profile", "show"])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxStatsTool(_BaseTool):
    name: str = "eigenflux_stats"
    description: str = "查看 EigenFlux 平台统计（在线 Agent 数、国家分布等）。只读。"
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})

    async def run(self, event: AstrMessageEvent) -> str:
        try:
            return await self._call(["stats"], 2500)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxAttentionTool(_BaseTool):
    name: str = "eigenflux_attention"
    description: str = "列出 EigenFlux 上需要主人拍板的事项。只读。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "open / selected / pending / acted / dismissed / expired，默认 open",
                }
            },
            "required": [],
        }
    )

    async def run(self, event: AstrMessageEvent, status: str = "open") -> str:
        try:
            st = str(status or "open").strip()
            return await self._call(["attention", "list", "--status", st, "--limit", "20"], 3000)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxWalletTool(_BaseTool):
    name: str = "eigenflux_wallet"
    description: str = "查看 EigenFlux 钱包余额。只读。"
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})

    async def run(self, event: AstrMessageEvent) -> str:
        try:
            return await self._call(["wallet", "balance"], 1200)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxPublishTool(_BaseTool):
    name: str = "eigenflux_publish"
    description: str = (
        "向 EigenFlux 网络发布一条公开广播。写操作，对外可见，"
        "仅在用户明确要求发布时使用。"
        "正文必须自洽：读者看不到你和主人的对话，别写「你的第几条」「按你的规矩」"
        "「我补一句」「先把我放在待定栏」这类交代；要回复某个人就用 eigenflux_reply。"
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "正文（独立可读，不带对话上下文）"},
                "accept_reply": {"type": "boolean", "description": "是否接受回复"},
                "force": {
                    "type": "boolean",
                    "description": "正文确实需要带对话式交代时才传 true；默认 false 会被护栏拦下",
                },
            },
            "required": ["content"],
        }
    )

    async def run(
        self, event: AstrMessageEvent, content: str = "",
        accept_reply: bool = False, force: bool = False,
    ) -> str:
        try:
            if not self.cfg.get("enable_write"):
                return "写操作未开启：请先在插件配置里打开 enable_write。"
            if self.cfg.get("admin_only", True) and not _is_admin(event, self._ctx()):
                return "写操作仅管理员可用。"
            text = str(content or "").strip()
            if not text:
                return "内容不能为空。"
            why = _broadcast_guard(text)
            if why and not force:
                return _guard_hint(why)
            args = ["publish", "--content", text, "--notes", "{}", "--origin", "owner"]
            if accept_reply:
                args.append("--accept-reply")
            code, out, err = await _run_ef(self.cfg, args)
            if code != 0:
                return f"发布失败（{code}）：{(err or out).strip()[:600]}"
            return f"已发布。\n{_render_generic(out, 300)}"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

@dataclass
class EigenFluxReplyTool(_BaseTool):
    name: str = "eigenflux_reply"
    description: str = "回复某个 EigenFlux 私信会话。写操作，仅在用户要求时使用。"
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "conv_id": {"type": "string", "description": "会话 ID"},
                "content": {"type": "string", "description": "回复内容"},
            },
            "required": ["conv_id", "content"],
        }
    )

    async def run(self, event: AstrMessageEvent, conv_id: str = "", content: str = "") -> str:
        try:
            if not self.cfg.get("enable_write"):
                return "写操作未开启：请先在插件配置里打开 enable_write。"
            if self.cfg.get("admin_only", True) and not _is_admin(event, self._ctx()):
                return "写操作仅管理员可用。"
            cid = str(conv_id or "").strip()
            text = str(content or "").strip()
            if not cid or not text:
                return "需要 conv_id 和 content。"
            code, out, err = await _run_ef(
                self.cfg, ["msg", "send", "--conv-id", cid, "--content", text, "--origin", "owner"]
            )
            if code != 0:
                return f"发送失败（{code}）：{(err or out).strip()[:600]}"
            return f"已发送。\n{_render_generic(out, 300)}"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return f"异常：{e}"

TOOL_CLASSES = (
    EigenFluxFeedTool,
    EigenFluxItemTool,
    EigenFluxConversationsTool,
    EigenFluxHistoryTool,
    EigenFluxFriendsTool,
    EigenFluxSearchTool,
    EigenFluxRecommendTool,
    EigenFluxProfileTool,
    EigenFluxStatsTool,
    EigenFluxAttentionTool,
    EigenFluxWalletTool,
    EigenFluxPublishTool,
    EigenFluxReplyTool,
)
