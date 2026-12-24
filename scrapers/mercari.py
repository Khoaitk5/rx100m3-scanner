"""Mercari Japan scraper using Playwright headless Chromium."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

from models import Listing, ScraperBlockedError, ScraperError

logger = logging.getLogger(__name__)

MERCARI_BASE_URL = "https://jp.mercari.com"

MERCARI_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

BLOCK_MARKERS = (
    "access denied",
    "verify you are human",
    "verify you are a human",
    "just a moment",
    "recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "captcha",
    "robot check",
    "アクセスが制限",
    "ロボットによるアクセス",
    "一時的にアクセスを制限",
)

EMPTY_RESULT_MARKERS = (
    "no items found",
    "出品された商品がありません",
    "該当する商品がありません",
    "見つかりませんでした",
    "we couldn't find anything",
)

_ITEM_ID_RE = re.compile(r"/(?:item|shops/product)/([a-zA-Z0-9_-]+)")
_JPY_PRICE_RE = re.compile(r"(?:[¥￥]|JPY\s*)([\d,]+)|([\d,]+)\s*円")
_PLAIN_INT_RE = re.compile(r"^\s*([\d,]+)\s*$")
_USD_OR_FOREIGN_RE = re.compile(r"(?:US?\$|\$|EUR|€|£|GBP|USD)", re.IGNORECASE)

# JS snippet that inspects both light DOM and open shadow DOM for Mercari item cards
_DOM_EXTRACT_JS = r"""
() => {
  const results = [];
  const seenHrefs = new Set();

  function collectRoots(root, acc) {
    acc.push(root);
    const elements = root.querySelectorAll ? root.querySelectorAll('*') : [];
    for (const el of elements) {
      if (el.shadowRoot) {
        collectRoots(el.shadowRoot, acc);
      }
    }
  }

  function findImgSrc(node) {
    const img = node.querySelector && node.querySelector('img');
    if (img && img.src) return img.src;
    if (node.shadowRoot) {
      const sImg = node.shadowRoot.querySelector('img');
      if (sImg && sImg.src) return sImg.src;
    }
    const thumb = node.querySelector && node.querySelector('mer-item-thumbnail');
    if (thumb) {
      const attrSrc = thumb.getAttribute('src');
      if (attrSrc) return attrSrc;
      if (thumb.shadowRoot) {
        const tImg = thumb.shadowRoot.querySelector('img');
        if (tImg && tImg.src) return tImg.src;
      }
    }
    return '';
  }

  const roots = [];
  collectRoots(document, roots);

  for (const root of roots) {
    const links = root.querySelectorAll
      ? root.querySelectorAll('a[href*="/item/"], a[href*="/shops/product/"]')
      : [];
    for (const a of links) {
      const href = a.getAttribute('href') || '';
      if (!href || seenHrefs.has(href)) continue;
      seenHrefs.add(href);

      const thumb = a.querySelector('mer-item-thumbnail');
      const ariaLabel = a.getAttribute('aria-label') || '';
      const thumbName = thumb ? (thumb.getAttribute('item-name') || thumb.getAttribute('alt') || '') : '';
      const thumbPrice = thumb ? (thumb.getAttribute('price') || '') : '';
      const thumbSticker = thumb ? (thumb.getAttribute('sticker') || '') : '';
      const text = (a.innerText || a.textContent || '').trim();
      const imgSrc = findImgSrc(a);

      // Extract dedicated name / price elements if present
      const nameEl = a.querySelector('[data-testid="thumbnail-item-name"], span[class*="itemName"]');
      const priceEl = a.querySelector('[class*="number"], [data-testid="price"], span[class*="price"]');

      results.push({
        href,
        title: (thumbName || (nameEl && nameEl.textContent) || '').trim(),
        priceAttr: thumbPrice,
        priceText: priceEl ? (priceEl.textContent || '').trim() : '',
        ariaLabel: ariaLabel.trim(),
        text,
        sticker: thumbSticker.trim(),
        imgSrc,
      });
    }
  }
  return results;
}
"""


def _parse_jpy_price(raw_value: Any, allow_plain_digits: bool = False) -> Optional[int]:
    """Parse a JPY integer price, rejecting foreign currency strings like '$180'."""
    if raw_value is None:
        return None
    if isinstance(raw_value, (int, float)):
        val = int(round(raw_value))
        return val if val > 0 else None

    text = str(raw_value).strip()
    if not text:
        return None
    if _USD_OR_FOREIGN_RE.search(text):
        return None

    match = _JPY_PRICE_RE.search(text)
    if match:
        digits = match.group(1) or match.group(2)
        try:
            val = int(digits.replace(",", ""))
            return val if val > 0 else None
        except ValueError:
            return None

    if allow_plain_digits:
        plain = _PLAIN_INT_RE.match(text)
        if plain:
            try:
                val = int(plain.group(1).replace(",", ""))
                return val if val > 0 else None
            except ValueError:
                return None

    return None


def _is_sold_status(status_value: str) -> bool:
    upper = (status_value or "").upper()
    if not upper:
        return False
    return any(
        token in upper
        for token in ("SOLD", "TRADING", "STOP", "CANCEL", "DELETE", "売り切れ")
    )


def parse_mercari_api_items(
    items: List[Dict[str, Any]], keyword: str, max_items: int = 60
) -> List[Listing]:
    """Parse structured item dicts intercepted from Mercari's search API JSON."""
    listings: List[Listing] = []
    seen_ids: set[str] = set()

    for raw in items:
        if not isinstance(raw, dict):
            continue

        item_id = str(raw.get("id") or "").strip()
        if not item_id or item_id in seen_ids:
            continue

        status = str(raw.get("status") or "")
        if _is_sold_status(status):
            continue

        title = str(raw.get("name") or raw.get("title") or "").strip()
        price_jpy = _parse_jpy_price(raw.get("price"), allow_plain_digits=True)
        if not title or not price_jpy:
            continue

        seen_ids.add(item_id)

        item_type = str(raw.get("itemType") or raw.get("item_type") or "").upper()
        if "BEYOND" in item_type or "SHOP" in item_type or not item_id.startswith("m"):
            url = f"{MERCARI_BASE_URL}/shops/product/{item_id}"
        else:
            url = f"{MERCARI_BASE_URL}/item/{item_id}"

        thumbs = raw.get("thumbnails") or raw.get("photos") or []
        thumbnail_url = ""
        if isinstance(thumbs, list) and thumbs:
            first_thumb = thumbs[0]
            if isinstance(first_thumb, str):
                thumbnail_url = first_thumb
            elif isinstance(first_thumb, dict):
                thumbnail_url = str(first_thumb.get("url") or "")

        payer_id = str(raw.get("shippingPayerId") or raw.get("shipping_payer_id") or "")
        if payer_id == "2":
            shipping_info = "送料込み (Người bán trả)"
        elif payer_id == "1":
            shipping_info = "着払い (Người mua trả)"
        else:
            shipping_info = "Xem trên Mercari"

        category = str(
            raw.get("categoryName")
            or raw.get("category_name")
            or raw.get("categoryId")
            or raw.get("itemCategoryId")
            or ""
        ).strip()

        listings.append(
            Listing(
                item_id=item_id,
                source="mercari",
                title=title,
                url=url,
                price_jpy=price_jpy,
                shipping_info=shipping_info,
                thumbnail_url=thumbnail_url,
                category=category,
                keyword=keyword,
            )
        )
        if len(listings) >= max_items:
            break

    return listings


def parse_mercari_dom_items(
    raw_items: List[Dict[str, Any]],
    keyword: str,
    max_items: int = 60,
    page_is_jpy: bool = True,
) -> tuple[List[Listing], bool]:
    """Parse raw DOM-extracted item dicts into Listing objects.

    Returns ``(listings, saw_foreign_currency)`` so the scraper can detect if
    ``/en/search`` auto-converted prices to USD.
    """
    listings: List[Listing] = []
    seen_ids: set[str] = set()
    saw_foreign_currency = False

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        href = str(raw.get("href") or "").strip()
        match = _ITEM_ID_RE.search(href)
        if not match:
            continue
        item_id = match.group(1)
        if item_id in seen_ids:
            continue

        sticker = str(raw.get("sticker") or "")
        text = str(raw.get("text") or "")
        aria = str(raw.get("ariaLabel") or "")
        if _is_sold_status(sticker) or "SOLD" in text.upper() or "売り切れ" in text:
            continue

        # Detect foreign currency conversion (e.g., USD on US GitHub runner)
        combined_price_sources = f"{raw.get('priceAttr', '')} {raw.get('priceText', '')} {text} {aria}"
        if _USD_OR_FOREIGN_RE.search(combined_price_sources) and "¥" not in combined_price_sources and "￥" not in combined_price_sources:
            saw_foreign_currency = True
            continue

        # mer-item-thumbnail's price attribute is always an integer JPY amount unless foreign currency was shown
        price_jpy = (
            _parse_jpy_price(raw.get("priceAttr"), allow_plain_digits=True)
            or _parse_jpy_price(raw.get("priceText"), allow_plain_digits=page_is_jpy)
            or _parse_jpy_price(text, allow_plain_digits=False)
            or _parse_jpy_price(aria, allow_plain_digits=False)
        )
        if not price_jpy:
            continue

        # Title extraction fallback order
        title = str(raw.get("title") or "").strip()
        if not title and aria:
            # Strip trailing price info from aria-label if present
            title = re.sub(r"\s*(?:[¥￥]|JPY)[\d,]+.*$", "", aria).strip()
        if not title and text:
            lines = [
                line.strip()
                for line in text.splitlines()
                if line.strip() and not _JPY_PRICE_RE.search(line)
            ]
            title = lines[0] if lines else ""
        if not title:
            continue

        seen_ids.add(item_id)
        url = href if href.startswith("http") else f"{MERCARI_BASE_URL}{href}"
        # Normalize /en/item/ -> /item/ or keep direct clickable URL
        thumbnail_url = str(raw.get("imgSrc") or "").strip()

        listings.append(
            Listing(
                item_id=item_id,
                source="mercari",
                title=title,
                url=url,
                price_jpy=price_jpy,
                shipping_info="Xem trên Mercari",
                thumbnail_url=thumbnail_url,
                keyword=keyword,
            )
        )
        if len(listings) >= max_items:
            break

    return listings, saw_foreign_currency


def _detect_block_text(title: str, body_text: str, status_code: int = 200) -> Optional[str]:
    if status_code in (403, 429, 503):
        return f"Mercari Japan trả về HTTP {status_code} (có thể bị giới hạn truy cập / rate-limit)."

    combined = f"{title} {body_text[:3000]}".lower()
    for marker in BLOCK_MARKERS:
        if marker in combined:
            return f"Phát hiện trang chặn / CAPTCHA trên Mercari Japan (dấu hiệu: '{marker}')."
    return None


class MercariScraper:
    """Scrapes Mercari Japan using Playwright headless Chromium."""

    def __init__(self, timeout_sec: int = 30, max_items: int = 60) -> None:
        self.timeout_sec = timeout_sec
        self.max_items = max_items

    @staticmethod
    def build_search_url(keyword: str, english_ui: bool = True) -> str:
        encoded = quote_plus(keyword.strip())
        prefix = "/en/search" if english_ui else "/search"
        return f"{MERCARI_BASE_URL}{prefix}?keyword={encoded}&status=on_sale"

    def _scrape_url(
        self, page: Any, url: str, keyword: str, page_is_jpy: bool
    ) -> tuple[List[Listing], bool]:
        """Navigate to a Mercari search page and extract via API interception + DOM fallback."""
        intercepted_api_items: List[Dict[str, Any]] = []
        blocked_api_status: List[int] = []

        def _on_response(response: Any) -> None:
            try:
                resp_url = response.url
                if "entities:search" in resp_url or (
                    "api.mercari.jp" in resp_url and "search" in resp_url
                ):
                    if response.status in (403, 429):
                        blocked_api_status.append(response.status)
                        return
                    if response.status == 200:
                        content_type = response.headers.get("content-type", "")
                        if "json" in content_type.lower():
                            data = response.json()
                            items = data.get("items") if isinstance(data, dict) else None
                            if isinstance(items, list) and items:
                                intercepted_api_items.extend(items)
            except Exception:
                # Ignore non-JSON or closed-page response errors
                pass

        page.on("response", _on_response)
        try:
            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=self.timeout_sec * 1000,
            )
            status_code = response.status if response else 200

            # Wait briefly for dynamic items to render
            try:
                page.wait_for_selector(
                    'a[href*="/item/"], a[href*="/shops/product/"], mer-item-thumbnail, [data-testid="item-cell"]',
                    timeout=min(self.timeout_sec * 1000, 15_000),
                )
            except Exception:
                # Selector timeout may indicate empty results, block page, or slow load
                pass

            # Light scroll to trigger lazy-loaded thumbnails
            try:
                page.evaluate("window.scrollBy(0, 900)")
                page.wait_for_timeout(1200)
            except Exception:
                pass

            page_title = page.title() or ""
            body_text = page.evaluate(
                "() => document.body ? document.body.innerText : ''"
            ) or ""

            if blocked_api_status:
                raise ScraperBlockedError(
                    f"Mercari API trả về HTTP {blocked_api_status[0]} (rate-limit / chặn truy cập)."
                )

            block_reason = _detect_block_text(
                page_title, body_text, status_code=status_code
            )
            if block_reason:
                raise ScraperBlockedError(block_reason)

            # Strategy 1: Structured API JSON (always exact JPY!)
            if intercepted_api_items:
                api_listings = parse_mercari_api_items(
                    intercepted_api_items, keyword=keyword, max_items=self.max_items
                )
                if api_listings:
                    logger.info(
                        "Mercari ('%s'): trích xuất %d tin từ API JSON.",
                        keyword,
                        len(api_listings),
                    )
                    return api_listings, False

            # Strategy 2: DOM + Shadow DOM extraction
            raw_dom_items = page.evaluate(_DOM_EXTRACT_JS) or []
            dom_listings, saw_foreign_currency = parse_mercari_dom_items(
                raw_dom_items,
                keyword=keyword,
                max_items=self.max_items,
                page_is_jpy=page_is_jpy,
            )
            if dom_listings:
                logger.info(
                    "Mercari ('%s'): trích xuất %d tin từ DOM.",
                    keyword,
                    len(dom_listings),
                )
                return dom_listings, False

            if saw_foreign_currency:
                return [], True

            lower_body = body_text.lower()
            if any(marker in lower_body for marker in EMPTY_RESULT_MARKERS):
                logger.info("Mercari trả về 0 kết quả cho từ khóa '%s'.", keyword)
                return [], False

            raise ScraperError(
                "Không trích xuất được tin nào từ Mercari Japan — có thể trang đã đổi giao diện HTML hoặc chậm tải."
            )
        finally:
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass

    def search(self, keyword: str) -> List[Listing]:
        """Launch headless Chromium and scrape Mercari Japan for ``keyword``."""
        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ScraperError(
                "Chưa cài đặt Playwright. Hãy chạy 'pip install playwright && playwright install chromium'."
            ) from exc

        primary_url = self.build_search_url(keyword, english_ui=True)
        logger.info("Đang quét Mercari Japan: %s", primary_url)

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-blink-features=AutomationControlled",
                    ],
                )
                context = browser.new_context(
                    user_agent=MERCARI_USER_AGENT,
                    locale="ja-JP",
                    timezone_id="Asia/Tokyo",
                    viewport={"width": 1366, "height": 900},
                )
                page = context.new_page()
                try:
                    listings, saw_foreign = self._scrape_url(
                        page, primary_url, keyword=keyword, page_is_jpy=False
                    )
                    # If /en/search displayed USD due to US runner Geo-IP and API wasn't caught,
                    # retry on the Japanese search page which always renders JPY (¥).
                    if not listings and saw_foreign:
                        jp_url = self.build_search_url(keyword, english_ui=False)
                        logger.info(
                            "Mercari /en/search hiển thị ngoại tệ (USD). Chuyển sang bản JPY: %s",
                            jp_url,
                        )
                        listings, _ = self._scrape_url(
                            page, jp_url, keyword=keyword, page_is_jpy=True
                        )
                    return listings
                finally:
                    context.close()
                    browser.close()
        except ScraperError:
            raise
        except PlaywrightTimeoutError as exc:
            raise ScraperError(
                f"Hết thời gian chờ (timeout {self.timeout_sec}s) khi tải Mercari Japan."
            ) from exc
        except Exception as exc:
            raise ScraperError(f"Lỗi khi quét Mercari Japan: {exc}") from exc
