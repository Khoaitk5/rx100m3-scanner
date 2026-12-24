"""Configuration management loading from .env and environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        cleaned = value.strip().replace(",", "").replace("_", "").replace(".", "")
        parsed = int(cleaned)
        return parsed if parsed > 0 else default
    except ValueError:
        return default


def _parse_optional_int(value: str | None) -> Optional[int]:
    if value is None or value.strip() == "":
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _parse_float(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = float(value.strip().replace(",", "."))
        return parsed if parsed > 0 else default
    except ValueError:
        return default


def _parse_keywords(value: str | None, default: str = "rx100m3") -> List[str]:
    raw = value if (value is not None and value.strip() != "") else default
    keywords = [part.strip() for part in raw.split(",") if part.strip()]
    return keywords or [default]


@dataclass(frozen=True)
class Settings:
    """Application settings sourced from environment variables / GitHub config."""

    discord_webhook_url: str
    discord_bot_token: str
    discord_guild_id: Optional[int]
    discord_channel_id: Optional[int]
    discord_mention_user_id: str
    scanner_enabled: bool
    scan_interval_hours: int
    max_price_vnd: int
    hide_junk: bool
    keywords: List[str]
    fallback_jpy_vnd_rate: float
    price_drop_threshold_pct: float
    closing_soon_hours: float
    seen_retention_days: int
    seen_items_path: Path
    request_timeout_sec: int
    max_items_per_source: int
    dry_run: bool


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from optional .env file and OS environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        load_dotenv(override=False)

    project_root = Path(__file__).resolve().parent
    default_seen_path = project_root / "data" / "seen_items.json"
    seen_path_env = os.getenv("SEEN_ITEMS_PATH", "").strip()
    seen_items_path = Path(seen_path_env) if seen_path_env else default_seen_path

    return Settings(
        discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
        discord_bot_token=os.getenv("DISCORD_BOT_TOKEN", "").strip(),
        discord_guild_id=_parse_optional_int(os.getenv("DISCORD_GUILD_ID")),
        discord_channel_id=_parse_optional_int(os.getenv("DISCORD_CHANNEL_ID")),
        discord_mention_user_id=os.getenv("DISCORD_MENTION_USER_ID", "").strip(),
        scanner_enabled=_parse_bool(os.getenv("SCANNER_ENABLED"), default=True),
        scan_interval_hours=_parse_int(os.getenv("SCAN_INTERVAL_HOURS"), default=5),
        max_price_vnd=_parse_int(os.getenv("MAX_PRICE_VND"), default=5_000_000),
        hide_junk=_parse_bool(os.getenv("HIDE_JUNK"), default=True),
        keywords=_parse_keywords(os.getenv("KEYWORDS"), default="rx100m3"),
        fallback_jpy_vnd_rate=_parse_float(
            os.getenv("FALLBACK_JPY_VND_RATE"), default=161.0
        ),
        price_drop_threshold_pct=_parse_float(
            os.getenv("PRICE_DROP_THRESHOLD_PCT"), default=5.0
        ),
        closing_soon_hours=_parse_float(
            os.getenv("CLOSING_SOON_HOURS"), default=12.0
        ),
        seen_retention_days=_parse_int(os.getenv("SEEN_RETENTION_DAYS"), default=30),
        seen_items_path=seen_items_path,
        request_timeout_sec=_parse_int(os.getenv("REQUEST_TIMEOUT_SEC"), default=30),
        max_items_per_source=_parse_int(os.getenv("MAX_ITEMS_PER_SOURCE"), default=60),
        dry_run=_parse_bool(os.getenv("DRY_RUN"), default=False),
    )
