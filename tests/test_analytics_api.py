"""Tests for analytics, alerts, and FastAPI endpoints (MVP 6-7)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from pricewatch.analytics import (
    backtest_forecast,
    detect_price_anomalies,
    evaluate_anomaly_detector,
    forecast_prices,
    match_products_across_sites,
)
from pricewatch.api import create_app
from pricewatch.models import ProductRecord
from pricewatch.storage import StorageRepository


def test_anomaly_detection_flags_parse_error_and_deal() -> None:
    prices = [50.0, 50.5, 49.8, 50.2, 50.1, 49.9, 50.0, 1.0, 50.2, 32.0]
    anomalies = detect_price_anomalies(prices)
    kinds = {a["index"]: a["kind"] for a in anomalies}
    assert kinds.get(7) == "likely_parse_error"
    assert 9 in kinds


def test_forecast_and_backtest_metrics() -> None:
    rng = np.random.default_rng(7)
    series = [60.0 - 0.3 * i + float(rng.normal(0, 0.2)) for i in range(30)]
    fc = forecast_prices(series, horizon=7)
    assert len(fc["forecast"]) == 7
    assert fc["signal"] in ("buy", "wait")

    bt = backtest_forecast(series, test_size=7)
    assert bt["mae_model"] < bt["mae_naive"]


def test_evaluate_anomaly_detector_precision_recall() -> None:
    metrics = evaluate_anomaly_detector()
    assert metrics["recall"] >= 0.66
    assert metrics["f1"] >= 0.5


def test_cross_site_matching() -> None:
    prods = [
        {"id": 1, "site_id": 1, "title": "A Light in the Attic Hardcover"},
        {"id": 2, "site_id": 2, "title": "A Light in the Attic Hardcover Book"},
        {"id": 3, "site_id": 2, "title": "Completely Unrelated Python Manual"},
    ]
    matches = match_products_across_sites(prods, threshold=0.6)
    assert len(matches) == 1
    assert matches[0][0] == 1 and matches[0][1] == 2


def test_fastapi_endpoints(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'api.db'}"
    repo = StorageRepository(db_url)
    repo.create_tables()
    site = repo.ensure_site("books", "https://books.toscrape.com", "books_toscrape")
    repo.start_run("r1", site.id)
    repo.upsert_products_batch(
        site.id,
        "r1",
        [
            ProductRecord(
                external_id="b1",
                url="https://books.toscrape.com/b1",
                title="Test Book",
                price=25.0,
                rating=4.0,
            )
        ],
    )

    client = TestClient(create_app(db_url))
    assert client.get("/").status_code == 200
    assert client.get("/health").status_code == 200
    prods = client.get("/products").json()
    assert len(prods) == 1
    pid = prods[0]["id"]
    assert client.get(f"/products/{pid}").json()["title"] == "Test Book"
    assert len(client.get(f"/products/{pid}/history").json()["history"]) == 1
    assert len(client.get("/runs").json()) == 1
    assert client.get("/rejects").status_code == 200
