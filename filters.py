"""Smart filtering for camera bodies, accessory removal, junk detection, and description analysis."""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Iterable, List, Tuple

from exchange import jpy_to_vnd
from models import Listing

logger = logging.getLogger(__name__)

# Complete accessory blacklist (Japanese + English), including LCD screen protectors & parts
ACCESSORY_BLACKLIST: Tuple[str, ...] = (
    # Core requested blacklist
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
    # LCD protectors / films / sheets / stickers (JP & EN)
    "液晶保護",
    "保護シート",
    "液晶フィルム",
    "液晶シート",
    "液晶ガード",
    "画面保護",
    "モニター保護",
    "強化ガラス",
    "フィルム",
    "シート",
    "プロテクター",
    "アンチグレア",
    "ブルーライト",
    "反射防止",
    "傷防止",
    "スキンシール",
    "ステッカー",
    "デカール",
    "貼り革",
    "SCREEN PROTECTOR",
    "TEMPERED GLASS",
    "PROTECTIVE FILM",
    "LCD PROTECTOR",
    "LCD FILM",
    "GLASS FILM",
    # Cases, pouches, grips, caps, filters, chargers, manuals, boxes, spare parts
    "AG-R2",
    "LCJ-RX",
    "BC-TRX",
    "ACC-TRBX",
    "チャージャー",
    "ポーチ",
    "バッグ",
    "レンズキャップ",
    "レンズフード",
    "レンズフィルター",
    "フィルターアダプター",
    "三脚",
    "自撮り棒",
    "リモコン",
    "SDカード",
    "メモリーカード",
    "ガイドブック",
    "マニュアル",
    "カタログ",
    "パンフレット",
    "取扱説明書",
    "パーツ",
    "修理部品",
    "フレキシブル",
    "液晶パネル",
    "レンズユニット",
    "ホットシュー",
    "CAMERA CASE",
    "POUCH",
    "STRAP",
    "BATTERY",
    "CHARGER",
    "GRIP",
    "HOUSING",
    "MANUAL",
    "BOX ONLY",
    "EMPTY BOX",
)

# Keywords that almost always indicate a non-camera / standalone accessory / empty box
STRICT_ACCESSORY_KEYWORDS: Tuple[str, ...] = (
    "NP-BX1",
    "VCT-SGR1",
    "VCT-SRG1",
    "RM-VPR1",
    "AC-UD10",
    "MPK-URX100A",
    "AG-R2",
    "LCJ-RX",
    "BC-TRX",
    "ACC-TRBX",
    "DMW-BLG10",
    "DMW-BLH7",
    "DMW-BLE9",
    "DE-A99",
    "DE-A98",
    "DMW-AC10",
    "DMW-DCC11",
    "DMW-BCSK",
    "DMW-CT85",
    "DMW-CLX9",
    "取り外し品",
    "ハンドグリップ",
    "ハンドグリプ",
    "リモートシャッター",
    "リモートコマンダー",
    "レリーズ",
    "エキプロ",
    "ESCORTE",
    "ケンコー・トキナー",
    "ケンコートキナー",
    "ケンコー",
    "KENKO",
    "ハクバ",
    "HAKUBA",
    "エツミ",
    "ETSUMI",
    "JJC",
    "SMALLRIG",
    "GARIZ",
    "NINOLITE",
    "ROWA",
    "ロワジャパン",
    "ミヤビックス",
    "PDA工房",
    "GRAMAS",
    "ULANZI",
    "ハウジング",
    "元箱のみ",
    "箱のみ",
    "空箱",
    "カメラ無し",
    "カメラなし",
    "本体無し",
    "本体なし",
    "取説のみ",
    "説明書のみ",
    "バッテリーのみ",
    "ケースのみ",
    "保護シート",
    "液晶保護",
    "液晶フィルム",
    "液晶シート",
    "液晶ガード",
    "保護フィルム",
    "ガラスフィルム",
    "強化ガラス",
    "プロテクター",
    "アンチグレア",
    "ブルーライトカット",
    "スキンシール",
    "貼り革",
    "ガイドブック",
    "カタログ",
    "パンフレット",
    "修理部品",
    "液晶パネル",
    "レンズユニット",
    "フレキシブル",
    "SCREEN PROTECTOR",
    "TEMPERED GLASS",
    "PROTECTIVE FILM",
    "LCD PROTECTOR",
    "LCD FILM",
    "GLASS FILM",
    "BOX ONLY",
    "EMPTY BOX",
)

# Words indicating the listing is FOR a camera rather than being the camera body itself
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
    "FOR SONY",
    "FOR RX100",
    "COMPATIBLE",
)

# Junk / defective / untested item keywords (for titles)
JUNK_KEYWORDS: Tuple[str, ...] = (
    "ジャンク",
    "部品取り",
    "難あり",
    "訳あり",
    "動作未確認",
    "電源入らず",
    "電源が入らない",
    "電源が入りません",
    "電源不可",
    "破損",
    "現状品",
    "現状渡し",
    "不動",
    "故障",
    "撮影不可",
    "起動不可",
    "起動しない",
    "レンズエラー",
    "液晶割れ",
    "画面割れ",
    "水没",
    "通電のみ",
    "通電確認のみ",
    "JUNK",
    "FOR PARTS",
    "NOT WORKING",
    "BROKEN",
    "DEFECTIVE",
)

# Strong junk/defect indicators when scanning product descriptions (outside legal disclaimers)
DESCRIPTION_JUNK_KEYWORDS: Tuple[str, ...] = (
    "ジャンク品",
    "ジャンク扱い",
    "完全ジャンク",
    "ジャンクとして",
    "部品取り",
    "電源入らず",
    "電源が入らない",
    "電源が入りません",
    "起動しない",
    "起動しません",
    "起動不可",
    "撮影不可",
    "撮影できません",
    "撮影できない",
    "シャッター切れません",
    "シャッターが切れない",
    "レンズエラー",
    "レンズが出ない",
    "レンズが戻らない",
    "レンズが収納されない",
    "液晶割れ",
    "画面割れ",
    "液晶が映らない",
    "画面が映らない",
    "水没",
    "不動品",
    "故障品",
    "破損あり",
    "E:62",
    "E:61",
)

# Section headers that begin generic seller legal/return/shipping disclaimers
_DISCLAIMER_SECTION_RE = re.compile(
    r"(?:【\s*(?:入札についての注意事項|注意事項|お取引について|発送詳細|支払詳細|お支払い方法)\s*】|"
    r"■\s*(?:注意事項|発送詳細|支払詳細|お支払い方法))"
)

# Individual disclaimer sentences (standard Japanese reseller boilerplate)
_DISCLAIMER_SENTENCE_RE = re.compile(
    r"[^。\n]*(?:返品(?:対応)?(?:は|に)?(?:いたしかね|対応いたしかね|不可|お断り)|"
    r"ノークレーム|ノーリターン|認識でお願い|ご理解の上.*入札|"
    r"動作未確認の商品についても|不具合があっても)[^。\n]*[。\n]?"
)

# Explicit confirmation that the camera works normally
_WORKING_CONFIRMATION_RE = re.compile(
    r"動作確認済|正常に作動|正常に動作|問題なく動作|基本動作を確認済|撮影.*確認済|通電[、・\s]*シャッターOK"
)

# Official condition codes/labels that indicate poor / junk condition
POOR_OFFICIAL_CONDITIONS: Tuple[str, ...] = (
    "全体的に状態が悪い",
    "USED80",
    "POOR",
)

# Negated defect expressions in Japanese descriptions (e.g., "不具合はありません", "破損なし")
_NEGATED_DEFECT_RE = re.compile(
    r"(?:ジャンク|不具合|故障|破損|難|問題|異常|エラー|割れ|水没|カビ|クモリ|曇り)"
    r"(?:など|等|箇所|点)?(?:は|も|が)?(?:一切|全く|特に|ほとんど)?(?:ありませ|ございませ|なく|ない|無し|なし|見られませ|見受けられませ|確認されませ)"
)

LABEL_JUNK = "⚠️ JUNK / LỖI"
LABEL_NORMAL = "✅ Bình thường / Cần kiểm tra"

# Official Japanese condition mapping -> Vietnamese
OFFICIAL_CONDITION_VI: dict[str, str] = {
    "新品、未使用": "Mới nguyên chưa dùng",
    "NEW": "Mới nguyên chưa dùng",
    "未使用に近い": "Gần như mới",
    "USED10": "Gần như mới",
    "目立った傷や汚れなし": "Đẹp, không xước đáng kể",
    "USED20": "Đẹp, không xước đáng kể",
    "やや傷や汚れあり": "Có trầy xước nhẹ",
    "USED40": "Có trầy xước nhẹ",
    "傷や汚れあり": "Có vết trầy xước rõ",
    "USED60": "Có vết trầy xước rõ",
    "全体的に状態が悪い": "Tình trạng kém / hư hại nặng",
    "USED80": "Tình trạng kém / hư hại nặng",
}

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
    "フィルム",
    "シート",
    "三脚",
    "書籍",
    "本、雑誌",
    "雑誌",
    "説明書",
    "マニュアル",
    "パーツ",
    "その他カメラ",
    "camera accessories",
    "bags",
    "cases",
    "batteries",
    "manuals",
    "straps",
    "screen protector",
)

# Inclusion suffix pattern: e.g., "バッテリー付き", "バッテリー2個付き",
# "バッテリー・充電器付き", "バッテリー 元箱 付き", "保護フィルム貼付済"
_INCLUSION_SUFFIX_RE = re.compile(
    r"^(?:[0-9]+[個本枚点台]?)?(?:[\s・/／+＋&＆][^\s、。]{1,10}){0,2}[\s]*(?:[0-9]+[個本枚点台]?)?(?:付き|付属|つき|付|貼付|貼り付け|貼り済|貼済|あり|完備)"
)

# Condition highlights extracted from product descriptions
_CONDITION_SIGNALS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"動作確認済|動作良好|動作OK|問題なく動作|正常に動作|正常に作動|全機能.*確認|撮影.*確認済|シャッター.*OK"), "✅ Đã test hoạt động"),
    (re.compile(r"詳細.*未確認|通電のみ|通電は確認.*未確認"), "⚠️ Mới test nguồn, chưa test hết chức năng"),
    (re.compile(r"美品|極上品|綺麗|きれい|目立つ傷(?:は|も)?(?:なし|無し|ありませ)|使用感(?:が|は)?少な"), "✨ Ngoại hình đẹp"),
    (re.compile(r"小傷|細かな傷|細かい傷|スレ|擦れ|使用感|塗装剥がれ|塗装ハゲ|小スレ"), "🔸 Có trầy xước/dấu sử dụng"),
    (re.compile(r"凹み|へこみ|打痕|アタリ|あたり"), "🔸 Có vết cấn/móp nhẹ"),
    (re.compile(r"光学.*綺麗|レンズ.*綺麗|カビ.*(?:なし|無し|ありませ)|クモリ.*(?:なし|無し|ありませ)"), "🔭 Ống kính sạch đẹp"),
    (re.compile(r"(?<!なし)(?<!無し)(?:カビ|クモリ|曇り)(?!.*(?:なし|無し|ありませ|なく))"), "⚠️ Có ghi chú mốc/mù lens"),
    (re.compile(r"液晶.*綺麗|画面.*綺麗|モニター.*綺麗"), "🖥️ Màn hình LCD đẹp"),
    (re.compile(r"コーティング剥がれ|液晶.*傷|画面.*傷|液晶.*スレ"), "🔸 Màn hình có xước/bong coat"),
    (re.compile(r"黄ばみ|画面焼け|液晶焼け"), "⚠️ Màn hình hơi ố vàng"),
    (re.compile(r"フラッシュ.*(?:OK|確認|発光|問題な)|ストロボ.*(?:OK|確認|発光)"), "⚡ Flash hoạt động"),
    (re.compile(r"ファインダー.*(?:OK|確認|良好|綺麗|問題な)|EVF.*(?:OK|確認)"), "👁️ EVF hoạt động"),
    (re.compile(r"Wi-?Fi.*(?:OK|確認|良好)"), "📶 Wi-Fi OK"),
)

# Boilerplate lines to skip when selecting the most informative description excerpt
_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:ご覧いただき|ご閲覧|閲覧ありがとう|アクセスありがとう|商品に興味をもって|数ある商品|以下お読み|必ずお読み|"
    r"※?写真に写っている|※?ノークレーム|※?返品|※?神経質な方|※?評価|※?落札後|※?支払い|※?お支払い|"
    r"※?発送|※?同梱|※?まとめて取引|Yahoo!かんたん決済|送料|注意事項|発送詳細|支払詳細|【注意事項】|■\s*(?:発送|支払|注意))"
)

_RELEVANT_CONDITION_LINE_RE = re.compile(
    r"外観|光学|動作|状態|コンディション|液晶|画面|レンズ|シャッター|フラッシュ|ファインダー|傷|スレ|凹み|確認|美品|使用感|付属品"
)


def normalize_text(text: str) -> str:
    """Normalize Japanese full-width/half-width text."""
    return unicodedata.normalize("NFKC", text or "").strip()


# Distinct camera model tokens used to catch multi-model accessory spam titles
# (e.g. "RX100M7/RX100M6/RX100M5/RX100M4/RX100M3" or "ZV-1 A7C A7SIII ZV-E10 RX100 A6700")
_CAMERA_MODEL_TOKENS_RE = re.compile(
    r"(?:RX100\s*M[1-7]A?|RX100\s*(?:VII|VI|IV|III|II|V)\b|ZV-1[FG]?|ZV-E10|A7[A-Z0-9]{0,4}|"
    r"A6[0-9]{3}|ILCE-[A-Z0-9-]+|HX[0-9]{2,3}|WX[0-9]{3}|LX100M?2?|LX9\b|LX10\b|LX15\b|TZ95|TZ100|ZS100|TX1\b|TX2\b|GH7|X-T[0-9]{2,3}|X-H1|XF10)",
    re.IGNORECASE,
)

# Known model aliases so target-model verification accepts common Japanese variants
_LUMIX_TX1_ALIAS_RE = re.compile(
    r"(?:DMC-?TX1(?![0-9])|DC-?TX1(?![0-9])|"
    r"(?:LUMIX|ルミックス|PANASONIC|パナソニック)[^\n]{0,30}(?<![A-Z0-9])TX1(?![0-9])|"
    r"(?<![A-Z0-9])(?:DMC-?)?(?:TZ100|ZS100)(?![0-9]))",
    re.IGNORECASE,
)

_LUMIX_LX10_ALIAS_RE = re.compile(
    r"(?:(?:DMC|DC)-?(?:LX9|LX10|LX15)(?![0-9])|"
    r"(?:LUMIX|ルミックス|PANASONIC|パナソニック)[^\n]{0,30}(?<![A-Z0-9])(?:LX9|LX10|LX15)(?![0-9]))",
    re.IGNORECASE,
)

# Wrong-brand collision guards (e.g. Casio EX-ZS100 and Sony DSC-TX1 are NOT Panasonic Lumix!)
_TX1_WRONG_BRAND_RE = re.compile(
    r"(?:CASIO|カシオ|EXILIM|EX-?ZS100|DSC-?TX1|SONY|ソニー|サイバーショット|CYBER-?SHOT)",
    re.IGNORECASE,
)

_MODEL_ALIAS_PATTERNS: dict[str, re.Pattern[str]] = {
    "rx100m3": re.compile(
        r"RX100\s*(?:M3|MARK\s*3|MARK\s*III|MK3|III|Ⅲ)", re.IGNORECASE
    ),
    "rx100m5": re.compile(
        r"RX100\s*(?:M5A?|MARK\s*5A?|MARK\s*VA?|MK5A?|VA?\b|Ⅴ)", re.IGNORECASE
    ),
    "rx100m4": re.compile(
        r"RX100\s*(?:M4|MARK\s*4|MARK\s*IV|MK4|IV|Ⅳ)", re.IGNORECASE
    ),
    "rx100m6": re.compile(
        r"RX100\s*(?:M6|MARK\s*6|MARK\s*VI|MK6|VI|Ⅵ)", re.IGNORECASE
    ),
    "rx100m7": re.compile(
        r"RX100\s*(?:M7|MARK\s*7|MARK\s*VII|MK7|VII|Ⅶ)", re.IGNORECASE
    ),
    "tx1": _LUMIX_TX1_ALIAS_RE,
    "dmc-tx1": _LUMIX_TX1_ALIAS_RE,
    "lumixtx1": _LUMIX_TX1_ALIAS_RE,
    "tz100": _LUMIX_TX1_ALIAS_RE,
    "zs100": _LUMIX_TX1_ALIAS_RE,
    "lx10": _LUMIX_LX10_ALIAS_RE,
    "lx9": _LUMIX_LX10_ALIAS_RE,
    "lx15": _LUMIX_LX10_ALIAS_RE,
    "dmc-lx9": _LUMIX_LX10_ALIAS_RE,
    "lumixlx10": _LUMIX_LX10_ALIAS_RE,
}

# Search query expansions so listings using Roman numerals or regional names
# (RX100 III / RX100V / DMC-TX1 / DMC-LX9 / DMC-LX10 / DMC-LX15) are never missed.
_SEARCH_QUERY_EXPANSIONS: dict[str, Tuple[str, ...]] = {
    "rx100m3": ("rx100m3", "rx100iii"),
    "rx100m5": ("rx100m5", "rx100v", "rx100m5a"),
    "rx100m4": ("rx100m4", "rx100iv"),
    "rx100m6": ("rx100m6", "rx100vi"),
    "rx100m7": ("rx100m7", "rx100vii"),
    "tx1": ("DMC-TX1", "LUMIX TX1", "LUMIX TZ100", "LUMIX ZS100"),
    "dmc-tx1": ("DMC-TX1", "LUMIX TX1", "LUMIX TZ100", "LUMIX ZS100"),
    "lumixtx1": ("DMC-TX1", "LUMIX TX1", "LUMIX TZ100", "LUMIX ZS100"),
    "tz100": ("DMC-TX1", "LUMIX TX1", "LUMIX TZ100", "LUMIX ZS100"),
    "zs100": ("DMC-TX1", "LUMIX TX1", "LUMIX TZ100", "LUMIX ZS100"),
    "lx10": ("DMC-LX9", "LUMIX LX9", "DMC-LX10", "DMC-LX15"),
    "lx9": ("DMC-LX9", "LUMIX LX9", "DMC-LX10", "DMC-LX15"),
    "lx15": ("DMC-LX9", "LUMIX LX9", "DMC-LX10", "DMC-LX15"),
    "dmc-lx9": ("DMC-LX9", "LUMIX LX9", "DMC-LX10", "DMC-LX15"),
    "lumixlx10": ("DMC-LX9", "LUMIX LX9", "DMC-LX10", "DMC-LX15"),
}


def get_search_query_variants(keyword: str) -> List[str]:
    """Return all search query variants for a canonical camera keyword."""
    cleaned = keyword.strip()
    if not cleaned:
        return []
    key = normalize_text(cleaned).lower().replace(" ", "")
    variants = _SEARCH_QUERY_EXPANSIONS.get(key)
    if variants:
        return list(variants)
    return [cleaned]


def matches_target_keyword(title: str, keyword: str) -> bool:
    """Verify the listing title actually mentions the target camera model (not just a hidden tag)."""
    if not keyword:
        return True
    norm_title = normalize_text(title)
    kw_clean = normalize_text(keyword).lower().replace(" ", "")
    if kw_clean in ("tx1", "dmc-tx1", "lumixtx1", "tz100", "zs100"):
        if _TX1_WRONG_BRAND_RE.search(norm_title):
            return False
    alias_re = _MODEL_ALIAS_PATTERNS.get(kw_clean)
    if alias_re is not None:
        return bool(alias_re.search(norm_title))
    return kw_clean in norm_title.lower().replace(" ", "")


# Matches dropshipper cable/charger/battery SKU prefixes like "TC112→Panasonic...", "KC02→SONY..."
_ACCESSORY_SKU_PREFIX_RE = re.compile(
    r"^[A-Z]{1,4}[0-9]{2,5}[A-Z]?\s*[→⇒➡]", re.IGNORECASE
)

# Minimum realistic JPY price for a working camera body on Mercari (fixed-price marketplace).
# Yahoo Auctions is NOT subject to this floor because Yahoo has legitimate 1-yen start auctions.
MERCARI_MIN_CAMERA_PRICE_JPY = 8000

# Matches "<camera/model>...用" (e.g. "RX100M3用", "RX100V/IV/RX1RII用", "DMC-TX1用", "LUMIX TX1用")
# which unconditionally indicates an accessory MADE FOR the camera, never the camera itself.
_FOR_MODEL_SUFFIX_RE = re.compile(
    r"(?:RX100[^\s、。]{0,24}|サイバーショット[^\s、。]{0,16}|CYBER-?SHOT[^\s、。]{0,16}|"
    r"DMC-?TX1[^\s、。]{0,16}|TX1[^\s、。]{0,16}|TZ100[^\s、。]{0,16}|ZS100[^\s、。]{0,16}|"
    r"DMC-?LX9[^\s、。]{0,16}|LX9[^\s、。]{0,12}|LX10[^\s、。]{0,12}|LX15[^\s、。]{0,12}|"
    r"LUMIX[^\s、。]{0,16}|ルミックス[^\s、。]{0,16})用(?:\b|[\s　【〔(（/／・]|$)",
    re.IGNORECASE,
)


def is_multi_model_spam(title: str) -> bool:
    """Return True if the title lists >= 3 distinct camera models or slash-separated RX100 generations."""
    norm_title = normalize_text(title).upper()
    matches = {
        re.sub(r"\s+", "", m.group(0))
        for m in _CAMERA_MODEL_TOKENS_RE.finditer(norm_title)
    }
    if len(matches) >= 3:
        return True
    # Catch slash-separated RX100 generation lists like "RX100M5/M4/M3" or "RX100V/IV/RX1RII"
    if re.search(
        r"RX100\s*(?:M[1-7]A?|VII|VI|IV|III|II|VA?)\s*[/／・,]\s*(?:RX100\s*)?(?:M[1-7]A?|VII|VI|IV|III|II|VA?)",
        norm_title,
    ):
        return True
    return False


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

    # If a full breadcrumb path is provided (Yahoo or Mercari, containing ">")
    # and does NOT contain Digital Camera anywhere, reject it.
    if ">" in category:
        return True

    return False


def is_accessory(title: str, category: str = "", keyword: str = "") -> bool:
    """Return True if the listing appears to be an accessory/non-camera rather than the target camera."""
    if is_non_camera_category(category):
        return True

    if is_multi_model_spam(title):
        return True

    norm_title_check = normalize_text(title)
    if _ACCESSORY_SKU_PREFIX_RE.search(norm_title_check):
        return True

    if _FOR_MODEL_SUFFIX_RE.search(norm_title_check):
        return True

    if keyword and not matches_target_keyword(title, keyword):
        return True

    norm_title = normalize_text(title)
    upper_title = norm_title.upper()

    # 1. Strict accessory model codes / LCD protectors / box-only phrases
    # Exception: "保護フィルム貼付済" / "液晶保護フィルム貼り済み" on a camera body
    for kw in STRICT_ACCESSORY_KEYWORDS:
        kw_upper = kw.upper()
        if kw_upper not in upper_title:
            continue
        # Only exempt screen protector keywords if clearly marked as already applied to a camera body
        if kw in ("保護フィルム", "ガラスフィルム", "液晶保護", "液晶フィルム", "保護シート"):
            idx = upper_title.find(kw_upper)
            after = norm_title[idx + len(kw) :]
            if re.match(r"^(?:シート|フィルム)?(?:を)?(?:貼付|貼り付け|貼り済|貼済|装着済|付き|付)", after) and not any(
                ind in upper_title for ind in STANDALONE_ACCESSORY_INDICATORS
            ):
                continue
        return True

    has_standalone_indicator = any(
        indicator in upper_title for indicator in STANDALONE_ACCESSORY_INDICATORS
    )

    # 2. Check full accessory blacklist
    for kw in ACCESSORY_BLACKLIST:
        kw_upper = kw.upper()
        if kw_upper not in upper_title:
            continue

        # If title also says "用 / 専用 / 対応 / 互換 / のみ / FOR SONY", it's an accessory
        if has_standalone_indicator:
            return True

        # Allow if every occurrence is explicitly qualified as an included bonus
        # (e.g., "SONY DSC-RX100M3 本体 バッテリー付き", "バッテリー 元箱 付き")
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


def _strip_description_disclaimers(description: str) -> str:
    """Remove generic Japanese seller legal/return-policy boilerplate before defect checks."""
    norm = normalize_text(description)
    # Truncate at standard disclaimer/shipping/payment section headers
    match = _DISCLAIMER_SECTION_RE.search(norm)
    if match:
        norm = norm[: match.start()]
    # Remove standalone boilerplate disclaimer sentences
    norm = _DISCLAIMER_SENTENCE_RE.sub(" ", norm)
    return norm


def is_junk_text(
    title: str, description: str = "", official_condition: str = ""
) -> bool:
    """Detect whether a listing is Junk/defective based on title, condition, and description."""
    norm_title = normalize_text(title)
    upper_title = norm_title.upper()
    for kw in JUNK_KEYWORDS:
        if kw.upper() in upper_title:
            return True

    norm_cond = normalize_text(official_condition).upper()
    if norm_cond:
        for poor in POOR_OFFICIAL_CONDITIONS:
            if poor.upper() in norm_cond:
                return True

    if description:
        core_desc = _strip_description_disclaimers(description)
        # Strip negated defect phrases (e.g., "不具合はありません", "破損なし")
        cleaned_desc = _NEGATED_DEFECT_RE.sub("", core_desc)
        upper_desc = cleaned_desc.upper()
        for kw in DESCRIPTION_JUNK_KEYWORDS:
            if kw.upper() in upper_desc:
                return True

        # Only treat "動作未確認" in description as junk if the description does NOT confirm working
        if "動作未確認" in cleaned_desc and not _WORKING_CONFIRMATION_RE.search(core_desc):
            return True

    return False


def classify_condition(
    title: str, description: str = "", official_condition: str = ""
) -> Tuple[bool, str]:
    """Classify listing condition as Junk or Normal/Needs Inspection."""
    if is_junk_text(title, description=description, official_condition=official_condition):
        return True, LABEL_JUNK

    if official_condition:
        norm_cond = normalize_text(official_condition)
        vi = OFFICIAL_CONDITION_VI.get(norm_cond) or OFFICIAL_CONDITION_VI.get(
            norm_cond.upper()
        )
        if vi:
            jp_suffix = (
                f" ({norm_cond})"
                if not norm_cond.upper().startswith(("USED", "NEW"))
                else ""
            )
            return False, f"✅ {vi}{jp_suffix}"

    return False, LABEL_NORMAL


def summarize_description_condition(
    description: str, official_condition: str = ""
) -> Tuple[str, str]:
    """Extract Vietnamese condition highlights and a concise relevant excerpt from description."""
    if not description and not official_condition:
        return "", ""

    core_desc = _strip_description_disclaimers(description) if description else ""
    highlights: List[str] = []

    if core_desc:
        for pattern, label in _CONDITION_SIGNALS:
            if pattern.search(core_desc) and label not in highlights:
                highlights.append(label)
            if len(highlights) >= 5:
                break

    # Pick the most informative condition lines from the Japanese description
    excerpt_lines: List[str] = []
    fallback_lines: List[str] = []
    if core_desc:
        for raw_line in core_desc.splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            if len(line) < 4:
                continue
            if _BOILERPLATE_LINE_RE.search(line):
                continue
            if _RELEVANT_CONDITION_LINE_RE.search(line):
                excerpt_lines.append(line)
            elif len(fallback_lines) < 3:
                fallback_lines.append(line)

    chosen = excerpt_lines if excerpt_lines else fallback_lines
    excerpt = " / ".join(chosen[:5])
    if len(excerpt) > 320:
        excerpt = excerpt[:319].rstrip() + "…"

    summary = " • ".join(highlights)
    return summary, excerpt


def apply_detail_analysis(
    listings: Iterable[Listing],
    hide_junk: bool = True,
    translate_descriptions: bool = True,
) -> List[Listing]:
    """Re-evaluate listings after detail-page enrichment and translate condition excerpts to Vietnamese."""
    from translator import translate_ja_to_vi

    kept: List[Listing] = []
    dropped_accessory = 0
    dropped_junk = 0

    for item in listings:
        # Detail page often exposes exact category breadcrumb
        if is_non_camera_category(item.category):
            logger.info(
                "Loại sau đọc chi tiết [%s] (sai danh mục: '%s'): %s",
                item.unique_key,
                item.category,
                item.title,
            )
            dropped_accessory += 1
            continue

        is_junk, condition_label = classify_condition(
            item.title,
            description=item.description,
            official_condition=item.official_condition,
        )
        item.is_junk = is_junk
        item.condition_label = condition_label

        if hide_junk and is_junk:
            logger.info(
                "Loại sau đọc chi tiết [%s] (Junk/lỗi trong mô tả, cond='%s'): %s",
                item.unique_key,
                item.official_condition,
                item.title,
            )
            dropped_junk += 1
            continue

        summary, excerpt_ja = summarize_description_condition(
            item.description, official_condition=item.official_condition
        )
        item.condition_summary = summary
        if excerpt_ja and translate_descriptions:
            item.description_excerpt = translate_ja_to_vi(excerpt_ja)
        else:
            item.description_excerpt = excerpt_ja
        kept.append(item)

    if dropped_accessory or dropped_junk:
        logger.info(
            "Sau khi đọc mô tả chi tiết: loại thêm %d phụ kiện/sai danh mục, %d hàng Junk/lỗi.",
            dropped_accessory,
            dropped_junk,
        )
    return kept


def filter_and_enrich_listings(
    listings: Iterable[Listing],
    exchange_rate: float,
    max_price_vnd: int,
    hide_junk: bool = True,
) -> List[Listing]:
    """Fast Stage-1 filter using search metadata (accessories, junk, price cap)."""
    kept: List[Listing] = []
    skipped_invalid = 0
    skipped_accessory = 0
    skipped_junk = 0
    skipped_price = 0

    for item in listings:
        if item.price_jpy <= 0:
            skipped_invalid += 1
            continue

        # Fixed-price Mercari listings under 8,000 JPY are accessories/parts, not working 1-inch cameras
        if item.source == "mercari" and item.price_jpy < MERCARI_MIN_CAMERA_PRICE_JPY:
            skipped_accessory += 1
            continue

        if is_accessory(item.title, item.category, keyword=item.keyword):
            skipped_accessory += 1
            continue

        is_junk, condition_label = classify_condition(
            item.title,
            description=item.description,
            official_condition=item.official_condition,
        )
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
        "Kết quả lọc sơ bộ: giữ %d tin | loại phụ kiện: %d | loại giá > %s₫: %d | ẩn Junk: %d | giá lỗi: %d",
        len(kept),
        skipped_accessory,
        f"{max_price_vnd:,}",
        skipped_price,
        skipped_junk,
        skipped_invalid,
    )

    kept.sort(key=lambda x: (x.price_jpy, x.source, x.item_id))
    return kept
