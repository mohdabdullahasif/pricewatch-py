"""Tests for sync and async resilient fetchers (MVP 1 & MVP 4)."""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import responses
import respx

from pricewatch.fetcher import (
    AsyncResilientFetcher,
    NonRetryableHTTPError,
    ResilientFetcher,
    RobotsDisallowedError,
)


@responses.activate
def test_fetcher_retries_on_429_and_500_then_succeeds(tmp_path: Path) -> None:
    url = "https://example.com/page-1"
    responses.add(responses.GET, "https://example.com/robots.txt", status=404)
    responses.add(responses.GET, url, status=429, headers={"Retry-After": "0"})
    responses.add(responses.GET, url, status=503)
    responses.add(responses.GET, url, status=200, body="<html>ok</html>")

    fetcher = ResilientFetcher(
        rate_limit_rps=100.0,
        max_retries=4,
        cache_dir=tmp_path / "cache",
    )
    res = fetcher.fetch(url)
    assert res.status_code == 200
    assert res.text == "<html>ok</html>"
    assert res.retries == 2
    fetcher.close()


@responses.activate
def test_fetcher_does_not_retry_404(tmp_path: Path) -> None:
    url = "https://example.com/missing"
    responses.add(responses.GET, "https://example.com/robots.txt", status=404)
    responses.add(responses.GET, url, status=404)

    fetcher = ResilientFetcher(rate_limit_rps=100.0, max_retries=3, cache_dir=tmp_path / "cache")
    with pytest.raises(NonRetryableHTTPError):
        fetcher.fetch(url)
    assert len(responses.calls) == 2  # robots.txt + single GET
    fetcher.close()


@responses.activate
def test_fetcher_respects_robots_txt(tmp_path: Path) -> None:
    responses.add(
        responses.GET,
        "https://example.com/robots.txt",
        status=200,
        body="User-agent: *\nDisallow: /private/\n",
    )
    fetcher = ResilientFetcher(rate_limit_rps=100.0, cache_dir=tmp_path / "cache")
    with pytest.raises(RobotsDisallowedError):
        fetcher.fetch("https://example.com/private/secret")
    fetcher.close()


@responses.activate
def test_fetcher_disk_cache_avoids_second_hit(tmp_path: Path) -> None:
    url = "https://example.com/cached"
    responses.add(responses.GET, "https://example.com/robots.txt", status=404)
    responses.add(responses.GET, url, status=200, body="cached-body")

    fetcher = ResilientFetcher(rate_limit_rps=100.0, cache_dir=tmp_path / "cache")
    first = fetcher.fetch(url)
    second = fetcher.fetch(url)
    assert not first.from_cache
    assert second.from_cache
    assert second.text == "cached-body"
    assert len(responses.calls) == 2
    fetcher.close()


@respx.mock
async def test_async_fetcher_concurrent_and_retries(tmp_path: Path) -> None:
    respx.get("https://example.com/robots.txt").mock(return_value=httpx.Response(404))
    route = respx.get("https://example.com/p1").mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(200, text="async-ok"),
        ]
    )

    fetcher = AsyncResilientFetcher(
        rate_limit_rps=100.0,
        max_retries=3,
        concurrency=4,
        cache_dir=tmp_path / "acache",
    )
    res = await fetcher.fetch("https://example.com/p1")
    assert res.text == "async-ok"
    assert res.retries == 1
    assert route.call_count == 2
    await fetcher.aclose()
