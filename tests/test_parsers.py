"""Tests for parsers, price normalization, and Pydantic validation (MVP 2)."""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from pricewatch.models import ProductRecord, normalize_price
from pricewatch.parsers import get_parser

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("£51.77", 51.77),
        ("Â£19.99", 19.99),
        ("$1,299.50", 1299.50),
        ("€1.299,99", 1299.99),
        ("19,95", 19.95),
    ],
)
def test_normalize_price_formats(raw: str, expected: float) -> None:
    assert normalize_price(raw) == pytest.approx(expected)


def test_books_parser_normal_fixture() -> None:
    html = (FIXTURES / "books_normal.html").read_text(encoding="utf-8")
    parser = get_parser("books_toscrape")
    items = parser.parse_listing(html, "https://books.toscrape.com/catalogue/page-1.html")
    assert len(items) == 2
    rec = ProductRecord.model_validate({k: v for k, v in items[0].items() if not k.startswith("_")})
    assert rec.title == "A Light in the Attic"
    assert rec.price == pytest.approx(51.77)
    assert rec.rating == 3.0
    assert rec.in_stock is True
    assert parser.next_page(html, "https://books.toscrape.com/catalogue/page-1.html") == (
        "https://books.toscrape.com/catalogue/page-2.html"
    )


def test_books_parser_jsonld_fallback() -> None:
    html = (FIXTURES / "books_jsonld.html").read_text(encoding="utf-8")
    parser = get_parser("books_toscrape")
    items = parser.parse_listing(html, "https://books.toscrape.com/")
    assert len(items) == 1
    assert items[0]["title"] == "JSON-LD Fallback Book"
    assert normalize_price(items[0]["price"]) == pytest.approx(24.50)


def test_product_record_rejects_invalid_price_and_rating() -> None:
    with pytest.raises(ValidationError):
        ProductRecord(
            external_id="1",
            url="https://books.toscrape.com/a",
            title="Test",
            price=-5.0,
        )
    with pytest.raises(ValidationError):
        ProductRecord(
            external_id="1",
            url="https://books.toscrape.com/a",
            title="Test",
            price=10.0,
            rating=6.0,
        )
