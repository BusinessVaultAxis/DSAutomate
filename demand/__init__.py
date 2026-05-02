"""Demand module — facade.

Re-exports the public surface so callers can `from demand import compute_demand`
without caring whether the function lives in `scorer.py` or `scraper.py`.
"""
from demand.scraper import (
    build_ebay_queries,
    compute_demand_from_browse_api,
    compute_demand_from_rss,
    compute_demand_from_sold_html,
    count_sold_item_cards,
    ebay_sold_search_url,
    fetch_ebay_html,
    looks_like_ebay_block,
    parse_ebay_sold_prices_from_html,
    playwright_demand,
    playwright_sold_titles,
    scrape_sold_listings,
)
from demand.scorer import compute_demand, compute_demand_single

__all__ = [
    "build_ebay_queries",
    "compute_demand",
    "compute_demand_from_browse_api",
    "compute_demand_from_rss",
    "compute_demand_from_sold_html",
    "compute_demand_single",
    "count_sold_item_cards",
    "ebay_sold_search_url",
    "fetch_ebay_html",
    "looks_like_ebay_block",
    "parse_ebay_sold_prices_from_html",
    "playwright_demand",
    "playwright_sold_titles",
    "scrape_sold_listings",
]
