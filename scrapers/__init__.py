"""Scrapers module — thin router.

Detects supplier from URL and dispatches to the matching per-supplier module:
  - scrapers.walmart      → walmart.com
  - scrapers.amazon       → amazon.com / amzn.com
  - scrapers.alibaba      → alibaba.com / aliexpress.com
  - scrapers.etsy         → etsy.com
  - scrapers.silverpalace → silverpalaceinc.com (Shopify) + any /products/ URL

Shared HTTP plumbing, JSON-LD parsing, image extraction, UGC stripping, and
the universal-extractor fallback live in scrapers/core.py.
"""
from __future__ import annotations
from typing import Any
from urllib.parse import urlparse

from utils import normalize_whitespace
from images import finalize_image_urls, finalize_image_urls_with_debug
import html as html_lib
import re

from scrapers.core import (
    SimpleHTMLCollector,
    SUPPLIER_CACHE,
    SUPPLIER_CACHE_TTL_SECONDS,
    _detect_stock_status,
    _extract_h1_title,
    _extract_image_urls_from_html,
    _extract_image_urls_from_parser_links,
    _extract_images_from_json_ld,
    _extract_images_from_keyed_json,
    _extract_json_ld_objects,
    _extract_known_image_hosts,
    _extract_price_from_json_ld,
    _extract_stock_from_json_ld,
    _extract_url_slug_title,
    _extract_variations_from_json,
    _first_clean_text,
    _flatten_json_ld_products,
    _strip_html_tags,
    _strip_ugc_sections,
    _supplier_cache_get,
    _supplier_cache_set,
    _supplier_session,
    _text_is_garbage_title,
    fetch_text,
)
from scrapers import walmart as _walmart
from scrapers import amazon as _amazon
from scrapers import etsy as _etsy
from scrapers import silverpalace as _silverpalace
from scrapers import alibaba as _alibaba

# Re-export per-supplier helpers under their legacy private names so existing
# imports / tests keep working until callers migrate to the new modules.
_extract_walmart_data = _walmart.extract
_extract_variations_from_walmart = _walmart._extract_variations_from_walmart
_parse_walmart_variant_criteria = _walmart._parse_walmart_variant_criteria
_filter_swatch_images = _walmart._filter_swatch_images
_extract_amazon_data = _amazon.extract
_extract_etsy_data = _etsy.extract
_extract_etsy_data_from_html = _etsy._extract_from_html
_extract_variations_from_etsy = _etsy._extract_variations_from_etsy
_extract_silverpalace_data = _silverpalace.extract
_extract_alibaba_data = _alibaba.extract
shopify_extract = _silverpalace.shopify_extract
looks_like_shopify_product_url = _silverpalace.looks_like_shopify_product_url

_detect_stock_status_amazon = _amazon.detect_stock_status
_detect_stock_status_walmart = _walmart.detect_stock_status
_detect_stock_status_etsy = _etsy.detect_stock_status
_detect_stock_status_silverpalace = _silverpalace.detect_stock_status
_detect_stock_status_alibaba = _alibaba.detect_stock_status


# ---------------------------------------------------------------------------
# Site-specific dispatch
# ---------------------------------------------------------------------------

def _site_specific_extract(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    host = (urlparse(url).netloc or "").lower()
    if "walmart." in host:
        return _walmart.extract(url, html, parser)
    if "amazon." in host or "amzn." in host:
        return _amazon.extract(url, html, parser)
    if "etsy.com" in host:
        return _etsy.extract(url, html, parser)
    if "silverpalaceinc.com" in host or "silverpalace" in host:
        return _silverpalace.extract(url, html, parser)
    return {"title": "", "description": "", "supplierPrice": "N/A", "images": [], "inStock": True, "variations": []}


def fetch_html_for_monitor(url: str) -> tuple[str, str]:
    """Dispatch a monitor fetch to the matching supplier module.

    Returns ``(html, method)``. ``method`` is one of:
      - ``'ok'`` — real product HTML retrieved
      - ``'blocked'`` — bot-block stub or repeated failure
      - ``'etsy_blocked'`` — Etsy 403 (expected, no retry)
      - ``'alibaba_js_required'`` — Alibaba JS-rendered, can't HTTP-scrape
      - ``'error'`` — network error
      - ``'unsupported_host'`` — no supplier module owns this URL

    Each supplier module owns its own UA list, headers, retry policy, and
    knows what blocked vs. ok looks like for its own pages. The monitor
    loop is intentionally dumb — it just records the result.
    """
    host = (urlparse(url or "").netloc or "").lower()
    if "walmart." in host:
        return _walmart.fetch_for_monitor(url)
    if "amazon." in host or "amzn." in host:
        return _amazon.fetch_for_monitor(url)
    if "etsy.com" in host:
        return _etsy.fetch_for_monitor(url)
    if "silverpalaceinc.com" in host or "silverpalace" in host:
        return _silverpalace.fetch_for_monitor(url)
    if "alibaba.com" in host or "aliexpress.com" in host:
        return _alibaba.fetch_for_monitor(url)
    return "", "unsupported_host"


def detect_stock_status_for_monitor(url: str, html: str, variant_hint: str | None = None) -> str:
    """3-state stock detection for the monitor system.
    Returns: 'in_stock' | 'out_of_stock' | 'check_failed'
    RULE: Only flag out_of_stock if page was successfully read AND positively
    confirms unavailability. Innocent until proven guilty.

    ``variant_hint`` is currently honored by the Alibaba detector — it allows
    the monitor to check the specific variant being sold rather than overall
    product availability. Other suppliers ignore it today.
    """
    host = (urlparse(url or "").netloc or "").lower()
    if "amazon." in host or "amzn." in host:
        return _amazon.detect_stock_status(html)
    if "walmart." in host:
        return _walmart.detect_stock_status(html)
    if "etsy.com" in host:
        return _etsy.detect_stock_status(html)
    if "silverpalaceinc.com" in host or "silverpalace" in host:
        return _silverpalace.detect_stock_status(html)
    if "alibaba.com" in host or "aliexpress.com" in host:
        return _alibaba.detect_stock_status(html, variant_hint=variant_hint)

    # Generic fallback — only trust positive OOS signals
    if not html or len(html) < 5000:
        return "check_failed"
    text_lower = html.lower()
    if any(x in text_lower for x in ["captcha", "access denied", "robot check"]):
        return "check_failed"
    oos_patterns = [
        r"\bout[\s-]of[\s-]stock\b", r"\bsold[\s-]out\b", r"\bcurrently unavailable\b",
        r'"availability"\s*:\s*"outofstock"', r'"availability"\s*:\s*"https://schema\.org/outofstock"',
    ]
    for pat in oos_patterns:
        if re.search(pat, text_lower, re.IGNORECASE):
            return "out_of_stock"
    result = _detect_stock_status(html, SimpleHTMLCollector())
    if not result:
        return "check_failed"
    return "in_stock"


# ---------------------------------------------------------------------------
# Universal extractor — JSON-LD first, then site-specific, then fallbacks
# ---------------------------------------------------------------------------

def universal_extract(url: str, html: str) -> dict:
    host = (urlparse(url or "").netloc or "").lower()
    supplier_tag = (
        "amazon" if "amazon." in host else
        "walmart" if "walmart." in host else
        "etsy" if "etsy.com" in host else
        "alibaba" if "alibaba.com" in host else
        "silverpalace" if "silverpalace" in host else
        ""
    )
    if supplier_tag:
        html = _strip_ugc_sections(html, supplier=supplier_tag)

    parser = SimpleHTMLCollector()
    try:
        parser.feed(html or "")
    except Exception:
        pass

    json_ld_objects = _extract_json_ld_objects(html)
    product_nodes: list[dict[str, Any]] = []
    for obj in json_ld_objects:
        product_nodes.extend(_flatten_json_ld_products(obj))

    site_data = _site_specific_extract(url, html, parser)

    title = ""
    description = ""
    supplier_price = "N/A"
    images: list[str] = []
    in_stock = True
    variations: list[dict[str, Any]] = []
    image_debug: dict[str, Any] = {
        "rawSources": {"jsonLdImages": [], "siteImages": [], "metaImages": [], "htmlImages": [], "parserImages": []},
        "normalizedBySource": {"jsonLdImages": [], "siteImages": [], "metaImages": [], "htmlImages": [], "parserImages": []},
        "filteredOut": [],
        "finalImages": [],
    }

    for product in product_nodes:
        title = _first_clean_text(product.get("name"), product.get("headline")) or title
        if not description:
            description = normalize_whitespace(html_lib.unescape(str(product.get("description") or "")))
        if supplier_price == "N/A":
            supplier_price = _extract_price_from_json_ld(product)
        in_stock = _extract_stock_from_json_ld(product)
        if not images:
            image_debug["rawSources"]["jsonLdImages"] = _extract_images_from_json_ld(url, product)
            image_debug["normalizedBySource"]["jsonLdImages"], dbg = finalize_image_urls_with_debug(
                url, image_debug["rawSources"]["jsonLdImages"]
            )
            image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
            images = image_debug["normalizedBySource"]["jsonLdImages"]
        if not variations:
            variations = site_data.get("variations") or []
        if title and images:
            break

    if not title:
        title = _first_clean_text(
            site_data.get("title"),
            parser.meta.get("og:title"),
            parser.meta.get("twitter:title"),
            _extract_h1_title(html),
            parser.title.strip(),
        )
    if not description:
        description = normalize_whitespace(html_lib.unescape(
            site_data.get("description")
            or parser.meta.get("og:description")
            or parser.meta.get("description")
            or ""
        ))
    if supplier_price == "N/A":
        site_price = normalize_whitespace(str(site_data.get("supplierPrice") or ""))
        if re.fullmatch(r"\d+(?:\.\d+)?", site_price):
            supplier_price = site_price
    if supplier_price == "N/A":
        meta_price = normalize_whitespace(
            str(parser.meta.get("product:price:amount") or parser.meta.get("og:price:amount") or "")
        )
        if re.fullmatch(r"\d+(?:\.\d+)?", meta_price):
            supplier_price = meta_price
        else:
            m2 = re.search(r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?', html or "", flags=re.IGNORECASE)
            if not m2:
                m2 = re.search(r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)", html or "")
            if m2:
                supplier_price = m2.group(1)

    image_debug["rawSources"]["siteImages"] = [x for x in (site_data.get("images") or []) if isinstance(x, str) and x.strip()]
    image_debug["normalizedBySource"]["siteImages"], dbg = finalize_image_urls_with_debug(url, image_debug["rawSources"]["siteImages"])
    image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
    if image_debug["normalizedBySource"]["siteImages"]:
        images = finalize_image_urls(url, (images or []) + image_debug["normalizedBySource"]["siteImages"])

    if not images:
        meta_imgs = [parser.meta.get("og:image"), parser.meta.get("twitter:image")]
        image_debug["rawSources"]["metaImages"] = [x for x in meta_imgs if isinstance(x, str) and x.strip()]
        image_debug["normalizedBySource"]["metaImages"], dbg = finalize_image_urls_with_debug(url, image_debug["rawSources"]["metaImages"])
        image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
        images = image_debug["normalizedBySource"]["metaImages"]

    if not images:
        image_debug["rawSources"]["htmlImages"] = _extract_image_urls_from_html(url, html)
        image_debug["normalizedBySource"]["htmlImages"], dbg = finalize_image_urls_with_debug(url, image_debug["rawSources"]["htmlImages"])
        image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
        images = image_debug["normalizedBySource"]["htmlImages"]

    if not images:
        image_debug["rawSources"]["parserImages"] = list((parser.img_srcs or []) + (getattr(parser, "link_hrefs", None) or []))
        image_debug["normalizedBySource"]["parserImages"], dbg = finalize_image_urls_with_debug(url, image_debug["rawSources"]["parserImages"])
        image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
        images = image_debug["normalizedBySource"]["parserImages"]

    images = finalize_image_urls(url, images)
    image_debug["finalImages"] = list(images)

    if not variations:
        variations = _extract_variations_from_json(html)

    if not site_data.get("inStock", None) is False:
        in_stock = _detect_stock_status(html, parser)
    else:
        in_stock = False

    title = title or _extract_url_slug_title(url) or "Unknown Product"
    if _text_is_garbage_title(title):
        title = _extract_url_slug_title(url) or "Unknown Product"

    return {
        "title": title,
        "description": description if description else "No description found",
        "supplierPrice": supplier_price,
        "images": images,
        "imageDebug": image_debug,
        "inStock": in_stock,
        "variations": variations,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def extract_product_data(url: str) -> dict:
    """Entry point: detect supplier from URL and dispatch to the matching module."""
    url = (url or "").strip()
    host = (urlparse(url).netloc or "").lower()

    # Alibaba requires Playwright (JS-rendered)
    if "alibaba.com" in host or "aliexpress.com" in host:
        result = _alibaba.extract(url)
        if not result.get("imageDebug"):
            result["imageDebug"] = {}
        return result

    # Etsy blocks requests — use Playwright directly
    if "etsy.com" in host:
        parser = SimpleHTMLCollector()
        result = _etsy.extract(url, "", parser)
        result.setdefault("imageDebug", {})
        result["blocked"] = False
        return result

    # Walmart blocks desktop user agents — mobile UA + retry handled in walmart.py
    if "walmart." in host:
        result = _walmart.fetch_and_extract(url)
        if result is not None:
            return result
        # Fall through to generic fetch path if Walmart-specific path failed entirely.

    # Shopify product pages (including SilverPalace)
    if _silverpalace.looks_like_shopify_product_url(url):
        shop = _silverpalace.shopify_extract(url)
        if shop:
            if not shop.get("imageDebug"):
                shop["imageDebug"] = {}
            shop["blocked"] = False
            return shop

    # Generic fetch path — covers Amazon and any unsupported supplier.
    # If SCRAPER_API_KEY is set, fetch_text() automatically routes Amazon/Walmart
    # requests through ScraperAPI for bot detection bypass.
    is_amazon = "amazon." in host or "amzn." in host
    if is_amazon:
        from scrapers.core import _should_use_scraperapi
        if _should_use_scraperapi(url):
            print(f"[amazon] ScraperAPI routing for {url[:60]}", flush=True)
        else:
            print("[amazon] SCRAPER_API_KEY not set — direct fetch only (blocked from Replit IP)", flush=True)
    try:
        html = fetch_text(url)
        if is_amazon and html and len(html) > 80000:
            print(f"[amazon] ScraperAPI success — {len(html)} bytes", flush=True)
        elif is_amazon:
            print(f"[amazon] fetch returned {len(html or '')} bytes (likely blocked)", flush=True)
    except Exception as e:
        return {
            "title": "Fetch Failed",
            "description": str(e),
            "supplierPrice": "N/A",
            "images": [],
            "imageDebug": {},
            "inStock": False,
            "variations": [],
            "blocked": False,
        }

    # Detect bot-block pages and retry with Playwright for known JS-heavy sites
    _quick_parser = SimpleHTMLCollector()
    try:
        _quick_parser.feed(html[:8000])
    except Exception:
        pass
    _page_title = _quick_parser.title.strip() or ""

    walmart_blocked = "walmart." in host and _text_is_garbage_title(_page_title)
    amazon_blocked = ("amazon." in host or "amzn." in host) and (
        "api.fls.doubleclick" in html or _text_is_garbage_title(_page_title)
    )

    if walmart_blocked or amazon_blocked:
        try:
            from playwright.sync_api import sync_playwright
            import shutil
            with sync_playwright() as pw:
                chromium_path = (
                    shutil.which("chromium") or shutil.which("chromium-browser") or
                    shutil.which("google-chrome") or shutil.which("google-chrome-stable")
                )
                launch_kwargs: dict[str, Any] = {
                    "headless": True,
                    "args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                }
                if chromium_path:
                    launch_kwargs["executable_path"] = chromium_path
                browser = pw.chromium.launch(**launch_kwargs)
                ctx = browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800},
                    locale="en-US",
                )
                page = ctx.new_page()
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2000)
                    html = page.content()
                finally:
                    try:
                        page.close(); ctx.close(); browser.close()
                    except Exception:
                        pass
        except Exception:
            pass

    data = universal_extract(url, html)
    return {**data, "blocked": False}
