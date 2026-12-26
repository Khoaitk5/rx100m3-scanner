"""Mercari Japan scraper using Playwright headless Chromium (search + detail descriptions)."""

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

# Mercari standard itemConditionId mapping
MERCARI_CONDITION_MAP: Dict[str, str] = {
    "1": "新品、未使用",
    "2": "未使用に近い",
    "3": "目立った傷や汚れなし",
    "4": "やや傷や汚れあり",
    "5": "傷や汚れあり",
    "6": "全体的に状態が悪い",
}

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
    "no results",
    "couldn't find",
    "出品された商品がありません",
    "該当する商品がありません",
    "見つかりませんでした",
    "見つかりません",
    "we couldn't find anything",
    "検索結果 0件",
)

_ITEM_ID_RE = re.compile(r"/(?:item|shops/product)/([a-zA-Z0-9_-]+)")
_JPY_PRICE_RE = re.compile(r"(?:[¥￥]|JPY\s*)([\d,]+)|([\d,]+)\s*円")
_PLAIN_INT_RE = re.compile(r"^\s*([\d,]+)\s*$")
_USD_OR_FOREIGN_RE = re.compile(r"(?:US?\$|\$|EUR|€|£|GBP|USD)", re.IGNORECASE)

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

_DETAIL_DOM_EXTRACT_JS = r"""
() => {
  const descEl = document.querySelector('[data-testid="description"], pre[data-testid="description"]');
  const condEl = document.querySelector('[data-testid="商品の状態"], [data-testid="item-condition"]');
  const catEl = document.querySelector('[data-testid="item-detail-category"]');
  return {
    description: descEl ? (descEl.innerText || descEl.textContent || '').trim() : '',
    condition: condEl ? (condEl.innerText || condEl.textContent || '').trim() : '',
    category: catEl ? (catEl.innerText || catEl.textContent || '').replace(/\s+/g, ' ').trim() : '',
  };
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

        cond_id = str(raw.get("itemConditionId") or raw.get("item_condition_id") or "").strip()
        official_condition = MERCARI_CONDITION_MAP.get(cond_id, "")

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
                official_condition=official_condition,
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
    """Parse raw DOM-extracted item dicts into Listing objects."""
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

        combined_price_sources = (
            f"{raw.get('priceAttr', '')} {raw.get('priceText', '')} {text} {aria}"
        )
        if (
            _USD_OR_FOREIGN_RE.search(combined_price_sources)
            and "¥" not in combined_price_sources
            and "￥" not in combined_price_sources
        ):
            saw_foreign_currency = True
            continue

        price_jpy = (
            _parse_jpy_price(raw.get("priceAttr"), allow_plain_digits=True)
            or _parse_jpy_price(raw.get("priceText"), allow_plain_digits=page_is_jpy)
            or _parse_jpy_price(text, allow_plain_digits=False)
            or _parse_jpy_price(aria, allow_plain_digits=False)
        )
        if not price_jpy:
            continue

        title = str(raw.get("title") or "").strip()
        if not title and aria:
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
    """Scrapes Mercari Japan search pages and item detail descriptions using Playwright."""

    def __init__(self, timeout_sec: int = 30, max_items: int = 60) -> None:
        self.timeout_sec = timeout_sec
        self.max_items = max_items

    @staticmethod
    def build_search_url(
        keyword: str,
        english_ui: bool = True,
        max_price_jpy: Optional[int] = None,
        min_price_jpy: int = 8000,
    ) -> str:
        encoded = quote_plus(keyword.strip())
        prefix = "/en/search" if english_ui else "/search"
        url = f"{MERCARI_BASE_URL}{prefix}?keyword={encoded}&status=on_sale"
        # Skip < 8,000 JPY on Mercari so cheap accessories don't crowd real cameras out of top 60
        if min_price_jpy and min_price_jpy > 0:
            url += f"&price_min={int(min_price_jpy)}"
        if max_price_jpy and max_price_jpy > 0:
            url += f"&price_max={int(max_price_jpy)}"
        return url

    def _scrape_url(
        self, page: Any, url: str, keyword: str, page_is_jpy: bool
    ) -> tuple[List[Listing], bool]:
        """Navigate to a Mercari search page and extract via API interception + DOM fallback."""
        intercepted_api_items: List[Dict[str, Any]] = []
        saw_valid_api_search: List[bool] = []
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
                            if isinstance(data, dict) and isinstance(data.get("items"), list):
                                saw_valid_api_search.append(True)
                                if data["items"]:
                                    intercepted_api_items.extend(data["items"])
            except Exception:
                pass

        page.on("response", _on_response)
        try:
            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=self.timeout_sec * 1000,
            )
            status_code = response.status if response else 200

            try:
                page.wait_for_selector(
                    'a[href*="/item/"], a[href*="/shops/product/"], mer-item-thumbnail, [data-testid="item-cell"]',
                    timeout=min(self.timeout_sec * 1000, 15_000),
                )
            except Exception:
                pass

            try:
                page.evaluate("window.scrollBy(0, 900)")
                page.wait_for_timeout(1200)
            except Exception:
                pass

            page_title = page.title() or ""
            body_text = (
                page.evaluate("() => document.body ? document.body.innerText : ''")
                or ""
            )

            if blocked_api_status:
                raise ScraperBlockedError(
                    f"Mercari API trả về HTTP {blocked_api_status[0]} (rate-limit / chặn truy cập)."
                )

            block_reason = _detect_block_text(
                page_title, body_text, status_code=status_code
            )
            if block_reason:
                raise ScraperBlockedError(block_reason)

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
            if saw_valid_api_search or any(
                marker in lower_body for marker in EMPTY_RESULT_MARKERS
            ):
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

    def search(
        self, keyword: str, max_price_jpy: Optional[int] = None
    ) -> List[Listing]:
        """Launch headless Chromium and scrape Mercari Japan for ``keyword``."""
        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ScraperError(
                "Chưa cài đặt Playwright. Hãy chạy 'pip install playwright && playwright install chromium'."
            ) from exc

        primary_url = self.build_search_url(
            keyword, english_ui=True, max_price_jpy=max_price_jpy
        )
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
                    if not listings and saw_foreign:
                        jp_url = self.build_search_url(
                            keyword, english_ui=False, max_price_jpy=max_price_jpy
                        )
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

    def enrich_with_details(
        self, listings: List[Listing], max_details: int = 15
    ) -> None:
        """Open Mercari detail pages in one browser session to extract descriptions & categories."""
        targets = [it for it in listings if it.source == "mercari"][:max_details]
        if not targets:
            return

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return

        logger.info(
            "Đang đọc mô tả chi tiết cho %d tin Mercari Japan...", len(targets)
        )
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
                    for item in targets:
                        detail_url = (
                            item.url.replace("/en/item/", "/item/")
                            .replace("/en/shops/product/", "/shops/product/")
                        )
                        api_detail: Dict[str, Any] = {}

                        def _on_detail_resp(resp: Any) -> None:
                            try:
                                rurl = resp.url
                                if resp.status == 200 and (
                                    "items/get" in rurl or "products/" in rurl
                                ):
                                    if "json" in resp.headers.get("content-type", "").lower():
                                        payload = resp.json()
                                        data = payload.get("data") if isinstance(payload, dict) else None
                                        if isinstance(data, dict) and data.get("description"):
                                            api_detail.update(data)
                            except Exception:
                                pass

                        page.on("response", _on_detail_resp)
                        try:
                            page.goto(
                                detail_url,
                                wait_until="domcontentloaded",
                                timeout=min(self.timeout_sec * 1000, 20_000),
                            )
                            try:
                                page.wait_for_selector(
                                    '[data-testid="description"], [data-testid="商品の状態"]',
                                    timeout=8_000,
                                )
                            except Exception:
                                page.wait_for_timeout(1200)

                            if api_detail:
                                desc = str(api_detail.get("description") or "").strip()
                                if desc:
                                    item.description = desc
                                cond_obj = api_detail.get("item_condition")
                                if isinstance(cond_obj, dict) and cond_obj.get("name"):
                                    item.official_condition = str(cond_obj["name"]).strip()
                                cat_obj = api_detail.get("item_category")
                                if isinstance(cat_obj, dict):
                                    parts = [
                                        str(cat_obj.get(k) or "").strip()
                                        for k in (
                                            "root_category_name",
                                            "parent_category_name",
                                            "name",
                                        )
                                        if cat_obj.get(k)
                                    ]
                                    if parts:
                                        item.category = " > ".join(parts)

                            if not item.description or not item.official_condition:
                                dom_detail = page.evaluate(_DETAIL_DOM_EXTRACT_JS) or {}
                                if not item.description and dom_detail.get("description"):
                                    item.description = str(dom_detail["description"]).strip()
                                if not item.official_condition and dom_detail.get("condition"):
                                    item.official_condition = str(dom_detail["condition"]).strip()
                                if dom_detail.get("category") and (
                                    not item.category or item.category.isdigit()
                                ):
                                    item.category = str(dom_detail["category"]).strip()
                        except Exception as exc:
                            logger.warning(
                                "Không đọc được mô tả Mercari %s: %s",
                                item.item_id,
                                exc,
                            )
                        finally:
                            try:
                                page.remove_listener("response", _on_detail_resp)
                            except Exception:
                                pass
                            page.wait_for_timeout(400)
                finally:
                    context.close()
                    browser.close()
        except Exception as exc:
            logger.warning("Lỗi khi mở trình duyệt đọc mô tả Mercari: %s", exc)
