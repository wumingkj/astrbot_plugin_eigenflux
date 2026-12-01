"""待确认队列：落盘、读回、改状态。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from astrbot.api import logger

from .cli import _resolve_home


class QueueMixin:

    def _restore_pending_confirm(self):
        for x in self._load_pending():
            if str(x.get("status") or "") == "waiting" and isinstance(x.get("confirm"), dict):
                item_id = str(x.get("id") or "")
                if item_id:
                    self._pending_confirm[item_id] = dict(x["confirm"])
        if self._pending_confirm:
            logger.info(f"[EigenFlux] 恢复 {len(self._pending_confirm)} 条待确认任务")

    def _pending_path(self) -> Path:
        return Path(_resolve_home(self.cfg)) / "astrbot_pending.json"

    def _load_pending(self) -> list[dict]:
        try:
            p = self._pending_path()
            if not p.exists():
                return []
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _save_pending(self, items: list[dict]):
        try:
            p = self._pending_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(items[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[EigenFlux] 保存待处理失败: {e}")

    def _pending_keep_hours(self) -> int:
        """已办结条目在队列里保留多久（小时）。默认 24。"""
        try:
            return max(1, int(self.cfg.get("pending_ttl_minutes") or 1440) // 60)
        except (TypeError, ValueError):
            return 24

    def _set_pending_status(self, item_id: str, status: str, note: str = "") -> dict | None:
        """改队列条目的状态，并记时间。返回被改的那条。"""
        pending = self._load_pending()
        target = None
        for x in pending:
            if str(x.get("id") or "") == item_id:
                x["status"] = status
                x["status_at"] = int(time.time())
                if note:
                    # 结果全文留着，前端弹窗要完整展示；状态栏只截一小段
                    x["status_note"] = note
                target = x
                break
        if target is not None:
            self._save_pending(pending)
        return target

    def _set_pending_field(self, item_id: str, key: str, value) -> dict | None:
        """给队列条目写一个自定义字段（如 confirm），供重启恢复。"""
        pending = self._load_pending()
        target = None
        for x in pending:
            if str(x.get("id") or "") == item_id:
                x[key] = value
                target = x
                break
        if target is not None:
            self._save_pending(pending)
        return target
