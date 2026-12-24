"""Persistent JSON deduplication store with price-drop detection & 30-day cleanup."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from exchange import jpy_to_vnd
from models import Listing

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_datetime(value: str | None) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


class SeenStorage:
    """Manages data/seen_items.json for anti-spam deduplication."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: Dict[str, dict] = {}

    def load(self) -> None:
        """Load existing seen records from disk."""
        if not self.path.exists():
            logger.info("File %s chưa tồn tại, khởi tạo danh sách rỗng.", self.path)
            self.records = {}
            return

        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            if not raw:
                self.records = {}
                return
            data = json.loads(raw)
            if isinstance(data, dict):
                self.records = data
            else:
                logger.warning(
                    "Định dạng %s không hợp lệ (không phải JSON object), reset rỗng.",
                    self.path,
                )
                self.records = {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Không đọc được %s (%s), khởi tạo rỗng.", self.path, exc)
            self.records = {}

        logger.info("Đã nạp %d bản ghi từ %s.", len(self.records), self.path)

    def prune_old(
        self, retention_days: int = 30, now: Optional[datetime] = None
    ) -> int:
        """Remove records older than ``retention_days`` days."""
        current = now or _utc_now()
        cutoff = current - timedelta(days=retention_days)
        removed_keys: List[str] = []

        for key, record in self.records.items():
            if not isinstance(record, dict):
                removed_keys.append(key)
                continue

            ts = (
                _parse_iso_datetime(record.get("last_seen_at"))
                or _parse_iso_datetime(record.get("last_notified_at"))
                or _parse_iso_datetime(record.get("first_seen_at"))
            )
            if ts is None or ts < cutoff:
                removed_keys.append(key)

        for key in removed_keys:
            del self.records[key]

        if removed_keys:
            logger.info(
                "Đã dọn dẹp %d bản ghi cũ hơn %d ngày trong seen_items.json.",
                len(removed_keys),
                retention_days,
            )
        return len(removed_keys)

    @staticmethod
    def _is_closing_soon(
        item: Listing, closing_soon_hours: float, now_epoch: int
    ) -> bool:
        """Return True if a Yahoo Auction listing is within the closing-soon window."""
        if item.source != "yahoo" or closing_soon_hours <= 0:
            return False
        remaining: Optional[int] = None
        if item.end_time_epoch is not None:
            remaining = item.end_time_epoch - now_epoch
        elif item.remaining_seconds is not None:
            remaining = item.remaining_seconds
        if remaining is None:
            return False
        return 0 < remaining <= int(closing_soon_hours * 3600)

    def evaluate_listings(
        self,
        listings: Iterable[Listing],
        exchange_rate: float,
        drop_threshold_pct: float = 5.0,
        closing_soon_hours: float = 12.0,
        now: Optional[datetime] = None,
    ) -> List[Listing]:
        """Return new listings, >= 5% price drops, or eligible Yahoo auctions closing within threshold."""
        current = now or _utc_now()
        now_iso = current.isoformat()
        now_epoch = int(current.timestamp())
        to_notify: List[Listing] = []

        for item in listings:
            key = item.unique_key
            existing = self.records.get(key)
            closing_soon = self._is_closing_soon(item, closing_soon_hours, now_epoch)

            if existing is None:
                # Brand-new item (may already be closing soon!)
                item.is_price_drop = False
                item.previous_price_jpy = None
                item.previous_price_vnd = None
                item.price_drop_pct = 0.0
                item.is_closing_soon = closing_soon
                to_notify.append(item)
                continue

            # Refresh last_seen_at so active listings are not prematurely pruned
            existing["last_seen_at"] = now_iso

            should_notify = False
            item.is_price_drop = False
            item.is_closing_soon = False

            old_price = existing.get("last_price_jpy")
            if isinstance(old_price, (int, float)) and old_price > 0:
                old_price_int = int(old_price)
                if item.price_jpy < old_price_int:
                    drop_pct = ((old_price_int - item.price_jpy) / old_price_int) * 100.0
                    if drop_pct >= drop_threshold_pct:
                        item.is_price_drop = True
                        item.previous_price_jpy = old_price_int
                        item.previous_price_vnd = jpy_to_vnd(
                            old_price_int, exchange_rate
                        )
                        item.price_drop_pct = round(drop_pct, 1)
                        should_notify = True

            # Urgent closing-soon alert: fire once when an eligible auction enters <= 12h left
            already_closing_alerted = bool(existing.get("closing_soon_notified", False))
            if closing_soon:
                item.is_closing_soon = True
                if not already_closing_alerted:
                    should_notify = True

            if should_notify:
                to_notify.append(item)

        return to_notify

    def mark_notified(
        self, listings: Iterable[Listing], now: Optional[datetime] = None
    ) -> None:
        """Record successfully notified listings into the store."""
        current = now or _utc_now()
        now_iso = current.isoformat()

        for item in listings:
            key = item.unique_key
            existing = self.records.get(key)
            first_seen_at = (
                existing.get("first_seen_at")
                if isinstance(existing, dict) and existing.get("first_seen_at")
                else now_iso
            )
            prev_closing_notified = (
                bool(existing.get("closing_soon_notified", False))
                if isinstance(existing, dict)
                else False
            )
            self.records[key] = {
                "item_id": item.item_id,
                "source": item.source,
                "last_price_jpy": item.price_jpy,
                "first_seen_at": first_seen_at,
                "last_notified_at": now_iso,
                "last_seen_at": now_iso,
                "closing_soon_notified": prev_closing_notified or item.is_closing_soon,
            }

    def save(self) -> None:
        """Persist seen records as deterministic, human-readable JSON."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(
            self.records, indent=2, ensure_ascii=False, sort_keys=True
        )
        self.path.write_text(serialized + "\n", encoding="utf-8")
        logger.info("Đã lưu %d bản ghi vào %s.", len(self.records), self.path)
