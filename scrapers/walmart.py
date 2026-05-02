"""Walmart supplier extraction.

This module owns ONE concern: pulling product data from walmart.com pages.
Includes mobile-UA fetch with retry, swatch image filtering, variantCriteria
parsing, and Walmart-specific stock detection.
"""
from __future__ import annotations
import html as html_lib
import json
import re
import time
import urllib.request as _ur
from typing import Any

from utils import normalize_whitespace
from images import finalize_image_urls

from scrapers.core import (
    SimpleHTMLCollector,
    _detect_stock_status,
    _extract_h1_title,
    _extract_image_urls_from_html,
    _extract_image_urls_from_parser_links,
    _extract_images_from_keyed_json,
    _extract_known_image_hosts,
    _first_clean_text,
    _strip_html_tags,
    _strip_ugc_sections,
    _text_is_garbage_title,
)


def _walmart_next_data(html: str) -> dict[str, Any] | None:
    """Return the parsed __NEXT_DATA__ JSON blob, or None."""
    m = re.search(
        r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html or "", re.DOTALL | re.IGNORECASE,
    )
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _walmart_product_node(next_data: dict[str, Any]) -> dict[str, Any] | None:
    """Walk __NEXT_DATA__ to the product object Walmart uses on PDP."""
    for path in (
        ["props", "pageProps", "initialData", "data", "product"],
        ["props", "pageProps", "product"],
    ):
        node: Any = next_data
        for key in path:
            if isinstance(node, dict):
                node = node.get(key)
            else:
                node = None
                break
        if isinstance(node, dict):
            return node
    return None


def _extract_walmart_price(html: str) -> str:
    """Extract Walmart's current selling price.

    Priority order (most reliable first):
      1. __NEXT_DATA__ → product.priceInfo.currentPrice.price
         (Walmart's authoritative buybox price; survives layout redesigns)
      2. itemprop="price" content="…"  (microdata)
      3. data-automation-id="buybox-price" / "product-price" element
      4. JSON keys (priceString, currentPrice.price, salePrice, etc.)
      5. "Now $X.XX" pattern in plain text
    Returns the bare numeric string ("39.99") or "N/A" if no signal found.
    """
    # 1) __NEXT_DATA__ priceInfo.currentPrice.price — the source of truth
    nd = _walmart_next_data(html)
    if nd:
        product = _walmart_product_node(nd)
        if product:
            price_info = product.get("priceInfo") or {}
            current = price_info.get("currentPrice") or {}
            for key in ("price", "priceString"):
                v = current.get(key)
                if v is not None:
                    s = re.sub(r"[^0-9.]", "", str(v))
                    if re.fullmatch(r"\d+(?:\.\d+)?", s):
                        return s
            # Some pages nest under priceInfo.linePriceDisplay or priceMap
            for nested_key in ("linePriceDisplay", "wasPrice"):
                nested = price_info.get(nested_key)
                if isinstance(nested, dict):
                    v = nested.get("price")
                    if v is not None:
                        s = re.sub(r"[^0-9.]", "", str(v))
                        if re.fullmatch(r"\d+(?:\.\d+)?", s):
                            return s

    # 2) itemprop="price" microdata
    itemprop_m = re.search(
        r'itemprop=["\']price["\'][^>]*content=["\']([0-9]+(?:\.[0-9]+)?)["\']',
        html or "", re.IGNORECASE,
    )
    if not itemprop_m:
        itemprop_m = re.search(
            r'content=["\']([0-9]+(?:\.[0-9]+)?)["\'][^>]*itemprop=["\']price["\']',
            html or "", re.IGNORECASE,
        )
    if itemprop_m:
        return itemprop_m.group(1)

    # 3) buybox-price / product-price DOM element
    bb_m = re.search(
        r'data-automation-id=["\']buybox-price["\'][^>]*>(.*?)</span>',
        html or "", re.IGNORECASE | re.DOTALL,
    )
    if not bb_m:
        bb_m = re.search(
            r'data-automation-id=["\']product-price["\'][^>]*>.*?\$\s*([0-9]+(?:\.[0-9]{2})?)',
            html or "", re.IGNORECASE | re.DOTALL,
        )
    if bb_m and bb_m.lastindex:
        raw = re.sub(r"<[^>]+>", "", bb_m.group(1))
        nm = re.search(r"([0-9]+(?:\.[0-9]{2})?)", raw)
        if nm:
            return nm.group(1)

    # 4) JSON key fallbacks
    for pattern in (
        r'"priceString"\s*:\s*"\$?([0-9,]{1,10}(?:\.[0-9]{2})?)"',
        r'"currentPrice"\s*:\s*\{[^\}]*"price"\s*:\s*(\d+(?:\.\d+)?)',
        r'"priceValue"\s*:\s*(\d+(?:\.\d+)?)',
        r'"finalPrice"\s*:\s*(\d+(?:\.\d+)?)',
        r'"salePrice"\s*:\s*(\d+(?:\.\d+)?)',
        r'"price"\s*:\s*\{[^}]*"amount"\s*:\s*"?(\d+(?:\.\d+)?)"?',
    ):
        m = re.search(pattern, html or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            raw = m.group(1).replace(",", "")
            if re.fullmatch(r"\d+(?:\.\d+)?", raw.strip()):
                return raw.strip()

    # 5) "Now $X.XX" plain text fallback
    now_m = re.search(r"Now\s*\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)", html or "", re.IGNORECASE)
    if now_m:
        return now_m.group(1)

    return "N/A"


# Walmart serves tiny solid-color squares for the color picker. These contain
# 'swatch' in the URL path and are useless as listing photos.
def _filter_swatch_images(images: list[str]) -> list[str]:
    filtered: list[str] = []
    for img in (images or []):
        low = (img or "").lower()
        if "swatch" in low:
            continue
        size_m = re.search(r"(?:odnHeight|odnWidth|h=|w=)(\d+)", low)
        if size_m and int(size_m.group(1)) < 100:
            continue
        filtered.append(img)
    return filtered if filtered else images


def _parse_walmart_variant_criteria(criteria: list) -> list[dict[str, Any]]:
    """Parse Walmart variantCriteria array into a flat variation list.

    Each element in criteria represents a variation dimension (Shape, Size,
    Color, etc.).  We generate all combinations so each variation has a unique
    name like 'Round / 1 Carat / White Gold' and carries its own stock status.
    """
    dimensions: list[tuple[str, list[tuple[str, bool]]]] = []
    for criterion in (criteria or []):
        if not isinstance(criterion, dict):
            continue
        dim_name = str(criterion.get("name") or criterion.get("id") or "").strip()
        if not dim_name:
            continue
        variant_list = criterion.get("variantList") or []
        values: list[tuple[str, bool]] = []
        for v in variant_list:
            if not isinstance(v, dict):
                continue
            val_name = str(v.get("name") or v.get("label") or "").strip()
            if not val_name:
                continue
            availability = str(v.get("availabilityStatus") or "IN_STOCK").upper()
            in_stock = "OUT" not in availability and availability != "UNAVAILABLE"
            values.append((val_name, in_stock))
        if values:
            dimensions.append((dim_name, values))

    if not dimensions:
        return []

    from itertools import product as _iproduct
    variations: list[dict[str, Any]] = []
    all_value_lists = [vals for _, vals in dimensions]
    for combo in _iproduct(*all_value_lists):
        if len(variations) >= 100:
            break
        name = " / ".join(v[0] for v in combo)
        options = {dimensions[i][0]: combo[i][0] for i in range(len(dimensions))}
        combo_in_stock = all(v[1] for v in combo)
        variations.append({
            "name": name,
            "options": options,
            "inStock": combo_in_stock,
            "price": None,
            "sku": "",
        })
    return variations


def _extract_variations_from_walmart(html: str) -> list[dict[str, Any]]:
    """Extract Walmart size/color variants from page JSON."""
    next_data_m = re.search(
        r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html or "", re.DOTALL | re.IGNORECASE
    )
    if next_data_m:
        try:
            nd = json.loads(next_data_m.group(1))
            product = None
            for path in [
                ["props", "pageProps", "initialData", "data", "product"],
                ["props", "pageProps", "product"],
            ]:
                node = nd
                for key in path:
                    if isinstance(node, dict):
                        node = node.get(key)
                    else:
                        node = None
                        break
                if isinstance(node, dict):
                    product = node
                    break
            if product:
                criteria = product.get("variantCriteria") or []
                if criteria:
                    result = _parse_walmart_variant_criteria(criteria)
                    if result:
                        return result
        except Exception:
            pass

    m = re.search(r'"variantCriteria"\s*:\s*(\[.*?\])', html or "", re.DOTALL | re.IGNORECASE)
    if m:
        try:
            criteria = json.loads(m.group(1))
            if criteria:
                result = _parse_walmart_variant_criteria(criteria)
                if result:
                    return result
        except Exception:
            pass

    variations: list[dict[str, Any]] = []
    for key in ["variants", "variantsGroupByDimension"]:
        m = re.search(rf'"{re.escape(key)}"\s*:\s*(\[.*?\])', html or "", re.DOTALL | re.IGNORECASE)
        if m:
            try:
                items = json.loads(m.group(1))
                for item in (items or [])[:50]:
                    if isinstance(item, dict):
                        name = (
                            item.get("name") or item.get("label") or
                            item.get("id") or item.get("variantKey") or ""
                        )
                        if name:
                            variations.append({"name": str(name), "options": {}, "inStock": True})
            except Exception:
                pass
            if variations:
                break
    return variations


def detect_stock_status(html: str) -> str:
    """Walmart-specific stock detection. Returns 'in_stock', 'out_of_stock', or 'check_failed'."""
    if not html or len(html) < 10000:
        return "check_failed"
    text_lower = html.lower()
    # "captcha" alone is too loose — it shows up in CSP headers that whitelist
    # www.recaptcha.net on real product pages. Rely on block-page phrases.
    if any(x in text_lower for x in ["robot or human", "are you a human", "access denied"]):
        return "check_failed"

    if re.search(r'"availability"\s*:\s*"https://schema\.org/instock"', html, re.IGNORECASE):
        return "in_stock"
    if re.search(r'"availability"\s*:\s*"https://schema\.org/outofstock"', html, re.IGNORECASE):
        return "out_of_stock"

    if re.search(r'"availabilityStatus"\s*:\s*"IN_STOCK"', html, re.IGNORECASE):
        return "in_stock"
    if re.search(r'"availabilityStatus"\s*:\s*"OUT_OF_STOCK"', html, re.IGNORECASE):
        return "out_of_stock"

    if re.search(r'add to cart', text_lower) and not re.search(r'add to cart.*disabled', text_lower):
        return "in_stock"

    return "check_failed"


def extract(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    """Walmart product extraction from HTML + parsed metadata."""
    title = _extract_h1_title(html)
    if not title:
        title = _first_clean_text(parser.meta.get("og:title"))

    description = ""
    about_m = re.search(r'"aboutThisItem"\s*:\s*"(.*?)"', html, re.IGNORECASE | re.DOTALL)
    if about_m:
        description = _strip_html_tags(html_lib.unescape(about_m.group(1).replace("\\n", "\n")))
    if not description:
        desc_m = re.search(r'"shortDescription"\s*:\s*"(.*?)"', html, re.IGNORECASE | re.DOTALL)
        if desc_m:
            description = _strip_html_tags(html_lib.unescape(desc_m.group(1)))
    if not description:
        description = normalize_whitespace(
            html_lib.unescape(parser.meta.get("og:description") or parser.meta.get("description") or "")
        )

    price = _extract_walmart_price(html)

    # ── Image extraction: PRODUCT images only ────────────────────────────────
    # Excludes (truncated by _strip_ugc_sections markers in scrapers/core.py):
    #   - data-testid="reviews-section"
    #   - data-testid="review-image"
    #   - .customer-review img
    #   - .ugc-image / .review-media
    # If you change image selectors here, update the markers in core.py too —
    # otherwise customer photos will leak back into the listing image set.
    product_html = _strip_ugc_sections(html, supplier="walmart")

    images: list[str] = []
    images.extend(_extract_images_from_keyed_json(url, product_html, ["imageInfo", "allImages", "thumbnailUrl", "image", "images"]))
    for img in _extract_known_image_hosts(url, product_html):
        low = img.lower()
        if "walmartimages.com" in low or "scene7.com" in low:
            images.append(img)
    if not images:
        for img in _extract_image_urls_from_html(url, product_html):
            if "walmartimages.com" in img.lower() or "scene7.com" in img.lower():
                images.append(img)
    if not images:
        images.extend(_extract_image_urls_from_parser_links(url, parser))
    if not images:
        images = _extract_image_urls_from_html(url, product_html)

    images = _filter_swatch_images(images)

    variations = _extract_variations_from_walmart(html)

    # A product is only truly out of stock if ALL of its variations are out of stock.
    if variations:
        any_in_stock = any(v.get("inStock", True) for v in variations)
        in_stock = any_in_stock
    else:
        in_stock = _detect_stock_status(html, parser)

    return {
        "title": title,
        "description": description,
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
        "inStock": in_stock,
        "variations": variations,
    }


# ---------------------------------------------------------------------------
# Walmart fetch (mobile UA + retries) — used by the scrapers router
# ---------------------------------------------------------------------------

_WALMART_UA_LIST = [
    # Mobile iOS — best bypass rate
    (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    # Android Chrome
    (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/112.0.0.0 Mobile Safari/537.36"
    ),
    # Desktop Chrome as final fallback
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
]


def _walmart_request(url: str, ua: str) -> str:
    """Single Walmart fetch with the given UA. Returns raw HTML or "" on failure."""
    req = _ur.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.walmart.com/",
    })
    try:
        resp = _ur.urlopen(req, timeout=25)
        return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def _fetch_html_with_retry(url: str) -> str:
    """Fetch a Walmart product page via ScraperAPI, then direct UA retry.

    Real Walmart product pages are 300KB+. Bot-block intermediates are ~15KB.
    ScraperAPI renders JS with retry on transient 5xx; falls back to direct
    UA rotation when the key is missing or every ScraperAPI attempt fails.
    """
    import os as _os
    from scrapers.core import fetch_with_scraperapi
    if _os.environ.get("SCRAPER_API_KEY"):
        # Walmart requires premium=true (residential proxy) on ScraperAPI.
        # render=false keeps credit cost at 10/req and still returns the
        # full __NEXT_DATA__ payload needed for stock + variant detection.
        html, _method = fetch_with_scraperapi(url, render=False, premium=True)
        if html and len(html) > 50000:
            return html
        if html:
            print(f"[walmart] ScraperAPI short response ({len(html)} bytes), trying direct", flush=True)
    else:
        print("[walmart] SCRAPER_API_KEY not set — direct fetch only (blocked from Replit IP)", flush=True)
    for attempt, ua in enumerate(_WALMART_UA_LIST):
        html = _walmart_request(url, ua)
        if len(html) > 50000:
            return html
        if attempt < len(_WALMART_UA_LIST) - 1:
            time.sleep(2)
    return ""


def fetch_for_monitor(url: str) -> tuple[str, str]:
    """Lightweight fetch used by the monitor loop.

    Returns ``(html, method)`` where method is ``'ok'`` if real product HTML
    was retrieved, ``'blocked'`` if every UA returned a bot-block stub, or
    ``'error'`` if no fetch attempt completed.
    """
    html = _fetch_html_with_retry(url)
    if html:
        return html, "ok"
    return "", "blocked"


def fetch_and_extract(url: str) -> dict[str, Any] | None:
    """Fetch + parse a Walmart URL via ScraperAPI, then direct UA retry.

    Returns None if every attempt was a bot-block stub.
    """
    import os as _os
    from scrapers.core import fetch_with_scraperapi

    if _os.environ.get("SCRAPER_API_KEY"):
        html, _method = fetch_with_scraperapi(url, render=False, premium=True)
        if html and len(html) > 50000:
            parser = SimpleHTMLCollector()
            try:
                parser.feed(html)
            except Exception:
                pass
            data = extract(url, html, parser)
            data.setdefault("imageDebug", {})
            data["blocked"] = False
            return data
        if html:
            print(f"[walmart] ScraperAPI short response ({len(html)} bytes), trying direct", flush=True)
    else:
        print("[walmart] SCRAPER_API_KEY not set — direct fetch only (blocked from Replit IP)", flush=True)

    # Direct UA rotation fallback
    for attempt, ua in enumerate(_WALMART_UA_LIST):
        html = _walmart_request(url, ua)
        if len(html) <= 50000:
            if attempt < len(_WALMART_UA_LIST) - 1:
                time.sleep(2)
            continue
        parser = SimpleHTMLCollector()
        try:
            parser.feed(html)
        except Exception:
            pass
        data = extract(url, html, parser)
        if (not data.get("title") or not data.get("images")) and attempt < len(_WALMART_UA_LIST) - 1:
            time.sleep(2)
            continue
        data.setdefault("imageDebug", {})
        data["blocked"] = False
        return data
    return None
