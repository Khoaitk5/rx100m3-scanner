"""Discord Webhook notifier with rich embeds, batching, and rate-limit handling."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import List, Sequence

import httpx

from models import Listing, TrackedItemUpdate

logger = logging.getLogger(__name__)

COLOR_NORMAL = 0x2ECC71  # Green for working / normal listings
COLOR_JUNK = 0xE67E22  # Orange-red for Junk / defective listings
COLOR_CLOSING_SOON = 0xED4245  # Bright Red for IMPORTANT closing-soon auctions (<= 12h)
COLOR_WATCHLIST = 0x3498DB  # Blue for periodic watchlist status dashboard
COLOR_ALERT = 0xE74C3C  # Red for scraper error / CAPTCHA alerts

MAX_TITLE_LEN = 250
DEFAULT_BATCH_SIZE = 5  # Safe under Discord's 10-embed & 6000-char limits
DEFAULT_BATCH_SLEEP_SEC = 1.2


def _fmt_jpy(amount: int) -> str:
    return f"¥{amount:,}"


def _fmt_vnd(amount: int) -> str:
    return f"{amount:,} ₫"


def _truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def build_listing_embed(listing: Listing, exchange_rate: float) -> dict:
    """Build a Discord Embed payload for a single camera listing."""
    if listing.is_closing_soon:
        color = COLOR_CLOSING_SOON
    elif listing.is_junk:
        color = COLOR_JUNK
    else:
        color = COLOR_NORMAL

    if listing.is_closing_soon and listing.is_price_drop:
        prefix = f"🚨 [IMPORTANT • SẮP HẾT GIỜ • GIẢM -{listing.price_drop_pct:.1f}%] "
    elif listing.is_closing_soon:
        prefix = "🚨 [IMPORTANT • SẮP HẾT GIỜ BID] "
    elif listing.is_price_drop:
        prefix = f"📉 [GIẢM -{listing.price_drop_pct:.1f}%] "
    else:
        prefix = "🆕 "

    title = _truncate(f"{prefix}{listing.title}", MAX_TITLE_LEN)

    if listing.source == "mercari":
        author_name = "🛒 Mercari Japan"
    elif listing.source == "yahoo":
        author_name = (
            "🚨 IMPORTANT • Yahoo Auctions Japan (Sắp hết giờ!)"
            if listing.is_closing_soon
            else "🔨 Yahoo Auctions Japan"
        )
    else:
        author_name = listing.source_display_name

    # Price field (shows old -> new if price dropped)
    if listing.is_price_drop and listing.previous_price_jpy is not None:
        old_vnd = listing.previous_price_vnd or int(
            round(listing.previous_price_jpy * exchange_rate)
        )
        price_value = (
            f"~~{_fmt_jpy(listing.previous_price_jpy)}~~ → **{_fmt_jpy(listing.price_jpy)}** "
            f"(-{listing.price_drop_pct:.1f}%)\n"
            f"~~{_fmt_vnd(old_vnd)}~~ → **~{_fmt_vnd(listing.price_vnd)}**"
        )
    else:
        price_value = (
            f"**{_fmt_jpy(listing.price_jpy)}**\n"
            f"(~{_fmt_vnd(listing.price_vnd)})"
        )

    price_label = "💰 Giá đấu hiện tại (現在)" if listing.source == "yahoo" else "💰 Giá bán"

    fields: List[dict] = [
        {"name": price_label, "value": price_value, "inline": True},
    ]

    if listing.buyout_price_jpy:
        buyout_vnd = listing.buyout_price_vnd or int(
            round(listing.buyout_price_jpy * exchange_rate)
        )
        fields.append(
            {
                "name": "⚡ Giá mua ngay (即決)",
                "value": f"**{_fmt_jpy(listing.buyout_price_jpy)}**\n(~{_fmt_vnd(buyout_vnd)})",
                "inline": True,
            }
        )

    shipping_text = listing.shipping_info.strip() or "Xem trên trang sản phẩm"
    fields.append(
        {"name": "🚚 Phí ship nội địa (送料)", "value": shipping_text, "inline": True}
    )

    fields.append(
        {"name": "🔍 Tình trạng", "value": listing.condition_label, "inline": True}
    )

    if listing.source == "yahoo":
        bids_text = f"{listing.bids} lượt" if listing.bids is not None else "Không rõ"
        if listing.time_left and listing.end_time_epoch:
            time_text = f"{listing.time_left} (<t:{listing.end_time_epoch}:R>)"
        elif listing.end_time_epoch:
            time_text = f"<t:{listing.end_time_epoch}:R>"
        else:
            time_text = listing.time_left.strip() or "Không rõ"
        if listing.is_closing_soon:
            time_text = f"🚨 **{time_text}** — SẮP ĐÓNG!"
        fields.append(
            {"name": "📊 Số lượt bid (入札)", "value": bids_text, "inline": True}
        )
        fields.append(
            {"name": "⏳ Thời gian còn lại (残り時間)", "value": time_text, "inline": True}
        )
    else:
        fields.append({"name": "📌 Trạng thái", "value": "Đang mở bán (On Sale)", "inline": True})

    if listing.keyword:
        fields.append(
            {"name": "🏷️ Từ khóa", "value": f"`{listing.keyword}`", "inline": True}
        )

    if listing.condition_summary or listing.description_excerpt:
        desc_parts: List[str] = []
        if listing.condition_summary:
            desc_parts.append(listing.condition_summary)
        if listing.description_excerpt:
            desc_parts.append(f"> {listing.description_excerpt}")
        fields.append(
            {
                "name": "📝 Mô tả tình trạng (Tiếng Việt)",
                "value": _truncate("\n".join(desc_parts), 1000),
                "inline": False,
            }
        )

    embed: dict = {
        "author": {"name": author_name},
        "title": title,
        "url": listing.url,
        "color": color,
        "fields": fields,
        "footer": {
            "text": (
                f"{listing.source_display_name} • "
                f"Tỷ giá: 1 JPY ≈ {exchange_rate:.2f} VND • "
                f"ID: {listing.item_id}"
            )
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if listing.is_closing_soon:
        embed["description"] = (
            "🔥 **IMPORTANT — PHIÊN ĐẤU GIÁ SẮP KẾT THÚC!**\n"
            "Máy vẫn đang nằm trong ngưỡng giá & đạt điều kiện tình trạng."
        )

    if listing.thumbnail_url and listing.thumbnail_url.startswith(("http://", "https://")):
        embed["thumbnail"] = {"url": listing.thumbnail_url}

    return embed


class DiscordNotifier:
    """Sends batched embeds and error alerts to a Discord Webhook URL."""

    def __init__(
        self,
        webhook_url: str,
        batch_size: int = DEFAULT_BATCH_SIZE,
        batch_sleep_sec: float = DEFAULT_BATCH_SLEEP_SEC,
        timeout: float = 15.0,
        dry_run: bool = False,
        mention_user_id: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.batch_size = max(1, min(batch_size, 10))
        self.batch_sleep_sec = batch_sleep_sec
        self.timeout = timeout
        self.dry_run = dry_run
        self.mention_user_id = mention_user_id.strip()
        self._client = client

    def _post_payload(self, payload: dict) -> bool:
        if self.dry_run:
            logger.info(
                "[DRY_RUN] Bỏ qua gửi Discord (%d embeds).",
                len(payload.get("embeds", [])),
            )
            return True

        if not self.webhook_url:
            logger.error(
                "Thiếu DISCORD_WEBHOOK_URL! Không thể gửi thông báo về Discord."
            )
            return False

        owns_client = self._client is None
        http = self._client or httpx.Client(timeout=self.timeout)
        try:
            for attempt in range(1, 4):
                try:
                    response = http.post(self.webhook_url, json=payload)
                    if response.status_code in (200, 204):
                        return True

                    if response.status_code == 429:
                        retry_after = 2.0
                        try:
                            retry_after = float(
                                response.json().get("retry_after", retry_after)
                            )
                        except Exception:
                            header_val = response.headers.get("Retry-After")
                            if header_val:
                                try:
                                    retry_after = float(header_val)
                                except ValueError:
                                    pass
                        wait_time = min(max(retry_after, 0.5), 30.0)
                        logger.warning(
                            "Discord rate-limit (429). Chờ %.1fs rồi thử lại (%d/3)...",
                            wait_time,
                            attempt,
                        )
                        time.sleep(wait_time)
                        continue

                    logger.error(
                        "Discord Webhook trả về HTTP %d: %s",
                        response.status_code,
                        response.text[:300],
                    )
                    if 500 <= response.status_code < 600 and attempt < 3:
                        time.sleep(2.0 * attempt)
                        continue
                    return False
                except httpx.HTTPError as exc:
                    logger.error(
                        "Lỗi kết nối Discord Webhook (lần %d/3): %s", attempt, exc
                    )
                    if attempt < 3:
                        time.sleep(2.0 * attempt)
            return False
        finally:
            if owns_client:
                http.close()

    def send_listings(
        self, listings: Sequence[Listing], exchange_rate: float
    ) -> List[Listing]:
        """Send listings in batches (closing-soon IMPORTANT items first) and return sent subset."""
        if not listings:
            return []

        # Prioritize urgent closing-soon auctions first (soonest end time first)
        ordered = sorted(
            listings,
            key=lambda it: (
                0 if it.is_closing_soon else 1,
                it.end_time_epoch if it.end_time_epoch is not None else 9_999_999_999,
                it.price_jpy,
            ),
        )

        sent_listings: List[Listing] = []
        total_batches = (len(ordered) + self.batch_size - 1) // self.batch_size

        for batch_index in range(total_batches):
            start = batch_index * self.batch_size
            chunk = list(ordered[start : start + self.batch_size])
            embeds = [build_listing_embed(item, exchange_rate) for item in chunk]

            payload: dict = {"embeds": embeds}
            if batch_index == 0:
                urgent_count = sum(1 for item in ordered if item.is_closing_soon)
                new_count = sum(
                    1
                    for item in ordered
                    if not item.is_price_drop and not item.is_closing_soon
                )
                drop_count = sum(1 for item in ordered if item.is_price_drop)
                summary_parts = []
                if urgent_count:
                    summary_parts.append(f"🚨 **{urgent_count} máy SẮP HẾT GIỜ BID (IMPORTANT)**")
                if new_count:
                    summary_parts.append(f"**{new_count}** tin mới")
                if drop_count:
                    summary_parts.append(f"**{drop_count}** tin giảm giá ≥ 5%")

                if urgent_count > 0:
                    mention_prefix = (
                        f"<@{self.mention_user_id}> " if self.mention_user_id else ""
                    )
                    payload["content"] = (
                        f"{mention_prefix}🚨 **IMPORTANT!** Tìm thấy {' • '.join(summary_parts)}!"
                    )
                    if self.mention_user_id:
                        payload["allowed_mentions"] = {
                            "users": [self.mention_user_id]
                        }
                else:
                    payload["content"] = (
                        f"📷 **Tìm thấy {' & '.join(summary_parts)} phù hợp!**"
                    )

            ok = self._post_payload(payload)
            if ok:
                sent_listings.extend(chunk)
                logger.info(
                    "Đã gửi batch %d/%d (%d tin) lên Discord.",
                    batch_index + 1,
                    total_batches,
                    len(chunk),
                )
            else:
                logger.error(
                    "Gửi batch %d/%d thất bại (%d tin chưa được đánh dấu đã gửi).",
                    batch_index + 1,
                    total_batches,
                    len(chunk),
                )

            if batch_index < total_batches - 1 and self.batch_sleep_sec > 0:
                time.sleep(self.batch_sleep_sec)

        return sent_listings

    def send_error_alert(
        self, source_name: str, error_message: str, keyword: str = ""
    ) -> bool:
        """Send a single warning embed when a marketplace fails or hits CAPTCHA."""
        details = _truncate(error_message.strip() or "Lỗi không xác định", 900)
        description = (
            f"Quá trình quét **{source_name}** gặp sự cố"
            + (f" (từ khóa: `{keyword}`)" if keyword else "")
            + ".\nHệ thống vẫn tiếp tục quét các sàn còn lại mà không bị dừng.\n\n"
            f"**Chi tiết lỗi:**\n```{details}```"
        )
        embed = {
            "title": f"⚠️ Cảnh báo lỗi quét sàn {source_name}",
            "description": description,
            "color": COLOR_ALERT,
            "footer": {"text": "RX100M3 Auto Scanner • GitHub Actions"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        return self._post_payload({"embeds": [embed]})

    def send_completion_notice(
        self,
        total_scraped: int,
        total_notified: int,
        exchange_rate: float,
        max_price_vnd: int = 5_000_000,
        source_errors_count: int = 0,
        watchlist_updates: Sequence[TrackedItemUpdate] = (),
    ) -> bool:
        """Send completion summary (+ live Watchlist Embed) and tag the user."""
        if not self.mention_user_id and not watchlist_updates:
            return False

        mention = f"<@{self.mention_user_id}> " if self.mention_user_id else ""
        error_note = (
            f" • ⚠️ {source_errors_count} lỗi sàn"
            if source_errors_count > 0
            else ""
        )
        if total_notified > 0:
            content = (
                f"{mention}✅ **Quét xong!** Đã gửi **{total_notified}** tin mới/cập nhật "
                f"(đã quét {total_scraped} tin • tỷ giá `1 JPY ≈ {exchange_rate:.2f} VND`{error_note})."
            )
        else:
            content = (
                f"{mention}✅ **Quét xong!** Hiện chưa có tin mới hoặc giảm giá ≥ 5% "
                f"(đã quét {total_scraped} tin • tỷ giá `1 JPY ≈ {exchange_rate:.2f} VND`{error_note})."
            )

        payload: dict = {"content": content}
        if self.mention_user_id:
            payload["allowed_mentions"] = {"users": [self.mention_user_id]}

        if watchlist_updates:
            watchlist_embed = build_watchlist_embed(
                watchlist_updates,
                max_price_vnd=max_price_vnd,
                exchange_rate=exchange_rate,
            )
            payload["embeds"] = [watchlist_embed]

        return self._post_payload(payload)


def _format_watchlist_line(item: TrackedItemUpdate) -> str:
    short_title = _truncate(item.title, 62)
    kw_tag = f" `{item.keyword}`" if item.keyword else ""
    src_icon = "🔨" if item.source == "yahoo" else "🛒"

    if item.status == "closing_soon":
        badge = "🚨"
    elif item.status == "active":
        badge = "🟢"
    elif item.status == "over_budget":
        badge = "❌"
    else:
        badge = "🏁"

    # Price + delta vs previous scan
    if item.current_price_jpy is not None:
        vnd_part = (
            f" (~{_fmt_vnd(item.current_price_vnd)})"
            if item.current_price_vnd is not None
            else ""
        )
        if item.price_delta_jpy > 0:
            delta_str = f" `↑+{_fmt_jpy(item.price_delta_jpy)}`"
        elif item.price_delta_jpy < 0:
            delta_str = f" `↓-{_fmt_jpy(abs(item.price_delta_jpy))}`"
        else:
            delta_str = ""
        price_str = f"**{_fmt_jpy(item.current_price_jpy)}**{vnd_part}{delta_str}"
    else:
        price_str = "Không rõ giá"

    # Bids + delta (Yahoo)
    bid_part = ""
    if item.source == "yahoo":
        if item.current_bids is not None:
            if item.bids_delta and item.bids_delta > 0:
                bid_part = f" • 📊 **{item.current_bids} bid** `(+{item.bids_delta})`"
            else:
                bid_part = f" • 📊 {item.current_bids} bid"

    # Remaining time (Yahoo)
    time_part = ""
    if item.source == "yahoo":
        if item.status == "ended":
            time_part = " • **Đã kết thúc**"
        elif item.time_left and item.end_time_epoch:
            time_part = f" • ⏳ {item.time_left} (<t:{item.end_time_epoch}:R>)"
        elif item.end_time_epoch:
            time_part = f" • ⏳ <t:{item.end_time_epoch}:R>"
        elif item.time_left:
            time_part = f" • ⏳ {item.time_left}"
    elif item.status == "sold":
        time_part = " • **Đã bán / ẩn tin**"

    over_note = " • **VƯỢT NGƯỠNG!**" if item.status == "over_budget" else ""

    return (
        f"{badge} {src_icon} [{short_title}]({item.url}){kw_tag}\n"
        f"└ 💰 {price_str}{bid_part}{time_part}{over_note}"
    )


def build_watchlist_embed(
    updates: Sequence[TrackedItemUpdate],
    max_price_vnd: int,
    exchange_rate: float,
) -> dict:
    """Build a compact Discord Embed showing live bid/price/time updates of tracked items."""
    closing_or_active = [u for u in updates if u.status in ("closing_soon", "active")]
    over_budget = [u for u in updates if u.status == "over_budget"]
    finished = [u for u in updates if u.status in ("ended", "sold")]

    sections: List[str] = []

    if closing_or_active:
        lines = [_format_watchlist_line(u) for u in closing_or_active[:12]]
        if len(closing_or_active) > 12:
            lines.append(f"*...và {len(closing_or_active) - 12} máy khác vẫn đang mở.*")
        sections.append(
            f"**📌 Vẫn đạt yêu cầu (≤ {_fmt_vnd(max_price_vnd)}) — {len(closing_or_active)} máy:**\n"
            + "\n".join(lines)
        )

    if over_budget:
        lines = [_format_watchlist_line(u) for u in over_budget[:6]]
        sections.append(
            f"**❌ Vừa vượt ngưỡng (> {_fmt_vnd(max_price_vnd)}) — ngừng theo dõi:**\n"
            + "\n".join(lines)
        )

    if finished:
        lines = [_format_watchlist_line(u) for u in finished[:6]]
        sections.append(
            "**🏁 Đã kết thúc / đã bán — ngừng theo dõi:**\n" + "\n".join(lines)
        )

    description = _truncate("\n\n".join(sections), 3950)
    has_urgent = any(u.status == "closing_soon" for u in updates)

    return {
        "title": "📋 Cập nhật các máy đang theo dõi từ lần quét trước",
        "description": description,
        "color": COLOR_CLOSING_SOON if has_urgent else COLOR_WATCHLIST,
        "footer": {
            "text": (
                f"Theo dõi {len(updates)} máy • "
                f"Ngưỡng: ≤ {_fmt_vnd(max_price_vnd)} • "
                f"Tỷ giá: 1 JPY ≈ {exchange_rate:.2f} VND"
            )
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
