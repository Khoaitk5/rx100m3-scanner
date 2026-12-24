"""Automatic JPY -> VND exchange rate fetcher with fallback."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, List, Tuple

import httpx

logger = logging.getLogger(__name__)

# Sanity bounds for 1 JPY in VND so malformed API responses cannot break filtering
MIN_VALID_JPY_VND = 50.0
MAX_VALID_JPY_VND = 500.0


@dataclass(frozen=True)
class ExchangeRateResult:
    """Result of fetching the JPY -> VND exchange rate."""

    rate: float
    source: str
    is_fallback: bool = False


def _parse_open_er_api(data: dict) -> float | None:
    rates = data.get("rates")
    if isinstance(rates, dict) and "VND" in rates:
        return float(rates["VND"])
    return None


def _parse_fawaz_currency_api(data: dict) -> float | None:
    jpy = data.get("jpy")
    if isinstance(jpy, dict) and "vnd" in jpy:
        return float(jpy["vnd"])
    return None


EXCHANGE_PROVIDERS: List[Tuple[str, str, Callable[[dict], float | None]]] = [
    (
        "open.er-api.com",
        "https://open.er-api.com/v6/latest/JPY",
        _parse_open_er_api,
    ),
    (
        "jsdelivr currency-api",
        "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/jpy.json",
        _parse_fawaz_currency_api,
    ),
    (
        "pages.dev currency-api",
        "https://latest.currency-api.pages.dev/v1/currencies/jpy.json",
        _parse_fawaz_currency_api,
    ),
]


def fetch_jpy_to_vnd_rate(
    fallback_rate: float = 161.0,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> ExchangeRateResult:
    """Fetch the latest JPY -> VND exchange rate from free no-key APIs.

    Falls back to ``fallback_rate`` if all providers fail or return invalid data.
    """
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=True)

    try:
        for provider_name, url, parser in EXCHANGE_PROVIDERS:
            try:
                response = http.get(url)
                response.raise_for_status()
                payload = response.json()
                rate = parser(payload)
                if rate is not None and MIN_VALID_JPY_VND <= rate <= MAX_VALID_JPY_VND:
                    logger.info(
                        "Tỷ giá JPY -> VND từ %s: 1 JPY = %.2f VND",
                        provider_name,
                        rate,
                    )
                    return ExchangeRateResult(
                        rate=rate, source=provider_name, is_fallback=False
                    )
                logger.warning(
                    "Tỷ giá từ %s không hợp lệ (%s), thử nguồn tiếp theo...",
                    provider_name,
                    rate,
                )
            except Exception as exc:
                logger.warning(
                    "Không lấy được tỷ giá từ %s: %s", provider_name, exc
                )
    finally:
        if owns_client:
            http.close()

    logger.warning(
        "Tất cả API tỷ giá đều lỗi. Sử dụng tỷ giá dự phòng: 1 JPY = %.2f VND",
        fallback_rate,
    )
    return ExchangeRateResult(
        rate=fallback_rate, source="fallback", is_fallback=True
    )


def jpy_to_vnd(price_jpy: int, rate: float) -> int:
    """Convert a JPY amount into an integer VND amount."""
    return int(round(price_jpy * rate))
