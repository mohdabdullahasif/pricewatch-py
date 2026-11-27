"""Structured logging, selector-break detection, circuit breaker, and health checks."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from pricewatch.storage import StorageRepository


def configure_logging() -> None:
    """Configure structlog to emit structured JSON logs."""
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.add_log_level,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        cache_logger_on_first_use=True,
    )


@dataclass
class CircuitBreaker:
    """Pauses requests to a domain after N consecutive failures."""

    failure_threshold: int = 5
    cooldown_seconds: float = 300.0
    _failures: dict[str, int] = field(default_factory=dict)
    _opened_until: dict[str, float] = field(default_factory=dict)

    def record_success(self, domain: str) -> None:
        self._failures[domain] = 0
        self._opened_until.pop(domain, None)

    def record_failure(self, domain: str) -> bool:
        count = self._failures.get(domain, 0) + 1
        self._failures[domain] = count
        if count >= self.failure_threshold:
            self._opened_until[domain] = time.monotonic() + self.cooldown_seconds
            return True
        return False

    def is_open(self, domain: str) -> bool:
        until = self._opened_until.get(domain)
        if until is None:
            return False
        if time.monotonic() >= until:
            self._opened_until.pop(domain, None)
            self._failures[domain] = 0
            return False
        return True


def detect_selector_break(
    current_parse_rate: float,
    baseline_rates: list[float],
    min_absolute_rate: float = 0.5,
    drop_ratio: float = 0.5,
) -> tuple[bool, str]:
    """Return (is_broken, reason) when parse rate collapses vs baseline."""
    if current_parse_rate < min_absolute_rate:
        return True, f"Parse rate {current_parse_rate:.1%} below minimum {min_absolute_rate:.1%}"
    if baseline_rates:
        baseline = sum(baseline_rates) / len(baseline_rates)
        if baseline > 0 and current_parse_rate < baseline * drop_ratio:
            return (
                True,
                f"Parse rate {current_parse_rate:.1%} dropped below {drop_ratio:.0%} of 7-run baseline {baseline:.1%}",
            )
    return False, ""


def build_health_report(
    repo: StorageRepository, expected_interval_hours: int = 12
) -> dict[str, Any]:
    """Build system health status including stale-data detection."""
    runs = repo.list_runs(limit=10)
    if not runs:
        return {"status": "degraded", "reason": "no_runs_recorded", "runs": []}

    latest = runs[0]
    last_ts = datetime.fromisoformat(latest["started_at"])
    if last_ts.tzinfo is None:
        last_ts = last_ts.replace(tzinfo=UTC)
    stale = datetime.now(UTC) - last_ts > timedelta(hours=expected_interval_hours)
    status = "healthy"
    if latest["status"] in ("failed", "halted_selector_break") or stale:
        status = "degraded"

    return {
        "status": status,
        "stale": stale,
        "last_run": latest,
        "recent_runs_count": len(runs),
    }
