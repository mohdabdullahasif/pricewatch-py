"""Parser registry and factory."""
from __future__ import annotations

from pricewatch.parsers.base import BaseParser
from pricewatch.parsers.books_toscrape import BooksToscrapeParser

PARSER_REGISTRY: dict[str, type[BaseParser]] = {
    "books_toscrape": BooksToscrapeParser,
}


def get_parser(name: str) -> BaseParser:
    """Instantiate a registered parser by name."""
    cls = PARSER_REGISTRY.get(name)
    if cls is None:
        raise KeyError(f"Unknown parser: {name!r}")
    return cls()
