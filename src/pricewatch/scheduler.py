"""APScheduler runner for periodic unattended scraping."""
from __future__ import annotations

import structlog
from apscheduler.schedulers.blocking import BlockingScheduler

from pricewatch.config import AppConfig
from pricewatch.monitor import configure_logging
from pricewatch.pipeline import PipelineRunner

logger = structlog.get_logger(__name__)


def run_once(cfg: AppConfig) -> None:
    """Execute all enabled sites once."""
    runner = PipelineRunner(cfg, bypass_cache=True)
    for site in cfg.sites:
        if not site.enabled:
            continue
        metrics = runner.run_site_sync(site)
        logger.info("scheduled_run_finished", site=site.name, metrics=metrics.model_dump())


def start_scheduler(cfg: AppConfig) -> None:
    """Run scraping jobs every configured interval_hours."""
    configure_logging()
    scheduler = BlockingScheduler()
    scheduler.add_job(
        run_once,
        "interval",
        hours=cfg.schedule.interval_hours,
        args=[cfg],
        id="pricewatch_scrape",
    )
    logger.info("scheduler_started", interval_hours=cfg.schedule.interval_hours)
    run_once(cfg)
    scheduler.start()
