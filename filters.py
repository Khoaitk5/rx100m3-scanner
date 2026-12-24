"""Smart filtering for camera bodies, accessory removal, junk tagging, and price cap."""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Iterable, List, Tuple

from exchange import jpy_to_vnd
from models import Listing

logger = logging.getLogger(__name__)

# Complete accessory blacklist from requirements
ACCESSORY_BLACKLIST: Tuple[str, ...] = (
    "バッテリー",
    "NP-BX1",
    "充電器",
    "ケース",
    "カバー",
    "保護フィルム",
    "ガラスフィルム",
    "ストラップ",
    "グリップ",
    "VCT-SGR1",
    "ハウジング",
    "MPK-URX100A",
    "説明書",
    "元箱のみ",
    "ケーブル",
    "アダプター",
)

# Keywords that almost always represent standalone accessories / non-camera items
STRICT_ACCESSORY_KEYWORDS: Tuple[str, ...] = (
    "NP-BX1",
    "VCT-SGR1",
    "MPK-URX100A",
    "ハウジング",
    "元箱のみ",
    "箱のみ",
    "空箱",
    "取説のみ",
    "説明書のみ",
    "バッテリーのみ",
    "ケースのみ",
)

# Words indicating the listing is FOR a camera rather than being the camera itself
STANDALONE_ACCESSORY_INDICATORS: Tuple[str, ...] = (
    "用",
    "専用",
    "対応",
    "互換",
    "のみ",
    "単体",
    "単品",
    "社外品",
    "純正品のみ",
)

# Junk / defective item keywords
JUNK_KEYWORDS: Tuple[str, ...] = (
    "ジャンク",
    "部品取り",
    "難あり",
    "訳あり",
    "動作未確認",
    "電源入らず",
    "破損",
    "現状品",
)

LABEL_JUNK = "⚠️ JUNK / LỖI"
LABEL_NORMAL = "✅ Bình thường / Cần kiểm tra"

# Category filtering signals when marketplace provides category metadata
DIGITAL_CAMERA_CATEGORY_KEYWORDS: Tuple[str, ...] = (
    "デジタルカメラ",
    "コンパクトデジタルカメラ",
    "カメラ本体",
    "digital camera",
    "compact digital",
)

NON_CAMERA_CATEGORY_KEYWORDS: Tuple[str, ...] = (
    "アクセサリー",
    "バッグ",
    "ケース",
    "バッテリー",
    "電池",
    "充電器",
    "ストラップ",
    "保護フィルム",
    "三脚",
    "書籍",
    "本",
    "雑誌",
    "説明書",
    "マニュアル",
    "camera accessories",
    "bags",
    "cases",
    "batteries",
    "manuals",
    "straps",
)

# Inclusion suffix pattern: e.g., "バッテリー付き", "バッテリー2個付き", "バッテリー・充電器付き", "保護フィルム貼付済"
_INCLUSION_SUFFIX_RE = re.compile(
    r"^(?:[0-9]+[個本枚点台]?)?(?:[・/／+＋&＆][^\s、。]{1,12}){0,2}(?:[0-9]+[個本枚点台]?)?(?:付き|付属|つき|付|貼付|貼り付け|あり|完備)"
)


def normalize_text(text: str) -> str:
    """Normalize Japanese full-width/half-width text and uppercase ASCII."""
    return unicodedata.normalize("NFKC", text or "").strip()


def is_non_camera_category(category: str) -> bool:
    """Check if category metadata clearly indicates a non-camera accessory category."""
    if not category:
        return False
    norm = normalize_text(category).lower()

    # If the category explicitly identifies Digital Cameras, allow it
    for cam_kw in DIGITAL_CAMERA_CATEGORY_KEYWORDS:
        if cam_kw.lower() in norm:
            return False

    for bad_kw in NON_CAMERA_CATEGORY_KEYWORDS:
        if bad_kw.lower() in norm:
            return True

    return False


def is_accessory(title: str, category: str = "") -> bool:
    """Return True if the listing appears to be an accessory rather than a camera body."""
    if is_non_camera_category(category):
        return True

    norm_title = normalize_text(title)
    upper_title = norm_title.upper()

    # 1. Strict accessory model codes / box-only phrases always reject
    for kw in STRICT_ACCESSORY_KEYWORDS:
        if kw.upper() in upper_title:
            return True

    has_standalone_indicator = any(
        indicator in norm_title for indicator in STANDALONE_ACCESSORY_INDICATORS
    )

    # 2. Check full accessory blacklist
    for kw in ACCESSORY_BLACKLIST:
        kw_upper = kw.upper()
        if kw_upper not in upper_title:
            continue

        # If title also says "用 / 専用 / 対応 / 互換 / のみ", it's definitely an accessory
        if has_standalone_indicator:
            return True

        # Check every occurrence of the keyword in the title.
        # Allow if every occurrence is directly qualified as an included bonus
        # (e.g. "SONY DSC-RX100M3 本体 バッテリー付き", "保護フィルム貼付済").
        start = 0
        all_occurrences_are_included_bonus = True
        while True:
            idx = upper_title.find(kw_upper, start)
            if idx == -1:
                break
            after = norm_title[idx + len(kw) :]
            if not _INCLUSION_SUFFIX_RE.match(after):
                all_occurrences_are_included_bonus = False
                break
            start = idx + len(kw)

        if not all_occurrences_are_included_bonus:
            return True

    return False


def classify_condition(title: str) -> Tuple[bool, str]:
    """Classify listing condition as Junk or Normal/Needs Inspection."""
    norm_title = normalize_text(title)
    for kw in JUNK_KEYWORDS:
        if kw in norm_title:
            return True, LABEL_JUNK
    return False, LABEL_NORMAL


def filter_and_enrich_listings(
    listings: Iterable[Listing],
    exchange_rate: float,
    max_price_vnd: int,
    hide_junk: bool = False,
) -> List[Listing]:
    """Filter out accessories, over-budget items, and optional junk; enrich prices & labels."""
    kept: List[Listing] = []
    skipped_invalid = 0
    skipped_accessory = 0
    skipped_junk = 0
    skipped_price = 0

    for item in listings:
        if item.price_jpy <= 0:
            skipped_invalid += 1
            continue

        if is_accessory(item.title, item.category):
            skipped_accessory += 1
            continue

        is_junk, condition_label = classify_condition(item.title)
        if hide_junk and is_junk:
            skipped_junk += 1
            continue

        price_vnd = jpy_to_vnd(item.price_jpy, exchange_rate)
        if price_vnd > max_price_vnd:
            skipped_price += 1
            continue

        item.is_junk = is_junk
        item.condition_label = condition_label
        item.price_vnd = price_vnd
        if item.buyout_price_jpy and item.buyout_price_jpy > 0:
            item.buyout_price_vnd = jpy_to_vnd(item.buyout_price_jpy, exchange_rate)

        kept.append(item)

    logger.info(
        "Kết quả lọc: giữ %d tin | loại phụ kiện: %d | loại giá > %s₫: %d | ẩn Junk: %d | giá lỗi: %d",
        len(kept),
        skipped_accessory,
        f"{max_price_vnd:,}",
        skipped_price,
        skipped_junk,
        skipped_invalid,
    )

    kept.sort(key=lambda x: (x.price_jpy, x.source, x.item_id))
    return kept
