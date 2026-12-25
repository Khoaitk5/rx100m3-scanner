"""Data models and custom exceptions for the camera scanner."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


class ScraperError(Exception):
    """Base exception raised when a marketplace scraper fails."""


class ScraperBlockedError(ScraperError):
    """Raised when a marketplace returns CAPTCHA, WAF block, or rate-limit."""


@dataclass
class Listing:
    """Normalized representation of a product listing from any marketplace."""

    item_id: str
    source: str  # "mercari" or "yahoo"
    title: str
    url: str
    price_jpy: int
    buyout_price_jpy: Optional[int] = None
    shipping_info: str = ""
    bids: Optional[int] = None
    time_left: str = ""
    end_time_epoch: Optional[int] = None
    remaining_seconds: Optional[int] = None
    thumbnail_url: str = ""
    category: str = ""
    keyword: str = ""

    # Detail-page fields populated during description enrichment
    official_condition: str = ""
    description: str = ""

    # Enriched fields populated during filtering & deduplication
    price_vnd: int = 0
    buyout_price_vnd: Optional[int] = None
    is_junk: bool = False
    condition_label: str = "✅ Bình thường / Cần kiểm tra"
    condition_summary: str = ""
    description_excerpt: str = ""
    is_closing_soon: bool = False
    is_price_drop: bool = False
    previous_price_jpy: Optional[int] = None
    previous_price_vnd: Optional[int] = None
    price_drop_pct: float = 0.0

    @property
    def unique_key(self) -> str:
        """Globally unique key across marketplaces."""
        return f"{self.source}:{self.item_id}"

    @property
    def source_display_name(self) -> str:
        """Human-readable marketplace name."""
        if self.source == "mercari":
            return "Mercari Japan"
        if self.source == "yahoo":
            return "Yahoo Auctions Japan"
        return self.source


@dataclass
class TrackedItemUpdate:
    """Live status snapshot of a previously-notified listing for the Watchlist summary."""

    item_id: str
    source: str
    title: str
    url: str
    keyword: str
    status: str  # "closing_soon" | "active" | "over_budget" | "ended" | "sold"
    current_price_jpy: Optional[int] = None
    current_price_vnd: Optional[int] = None
    previous_price_jpy: Optional[int] = None
    price_delta_jpy: int = 0
    current_bids: Optional[int] = None
    previous_bids: Optional[int] = None
    bids_delta: Optional[int] = None
    time_left: str = ""
    end_time_epoch: Optional[int] = None

