"""Abstract base parser with CSS, XPath, and JSON-LD fallback helpers."""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from bs4 import BeautifulSoup
from lxml import html as lxml_html


class BaseParser(ABC):
    """Common interface for site-specific HTML parsers."""

    site_name: str = ""

    @abstractmethod
    def parse_listing(self, html: str, base_url: str) -> list[dict[str, Any]]:
        """Extract raw product dicts from a listing page."""

    @abstractmethod
    def parse_detail(self, html: str, url: str) -> dict[str, Any]:
        """Extract raw product dict from a product detail page."""

    @abstractmethod
    def next_page(self, html: str, current_url: str) -> str | None:
        """Return absolute URL of next listing page, or None."""

    @staticmethod
    def extract_json_ld(html: str) -> list[dict[str, Any]]:
        """Extract structured Product objects from JSON-LD script tags."""
        soup = BeautifulSoup(html, "lxml")
        items: list[dict[str, Any]] = []
        for script in soup.select('script[type="application/ld+json"]'):
            raw = script.string or ""
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            entries = data if isinstance(data, list) else [data]
            for entry in entries:
                if isinstance(entry, dict) and entry.get("@type") == "Product":
                    items.append(entry)
        return items

    @staticmethod
    def extract_xpath(html: str, xpath_expr: str) -> list[str]:
        """Fallback extraction using lxml XPath."""
        tree = lxml_html.fromstring(html)
        results = tree.xpath(xpath_expr)
        return [str(r).strip() for r in results]
