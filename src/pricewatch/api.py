"""Read-only FastAPI service for PriceWatch."""
from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from pricewatch.analytics import detect_price_anomalies, forecast_prices
from pricewatch.monitor import build_health_report
from pricewatch.storage import StorageRepository


def create_app(database_url: str | None = None) -> FastAPI:
    """Create the FastAPI application backed by *database_url*."""
    db_url = database_url or os.environ.get("DATABASE_URL", "sqlite:///pricewatch.db")
    repo = StorageRepository(db_url)
    repo.create_tables()

    app = FastAPI(
        title="PriceWatch API",
        version="0.1.0",
        description="Read-only API for scraped products, price history, runs, and health.",
    )

    @app.get("/")
    def root() -> dict[str, Any]:
        return {
            "name": "PriceWatch API",
            "docs": "/docs",
            "endpoints": [
                "GET /health",
                "GET /products",
                "GET /products/{product_id}",
                "GET /products/{product_id}/history",
                "GET /runs",
                "GET /rejects",
            ],
        }

    @app.get("/health")
    def health() -> dict[str, Any]:
        return build_health_report(repo)

    @app.get("/products")
    def list_products(
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        search: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        return repo.list_products(limit=limit, offset=offset, search=search, category=category)

    @app.get("/products/{product_id}")
    def get_product(product_id: int) -> dict[str, Any]:
        prod = repo.get_product(product_id)
        if prod is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return prod

    @app.get("/products/{product_id}/history")
    def get_product_history(product_id: int) -> dict[str, Any]:
        prod = repo.get_product(product_id)
        if prod is None:
            raise HTTPException(status_code=404, detail="Product not found")
        history = repo.get_product_history(product_id)
        prices = [float(h["price"]) for h in history]
        return {
            "product": prod,
            "history": history,
            "anomalies": detect_price_anomalies(prices),
            "forecast": forecast_prices(prices),
        }

    @app.get("/runs")
    def list_runs(limit: int = Query(20, ge=1, le=200)) -> list[dict[str, Any]]:
        return repo.list_runs(limit=limit)

    @app.get("/rejects")
    def list_rejects(limit: int = Query(50, ge=1, le=500)) -> list[dict[str, Any]]:
        return repo.list_rejects(limit=limit)

    return app


app = create_app()
