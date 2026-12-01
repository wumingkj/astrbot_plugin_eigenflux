"""待处理队列的存储格式：拆分、按状态裁剪。"""

from __future__ import annotations

import time

# 队列不是历史记录。办完的条目留在里面只会把待处理区填满，所以读列表时按 TTL
# 把「已办结」的挑掉；还活着的状态一律不碰。

_PENDING_DONE = {"done", "skipped", "ai_done", "rejected", "closed"}

def _split_pending(items: list[dict]) -> tuple[list[dict], list[dict]]:
    """拆成 (还活着的, 已办结的)。已办结按 status_at 倒序，新的在前。"""
    alive: list[dict] = []
    done: list[dict] = []
    for x in items:
        if not isinstance(x, dict):
            continue
        st = str(x.get("status") or "open").strip()
        (done if st in _PENDING_DONE else alive).append(x)

    def stamp(it: dict) -> int:
        raw = it.get("status_at") or it.get("ended_at") or it.get("at") or 0
        try:
            return int(raw)
        except (TypeError, ValueError):
            return 0

    done.sort(key=stamp, reverse=True)
    return alive, done

def _trim_pending(
    items: list[dict], keep_hours: int = 24, keep_max: int = 50, now: int | None = None
) -> tuple[list[dict], int]:
    """把过期的已办结条目挑掉，返回 (保留列表, 清掉条数)。

    活着的（待处理/判断中/待确认/失败）一条不动；已办结的只留最近 keep_hours
    小时内、且不超过 keep_max 条——留一点是为了「已完成」区还能回看，
    但绝不再混进待处理列表。
    """
    ts_now = int(now if now is not None else time.time())
    alive, done = _split_pending(items)
    keep_done: list[dict] = []
    for it in done[:keep_max]:
        raw = it.get("status_at") or it.get("ended_at") or it.get("at") or 0
        try:
            stamp = int(raw)
        except (TypeError, ValueError):
            stamp = 0
        # 时间戳缺失的宁可留着，别误删
        if not stamp or 0 <= ts_now - stamp < keep_hours * 3600:
            keep_done.append(it)
    kept_ids = {id(x) for x in alive} | {id(x) for x in keep_done}
    kept = [x for x in items if not isinstance(x, dict) or id(x) in kept_ids]
    return kept, len(items) - len(kept)
