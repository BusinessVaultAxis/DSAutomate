"""Pricing module — thin facade.

Re-exports the public surface so legacy ``from pricing import …`` keeps
working without any code changes elsewhere. The actual logic lives in:

  - ``pricing.core``      → margin math, fee constants, price utilities
  - ``titles.generator``  → SEO title generation + product attribute inference
  - ``titles.scraper``    → eBay sold-search title fetching
  - ``demand.scraper``    → eBay HTTP/Playwright scraping infrastructure
  - ``demand.scorer``     → demand orchestration + scoring thresholds

Re-exports from ``titles`` and ``demand`` are loaded **lazily** through PEP-562
``__getattr__``. The eager-import facade we used before created a circular
dependency: ``titles.generator`` imports from ``pricing.core``, which loads
``pricing/__init__.py``, which used to import from ``titles.generator`` at
module load → ``ImportError`` on partial init. Lazy loading breaks the cycle:
the facade does not pull from ``titles`` or ``demand`` until something
actually asks for one of those re-exported names.
"""
from __future__ import annotations
from typing import Any

# Pricing math is local to the package and has no further imports —
# always safe to import eagerly.
from pricing.core import (
    DEFAULT_SHIPPING_COST,
    EBAY_FEE_FIXED,
    EBAY_FEE_RATE,
    EBAY_PROMOTED_DEFAULT_RATE,
    MARGIN_TIER_THRESHOLD,
    TARGET_PROFIT_MARGIN,
    TARGET_PROFIT_MARGIN_HIGH,
    compute_price_breakdown,
    min_price_for_profit_margin,
    money2,
    parse_price_to_float,
    round_up_to_99,
)


# Map facade name → (submodule, attribute) — resolved on first access.
_LAZY_REEXPORTS: dict[str, tuple[str, str]] = {
    # titles.generator
    "CAT_CABLES_ADAPTERS": ("titles.generator", "CAT_CABLES_ADAPTERS"),
    "CAT_CASES":           ("titles.generator", "CAT_CASES"),
    "CAT_HEADSETS":        ("titles.generator", "CAT_HEADSETS"),
    "CAT_MOUNTS":          ("titles.generator", "CAT_MOUNTS"),
    "CAT_OTHER":           ("titles.generator", "CAT_OTHER"),
    "KNOWN_BRANDS":        ("titles.generator", "KNOWN_BRANDS"),
    "COLORS":              ("titles.generator", "COLORS"),
    "STOP_WORDS":          ("titles.generator", "STOP_WORDS"),
    "WEAK_END_WORDS":      ("titles.generator", "WEAK_END_WORDS"),
    "baseline_title_and_price":     ("titles.generator", "baseline_title_and_price"),
    "choose_ebay_title_and_price":  ("titles.generator", "choose_ebay_title_and_price"),
    "choose_seo_title":             ("titles.generator", "choose_seo_title"),
    "ends_with_weak_word":          ("titles.generator", "ends_with_weak_word"),
    "generate_listing_description": ("titles.generator", "generate_listing_description"),
    "generate_seo_queries":         ("titles.generator", "generate_seo_queries"),
    "infer_brand":                  ("titles.generator", "infer_brand"),
    "infer_color":                  ("titles.generator", "infer_color"),
    "infer_connectivity":           ("titles.generator", "infer_connectivity"),
    "infer_type_and_category":      ("titles.generator", "infer_type_and_category"),
    "pick_best_sold_title":         ("titles.generator", "pick_best_sold_title"),
    "smart_truncate_title":         ("titles.generator", "smart_truncate_title"),
    "strip_brand_words":            ("titles.generator", "strip_brand_words"),
    "strip_process_descriptors":    ("titles.generator", "strip_process_descriptors"),
    "strip_sku_suffix":             ("titles.generator", "strip_sku_suffix"),
    "title_tokens":                 ("titles.generator", "title_tokens"),
    # titles.scraper
    "ebay_sold_search":             ("titles.scraper", "ebay_sold_search"),
    # demand.scraper
    "build_ebay_queries":              ("demand.scraper", "build_ebay_queries"),
    "compute_demand_from_browse_api":  ("demand.scraper", "compute_demand_from_browse_api"),
    "compute_demand_from_rss":         ("demand.scraper", "compute_demand_from_rss"),
    "compute_demand_from_sold_html":   ("demand.scraper", "compute_demand_from_sold_html"),
    "count_sold_item_cards":           ("demand.scraper", "count_sold_item_cards"),
    "ebay_sold_search_url":            ("demand.scraper", "ebay_sold_search_url"),
    "fetch_ebay_html":                 ("demand.scraper", "fetch_ebay_html"),
    "looks_like_ebay_block":           ("demand.scraper", "looks_like_ebay_block"),
    "parse_ebay_sold_prices_from_html":("demand.scraper", "parse_ebay_sold_prices_from_html"),
    "playwright_demand":               ("demand.scraper", "playwright_demand"),
    "playwright_sold_titles":          ("demand.scraper", "playwright_sold_titles"),
    # demand.scorer
    "compute_demand":         ("demand.scorer", "compute_demand"),
    "compute_demand_single":  ("demand.scorer", "compute_demand_single"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_REEXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module 'pricing' has no attribute {name!r}")
    module_name, attr = target
    import importlib
    module = importlib.import_module(module_name)
    value = getattr(module, attr)
    # Cache so subsequent lookups skip the importlib hop.
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(list(globals().keys()) + list(_LAZY_REEXPORTS.keys()))
