"""Yahoo Auctions Japan scraper using httpx + BeautifulSoup."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, List, Optional
from urllib.parse import quote, urljoin

import httpx
from bs4 import BeautifulSoup, Tag

from models import Listing, ScraperBlockedError, ScraperError

logger = logging.getLogger(__name__)

YAHOO_BASE_URL = "https://auctions.yahoo.co.jp"
YAHOO_ITEM_BASE_URL = "https://page.auctions.yahoo.co.jp/jp/auction/"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://auctions.yahoo.co.jp/",
}

BLOCK_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "just a moment",
    "access denied",
    "verify you are a human",
    "verify you are human",
    "文字認証",
    "ロボットではない",
    "アクセスが集中",
    "不正なアクセス",
    "ご利用いただけません",
)

EMPTY_RESULT_MARKERS = (
    "一致する商品はありません",
    "該当する商品はありません",
    "条件に一致する商品は見つかりませんでした",
    "検索結果：0件",
    "対象の商品がありません",
)

_AUCTION_ID_RE = re.compile(r"/jp/auction/([a-zA-Z0-9_-]+)")
_INT_RE = re.compile(r"\d[\d,]*")


def _parse_int_from_text(text: str | None) -> Optional[int]:
    if not text:
        return None
    match = _INT_RE.search(text)
    if not match:
        return None
    try:
        return int(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _detect_block(html: str, status_code: int = 200) -> Optional[str]:
    if status_code in (403, 429, 503):
        return f"Yahoo Auctions trả về HTTP {status_code} (có thể bị giới hạn truy cập / rate-limit)."

    lower_html = html.lower()
    # Focus check on title and visible page body indicators to avoid false positives in scripts
    soup = BeautifulSoup(html, "html.parser")
    title_text = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()
    body_text = (soup.body.get_text(" ", strip=True)[:3000] if soup.body else lower_html[:3000]).lower()
    combined = f"{title_text} {body_text}"

    for marker in BLOCK_MARKERS:
        if marker in combined:
            return f"Phát hiện trang chặn / CAPTCHA trên Yahoo Auctions (dấu hiệu: '{marker}')."

    return None


def _extract_product_card(card: Tag, keyword: str) -> Optional[Listing]:
    title_link = card.select_one(".Product__titleLink") or card.select_one(
        'a[href*="/jp/auction/"]'
    )
    if title_link is None:
        return None

    href = str(title_link.get("href") or "").strip()
    url = urljoin(YAHOO_BASE_URL, href) if href else ""

    item_id = (
        str(title_link.get("data-auction-id") or "").strip()
        or str(card.get("data-auction-id") or "").strip()
    )
    if not item_id:
        bonus = card.select_one("[data-auction-id]")
        if bonus is not None:
            item_id = str(bonus.get("data-auction-id") or "").strip()
    if not item_id and href:
        match = _AUCTION_ID_RE.search(href)
        if match:
            item_id = match.group(1)
    if not item_id:
        return None

    if not url or "/jp/auction/" not in url:
        url = f"{YAHOO_ITEM_BASE_URL}{item_id}"

    title = (
        str(title_link.get("data-auction-title") or "").strip()
        or title_link.get_text(" ", strip=True)
    )
    if not title:
        return None

    # Current price (現在) & Buyout price (即決)
    current_price = _parse_int_from_text(
        str(title_link.get("data-auction-price") or "")
        or str(card.get("data-auction-price") or "")
    )
    buyout_price = _parse_int_from_text(
        str(title_link.get("data-auction-buynowprice") or "")
        or str(card.get("data-auction-buynowprice") or "")
    )

    for price_block in card.select(".Product__price"):
        label_el = price_block.select_one(".Product__label")
        val_el = price_block.select_one(".Product__priceValue")
        label = label_el.get_text(" ", strip=True) if label_el else ""
        val_text = val_el.get_text(" ", strip=True) if val_el else price_block.get_text(" ", strip=True)
        parsed = _parse_int_from_text(val_text)
        if parsed is None:
            continue
        if "即決" in label:
            if buyout_price is None:
                buyout_price = parsed
        elif "現在" in label or current_price is None:
            if current_price is None:
                current_price = parsed

    if current_price is None:
        # Fallback if listing is buyout-only
        current_price = buyout_price
    if current_price is None or current_price <= 0:
        return None

    # Domestic shipping (送料)
    shipping_info = ""
    postage_el = card.select_one(".Product__postage")
    if postage_el is not None:
        shipping_info = postage_el.get_text(" ", strip=True)
    if not shipping_info and card.select_one(".Product__icon--freeShipping"):
        shipping_info = "送料無料"

    # Bid count (入札)
    bids: Optional[int] = None
    bid_el = card.select_one(".Product__bid")
    if bid_el is not None:
        bid_text = bid_el.get_text(" ", strip=True)
        if bid_text in ("-", "－", "―"):
            bids = 0
        else:
            bids = _parse_int_from_text(bid_text)

    # Time remaining (残り時間)
    time_left = ""
    time_el = card.select_one(".Product__time")
    if time_el is not None:
        time_left = time_el.get_text(" ", strip=True)

    # Thumbnail image
    thumbnail_url = ""
    img_el = card.select_one(".Product__imageData img") or card.select_one("img")
    if img_el is not None:
        for attr in ("src", "data-src", "data-original"):
            candidate = str(img_el.get(attr) or "").strip()
            if candidate.startswith(("http://", "https://")):
                thumbnail_url = candidate
                break

    # Category metadata if exposed in DOM
    category = str(
        title_link.get("data-auction-category")
        or card.get("data-auction-category")
        or ""
    ).strip()
    if not category:
        cat_el = card.select_one(".Product__category")
        if cat_el is not None:
            category = cat_el.get_text(" ", strip=True)

    return Listing(
        item_id=item_id,
        source="yahoo",
        title=title,
        url=url,
        price_jpy=current_price,
        buyout_price_jpy=buyout_price if (buyout_price and buyout_price > 0) else None,
        shipping_info=shipping_info,
        bids=bids,
        time_left=time_left,
        thumbnail_url=thumbnail_url,
        category=category,
        keyword=keyword,
    )


def _walk_json_for_auctions(node: Any, out: List[dict]) -> None:
    """Recursively locate auction item dicts inside __NEXT_DATA__ JSON."""
    if isinstance(node, dict):
        if (
            ("auctionId" in node or "auctionID" in node)
            and ("title" in node or "name" in node)
        ):
            out.append(node)
            return
        for val in node.values():
            _walk_json_for_auctions(val, out)
    elif isinstance(node, list):
        for elem in node:
            _walk_json_for_auctions(elem, out)


def _parse_next_data_fallback(soup: BeautifulSoup, keyword: str, max_items: int) -> List[Listing]:
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return []
    try:
        data = json.loads(script.string)
    except json.JSONDecodeError:
        return []

    raw_items: List[dict] = []
    _walk_json_for_auctions(data, raw_items)
    listings: List[Listing] = []
    seen_ids: set[str] = set()

    for raw in raw_items:
        item_id = str(raw.get("auctionId") or raw.get("auctionID") or "").strip()
        if not item_id or item_id in seen_ids:
            continue
        title = str(raw.get("title") or raw.get("name") or "").strip()
        price = _parse_int_from_text(
            str(raw.get("price") or raw.get("currentPrice") or "")
        )
        if not title or not price or price <= 0:
            continue
        seen_ids.add(item_id)

        buyout = _parse_int_from_text(
            str(raw.get("bidOrBuy") or raw.get("buyNowPrice") or "")
        )
        bids = _parse_int_from_text(
            str(raw.get("bids") if raw.get("bids") is not None else raw.get("bidCount", ""))
        )
        url = str(raw.get("url") or f"{YAHOO_ITEM_BASE_URL}{item_id}")
        thumb = str(raw.get("imageUrl") or raw.get("thumbnail") or raw.get("img") or "")
        shipping = "送料無料" if raw.get("isFreeShipping") else str(raw.get("shipping") or "")
        time_left = str(raw.get("remainingTime") or raw.get("timeLeft") or "")
        category = str(raw.get("categoryName") or raw.get("category") or "")

        listings.append(
            Listing(
                item_id=item_id,
                source="yahoo",
                title=title,
                url=url,
                price_jpy=price,
                buyout_price_jpy=buyout if (buyout and buyout > 0) else None,
                shipping_info=shipping,
                bids=bids,
                time_left=time_left,
                thumbnail_url=thumb,
                category=category,
                keyword=keyword,
            )
        )
        if len(listings) >= max_items:
            break

    return listings


def parse_yahoo_search_html(
    html: str, keyword: str, max_items: int = 60
) -> List[Listing]:
    """Parse Yahoo Auctions Japan search result HTML into Listing objects."""
    block_reason = _detect_block(html)
    if block_reason:
        raise ScraperBlockedError(block_reason)

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("li.Product") or soup.select("div.Product")

    listings: List[Listing] = []
    seen_ids: set[str] = set()

    for card in cards:
        item = _extract_product_card(card, keyword=keyword)
        if item and item.item_id not in seen_ids:
            seen_ids.add(item.item_id)
            listings.append(item)
            if len(listings) >= max_items:
                break

    if not listings:
        listings = _parse_next_data_fallback(soup, keyword=keyword, max_items=max_items)

    if not listings:
        page_text = soup.get_text(" ", strip=True)
        if any(marker in page_text for marker in EMPTY_RESULT_MARKERS):
            logger.info("Yahoo Auctions trả về 0 kết quả cho từ khóa '%s'.", keyword)
            return []
        raise ScraperError(
            "Không trích xuất được tin nào từ Yahoo Auctions — có thể trang đã thay đổi cấu trúc HTML."
        )

    return listings


class YahooAuctionsScraper:
    """Scrapes Yahoo Auctions Japan search pages."""

    def __init__(
        self,
        timeout_sec: int = 30,
        max_items: int = 60,
        client: httpx.Client | None = None,
    ) -> None:
        self.timeout_sec = timeout_sec
        self.max_items = max_items
        self._client = client

    @staticmethod
    def build_search_url(keyword: str) -> str:
        encoded = quote(keyword.strip(), safe="")
        return f"{YAHOO_BASE_URL}/search/search/{encoded}/0?fr=auc_top"

    def search(self, keyword: str) -> List[Listing]:
        """Fetch and parse listings for a given search keyword."""
        url = self.build_search_url(keyword)
        logger.info("Đang quét Yahoo Auctions Japan: %s", url)

        owns_client = self._client is None
        http = self._client or httpx.Client(
            headers=DEFAULT_HEADERS,
            timeout=self.timeout_sec,
            follow_redirects=True,
        )
        try:
            response = http.get(url)
        except httpx.TimeoutException as exc:
            raise ScraperError(
                f"Hết thời gian chờ (timeout {self.timeout_sec}s) khi kết nối Yahoo Auctions."
            ) from exc
        except httpx.HTTPError as exc:
            raise ScraperError(f"Lỗi mạng khi kết nối Yahoo Auctions: {exc}") from exc
        finally:
            if owns_client:
                http.close()

        block_reason = _detect_block(response.text, status_code=response.status_code)
        if block_reason:
            raise ScraperBlockedError(block_reason)

        if response.status_code >= 400:
            raise ScraperError(
                f"Yahoo Auctions trả về lỗi HTTP {response.status_code}."
            )

        listings = parse_yahoo_search_html(
            response.text, keyword=keyword, max_items=self.max_items
        )
        logger.info(
            "Yahoo Auctions ('%s'): lấy được %d tin.", keyword, len(listings)
        )
        return listings
