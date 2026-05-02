"""eBay sold-listing scraping specifically for title candidates.

This module owns ONE concern: pulling titles from eBay sold listings to feed
the SEO title generator. Delegates the actual HTTP fetch + parse to
`demand.scraper.scrape_sold_listings` so demand and titles share a single
HTTP request per query (one scrape, two features).
"""
from __future__ import annotations

from demand.scraper import scrape_sold_listings


def ebay_sold_search(query: str, max_items: int = 40) -> dict:
    """Fetch sold-listing titles + prices for a query.

    Returns ``{"titles": [...], "prices": [...], "html": ""}``.

    The HTML field is preserved as an empty string for backward compatibility
    with the previous return shape — callers shouldn't depend on it. The
    underlying scrape is cached for 20 minutes inside `demand.scraper`, so
    calling this immediately after the demand engine ran for the same query
    is free.
    """
    scrape = scrape_sold_listings(query)
    if scrape is None:
        return {"titles": [], "prices": [], "html": ""}
    titles = list(scrape.get("titles") or [])
    prices = list(scrape.get("prices") or [])
    return {
        "titles": titles[:max_items],
        "prices": prices[:max_items],
        "html": "",
    }
