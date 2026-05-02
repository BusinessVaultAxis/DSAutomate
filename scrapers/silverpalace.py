"""SilverPalace supplier extraction (Shopify-based store).

This module owns ONE concern: pulling product data from silverpalaceinc.com.
SilverPalace runs on Shopify; the generic Shopify .js API extractor lives
here too since SilverPalace is the only Shopify supplier we currently use.
"""
from __future__ import annotations
import html as html_lib
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from utils import normalize_whitespace
from images import finalize_image_urls, normalize_img_url

from scrapers.core import (
    SimpleHTMLCollector,
    _detect_stock_status,
    _extract_h1_title,
    _extract_image_urls_from_html,
    _extract_variations_from_json,
    _first_clean_text,
    _strip_ugc_sections,
    fetch_text,
)


def _parse_variant_id_from_url(url: str) -> str:
    """Return the ?variant=ID query parameter, or '' if not present."""
    try:
        qs = parse_qs(urlparse(url or "").query)
        vid = (qs.get("variant") or [""])[0]
        return vid.strip()
    except Exception:
        return ""


def check_variant_stock(url: str) -> tuple[str, str]:
    """Look up one specific Shopify variant's stock via the .js endpoint.

    SilverPalace URLs encode the variant as ?variant=<id>. The .js endpoint
    returns every variant with an `available` flag; we match the ID directly
    — title substring matching is unreliable when two variants share a prefix
    (e.g. '7"' vs '7" GOLD').

    Returns:
        (status, variant_title) where status is one of 'in_stock',
        'out_of_stock', 'low_stock', 'check_failed'. variant_title is the
        human-readable variant name (e.g. '8"') that should be persisted to
        monitor_variant. Returns ('', '') if no variant ID is in the URL —
        caller should fall back to overall product stock.
    """
    variant_id = _parse_variant_id_from_url(url)
    if not variant_id:
        return "", ""

    try:
        base = (url or "").split("?")[0].rstrip("/")
        js_url = base + ".js"
        raw = fetch_text(js_url)
        data = json.loads(raw)
    except Exception:
        return "check_failed", ""

    variants = data.get("variants") or []
    try:
        target_id = int(variant_id)
    except ValueError:
        return "check_failed", ""

    matched = next((v for v in variants if int(v.get("id") or 0) == target_id), None)
    if not matched:
        return "check_failed", ""

    variant_title = str(matched.get("title") or "").strip()
    available = bool(matched.get("available", False))
    qty_raw = matched.get("inventory_quantity")
    try:
        qty = int(qty_raw) if qty_raw is not None else None
    except (TypeError, ValueError):
        qty = None

    if not available:
        return "out_of_stock", variant_title
    if qty is not None and 0 < qty <= 5:
        return "low_stock", variant_title
    return "in_stock", variant_title


def fetch_for_monitor(url: str) -> tuple[str, str]:
    """Lightweight fetch for the monitor loop.

    SilverPalace is a plain Shopify storefront that responds to direct HTTP
    requests with a desktop UA. Single attempt, no retry — Shopify is fast
    and rarely flaky.
    """
    try:
        html = fetch_text(url)
        if html and len(html) > 5000:
            return html, "ok"
        return "", "blocked"
    except Exception:
        return "", "error"


def detect_stock_status(html: str) -> str:
    """SilverPalace (Shopify) stock detection. Returns 'in_stock', 'out_of_stock', or 'check_failed'."""
    if not html or len(html) < 3000:
        return "check_failed"
    if re.search(r'"available"\s*:\s*true', html, re.IGNORECASE):
        low_stock_m = re.search(r'only\s+(\d+)\s+left', html, re.IGNORECASE)
        if low_stock_m:
            qty = int(low_stock_m.group(1))
            if qty <= 5:
                return "low_stock"
        return "in_stock"
    if re.search(r'"available"\s*:\s*false', html, re.IGNORECASE):
        return "out_of_stock"
    if re.search(r'add to cart', html.lower()):
        return "in_stock"
    return "check_failed"


def extract(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    """Named extractor for SilverPalace (Shopify-based). Does NOT recurse — the
    router calls the .js Shopify endpoint via shopify_extract first; if that
    fails we fall back to direct HTML scraping here.
    """
    title = _first_clean_text(
        _extract_h1_title(html),
        parser.meta.get("og:title"),
        parser.title.strip(),
    )
    description = normalize_whitespace(html_lib.unescape(
        parser.meta.get("og:description") or parser.meta.get("description") or ""
    ))
    price = "N/A"
    meta_price = parser.meta.get("product:price:amount") or parser.meta.get("og:price:amount") or ""
    if re.fullmatch(r"\d+(?:\.\d+)?", normalize_whitespace(meta_price)):
        price = normalize_whitespace(meta_price)
    else:
        for pattern in [r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?', r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)"]:
            m = re.search(pattern, html or "", re.IGNORECASE)
            if m:
                price = m.group(1)
                break

    # Strip review/UGC sections before image extraction — product images only
    product_html = _strip_ugc_sections(html, supplier="silverpalace")
    images = _extract_image_urls_from_html(url, product_html)
    in_stock = _detect_stock_status(html, parser)
    variations = _extract_variations_from_json(html)
    return {
        "title": title,
        "description": description,
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
        "inStock": in_stock,
        "variations": variations,
    }


# ---------------------------------------------------------------------------
# Shopify .js extractor (used by SilverPalace and any other Shopify store)
# ---------------------------------------------------------------------------

def looks_like_shopify_product_url(url: str) -> bool:
    return "/products/" in (url or "").lower()


def shopify_extract(url: str) -> dict | None:
    """Fetch and parse a Shopify product via the .js endpoint."""
    try:
        base = (url or "").split("?")[0].rstrip("/")
        js_url = base + ".js"
        html = fetch_text(js_url)
        data = json.loads(html)
    except Exception:
        return None

    title = normalize_whitespace(data.get("title") or "Unknown Product")
    body_html = data.get("body_html") or ""
    description = normalize_whitespace(re.sub(r"<[^>]+>", " ", body_html))

    supplier_price = "N/A"
    raw_variants = data.get("variants") or []
    variants_parsed: list[dict[str, Any]] = []

    if isinstance(raw_variants, list) and raw_variants:
        first = raw_variants[0]
        price_raw = first.get("price") or "N/A"
        try:
            price_val = float(str(price_raw).replace(",", ""))
            if price_val >= 100 and "." not in str(price_raw):
                price_val = price_val / 100.0
            supplier_price = f"{price_val:.2f}"
        except Exception:
            supplier_price = str(price_raw)

        for v in raw_variants[:30]:
            v_title = str(v.get("title") or "")
            if v_title.lower() in ("default title", ""):
                continue
            try:
                v_price = float(str(v.get("price") or 0).replace(",", ""))
                if v_price >= 100 and "." not in str(v.get("price", "")):
                    v_price /= 100.0
            except Exception:
                v_price = None
            avail = bool(v.get("available", True))
            opts: dict[str, str] = {}
            for key in ("option1", "option2", "option3"):
                val = v.get(key)
                if val and str(val).lower() not in ("", "none", "default", "default title"):
                    opts[key] = str(val)
            # Per-variant featured_image — Shopify includes this for color/shape variants
            var_imgs: list[str] = []
            fi = v.get("featured_image")
            if isinstance(fi, dict):
                fi_src = fi.get("src") or ""
                if fi_src:
                    var_imgs.append(normalize_img_url(url, fi_src))
            variants_parsed.append({
                "name": v_title,
                "price": v_price,
                "options": opts,
                "inStock": avail,
                "sku": str(v.get("sku") or ""),
                "images": var_imgs,
            })

    options: list[dict[str, Any]] = []
    for opt in (data.get("options") or []):
        if isinstance(opt, dict):
            opt_name = str(opt.get("name") or "")
            opt_vals = [str(v) for v in (opt.get("values") or []) if v]
            if opt_name and opt_vals:
                options.append({"name": opt_name, "values": opt_vals})

    # ── Image extraction: PRODUCT images only ────────────────────────────────
    # The Shopify .js endpoint returns ONLY official product media — review
    # photos and Q&A images live in a separate Shopify Reviews app and are
    # never included in /products/<handle>.js. All URLs should be on the
    # store's cdn.shopify.com (or merchant CDN). If you ever see a non-CDN
    # URL leak in here, audit the upstream Shopify Reviews integration.
    # Build image list — Shopify images endpoint includes variant_ids per image
    variant_id_to_images: dict[int, list[str]] = {}
    imgs: list[str] = []
    for im in data.get("images") or []:
        if isinstance(im, dict):
            src = im.get("src") or ""
            v_ids = im.get("variant_ids") or []
        else:
            src = str(im)
            v_ids = []
        if src:
            imgs.append(src)
            for vid in (v_ids or []):
                try:
                    variant_id_to_images.setdefault(int(vid), []).append(src)
                except Exception:
                    pass

    # Attach variant-specific images to each parsed variant
    for v_raw, v_parsed in zip(raw_variants[:30], variants_parsed):
        vid = v_raw.get("id")
        if vid and int(vid) in variant_id_to_images:
            v_imgs = [normalize_img_url(url, s) for s in variant_id_to_images[int(vid)] if s]
            if v_imgs:
                v_parsed["images"] = v_imgs

    in_stock = any(bool(v.get("available", True)) for v in raw_variants) if raw_variants else True

    return {
        "title": title,
        "description": description,
        "supplierPrice": supplier_price,
        "images": finalize_image_urls(url, imgs),
        "inStock": in_stock,
        "variations": variants_parsed,
        "options": options,
    }
