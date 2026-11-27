"""Pydantic validation models and price normalization utilities."""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, HttpUrl, field_validator

_CURRENCY_MAP = {
    "£": "GBP",
    "$": "USD",
    "€": "EUR",
    "¥": "JPY",
    "₹": "INR",
}


def detect_currency(raw: str, default: str = "GBP") -> str:
    """Detect currency code from price string."""
    for sym, code in _CURRENCY_MAP.items():
        if sym in raw:
            return code
    return default


def normalize_price(raw: str | float) -> float:
    """Parse price strings with currency symbols, thousand separators, or decimal commas."""
    if isinstance(raw, (int, float)):
        return float(raw)

    cleaned = raw.replace("Â", "").strip()
    for sym in _CURRENCY_MAP:
        cleaned = cleaned.replace(sym, "")
    cleaned = re.sub(r"[^\d.,\-]", "", cleaned)
    if not cleaned:
        raise ValueError(f"Empty or unparseable price: {raw!r}")

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # European format: 1.299,99
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # US/UK format: 1,299.99
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")

    return float(cleaned)


class ProductRecord(BaseModel):
    """Validated product record ready for storage."""

    external_id: str = Field(min_length=1)
    url: HttpUrl
    title: str = Field(min_length=1)
    price: float = Field(gt=0)
    currency: str = Field(default="GBP", min_length=3, max_length=3)
    rating: float | None = Field(default=None, ge=0.0, le=5.0)
    review_count: int = Field(default=0, ge=0)
    in_stock: bool = True
    category: str = "General"
    image_url: str | None = None

    @field_validator("title", "external_id", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("price", mode="before")
    @classmethod
    def _parse_price(cls, value: Any) -> float:
        return normalize_price(value)


class RejectRecord(BaseModel):
    """Invalid record logged for auditability."""

    url: str
    reason: str
    raw_snippet: str = ""


class RunMetrics(BaseModel):
    """Structured metrics for a single scrape run."""

    run_id: str
    site: str
    status: str = "running"
    pages_fetched: int = 0
    items_parsed: int = 0
    rejects: int = 0
    retries: int = 0
    duration_seconds: float = 0.0
    parse_rate: float = 1.0
    error: str | None = None
