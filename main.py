"""Main one-shot scanner script executed by GitHub Actions, CLI, or Discord Bot."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from config import Settings, load_settings
from exchange import fetch_jpy_to_vnd_rate
from filters import (
    apply_detail_analysis,
    filter_and_enrich_listings,
    get_search_query_variants,
)
from models import Listing, ScraperBlockedError, ScraperError
from notifier import DiscordNotifier
from scrapers.mercari import MercariScraper
from scrapers.yahoo import YahooAuctionsScraper
from storage import SeenStorage


@dataclass
class ScanSummary:
    """Summary returned after one scan cycle."""

    skipped_disabled: bool = False
    total_scraped: int = 0
    total_filtered: int = 0
    total_notified: int = 0
    exchange_rate: float = 161.0
    exchange_source: str = "fallback"
    source_errors: List[str] = field(default_factory=list)


def _configure_logging() -> None:
    if logging.getLogger().handlers:
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _deduplicate_listings(listings: List[Listing]) -> List[Listing]:
    """Deduplicate listings across multiple keywords, keeping the lowest JPY price."""
    by_key: Dict[str, Listing] = {}
    for item in listings:
        existing = by_key.get(item.unique_key)
        if existing is None or item.price_jpy < existing.price_jpy:
            by_key[item.unique_key] = item
    return list(by_key.values())


def execute_scan(
    settings: Optional[Settings] = None, force: bool = False
) -> ScanSummary:
    """Run one full scan cycle across Mercari Japan and Yahoo Auctions Japan."""
    _configure_logging()
    logger = logging.getLogger("main")

    cfg = settings or load_settings()

    if not cfg.scanner_enabled and not force:
        logger.info(
            "Scanner đang ở trạng thái tạm dừng (SCANNER_ENABLED=false). Bỏ qua đợt quét."
        )
        return ScanSummary(skipped_disabled=True)

    logger.info("=== Bắt đầu quét máy ảnh ===")
    logger.info(
        "Cấu hình: KEYWORDS=%s | MAX_PRICE_VND=%s₫ | HIDE_JUNK=%s | DRY_RUN=%s",
        cfg.keywords,
        f"{cfg.max_price_vnd:,}",
        cfg.hide_junk,
        cfg.dry_run,
    )

    # 1. Fetch JPY -> VND exchange rate (with safe fallback)
    fx = fetch_jpy_to_vnd_rate(fallback_rate=cfg.fallback_jpy_vnd_rate)

    # 2. Load seen_items.json & prune records older than 30 days
    storage = SeenStorage(cfg.seen_items_path)
    storage.load()
    storage.prune_old(retention_days=cfg.seen_retention_days)

    # 3. Initialize notifier and scrapers
    notifier = DiscordNotifier(
        webhook_url=cfg.discord_webhook_url,
        dry_run=cfg.dry_run,
        mention_user_id=cfg.discord_mention_user_id,
    )
    mercari_scraper = MercariScraper(
        timeout_sec=cfg.request_timeout_sec,
        max_items=cfg.max_items_per_source,
    )
    yahoo_scraper = YahooAuctionsScraper(
        timeout_sec=cfg.request_timeout_sec,
        max_items=cfg.max_items_per_source,
    )
    scrapers = [
        ("Mercari Japan", mercari_scraper),
        ("Yahoo Auctions Japan", yahoo_scraper),
    ]

    raw_listings: List[Listing] = []
    alerted_sources: Set[str] = set()
    source_errors: List[str] = []

    # 4. Scrape each source independently (expanding Roman-numeral/model variants like rx100iii, rx100v)
    search_max_jpy = int(cfg.max_price_vnd / fx.rate) + 1500
    for source_name, scraper in scrapers:
        blocked_this_source = False
        for canonical_kw in cfg.keywords:
            if blocked_this_source:
                break
            for query_variant in get_search_query_variants(canonical_kw):
                try:
                    items = scraper.search(query_variant, max_price_jpy=search_max_jpy)
                    for it in items:
                        it.keyword = canonical_kw
                    raw_listings.extend(items)
                except ScraperBlockedError as exc:
                    msg = str(exc)
                    logger.error(
                        "[%s | %s] Bị chặn / CAPTCHA: %s",
                        source_name,
                        query_variant,
                        msg,
                    )
                    source_errors.append(f"{source_name} ({query_variant}): {msg}")
                    if source_name not in alerted_sources:
                        notifier.send_error_alert(
                            source_name, msg, keyword=query_variant
                        )
                        alerted_sources.add(source_name)
                    blocked_this_source = True
                    break
                except ScraperError as exc:
                    msg = str(exc)
                    logger.error(
                        "[%s | %s] Lỗi quét sàn: %s",
                        source_name,
                        query_variant,
                        msg,
                    )
                    source_errors.append(f"{source_name} ({query_variant}): {msg}")
                    if source_name not in alerted_sources:
                        notifier.send_error_alert(
                            source_name, msg, keyword=query_variant
                        )
                        alerted_sources.add(source_name)
                except Exception as exc:
                    msg = f"Lỗi không mong muốn: {exc}"
                    logger.exception("[%s | %s] %s", source_name, query_variant, msg)
                    source_errors.append(f"{source_name} ({query_variant}): {msg}")
                    if source_name not in alerted_sources:
                        notifier.send_error_alert(
                            source_name, msg, keyword=query_variant
                        )
                        alerted_sources.add(source_name)

    unique_raw = _deduplicate_listings(raw_listings)
    live_by_key: Dict[str, Listing] = {item.unique_key: item for item in unique_raw}
    logger.info("Tổng số tin thu thập được (sau gộp trùng): %d", len(unique_raw))

    # 5. Stage-1 smart filtering (accessories, title/official junk, price cap)
    filtered = filter_and_enrich_listings(
        unique_raw,
        exchange_rate=fx.rate,
        max_price_vnd=cfg.max_price_vnd,
        hide_junk=cfg.hide_junk,
    )

    # 6. Anti-spam pre-filter: NEW, >= 5% price drop, or closing-soon Yahoo auctions (<= 12h)
    candidates = storage.evaluate_listings(
        filtered,
        exchange_rate=fx.rate,
        drop_threshold_pct=cfg.price_drop_threshold_pct,
        closing_soon_hours=cfg.closing_soon_hours,
    )

    # 7. Stage-2 detail-page enrichment (fetch real product description & exact condition)
    to_notify: List[Listing] = []
    if candidates:
        yahoo_scraper.enrich_with_details(candidates)
        mercari_scraper.enrich_with_details(candidates)
        to_notify = apply_detail_analysis(candidates, hide_junk=cfg.hide_junk)

    # 8. Build live Watchlist updates for previously-notified items (price/bid/time/over-budget/ended)
    mercari_ok = "Mercari Japan" not in alerted_sources
    yahoo_ok = "Yahoo Auctions Japan" not in alerted_sources
    missing_yahoo_ids = (
        storage.get_missing_tracked_yahoo_ids(live_by_key) if yahoo_ok else []
    )
    yahoo_detail_statuses = (
        yahoo_scraper.fetch_tracked_statuses(missing_yahoo_ids)
        if missing_yahoo_ids
        else {}
    )
    watchlist_updates = storage.build_watchlist_updates(
        live_by_key=live_by_key,
        yahoo_detail_statuses=yahoo_detail_statuses,
        exchange_rate=fx.rate,
        max_price_vnd=cfg.max_price_vnd,
        closing_soon_hours=cfg.closing_soon_hours,
        mercari_ok=mercari_ok,
        yahoo_ok=yahoo_ok,
    )

    # 9. Notify Discord for new / price-dropped / closing-soon items
    notified_count = 0
    if to_notify:
        logger.info("Có %d tin đạt chuẩn cần gửi thông báo về Discord.", len(to_notify))
        sent = notifier.send_listings(to_notify, exchange_rate=fx.rate)
        notified_count = len(sent)
        if sent:
            storage.mark_notified(sent)
    else:
        logger.info(
            "Không có tin mới hoặc tin giảm giá ≥ %.1f%% phù hợp sau khi kiểm tra mô tả.",
            cfg.price_drop_threshold_pct,
        )

    # 10. Save updated seen_items.json (including refreshed watchlist prices, bids & retired statuses)
    storage.save()

    # 11. Tag user on Discord upon run completion + attach live Watchlist Embed
    if cfg.discord_mention_user_id or watchlist_updates:
        notifier.send_completion_notice(
            total_scraped=len(unique_raw),
            total_notified=notified_count,
            exchange_rate=fx.rate,
            max_price_vnd=cfg.max_price_vnd,
            source_errors_count=len(source_errors),
            watchlist_updates=watchlist_updates,
        )

    logger.info(
        "=== Hoàn tất đợt quét | Đã quét: %d | Đạt lọc sơ bộ: %d | Đã báo Discord: %d | Lỗi sàn: %d | Tỷ giá: 1 JPY = %.2f VND (%s) ===",
        len(unique_raw),
        len(filtered),
        notified_count,
        len(source_errors),
        fx.rate,
        fx.source,
    )

    return ScanSummary(
        skipped_disabled=False,
        total_scraped=len(unique_raw),
        total_filtered=len(filtered),
        total_notified=notified_count,
        exchange_rate=fx.rate,
        exchange_source=fx.source,
        source_errors=source_errors,
    )


def run_scan() -> int:
    """CLI entry point returning exit code 0."""
    execute_scan()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_scan())
