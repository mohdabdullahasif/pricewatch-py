"""Alert evaluation and deduplicated Telegram / SMTP dispatch."""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

import requests
import structlog

from pricewatch.config import AlertConfig, WatchlistItem
from pricewatch.storage import StorageRepository

logger = structlog.get_logger(__name__)


def send_telegram(bot_token: str, chat_id: str, text: str) -> bool:
    """Send a Telegram message; returns True if delivered."""
    if not bot_token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        resp = requests.post(url, json={"chat_id": chat_id, "text": text}, timeout=10)
        return resp.status_code == 200
    except requests.RequestException as exc:
        logger.warning("telegram_send_failed", error=str(exc))
        return False


def send_email(cfg: AlertConfig, subject: str, body: str) -> bool:
    """Send an SMTP email; returns True if delivered."""
    if not (cfg.smtp_host and cfg.email_to and cfg.smtp_user):
        return False
    msg = EmailMessage()
    msg["From"] = cfg.smtp_user
    msg["To"] = cfg.email_to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=10) as server:
            server.starttls()
            if cfg.smtp_password:
                server.login(cfg.smtp_user, cfg.smtp_password)
            server.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        logger.warning("email_send_failed", error=str(exc))
        return False


class AlertManager:
    """Evaluates price/run events and dispatches deduplicated alerts."""

    def __init__(self, repo: StorageRepository, cfg: AlertConfig) -> None:
        self.repo = repo
        self.cfg = cfg

    def dispatch(
        self, alert_type: str, message: str, product_id: int | None = None
    ) -> bool:
        """Send alert if not already sent within dedupe_window_hours."""
        if self.repo.has_recent_alert(alert_type, product_id, self.cfg.dedupe_window_hours):
            return False

        sent_channel = "log"
        if send_telegram(self.cfg.telegram_bot_token, self.cfg.telegram_chat_id, message):
            sent_channel = "telegram"
        elif send_email(self.cfg, f"PriceWatch: {alert_type}", message):
            sent_channel = "email"

        logger.info("alert_dispatched", alert_type=alert_type, channel=sent_channel, message=message)
        self.repo.record_alert(alert_type, message, sent_channel, product_id=product_id)
        return True

    def process_price_events(
        self, events: list[dict[str, Any]], watchlist: list[WatchlistItem]
    ) -> list[str]:
        """Check price drops, back-in-stock, and watchlist targets."""
        fired: list[str] = []
        for ev in events:
            pid = int(ev["product_id"])
            title = str(ev["title"])
            old_p = float(ev["old_price"])
            new_p = float(ev["new_price"])

            if old_p > 0 and new_p < old_p:
                drop_pct = (old_p - new_p) / old_p * 100.0
                if drop_pct >= self.cfg.drop_threshold_pct:
                    msg = f"Price drop {drop_pct:.1f}% on '{title}': {old_p:.2f} -> {new_p:.2f}"
                    if self.dispatch("price_drop", msg, product_id=pid):
                        fired.append(msg)

            if not ev["was_in_stock"] and ev["in_stock"]:
                msg = f"Back in stock: '{title}' at {new_p:.2f}"
                if self.dispatch("back_in_stock", msg, product_id=pid):
                    fired.append(msg)

            for item in watchlist:
                if item.title_contains.lower() in title.lower() and new_p <= item.target_price:
                    msg = f"Watchlist target hit for '{title}': {new_p:.2f} <= {item.target_price:.2f}"
                    if self.dispatch("watchlist_target", msg, product_id=pid):
                        fired.append(msg)

        return fired
