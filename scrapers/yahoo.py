"""Yahoo Auctions Japan scraper using httpx + BeautifulSoup (+ __NEXT_DATA__ & detail pages)."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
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


def format_remaining_seconds(seconds: float | int | None) -> str:
    """Format remaining auction seconds into a concise Vietnamese duration string."""
    if seconds is None:
        return ""
    try:
        total = int(float(seconds))
    except (ValueError, TypeError):
        return ""
    if total <= 0:
        return "Đã kết thúc"

    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60

    if days > 0:
        return f"{days} ngày {hours} giờ" if hours > 0 else f"{days} ngày"
    if hours > 0:
        return f"{hours} giờ {minutes} phút" if minutes > 0 else f"{hours} giờ"
    if minutes > 0:
        return f"{minutes} phút"
    return "< 1 phút"


def _parse_end_time_and_left(
    left_time_raw: Any, end_time_raw: Any
) -> Tuple[str, Optional[int], Optional[int]]:
    """Compute formatted time_left, Unix end_epoch, and remaining_seconds from Yahoo's leftTime/endTime."""
    end_epoch: Optional[int] = None
    if isinstance(end_time_raw, str) and end_time_raw.strip():
        try:
            dt = datetime.fromisoformat(end_time_raw.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            end_epoch = int(dt.timestamp())
        except ValueError:
            pass

    remaining_sec: Optional[int] = None
    time_left = ""
    if left_time_raw is not None and str(left_time_raw).strip() != "":
        if isinstance(left_time_raw, (int, float)):
            remaining_sec = int(float(left_time_raw))
            time_left = format_remaining_seconds(remaining_sec)
        else:
            raw_str = str(left_time_raw).strip()
            try:
                remaining_sec = int(float(raw_str))
                time_left = format_remaining_seconds(remaining_sec)
            except ValueError:
                time_left = raw_str

    if remaining_sec is None and end_epoch is not None:
        remaining_sec = end_epoch - int(datetime.now(timezone.utc).timestamp())
    if not time_left and remaining_sec is not None:
        time_left = format_remaining_seconds(remaining_sec)

    return time_left, end_epoch, remaining_sec


def _extract_category_path(raw: Dict[str, Any]) -> str:
    """Build a readable category breadcrumb string from Yahoo's categoryPath or crumb."""
    cat_path = raw.get("categoryPath") or raw.get("crumb")
    if isinstance(cat_path, list):
        names = [
            str(entry.get("name") or "").strip()
            for entry in cat_path
            if isinstance(entry, dict) and entry.get("name")
        ]
        if names:
            return " > ".join(names)

    cat_obj = raw.get("category")
    if isinstance(cat_obj, dict) and cat_obj.get("name"):
        return str(cat_obj["name"]).strip()
    if isinstance(cat_obj, str) and cat_obj.strip():
        return cat_obj.strip()
    return str(raw.get("categoryName") or "").strip()


def _detect_block(html: str, status_code: int = 200) -> Optional[str]:
    if status_code in (403, 429, 503):
        return f"Yahoo Auctions trả về HTTP {status_code} (có thể bị giới hạn truy cập / rate-limit)."

    soup = BeautifulSoup(html, "html.parser")
    title_text = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()
    body_text = (
        soup.body.get_text(" ", strip=True)[:3000] if soup.body else html[:3000]
    ).lower()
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
        val_text = (
            val_el.get_text(" ", strip=True)
            if val_el
            else price_block.get_text(" ", strip=True)
        )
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
        current_price = buyout_price
    if current_price is None or current_price <= 0:
        return None

    shipping_info = ""
    postage_el = card.select_one(".Product__postage")
    if postage_el is not None:
        shipping_info = postage_el.get_text(" ", strip=True)
    if not shipping_info and card.select_one(".Product__icon--freeShipping"):
        shipping_info = "送料無料 (Freeship)"

    bids: Optional[int] = None
    bid_el = card.select_one(".Product__bid")
    if bid_el is not None:
        bid_text = bid_el.get_text(" ", strip=True)
        bids = 0 if bid_text in ("-", "－", "―") else _parse_int_from_text(bid_text)

    time_left = ""
    time_el = card.select_one(".Product__time")
    if time_el is not None:
        time_left = time_el.get_text(" ", strip=True)

    thumbnail_url = ""
    img_el = card.select_one(".Product__imageData img") or card.select_one("img")
    if img_el is not None:
        for attr in ("src", "data-src", "data-original"):
            candidate = str(img_el.get(attr) or "").strip()
            if candidate.startswith(("http://", "https://")):
                thumbnail_url = candidate
                break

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
        if ("auctionId" in node or "auctionID" in node) and (
            "title" in node or "name" in node
        ):
            out.append(node)
            return
        for val in node.values():
            _walk_json_for_auctions(val, out)
    elif isinstance(node, list):
        for elem in node:
            _walk_json_for_auctions(elem, out)


def _parse_next_data_search(
    soup: BeautifulSoup, keyword: str, max_items: int
) -> List[Listing]:
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return []
    try:
        data = json.loads(script.string)
    except json.JSONDecodeError:
        return []

    raw_items: List[dict] = []
    # Prefer the standard search listing path first so ordering matches Yahoo's search page
    try:
        listing_items = (
            data.get("props", {})
            .get("pageProps", {})
            .get("initialState", {})
            .get("search", {})
            .get("items", {})
            .get("listing", {})
            .get("items", [])
        )
        if isinstance(listing_items, list) and listing_items:
            raw_items.extend(listing_items)
    except AttributeError:
        pass

    if not raw_items:
        _walk_json_for_auctions(data, raw_items)

    listings: List[Listing] = []
    seen_ids: set[str] = set()

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item_id = str(raw.get("auctionId") or raw.get("auctionID") or "").strip()
        if not item_id or item_id in seen_ids:
            continue
        title = str(raw.get("title") or raw.get("name") or "").strip()
        price = _parse_int_from_text(
            str(raw.get("price") if raw.get("price") is not None else raw.get("currentPrice", ""))
        )
        if not title or not price or price <= 0:
            continue
        seen_ids.add(item_id)

        buyout_val = raw.get("buyNowPrice")
        if buyout_val is None:
            buyout_val = raw.get("bidOrBuy")
        buyout = _parse_int_from_text(str(buyout_val)) if buyout_val is not None else None

        bids_val = raw.get("bidCount")
        if bids_val is None:
            bids_val = raw.get("bids")
        bids = int(bids_val) if isinstance(bids_val, (int, float)) else _parse_int_from_text(str(bids_val or ""))

        url = str(raw.get("url") or f"{YAHOO_ITEM_BASE_URL}{item_id}")
        thumb = str(raw.get("imageUrl") or raw.get("thumbnail") or raw.get("img") or "")

        # Shipping info from Yahoo's structured fields
        if raw.get("isFreeShipping"):
            shipping = "送料無料 (Freeship)"
        else:
            ship_fee = raw.get("currentPriceShippingFee")
            if isinstance(ship_fee, (int, float)) and ship_fee > 0:
                shipping = f"+¥{int(ship_fee):,}"
            elif raw.get("hasShippingFee"):
                shipping = "Có phí ship (xem trên web)"
            else:
                shipping = str(raw.get("shipping") or "")

        # Remaining bid time & Unix end timestamp
        time_left, end_epoch, remaining_sec = _parse_end_time_and_left(
            raw.get("leftTime") or raw.get("remainingTime") or raw.get("timeLeft"),
            raw.get("endTime"),
        )

        category = _extract_category_path(raw)
        official_condition = str(raw.get("itemCondition") or "").strip()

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
                end_time_epoch=end_epoch,
                remaining_seconds=remaining_sec,
                thumbnail_url=thumb,
                category=category,
                official_condition=official_condition,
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

    # Prefer __NEXT_DATA__ (Yahoo Auctions' live SSR JSON with exact leftTime, endTime, categoryPath)
    listings = _parse_next_data_search(soup, keyword=keyword, max_items=max_items)

    # Fallback to classic li.Product / div.Product HTML cards
    if not listings:
        cards = soup.select("li.Product") or soup.select("div.Product")
        seen_ids: set[str] = set()
        for card in cards:
            item = _extract_product_card(card, keyword=keyword)
            if item and item.item_id not in seen_ids:
                seen_ids.add(item.item_id)
                listings.append(item)
                if len(listings) >= max_items:
                    break

    if not listings:
        page_text = soup.get_text(" ", strip=True)
        if any(marker in page_text for marker in EMPTY_RESULT_MARKERS):
            logger.info("Yahoo Auctions trả về 0 kết quả cho từ khóa '%s'.", keyword)
            return []
        raise ScraperError(
            "Không trích xuất được tin nào từ Yahoo Auctions — có thể trang đã thay đổi cấu trúc HTML."
        )

    return listings


def parse_yahoo_detail_html(html: str) -> Dict[str, Any]:
    """Extract condition, description, live price/bids, status, remaining time, and category from a Yahoo detail page."""
    soup = BeautifulSoup(html, "html.parser")
    result: Dict[str, Any] = {
        "title": "",
        "price_jpy": None,
        "bids": None,
        "status": "",
        "official_condition": "",
        "description": "",
        "category": "",
        "time_left": "",
        "end_time_epoch": None,
        "remaining_seconds": None,
    }

    script = soup.find("script", id="__NEXT_DATA__")
    if script and script.string:
        try:
            data = json.loads(script.string)
            detail = (
                data.get("props", {})
                .get("pageProps", {})
                .get("initialState", {})
                .get("item", {})
                .get("detail", {})
                .get("item", {})
            )
            if isinstance(detail, dict) and detail:
                result["title"] = str(detail.get("title") or "").strip()
                price_raw = detail.get("price")
                if isinstance(price_raw, (int, float)):
                    result["price_jpy"] = int(price_raw)
                elif price_raw is not None:
                    result["price_jpy"] = _parse_int_from_text(str(price_raw))

                bids_raw = detail.get("bids")
                if bids_raw is None:
                    bids_raw = detail.get("bidCount")
                if isinstance(bids_raw, (int, float)):
                    result["bids"] = int(bids_raw)
                elif bids_raw is not None:
                    result["bids"] = _parse_int_from_text(str(bids_raw))

                result["status"] = str(detail.get("status") or "").strip().lower()
                result["official_condition"] = str(
                    detail.get("conditionName") or detail.get("itemCondition") or ""
                ).strip()

                desc_html = detail.get("descriptionHtml")
                if isinstance(desc_html, str) and desc_html.strip():
                    desc_soup = BeautifulSoup(desc_html, "html.parser")
                    result["description"] = desc_soup.get_text("\n", strip=True)
                else:
                    desc_raw = detail.get("description")
                    if isinstance(desc_raw, list):
                        result["description"] = "\n".join(
                            str(part).strip() for part in desc_raw if str(part).strip()
                        )
                    elif isinstance(desc_raw, str):
                        result["description"] = desc_raw.strip()

                result["category"] = _extract_category_path(detail)
                time_left, end_epoch, remaining_sec = _parse_end_time_and_left(
                    detail.get("leftTime"), detail.get("endTime")
                )
                result["time_left"] = time_left
                result["end_time_epoch"] = end_epoch
                result["remaining_seconds"] = remaining_sec
                return result
        except (json.JSONDecodeError, AttributeError):
            pass

    # Fallback HTML extraction if __NEXT_DATA__ is not present
    desc_el = (
        soup.select_one("#description")
        or soup.select_one(".ProductExplanation__commentArea")
        or soup.select_one('[class*="Explanation"]')
    )
    if desc_el is not None:
        result["description"] = desc_el.get_text("\n", strip=True)

    return result


class YahooAuctionsScraper:
    """Scrapes Yahoo Auctions Japan search and detail pages."""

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
    def build_search_url(
        keyword: str, max_price_jpy: Optional[int] = None, digital_camera_only: bool = True
    ) -> str:
        encoded = quote(keyword.strip(), safe="")
        params = [f"p={encoded}", "n=100"]
        if digital_camera_only:
            # 2084261633 = 家電、AV、カメラ > カメラ、光学機器 > デジタルカメラ
            params.append("auccat=2084261633")
        if max_price_jpy and max_price_jpy > 0:
            params.append(f"aucmaxprice={int(max_price_jpy)}")
        return f"{YAHOO_BASE_URL}/search/search?{'&'.join(params)}"

    def search(
        self, keyword: str, max_price_jpy: Optional[int] = None
    ) -> List[Listing]:
        """Fetch and parse listings for a given search keyword."""
        url = self.build_search_url(keyword, max_price_jpy=max_price_jpy)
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

    def enrich_with_details(
        self, listings: List[Listing], max_details: int = 20
    ) -> None:
        """Fetch Yahoo Auction detail pages to populate official_condition, description, and remaining time."""
        targets = [it for it in listings if it.source == "yahoo"][:max_details]
        if not targets:
            return

        logger.info(
            "Đang đọc mô tả chi tiết cho %d tin Yahoo Auctions...", len(targets)
        )
        owns_client = self._client is None
        http = self._client or httpx.Client(
            headers=DEFAULT_HEADERS,
            timeout=min(self.timeout_sec, 20),
            follow_redirects=True,
        )
        try:
            for idx, item in enumerate(targets):
                try:
                    resp = http.get(item.url)
                    if resp.status_code != 200:
                        logger.warning(
                            "Yahoo detail %s trả về HTTP %d, bỏ qua đọc mô tả.",
                            item.item_id,
                            resp.status_code,
                        )
                        continue
                    details = parse_yahoo_detail_html(resp.text)
                    if details["official_condition"]:
                        item.official_condition = details["official_condition"]
                    if details["description"]:
                        item.description = details["description"]
                    if details["category"] and not item.category:
                        item.category = details["category"]
                    if details["time_left"] and not item.time_left:
                        item.time_left = details["time_left"]
                    if details["end_time_epoch"] and not item.end_time_epoch:
                        item.end_time_epoch = details["end_time_epoch"]
                    if details["remaining_seconds"] is not None and item.remaining_seconds is None:
                        item.remaining_seconds = details["remaining_seconds"]
                except Exception as exc:
                    logger.warning(
                        "Không đọc được mô tả Yahoo %s: %s", item.item_id, exc
                    )
                if idx < len(targets) - 1:
                    time.sleep(0.3)
        finally:
            if owns_client:
                http.close()

    def fetch_tracked_statuses(
        self, item_ids: List[str], max_items: int = 15
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch live status (price, bids, remaining time, open/closed) for specific Yahoo auction IDs."""
        targets = item_ids[:max_items]
        if not targets:
            return {}

        logger.info(
            "Đang kiểm tra trạng thái trực tiếp cho %d phiên Yahoo Auctions đang theo dõi...",
            len(targets),
        )
        results: Dict[str, Dict[str, Any]] = {}
        owns_client = self._client is None
        http = self._client or httpx.Client(
            headers=DEFAULT_HEADERS,
            timeout=min(self.timeout_sec, 15),
            follow_redirects=True,
        )
        try:
            for idx, item_id in enumerate(targets):
                url = f"{YAHOO_ITEM_BASE_URL}{item_id}"
                try:
                    resp = http.get(url)
                    if resp.status_code == 404:
                        results[item_id] = {"status": "closed"}
                    elif resp.status_code == 200:
                        parsed = parse_yahoo_detail_html(resp.text)
                        parsed["url"] = url
                        results[item_id] = parsed
                except Exception as exc:
                    logger.warning(
                        "Không kiểm tra được trạng thái Yahoo %s: %s", item_id, exc
                    )
                if idx < len(targets) - 1:
                    time.sleep(0.3)
        finally:
            if owns_client:
                http.close()
        return results
