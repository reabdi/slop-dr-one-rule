"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_path: str = "stockroom.db"
    tax_rate_percent: int = 20
    currency: str = "EUR"
    http_host: str = "127.0.0.1"
    http_port: int = 8080
    log_level: str = "INFO"
    default_page_size: int = 50


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer, got {raw!r}") from exc


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    if env is None:
        env = os.environ
    defaults = Settings()
    return Settings(
        db_path=env.get("STOCKROOM_DB", defaults.db_path),
        tax_rate_percent=_int(env, "STOCKROOM_TAX_RATE", defaults.tax_rate_percent),
        currency=env.get("STOCKROOM_CURRENCY", defaults.currency).upper(),
        http_host=env.get("STOCKROOM_HOST", defaults.http_host),
        http_port=_int(env, "STOCKROOM_PORT", defaults.http_port),
        log_level=env.get("STOCKROOM_LOG_LEVEL", defaults.log_level),
        default_page_size=_int(env, "STOCKROOM_PAGE_SIZE", defaults.default_page_size),
    )
