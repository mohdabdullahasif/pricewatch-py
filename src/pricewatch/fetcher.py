"""Resilient synchronous and asynchronous HTTP fetchers with cache, rate-limit, and robots.txt."""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
import requests
import structlog
from requests.adapters import HTTPAdapter
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

logger = structlog.get_logger(__name__)

_RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}


class RetryableHTTPError(Exception):
    """Raised on 408, 429, or 5xx responses to trigger backoff retry."""

    def __init__(self, status_code: int, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after


class NonRetryableHTTPError(Exception):
    """Raised on 4xx client errors (other than 408/429)."""

    def __init__(self, status_code: int, url: str) -> None:
        super().__init__(f"HTTP {status_code} for {url}")
        self.status_code = status_code
        self.url = url


class RobotsDisallowedError(Exception):
    """Raised when robots.txt disallows fetching the target URL."""


@dataclass
class FetchResult:
    """Result of fetching a single URL."""

    url: str
    status_code: int
    text: str
    from_cache: bool = False
    retries: int = 0


def _parse_retry_after(header_val: str | None) -> float | None:
    if not header_val:
        return None
    try:
        return max(0.0, float(header_val.strip()))
    except ValueError:
        return None


class DiskCache:
    """Simple SHA-256 on-disk response cache with TTL."""

    def __init__(self, cache_dir: str | Path, ttl_seconds: int = 3600) -> None:
        self.root = Path(cache_dir)
        self.ttl_seconds = ttl_seconds
        self.root.mkdir(parents=True, exist_ok=True)

    def _key_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.root / f"{digest}.json"

    def get(self, url: str) -> str | None:
        path = self._key_path(url)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if time.time() - float(payload.get("ts", 0)) > self.ttl_seconds:
            return None
        return str(payload.get("text", ""))

    def set(self, url: str, text: str) -> None:
        path = self._key_path(url)
        payload = {"url": url, "ts": time.time(), "text": text}
        path.write_text(json.dumps(payload), encoding="utf-8")


class ResilientFetcher:
    """Synchronous pooled fetcher with retries, rate limiting, robots.txt, and disk cache."""

    def __init__(
        self,
        user_agent: str = "PriceWatch/0.1",
        rate_limit_rps: float = 1.0,
        timeout: float = 10.0,
        max_retries: int = 3,
        cache_dir: str | Path | None = None,
        cache_ttl_seconds: int = 3600,
        bypass_cache: bool = False,
        respect_robots: bool = True,
    ) -> None:
        self.user_agent = user_agent
        self.rate_limit_rps = max(rate_limit_rps, 0.01)
        self.timeout = timeout
        self.max_retries = max_retries
        self.bypass_cache = bypass_cache
        self.respect_robots = respect_robots
        self.cache = DiskCache(cache_dir, cache_ttl_seconds) if cache_dir else None

        self._last_request_at: dict[str, float] = {}
        self._robots_cache: dict[str, RobotFileParser] = {}
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": self.user_agent})
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20)
        self._session.mount("http://", adapter)
        self._session.mount("https://", adapter)

    def close(self) -> None:
        self._session.close()

    def _wait_rate_limit(self, domain: str) -> None:
        min_interval = 1.0 / self.rate_limit_rps
        now = time.monotonic()
        last = self._last_request_at.get(domain)
        if last is not None:
            elapsed = now - last
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
        self._last_request_at[domain] = time.monotonic()

    def is_allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parsed = urlparse(url)
        domain = f"{parsed.scheme}://{parsed.netloc}"
        rp = self._robots_cache.get(domain)
        if rp is None:
            rp = RobotFileParser()
            robots_url = f"{domain}/robots.txt"
            try:
                resp = self._session.get(robots_url, timeout=self.timeout)
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                else:
                    rp.parse(["User-agent: *", "Allow: /"])
            except requests.RequestException:
                rp.parse(["User-agent: *", "Allow: /"])
            self._robots_cache[domain] = rp
        return rp.can_fetch(self.user_agent, url)

    def fetch(self, url: str) -> FetchResult:
        if self.cache and not self.bypass_cache:
            cached = self.cache.get(url)
            if cached is not None:
                return FetchResult(url=url, status_code=200, text=cached, from_cache=True)

        if not self.is_allowed(url):
            logger.warning("robots_disallowed", url=url)
            raise RobotsDisallowedError(f"Disallowed by robots.txt: {url}")

        domain = urlparse(url).netloc
        attempt_counter = 0

        @retry(
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential_jitter(initial=0.5, max=16.0),
            retry=retry_if_exception_type((RetryableHTTPError, requests.RequestException)),
            reraise=True,
        )
        def _do_request() -> FetchResult:
            nonlocal attempt_counter
            attempt_counter += 1
            self._wait_rate_limit(domain)
            resp = self._session.get(url, timeout=(self.timeout, self.timeout))
            if resp.status_code in _RETRYABLE_STATUSES:
                ra = _parse_retry_after(resp.headers.get("Retry-After"))
                if ra is not None:
                    time.sleep(min(ra, 30.0) + random.uniform(0.0, 0.25))
                raise RetryableHTTPError(resp.status_code, ra)
            if 400 <= resp.status_code < 500:
                raise NonRetryableHTTPError(resp.status_code, url)
            resp.raise_for_status()
            return FetchResult(
                url=url,
                status_code=resp.status_code,
                text=resp.text,
                from_cache=False,
                retries=attempt_counter - 1,
            )

        result = _do_request()
        if self.cache:
            self.cache.set(url, result.text)
        return result


class AsyncResilientFetcher:
    """Asynchronous fetcher using httpx + asyncio.Semaphore with rate limiting and cache."""

    def __init__(
        self,
        user_agent: str = "PriceWatch/0.1",
        rate_limit_rps: float = 2.0,
        timeout: float = 10.0,
        max_retries: int = 3,
        concurrency: int = 5,
        cache_dir: str | Path | None = None,
        cache_ttl_seconds: int = 3600,
        bypass_cache: bool = False,
        respect_robots: bool = True,
    ) -> None:
        self.user_agent = user_agent
        self.rate_limit_rps = max(rate_limit_rps, 0.01)
        self.timeout = timeout
        self.max_retries = max_retries
        self.bypass_cache = bypass_cache
        self.respect_robots = respect_robots
        self.semaphore = asyncio.Semaphore(concurrency)
        self.cache = DiskCache(cache_dir, cache_ttl_seconds) if cache_dir else None
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._last_request_at: dict[str, float] = {}
        self._robots_cache: dict[str, RobotFileParser] = {}
        self._client = httpx.AsyncClient(
            headers={"User-Agent": self.user_agent},
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _wait_rate_limit(self, domain: str) -> None:
        lock = self._domain_locks.setdefault(domain, asyncio.Lock())
        async with lock:
            min_interval = 1.0 / self.rate_limit_rps
            now = time.monotonic()
            last = self._last_request_at.get(domain)
            if last is not None and (now - last) < min_interval:
                await asyncio.sleep(min_interval - (now - last))
            self._last_request_at[domain] = time.monotonic()

    async def is_allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parsed = urlparse(url)
        domain = f"{parsed.scheme}://{parsed.netloc}"
        rp = self._robots_cache.get(domain)
        if rp is None:
            rp = RobotFileParser()
            try:
                resp = await self._client.get(f"{domain}/robots.txt")
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                else:
                    rp.parse(["User-agent: *", "Allow: /"])
            except httpx.HTTPError:
                rp.parse(["User-agent: *", "Allow: /"])
            self._robots_cache[domain] = rp
        return rp.can_fetch(self.user_agent, url)

    async def fetch(self, url: str) -> FetchResult:
        if self.cache and not self.bypass_cache:
            cached = self.cache.get(url)
            if cached is not None:
                return FetchResult(url=url, status_code=200, text=cached, from_cache=True)

        if not await self.is_allowed(url):
            raise RobotsDisallowedError(f"Disallowed by robots.txt: {url}")

        domain = urlparse(url).netloc
        attempt = 0
        async with self.semaphore:
            while True:
                attempt += 1
                await self._wait_rate_limit(domain)
                try:
                    resp = await self._client.get(url)
                    if resp.status_code in _RETRYABLE_STATUSES:
                        ra = _parse_retry_after(resp.headers.get("Retry-After"))
                        if attempt >= self.max_retries:
                            raise RetryableHTTPError(resp.status_code, ra)
                        delay = ra if ra is not None else (0.5 * (2 ** (attempt - 1)))
                        await asyncio.sleep(min(delay, 30.0) + random.uniform(0.0, 0.25))
                        continue
                    if 400 <= resp.status_code < 500:
                        raise NonRetryableHTTPError(resp.status_code, url)
                    resp.raise_for_status()
                    res = FetchResult(
                        url=url,
                        status_code=resp.status_code,
                        text=resp.text,
                        from_cache=False,
                        retries=attempt - 1,
                    )
                    if self.cache:
                        self.cache.set(url, res.text)
                    return res
                except httpx.HTTPError:
                    if attempt >= self.max_retries:
                        raise
                    await asyncio.sleep(0.5 * (2 ** (attempt - 1)) + random.uniform(0.0, 0.25))
