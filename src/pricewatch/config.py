"""Configuration loader with YAML and environment variable interpolation."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default = match.group(2) if match.group(2) is not None else ""
            return os.environ.get(var_name, default)

        return _ENV_PATTERN.sub(_repl, value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    return value


class SiteConfig(BaseModel):
    """Target site scraping configuration."""

    name: str
    base_url: str
    start_url: str
    parser: str
    rate_limit_rps: float = 1.0
    max_pages: int = 50
    enabled: bool = True


class ScheduleConfig(BaseModel):
    """Scheduler interval settings."""

    interval_hours: int = 6


class AlertConfig(BaseModel):
    """Alerting thresholds and notification channels."""

    drop_threshold_pct: float = 10.0
    dedupe_window_hours: int = 24
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_to: str = ""


class WatchlistItem(BaseModel):
    """User-defined product target price."""

    title_contains: str
    target_price: float


class AppConfig(BaseModel):
    """Top-level PriceWatch configuration."""

    database_url: str = "sqlite:///pricewatch.db"
    user_agent: str = "PriceWatch/0.1"
    cache_dir: str = ".cache/http"
    cache_ttl_seconds: int = 3600
    request_timeout_seconds: float = 10.0
    max_retries: int = 3
    concurrency: int = 5
    sites: list[SiteConfig] = Field(default_factory=list)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    alerts: AlertConfig = Field(default_factory=AlertConfig)
    watchlist: list[WatchlistItem] = Field(default_factory=list)


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load config from YAML file and expand environment variables."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        return AppConfig()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    expanded = _expand_env(raw)
    cfg = AppConfig.model_validate(expanded)
    if os.environ.get("DATABASE_URL"):
        cfg.database_url = os.environ["DATABASE_URL"]
    return cfg
