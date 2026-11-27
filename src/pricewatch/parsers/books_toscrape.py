"""Parser for books.toscrape.com with CSS -> XPath -> JSON-LD fallbacks."""
from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from pricewatch.models import detect_currency
from pricewatch.parsers.base import BaseParser

_RATING_MAP = {
    "One": 1.0,
    "Two": 2.0,
    "Three": 3.0,
    "Four": 4.0,
    "Five": 5.0,
}


class BooksToscrapeParser(BaseParser):
    """Parser for books.toscrape.com."""

    site_name = "books"

    def parse_listing(self, html: str, base_url: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        cards = soup.select("article.product_pod")
        items: list[dict[str, Any]] = []

        for card in cards:
            link = card.select_one("h3 a")
            price_el = card.select_one("p.price_color")
            rating_el = card.select_one("p.star-rating")
            avail_el = card.select_one("p.availability")
            img_el = card.select_one("div.image_container img")

            title = ""
            href = ""
            if link:
                title = str(link.get("title") or link.get_text(strip=True))
                href = str(link.get("href") or "")

            raw_price = price_el.get_text(strip=True) if price_el else ""
            rating: float | None = None
            if rating_el:
                raw_classes = rating_el.get("class")
                classes = raw_classes if isinstance(raw_classes, list) else []
                for cls in classes:
                    if cls in _RATING_MAP:
                        rating = _RATING_MAP[cls]
                        break

            in_stock = True
            if avail_el:
                in_stock = "in stock" in avail_el.get_text(" ", strip=True).lower()

            abs_url = urljoin(base_url, href) if href else base_url
            ext_id = href.rstrip("/").split("/")[-2] if "/catalogue/" in href else href or title
            if ext_id == "index.html" and "/" in href:
                parts = [p for p in href.split("/") if p and p != "index.html"]
                ext_id = parts[-1] if parts else title

            img_src = str(img_el.get("src") or "") if img_el else ""
            items.append(
                {
                    "external_id": ext_id,
                    "url": abs_url,
                    "title": title,
                    "price": raw_price,
                    "currency": detect_currency(raw_price, "GBP"),
                    "rating": rating,
                    "review_count": 0,
                    "in_stock": in_stock,
                    "category": "Books",
                    "image_url": urljoin(base_url, img_src) if img_src else None,
                    "_raw_snippet": str(card)[:400],
                }
            )

        # Fallback: try JSON-LD if CSS selectors returned nothing
        if not items:
            for ld in self.extract_json_ld(html):
                offers = ld.get("offers") or {}
                if isinstance(offers, dict):
                    items.append(
                        {
                            "external_id": str(ld.get("sku") or ld.get("name") or ""),
                            "url": str(ld.get("url") or base_url),
                            "title": str(ld.get("name") or ""),
                            "price": offers.get("price", ""),
                            "currency": str(offers.get("priceCurrency", "GBP")),
                            "in_stock": "InStock" in str(offers.get("availability", "InStock")),
                            "category": "Books",
                            "_raw_snippet": str(ld)[:400],
                        }
                    )

        return items

    def parse_detail(self, html: str, url: str) -> dict[str, Any]:
        soup = BeautifulSoup(html, "lxml")
        title_el = soup.select_one("div.product_main h1")
        price_el = soup.select_one("div.product_main p.price_color")
        avail_el = soup.select_one("div.product_main p.availability")
        title = title_el.get_text(strip=True) if title_el else ""
        if not title:
            # XPath fallback
            titles = self.extract_xpath(html, "//div[contains(@class,'product_main')]/h1/text()")
            title = titles[0] if titles else ""
        raw_price = price_el.get_text(strip=True) if price_el else ""
        in_stock = "in stock" in avail_el.get_text(" ", strip=True).lower() if avail_el else True
        ext_id = url.rstrip("/").split("/")[-2] if "index.html" in url else url.rstrip("/").split("/")[-1]
        return {
            "external_id": ext_id,
            "url": url,
            "title": title,
            "price": raw_price,
            "currency": detect_currency(raw_price, "GBP"),
            "in_stock": in_stock,
            "category": "Books",
            "_raw_snippet": html[:400],
        }

    def next_page(self, html: str, current_url: str) -> str | None:
        soup = BeautifulSoup(html, "lxml")
        nxt = soup.select_one("li.next a")
        if nxt and nxt.get("href"):
            return urljoin(current_url, str(nxt["href"]))
        return None
