"""Persistent JSON deduplication & active auction watchlist store."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from exchange import jpy_to_vnd
from models import Listing, TrackedItemUpdate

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
    """Manages data/seen_items.json for anti-spam deduplication and live watchlist tracking."""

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
                item.is_price_drop = False
                item.previous_price_jpy = None
                item.previous_price_vnd = None
                item.price_drop_pct = 0.0
                item.is_closing_soon = closing_soon
                to_notify.append(item)
                continue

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

            already_closing_alerted = bool(existing.get("closing_soon_notified", False))
            if closing_soon:
                item.is_closing_soon = True
                if not already_closing_alerted:
                    should_notify = True

            if should_notify:
                to_notify.append(item)

        return to_notify

    def get_missing_tracked_yahoo_ids(
        self, live_by_key: Dict[str, Listing]
    ) -> List[str]:
        """Return active tracked Yahoo auction IDs not present in the latest search results."""
        missing: List[str] = []
        for key, rec in self.records.items():
            if not isinstance(rec, dict):
                continue
            if rec.get("source") != "yahoo":
                continue
            if not rec.get("tracking_active", True):
                continue
            if key not in live_by_key:
                item_id = str(rec.get("item_id") or "").strip()
                if item_id:
                    missing.append(item_id)
        return missing

    def build_watchlist_updates(
        self,
        live_by_key: Dict[str, Listing],
        yahoo_detail_statuses: Dict[str, Dict[str, Any]],
        exchange_rate: float,
        max_price_vnd: int,
        closing_soon_hours: float = 12.0,
        mercari_ok: bool = True,
        yahoo_ok: bool = True,
        now: Optional[datetime] = None,
    ) -> List[TrackedItemUpdate]:
        """Compare all previously-notified active items against live prices, bids & remaining time.

        Call BEFORE ``mark_notified`` for the current run so this covers items from previous scans.
        """
        current = now or _utc_now()
        now_epoch = int(current.timestamp())
        now_iso = current.isoformat()
        updates: List[TrackedItemUpdate] = []

        for key, rec in self.records.items():
            if not isinstance(rec, dict):
                continue
            if not rec.get("tracking_active", True):
                continue

            source = str(rec.get("source") or "")
            item_id = str(rec.get("item_id") or "")
            if not source or not item_id:
                continue

            prev_price_raw = rec.get("last_tracked_price_jpy")
            if prev_price_raw is None:
                prev_price_raw = rec.get("last_price_jpy")
            prev_price = int(prev_price_raw) if isinstance(prev_price_raw, (int, float)) else None

            prev_bids_raw = rec.get("last_tracked_bids")
            prev_bids = int(prev_bids_raw) if isinstance(prev_bids_raw, (int, float)) else None

            saved_title = str(rec.get("title") or f"{source}:{item_id}")
            saved_url = str(
                rec.get("url")
                or (
                    f"https://page.auctions.yahoo.co.jp/jp/auction/{item_id}"
                    if source == "yahoo"
                    else f"https://jp.mercari.com/item/{item_id}"
                )
            )
            saved_keyword = str(rec.get("keyword") or "")
            saved_end_epoch = (
                int(rec["end_time_epoch"])
                if isinstance(rec.get("end_time_epoch"), (int, float))
                else None
            )

            live = live_by_key.get(key)

            # Case 1: Found directly in live search results (works even if price > MAX_PRICE_VND!)
            if live is not None:
                rec["title"] = live.title
                rec["url"] = live.url
                if live.keyword:
                    rec["keyword"] = live.keyword
                rec["last_seen_at"] = now_iso
                rec["last_tracked_price_jpy"] = live.price_jpy
                if live.bids is not None:
                    rec["last_tracked_bids"] = live.bids
                if live.end_time_epoch is not None:
                    rec["end_time_epoch"] = live.end_time_epoch

                price_vnd = jpy_to_vnd(live.price_jpy, exchange_rate)
                price_delta = (live.price_jpy - prev_price) if prev_price is not None else 0
                bids_delta = (
                    (live.bids - prev_bids)
                    if (live.bids is not None and prev_bids is not None)
                    else None
                )

                rem_sec: Optional[int] = None
                if live.end_time_epoch is not None:
                    rem_sec = live.end_time_epoch - now_epoch
                elif live.remaining_seconds is not None:
                    rem_sec = live.remaining_seconds

                if source == "yahoo" and rem_sec is not None and rem_sec <= 0:
                    status = "ended"
                    rec["tracking_active"] = False
                elif price_vnd > max_price_vnd:
                    status = "over_budget"
                    rec["tracking_active"] = False
                elif (
                    source == "yahoo"
                    and rem_sec is not None
                    and 0 < rem_sec <= int(closing_soon_hours * 3600)
                ):
                    status = "closing_soon"
                else:
                    status = "active"

                updates.append(
                    TrackedItemUpdate(
                        item_id=item_id,
                        source=source,
                        title=live.title,
                        url=live.url,
                        keyword=live.keyword or saved_keyword,
                        status=status,
                        current_price_jpy=live.price_jpy,
                        current_price_vnd=price_vnd,
                        previous_price_jpy=prev_price,
                        price_delta_jpy=price_delta,
                        current_bids=live.bids,
                        previous_bids=prev_bids,
                        bids_delta=bids_delta,
                        time_left=live.time_left,
                        end_time_epoch=live.end_time_epoch,
                    )
                )
                continue

            # Case 2: Yahoo auction not in search page -> check direct detail page status
            if source == "yahoo":
                if not yahoo_ok:
                    continue
                detail = yahoo_detail_statuses.get(item_id)
                if detail:
                    d_title = str(detail.get("title") or saved_title)
                    d_url = str(detail.get("url") or saved_url)
                    d_price = detail.get("price_jpy")
                    d_bids = detail.get("bids")
                    d_end = detail.get("end_time_epoch") or saved_end_epoch
                    d_left = str(detail.get("time_left") or "")
                    d_status = str(detail.get("status") or "").lower()

                    if d_title:
                        rec["title"] = d_title
                    if d_url:
                        rec["url"] = d_url
                    if isinstance(d_price, int) and d_price > 0:
                        rec["last_tracked_price_jpy"] = d_price
                    if isinstance(d_bids, int):
                        rec["last_tracked_bids"] = d_bids
                    if isinstance(d_end, int):
                        rec["end_time_epoch"] = d_end

                    rem_sec = (
                        (d_end - now_epoch)
                        if isinstance(d_end, int)
                        else detail.get("remaining_seconds")
                    )
                    price_vnd = (
                        jpy_to_vnd(d_price, exchange_rate)
                        if isinstance(d_price, int) and d_price > 0
                        else None
                    )
                    price_delta = (
                        (d_price - prev_price)
                        if (isinstance(d_price, int) and prev_price is not None)
                        else 0
                    )
                    bids_delta = (
                        (d_bids - prev_bids)
                        if (isinstance(d_bids, int) and prev_bids is not None)
                        else None
                    )

                    is_closed = (
                        d_status in ("closed", "cancelled", "deleted", "ended")
                        or (isinstance(rem_sec, int) and rem_sec <= 0)
                    )
                    if is_closed:
                        status = "ended"
                        rec["tracking_active"] = False
                    elif price_vnd is not None and price_vnd > max_price_vnd:
                        status = "over_budget"
                        rec["tracking_active"] = False
                    elif (
                        isinstance(rem_sec, int)
                        and 0 < rem_sec <= int(closing_soon_hours * 3600)
                    ):
                        status = "closing_soon"
                    else:
                        status = "active"

                    updates.append(
                        TrackedItemUpdate(
                            item_id=item_id,
                            source=source,
                            title=d_title,
                            url=d_url,
                            keyword=saved_keyword,
                            status=status,
                            current_price_jpy=d_price if isinstance(d_price, int) else prev_price,
                            current_price_vnd=price_vnd,
                            previous_price_jpy=prev_price,
                            price_delta_jpy=price_delta,
                            current_bids=d_bids if isinstance(d_bids, int) else prev_bids,
                            previous_bids=prev_bids,
                            bids_delta=bids_delta,
                            time_left=d_left,
                            end_time_epoch=d_end if isinstance(d_end, int) else None,
                        )
                    )
                elif saved_end_epoch is not None and saved_end_epoch <= now_epoch:
                    rec["tracking_active"] = False
                    updates.append(
                        TrackedItemUpdate(
                            item_id=item_id,
                            source=source,
                            title=saved_title,
                            url=saved_url,
                            keyword=saved_keyword,
                            status="ended",
                            current_price_jpy=prev_price,
                            current_price_vnd=(
                                jpy_to_vnd(prev_price, exchange_rate)
                                if prev_price
                                else None
                            ),
                            current_bids=prev_bids,
                            end_time_epoch=saved_end_epoch,
                        )
                    )
                continue

            # Case 3: Mercari listing disappeared from on_sale search -> likely sold/removed
            if source == "mercari" and mercari_ok:
                rec["tracking_active"] = False
                updates.append(
                    TrackedItemUpdate(
                        item_id=item_id,
                        source=source,
                        title=saved_title,
                        url=saved_url,
                        keyword=saved_keyword,
                        status="sold",
                        current_price_jpy=prev_price,
                        current_price_vnd=(
                            jpy_to_vnd(prev_price, exchange_rate)
                            if prev_price
                            else None
                        ),
                    )
                )

        # Sort watchlist: closing_soon -> active (soonest end first) -> over_budget -> ended/sold
        status_rank = {
            "closing_soon": 0,
            "active": 1,
            "over_budget": 2,
            "ended": 3,
            "sold": 4,
        }
        updates.sort(
            key=lambda u: (
                status_rank.get(u.status, 9),
                0 if u.source == "yahoo" else 1,
                u.end_time_epoch if u.end_time_epoch is not None else 9_999_999_999,
                u.current_price_jpy or 0,
            )
        )
        return updates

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
                "title": item.title,
                "url": item.url,
                "keyword": item.keyword,
                "last_price_jpy": item.price_jpy,
                "last_tracked_price_jpy": item.price_jpy,
                "last_tracked_bids": item.bids,
                "end_time_epoch": item.end_time_epoch,
                "first_seen_at": first_seen_at,
                "last_notified_at": now_iso,
                "last_seen_at": now_iso,
                "closing_soon_notified": prev_closing_notified or item.is_closing_soon,
                "tracking_active": True,
            }

    def save(self) -> None:
        """Persist seen records as deterministic, human-readable JSON."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(
            self.records, indent=2, ensure_ascii=False, sort_keys=True
        )
        self.path.write_text(serialized + "\n", encoding="utf-8")
        logger.info("Đã lưu %d bản ghi vào %s.", len(self.records), self.path)
