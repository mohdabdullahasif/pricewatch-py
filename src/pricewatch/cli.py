"""Typer CLI entry point for PriceWatch."""
from __future__ import annotations

import asyncio
import csv
import json
import time
from pathlib import Path

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from pricewatch.analytics import backtest_forecast, evaluate_anomaly_detector
from pricewatch.config import load_config
from pricewatch.monitor import build_health_report, configure_logging
from pricewatch.pipeline import PipelineRunner
from pricewatch.scheduler import start_scheduler
from pricewatch.storage import StorageRepository

app = typer.Typer(name="pricewatch", help="PriceWatch fault-tolerant scraping pipeline.")
console = Console()


@app.command("run")
def cmd_run(
    config: str = typer.Option("config.yaml", "--config", "-c"),
    bypass_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Run all enabled sites synchronously."""
    configure_logging()
    cfg = load_config(config)
    runner = PipelineRunner(cfg, bypass_cache=bypass_cache)
    for site in cfg.sites:
        if not site.enabled:
            continue
        metrics = runner.run_site_sync(site)
        console.print(
            f"[green]{site.name}[/green] status={metrics.status} "
            f"pages={metrics.pages_fetched} items={metrics.items_parsed} "
            f"rejects={metrics.rejects} duration={metrics.duration_seconds}s"
        )


@app.command("resume")
def cmd_resume(
    run_id: str = typer.Argument(..., help="Interrupted run ID to resume"),
    site_name: str = typer.Option("books", "--site", "-s"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Resume an interrupted run from its saved checkpoint."""
    configure_logging()
    cfg = load_config(config)
    site = next((s for s in cfg.sites if s.name == site_name), None)
    if site is None:
        console.print(f"[red]Unknown site: {site_name}[/red]")
        raise typer.Exit(1)
    runner = PipelineRunner(cfg)
    metrics = runner.run_site_sync(site, run_id=run_id)
    console.print(f"Resumed {run_id}: status={metrics.status} items={metrics.items_parsed}")


@app.command("status")
def cmd_status(config: str = typer.Option("config.yaml", "--config", "-c")) -> None:
    """Show system health and recent runs."""
    cfg = load_config(config)
    repo = StorageRepository(cfg.database_url)
    repo.create_tables()
    health = build_health_report(repo)
    console.print(f"Health: [bold]{health['status']}[/bold]")
    runs = repo.list_runs(limit=10)
    if runs:
        t = Table("Run ID", "Status", "Pages", "Items", "Rejects", "Parse Rate")
        for r in runs:
            t.add_row(
                r["id"],
                r["status"],
                str(r["pages_fetched"]),
                str(r["items_parsed"]),
                str(r["rejects"]),
                f"{r['parse_rate']:.1%}",
            )
        console.print(t)


@app.command("export")
def cmd_export(
    output: str = typer.Option("products.csv", "--output", "-o"),
    fmt: str = typer.Option("csv", "--format", "-f", help="csv or json"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Export stored products to CSV or JSON."""
    cfg = load_config(config)
    repo = StorageRepository(cfg.database_url)
    repo.create_tables()
    products = repo.list_products(limit=1000)
    out_path = Path(output)
    if fmt == "json":
        out_path.write_text(json.dumps(products, indent=2), encoding="utf-8")
    else:
        fieldnames = ["id", "site_id", "external_id", "url", "title", "category", "price", "currency", "in_stock", "rating", "last_seen"]
        with out_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(products)
    console.print(f"Exported {len(products)} products to {out_path}")


@app.command("serve")
def cmd_serve(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8000, "--port"),
) -> None:
    """Start the FastAPI read-only server."""
    uvicorn.run("pricewatch.api:app", host=host, port=port, reload=False)


@app.command("schedule")
def cmd_schedule(config: str = typer.Option("config.yaml", "--config", "-c")) -> None:
    """Start the periodic scheduler."""
    cfg = load_config(config)
    start_scheduler(cfg)


@app.command("benchmark")
def cmd_benchmark(
    pages: int = typer.Option(10, "--pages", "-n"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Benchmark sync vs async crawl throughput on books.toscrape.com."""
    cfg = load_config(config)
    site = cfg.sites[0]
    urls = [f"https://books.toscrape.com/catalogue/page-{i}.html" for i in range(1, pages + 1)]

    sync_site = site.model_copy(update={"max_pages": pages, "rate_limit_rps": 10.0})
    runner_sync = PipelineRunner(cfg, bypass_cache=True)
    t0 = time.monotonic()
    runner_sync.run_site_sync(sync_site)
    sync_sec = time.monotonic() - t0

    async_site = site.model_copy(update={"max_pages": pages, "rate_limit_rps": 20.0})
    runner_async = PipelineRunner(cfg, bypass_cache=True)
    t1 = time.monotonic()
    asyncio.run(runner_async.run_urls_async(async_site, urls))
    async_sec = time.monotonic() - t1

    speedup = sync_sec / max(async_sec, 1e-6)
    console.print(f"Sync: {sync_sec:.2f}s | Async: {async_sec:.2f}s | Speedup: {speedup:.2f}x")


@app.command("evaluate")
def cmd_evaluate() -> None:
    """Run ML anomaly and forecast backtest evaluations."""
    anom = evaluate_anomaly_detector()
    sample_series = [50.0 + (i % 5) * 0.4 - (0.15 * i) for i in range(40)]
    bt = backtest_forecast(sample_series, test_size=7)
    console.print(f"Anomaly detection: {anom}")
    console.print(f"Forecast backtest: {bt}")


if __name__ == "__main__":
    app()
