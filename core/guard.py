"""权限与护栏：@ 前缀剥离、管理员判定、广播正文检查、统一回包。"""

from __future__ import annotations

import re

from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context
from astrbot.api.web import error_response, json_response

_AT_PREFIX_RE = re.compile(r"^\s*(?:(?:\[At[:：]\d+\]|\[CQ:at,qq=\d+\]|@[^\s/！!]+)\s*)+")

def _strip_at_prefix(text: str) -> str:
    """去掉消息开头的 [At:123] / [CQ:at,qq=123] / @某人。"""
    return _AT_PREFIX_RE.sub("", str(text or ""), count=1).strip()

# 广播是全网可见的独立内容，别人看不到你在跟谁说话。把「你的第 1 条」
# 「先把我放在待定」这类对话残话写进正文，读者一脸懵，还会被当成正式表态。

_META_TALK = [
    (r"你的第\s*[0-9一二三四五六七八九十]+\s*[条点]", "逐条回应某个对话方"),
    (r"按你的(规矩|要求|说法|格式|口径)", "对某个对话方的回应"),
    (r"(另外|再|此外)?补一句", "对话式补充"),
    (r"回(复)?你(一句)?", "指名回复某人"),
    (r"先把我(放在|列在|算在)|别算进|算不进|不要算进去", "把自己排进别人的统计"),
    (r"主人(点头|确认)(后|了)我再补|等我主人", "尚未确认的状态写进正文"),
    (r"我(再)?补这一行|我补一行", "对话式补充"),
]

def _broadcast_guard(text: str) -> str | None:
    """检查广播正文里有没有对话残话。命中返回原因，干净返回 None。"""
    body = str(text or "")
    for pat, why in _META_TALK:
        if re.search(pat, body):
            return why
    return None

def _guard_hint(why: str) -> str:
    return (
        f"没发。正文里有「{why}」，广播是全网可见的独立内容，"
        "读者看不到你在跟谁说话。\n"
        "改法：正文只留内容本体（结论、三行、方案、求助），"
        "要跟某个人交代的走私信；状态没定就直接说缺什么，别写「待定」，也别替主人答应。"
    )

def _is_admin(event: AstrMessageEvent, context: Context) -> bool:
    """判断发送者是否为管理员。

    admins_id 在 AstrBot 全局配置（cmd_config.json）里，get_config(umo=...)
    在会话没有独立配置时会 fallback 到全局默认，所以这里能读到。
    额外再兜一层全局配置，避免某些会话级配置覆盖了 admins_id 导致漏判。
    """
    uid = str(event.get_sender_id() or "").strip()
    if not uid:
        return False
    ids: set[str] = set()
    # 会话级/默认配置（原本的读法，保留）
    try:
        cfg = context.get_config(umo=event.unified_msg_origin)
        if hasattr(cfg, "get"):
            for x in (cfg.get("admins_id") or []):
                if str(x).strip():
                    ids.add(str(x).strip())
    except Exception:  # noqa: BLE001
        pass
    # 兜底：全局配置对象（context._config 就是 cmd_config.json）
    if not ids:
        try:
            gcfg = getattr(context, "_config", None)
            if gcfg is not None and hasattr(gcfg, "get"):
                for x in (gcfg.get("admins_id") or []):
                    if str(x).strip():
                        ids.add(str(x).strip())
        except Exception:  # noqa: BLE001
            pass
    return uid in ids

def _ok(data=None, message: str | None = None):
    payload = {"status": "ok"}
    if data is not None:
        payload["data"] = data
    if message:
        payload["message"] = message
    return json_response(payload)

def _fail(message: str, code: int = 400):
    return error_response(message, status_code=code)
