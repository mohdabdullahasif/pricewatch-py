"""Sync and async scraping pipeline with validation, checkpoints, and selector-break protection."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import httpx
import requests
import structlog
from pydantic import ValidationError

from pricewatch.alerts import AlertManager
from pricewatch.config import AppConfig, SiteConfig
from pricewatch.fetcher import (
    AsyncResilientFetcher,
    NonRetryableHTTPError,
    ResilientFetcher,
    RetryableHTTPError,
    RobotsDisallowedError,
)
from pricewatch.models import ProductRecord, RejectRecord, RunMetrics
from pricewatch.monitor import CircuitBreaker, detect_selector_break
from pricewatch.parsers import get_parser
from pricewatch.storage import StorageRepository

logger = structlog.get_logger(__name__)


def _validate_items(
    raw_items: list[dict[str, Any]],
) -> tuple[list[ProductRecord], list[RejectRecord]]:
    valid: list[ProductRecord] = []
    rejects: list[RejectRecord] = []
    for item in raw_items:
        snippet = str(item.pop("_raw_snippet", ""))
        try:
            valid.append(ProductRecord.model_validate(item))
        except (ValidationError, ValueError) as exc:
            rejects.append(
                RejectRecord(
                    url=str(item.get("url", "")),
                    reason=str(exc).splitlines()[0],
                    raw_snippet=snippet,
                )
            )
    return valid, rejects


class PipelineRunner:
    """Orchestrates fetch -> parse -> validate -> store -> monitor -> alert."""

    def __init__(
        self,
        cfg: AppConfig,
        repo: StorageRepository | None = None,
        bypass_cache: bool = False,
    ) -> None:
        self.cfg = cfg
        self.repo = repo or StorageRepository(cfg.database_url)
        self.repo.create_tables()
        self.bypass_cache = bypass_cache
        self.alerts = AlertManager(self.repo, cfg.alerts)
        self.breaker = CircuitBreaker()

    def run_site_sync(
        self,
        site_cfg: SiteConfig,
        run_id: str | None = None,
        checkpoint_every: int = 5,
    ) -> RunMetrics:
        """Run a synchronous crawl for *site_cfg* with checkpointing."""
        rid = run_id or uuid.uuid4().hex[:12]
        site = self.repo.ensure_site(
            site_cfg.name, site_cfg.base_url, site_cfg.parser, site_cfg.enabled
        )
        self.repo.start_run(rid, site.id)
        parser = get_parser(site_cfg.parser)
        fetcher = ResilientFetcher(
            user_agent=self.cfg.user_agent,
            rate_limit_rps=site_cfg.rate_limit_rps,
            timeout=self.cfg.request_timeout_seconds,
            max_retries=self.cfg.max_retries,
            cache_dir=self.cfg.cache_dir,
            cache_ttl_seconds=self.cfg.cache_ttl_seconds,
            bypass_cache=self.bypass_cache,
        )

        cp = self.repo.load_checkpoint(rid) if run_id else None
        queue: list[str] = cp["queue"] if cp else [site_cfg.start_url]
        seen: set[str] = set(cp["seen"]) if cp else set()
        pages_fetched = int(cp["pages_fetched"]) if cp else 0

        metrics = RunMetrics(run_id=rid, site=site_cfg.name, pages_fetched=pages_fetched)
        t0 = time.monotonic()
        total_raw = 0
        baseline_rates = self.repo.recent_parse_rates(site.id, limit=7)

        try:
            while queue and metrics.pages_fetched < site_cfg.max_pages:
                url = queue.pop(0)
                if url in seen:
                    continue
                domain = urlparse(url).netloc
                if self.breaker.is_open(domain):
                    logger.warning("circuit_open", run_id=rid, domain=domain, url=url)
                    continue

                seen.add(url)
                try:
                    res = fetcher.fetch(url)
                    self.breaker.record_success(domain)
                except (
                    RetryableHTTPError,
                    NonRetryableHTTPError,
                    RobotsDisallowedError,
                    requests.RequestException,
                ) as exc:
                    self.breaker.record_failure(domain)
                    logger.warning("fetch_failed", run_id=rid, url=url, error=str(exc))
                    continue

                metrics.pages_fetched += 1
                metrics.retries += res.retries

                raw_items = parser.parse_listing(res.text, url)
                total_raw += len(raw_items)
                valid, rejects = _validate_items(raw_items)

                # Check selector break on first page or cumulatively
                page_rate = (len(valid) / len(raw_items)) if raw_items else 0.0
                if metrics.pages_fetched == 1 and len(raw_items) == 0:
                    broken, reason = True, "0 items extracted on first page"
                else:
                    broken, reason = detect_selector_break(page_rate, baseline_rates)

                if broken:
                    metrics.status = "halted_selector_break"
                    metrics.parse_rate = page_rate
                    metrics.error = reason
                    self.alerts.dispatch("selector_break", f"{site_cfg.name}: {reason}")
                    break

                batch_res = self.repo.upsert_products_batch(site.id, rid, valid, rejects)
                metrics.items_parsed += len(valid)
                metrics.rejects += len(rejects)
                self.alerts.process_price_events(batch_res["events"], self.cfg.watchlist)

                nxt = parser.next_page(res.text, url)
                if nxt and nxt not in seen:
                    queue.append(nxt)

                if metrics.pages_fetched % checkpoint_every == 0:
                    self.repo.save_checkpoint(
                        rid,
                        site_cfg.name,
                        {
                            "queue": queue,
                            "seen": list(seen),
                            "pages_fetched": metrics.pages_fetched,
                        },
                    )

            if metrics.status == "running":
                metrics.status = "completed"
                metrics.parse_rate = (metrics.items_parsed / total_raw) if total_raw else 0.0
                self.repo.delete_checkpoint(rid)
        except Exception as exc:
            metrics.status = "failed"
            metrics.error = str(exc)
            self.alerts.dispatch("run_failure", f"{site_cfg.name} run {rid} failed: {exc}")
            raise
        finally:
            metrics.duration_seconds = round(time.monotonic() - t0, 3)
            self.repo.finish_run(metrics)
            fetcher.close()

        return metrics

    async def run_urls_async(
        self,
        site_cfg: SiteConfig,
        urls: list[str],
        run_id: str | None = None,
    ) -> RunMetrics:
        """Concurrent producer/consumer crawl over a list of listing URLs."""
        rid = run_id or uuid.uuid4().hex[:12]
        site = self.repo.ensure_site(
            site_cfg.name, site_cfg.base_url, site_cfg.parser, site_cfg.enabled
        )
        self.repo.start_run(rid, site.id)
        parser = get_parser(site_cfg.parser)
        fetcher = AsyncResilientFetcher(
            user_agent=self.cfg.user_agent,
            rate_limit_rps=site_cfg.rate_limit_rps,
            timeout=self.cfg.request_timeout_seconds,
            max_retries=self.cfg.max_retries,
            concurrency=self.cfg.concurrency,
            cache_dir=self.cfg.cache_dir,
            cache_ttl_seconds=self.cfg.cache_ttl_seconds,
            bypass_cache=self.bypass_cache,
        )

        cp = self.repo.load_checkpoint(rid) if run_id else None
        seen: set[str] = set(cp["seen"]) if cp else set()
        pending = [u for u in urls[: site_cfg.max_pages] if u not in seen]

        url_queue: asyncio.Queue[str | None] = asyncio.Queue()
        for u in pending:
            url_queue.put_nowait(u)

        metrics = RunMetrics(run_id=rid, site=site_cfg.name)
        t0 = time.monotonic()
        total_raw = 0
        all_valid: list[ProductRecord] = []
        all_rejects: list[RejectRecord] = []

        async def _worker() -> None:
            nonlocal total_raw
            while True:
                url = await url_queue.get()
                if url is None:
                    url_queue.task_done()
                    break
                try:
                    res = await fetcher.fetch(url)
                    seen.add(url)
                    metrics.pages_fetched += 1
                    metrics.retries += res.retries
                    raw_items = parser.parse_listing(res.text, url)
                    total_raw += len(raw_items)
                    valid, rejects = _validate_items(raw_items)
                    all_valid.extend(valid)
                    all_rejects.extend(rejects)
                except (
                    RetryableHTTPError,
                    NonRetryableHTTPError,
                    RobotsDisallowedError,
                    httpx.HTTPError,
                ) as exc:
                    logger.warning("async_fetch_failed", run_id=rid, url=url, error=str(exc))
                finally:
                    url_queue.task_done()

        try:
            workers = [asyncio.create_task(_worker()) for _ in range(self.cfg.concurrency)]
            await url_queue.join()
            for _ in workers:
                url_queue.put_nowait(None)
            await asyncio.gather(*workers)

            batch_res = self.repo.upsert_products_batch(site.id, rid, all_valid, all_rejects)
            metrics.items_parsed = len(all_valid)
            metrics.rejects = len(all_rejects)
            metrics.parse_rate = (metrics.items_parsed / total_raw) if total_raw else 0.0
            metrics.status = "completed"
            self.alerts.process_price_events(batch_res["events"], self.cfg.watchlist)
            self.repo.delete_checkpoint(rid)
        finally:
            metrics.duration_seconds = round(time.monotonic() - t0, 3)
            self.repo.finish_run(metrics)
            await fetcher.aclose()

        return metrics
