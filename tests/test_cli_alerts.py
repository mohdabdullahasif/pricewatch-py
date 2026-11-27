"""Tests for CLI, config, alerts, circuit breaker, and async pipeline (MVP 4-8)."""
from __future__ import annotations

from pathlib import Path

import httpx
import respx
from typer.testing import CliRunner

from pricewatch.alerts import AlertManager
from pricewatch.cli import app
from pricewatch.config import AlertConfig, AppConfig, SiteConfig, WatchlistItem, load_config
from pricewatch.monitor import CircuitBreaker
from pricewatch.pipeline import PipelineRunner
from pricewatch.storage import StorageRepository

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()


def test_config_env_expansion(tmp_path: Path, monkeypatch: object) -> None:
    cfg_file = tmp_path / "cfg.yaml"
    cfg_file.write_text(
        "database_url: ${PW_TEST_DB:-sqlite:///fallback.db}\nsites: []\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.database_url == "sqlite:///fallback.db"


def test_circuit_breaker_opens_and_resets() -> None:
    cb = CircuitBreaker(failure_threshold=2, cooldown_seconds=60.0)
    assert not cb.is_open("example.com")
    cb.record_failure("example.com")
    assert not cb.is_open("example.com")
    assert cb.record_failure("example.com") is True
    assert cb.is_open("example.com")
    cb.record_success("example.com")
    assert not cb.is_open("example.com")


def test_alert_manager_deduplication(tmp_path: Path) -> None:
    repo = StorageRepository(f"sqlite:///{tmp_path / 'alerts.db'}")
    repo.create_tables()
    site = repo.ensure_site("books", "https://books.toscrape.com", "books_toscrape")
    am = AlertManager(repo, AlertConfig(drop_threshold_pct=10.0, dedupe_window_hours=24))
    events = [
        {
            "product_id": None,
            "title": "A Light in the Attic",
            "url": "https://books.toscrape.com/a",
            "old_price": 50.0,
            "new_price": 40.0,
            "was_in_stock": False,
            "in_stock": True,
        }
    ]
    # Insert a real product so FK holds
    from pricewatch.models import ProductRecord
    repo.upsert_products_batch(
        site.id,
        "r0",
        [
            ProductRecord(
                external_id="a1",
                url="https://books.toscrape.com/a",
                title="A Light in the Attic",
                price=50.0,
            )
        ],
    )
    pid = repo.list_products()[0]["id"]
    events[0]["product_id"] = pid
    fired = am.process_price_events(events, [WatchlistItem(title_contains="Attic", target_price=45.0)])
    assert len(fired) == 3  # price_drop, back_in_stock, watchlist_target

    # Second call within 24h is deduplicated
    fired2 = am.process_price_events(events, [WatchlistItem(title_contains="Attic", target_price=45.0)])
    assert len(fired2) == 0


@respx.mock
async def test_async_pipeline_run_urls(tmp_path: Path) -> None:
    normal_html = (FIXTURES / "books_normal.html").read_text(encoding="utf-8")
    respx.get("https://books.toscrape.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://books.toscrape.com/catalogue/page-1.html").mock(
        return_value=httpx.Response(200, text=normal_html)
    )

    cfg = AppConfig(
        database_url=f"sqlite:///{tmp_path / 'async_pw.db'}",
        cache_dir=str(tmp_path / "acache"),
        concurrency=2,
        sites=[
            SiteConfig(
                name="books",
                base_url="https://books.toscrape.com",
                start_url="https://books.toscrape.com/catalogue/page-1.html",
                parser="books_toscrape",
                rate_limit_rps=100.0,
                max_pages=2,
            )
        ],
    )
    pr = PipelineRunner(cfg, bypass_cache=True)
    metrics = await pr.run_urls_async(
        cfg.sites[0], ["https://books.toscrape.com/catalogue/page-1.html"]
    )
    assert metrics.status == "completed"
    assert metrics.items_parsed == 2


def test_cli_status_export_and_evaluate(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    db_path = tmp_path / "cli.db"
    cfg_path.write_text(f"database_url: sqlite:///{db_path}\nsites: []\n", encoding="utf-8")

    res_status = runner.invoke(app, ["status", "--config", str(cfg_path)])
    assert res_status.exit_code == 0

    out_json = tmp_path / "out.json"
    res_export = runner.invoke(
        app, ["export", "--config", str(cfg_path), "--output", str(out_json), "--format", "json"]
    )
    assert res_export.exit_code == 0
    assert out_json.exists()

    res_eval = runner.invoke(app, ["evaluate"])
    assert res_eval.exit_code == 0
    assert "Forecast backtest" in res_eval.output
