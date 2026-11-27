"""Tests for storage idempotency, rejects, selector-break detection, and resume (MVP 3-5)."""
from __future__ import annotations

from pathlib import Path

import responses

from pricewatch.config import AlertConfig, AppConfig, SiteConfig
from pricewatch.pipeline import PipelineRunner
from pricewatch.storage import StorageRepository

FIXTURES = Path(__file__).parent / "fixtures"


def _make_cfg(tmp_path: Path, max_pages: int = 2) -> AppConfig:
    return AppConfig(
        database_url=f"sqlite:///{tmp_path / 'pw.db'}",
        cache_dir=str(tmp_path / "cache"),
        alerts=AlertConfig(drop_threshold_pct=10.0),
        sites=[
            SiteConfig(
                name="books",
                base_url="https://books.toscrape.com",
                start_url="https://books.toscrape.com/catalogue/page-1.html",
                parser="books_toscrape",
                rate_limit_rps=100.0,
                max_pages=max_pages,
            )
        ],
    )


@responses.activate
def test_pipeline_idempotent_and_tracks_real_price_change(tmp_path: Path) -> None:
    normal_html = (FIXTURES / "books_normal.html").read_text(encoding="utf-8")
    dropped_html = normal_html.replace("Â£51.77", "£40.00")

    responses.add(responses.GET, "https://books.toscrape.com/robots.txt", status=404)
    responses.add(
        responses.GET,
        "https://books.toscrape.com/catalogue/page-1.html",
        status=200,
        body=normal_html,
    )
    responses.add(
        responses.GET,
        "https://books.toscrape.com/catalogue/page-1.html",
        status=200,
        body=normal_html,
    )
    responses.add(
        responses.GET,
        "https://books.toscrape.com/catalogue/page-1.html",
        status=200,
        body=dropped_html,
    )

    cfg = _make_cfg(tmp_path, max_pages=1)
    repo = StorageRepository(cfg.database_url)
    runner = PipelineRunner(cfg, repo=repo, bypass_cache=True)

    # Run 1: inserts 2 products + 2 history rows
    m1 = runner.run_site_sync(cfg.sites[0])
    assert m1.status == "completed"
    assert m1.items_parsed == 2
    prods = repo.list_products()
    assert len(prods) == 2
    assert len(repo.get_product_history(prods[0]["id"])) == 1

    # Run 2 (identical HTML): 0 new history rows
    m2 = runner.run_site_sync(cfg.sites[0])
    assert m2.status == "completed"
    assert len(repo.get_product_history(prods[0]["id"])) == 1

    # Run 3 (price dropped 51.77 -> 40.00): 1 new history row on product 1 + alert logged
    runner.run_site_sync(cfg.sites[0])
    hist = repo.get_product_history(prods[0]["id"])
    assert len(hist) == 2
    assert hist[-1]["price"] == 40.0


@responses.activate
def test_pipeline_logs_rejects_without_crashing(tmp_path: Path) -> None:
    malformed = (FIXTURES / "books_malformed_items.html").read_text(encoding="utf-8")
    responses.add(responses.GET, "https://books.toscrape.com/robots.txt", status=404)
    responses.add(
        responses.GET,
        "https://books.toscrape.com/catalogue/page-1.html",
        status=200,
        body=malformed,
    )

    cfg = _make_cfg(tmp_path, max_pages=1)
    repo = StorageRepository(cfg.database_url)
    runner = PipelineRunner(cfg, repo=repo, bypass_cache=True)
    metrics = runner.run_site_sync(cfg.sites[0])

    # 1 valid out of 3 -> parse_rate 33% < 50% triggers selector break halt on bad page
    assert metrics.status == "halted_selector_break"


@responses.activate
def test_selector_break_halts_broken_layout(tmp_path: Path) -> None:
    broken = (FIXTURES / "books_broken_layout.html").read_text(encoding="utf-8")
    responses.add(responses.GET, "https://books.toscrape.com/robots.txt", status=404)
    responses.add(
        responses.GET,
        "https://books.toscrape.com/catalogue/page-1.html",
        status=200,
        body=broken,
    )

    cfg = _make_cfg(tmp_path, max_pages=1)
    repo = StorageRepository(cfg.database_url)
    runner = PipelineRunner(cfg, repo=repo, bypass_cache=True)
    metrics = runner.run_site_sync(cfg.sites[0])
    assert metrics.status == "halted_selector_break"
    assert len(repo.list_products()) == 0


@responses.activate
def test_checkpoint_resume_continues_from_saved_page(tmp_path: Path) -> None:
    page2_html = (FIXTURES / "books_normal.html").read_text(encoding="utf-8")
    responses.add(responses.GET, "https://books.toscrape.com/robots.txt", status=404)
    responses.add(
        responses.GET,
        "https://books.toscrape.com/catalogue/page-2.html",
        status=200,
        body=page2_html,
    )

    cfg = _make_cfg(tmp_path, max_pages=2)
    repo = StorageRepository(cfg.database_url)
    repo.create_tables()
    repo.save_checkpoint(
        "run-crash-1",
        "books",
        {
            "queue": ["https://books.toscrape.com/catalogue/page-2.html"],
            "seen": ["https://books.toscrape.com/catalogue/page-1.html"],
            "pages_fetched": 1,
        },
    )

    runner = PipelineRunner(cfg, repo=repo, bypass_cache=True)
    metrics = runner.run_site_sync(cfg.sites[0], run_id="run-crash-1")
    assert metrics.status == "completed"
    assert metrics.pages_fetched == 2
    assert repo.load_checkpoint("run-crash-1") is None
