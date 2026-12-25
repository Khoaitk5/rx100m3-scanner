"""Free Japanese -> Vietnamese translator for product condition descriptions."""

from __future__ import annotations

import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

GOOGLE_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
MYMEMORY_TRANSLATE_URL = "https://api.mymemory.translated.net/get"


def _translate_google(text: str, http: httpx.Client) -> Optional[str]:
    resp = http.get(
        GOOGLE_TRANSLATE_URL,
        params={
            "client": "gtx",
            "sl": "ja",
            "tl": "vi",
            "dt": "t",
            "q": text,
        },
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, list) and data and isinstance(data[0], list):
        parts = [
            str(seg[0])
            for seg in data[0]
            if isinstance(seg, list) and seg and seg[0]
        ]
        translated = "".join(parts).strip()
        if translated:
            return translated
    return None


def _translate_mymemory(text: str, http: httpx.Client) -> Optional[str]:
    resp = http.get(
        MYMEMORY_TRANSLATE_URL,
        params={"q": text[:450], "langpair": "ja|vi"},
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        translated = str(
            data.get("responseData", {}).get("translatedText") or ""
        ).strip()
        if translated and "MYMEMORY WARNING" not in translated.upper():
            return translated
    return None


def translate_ja_to_vi(
    text: str,
    timeout: float = 8.0,
    client: httpx.Client | None = None,
) -> str:
    """Translate Japanese text into Vietnamese using free no-key translation APIs.

    Falls back cleanly to the original Japanese text if all providers fail.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return ""

    owns_client = client is None
    http = client or httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        },
    )
    try:
        for name, fn in (
            ("Google Translate", _translate_google),
            ("MyMemory", _translate_mymemory),
        ):
            try:
                translated = fn(cleaned, http)
                if translated:
                    return translated
            except Exception as exc:
                logger.warning("Không dịch được bằng %s: %s", name, exc)
    finally:
        if owns_client:
            http.close()

    return cleaned
