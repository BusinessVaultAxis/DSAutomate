"""Amazon supplier extraction.

This module owns ONE concern: pulling product data from amazon.com pages.
Includes color→images mapping for variation image awareness, plus Amazon-
specific stock detection targeting the #availability span.
"""
from __future__ import annotations
import html as html_lib
import json
import re
import urllib.error as _uerr
import urllib.request as _ur
from typing import Any

from utils import normalize_whitespace
from images import finalize_image_urls, normalize_img_url

from scrapers.core import (
    SimpleHTMLCollector,
    _detect_stock_status,
    _extract_image_urls_from_html,
    _extract_images_from_keyed_json,
    _extract_known_image_hosts,
    _first_clean_text,
    _strip_html_tags,
    _strip_ugc_sections,
)


# Amazon accepts both desktop and mobile UAs but rotates IP-level blocks
# aggressively. Mobile UA tends to win when desktop is throttled.
_AMAZON_UA_LIST = [
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
]


def fetch_for_monitor(url: str) -> tuple[str, str]:
    """Lightweight fetch for the monitor loop.

    Returns ``(html, method)`` where method is ``'ok'``, ``'blocked'`` (bot
    detection page or 4xx) or ``'error'`` (network failure).  Real Amazon
    product pages are 200KB+; bot stubs are tiny.

    Tries ScraperAPI first if configured, then falls back to direct UA rotation.
    """
    import os as _os
    from scrapers.core import fetch_with_scraperapi
    if _os.environ.get("SCRAPER_API_KEY"):
        html, _method = fetch_with_scraperapi(url)
        if html and len(html) > 80000 and "api.fls.doubleclick" not in html.lower()[:5000]:
            return html, "ok"
    for ua in _AMAZON_UA_LIST:
        try:
            req = _ur.Request(url, headers={
                "User-Agent": ua,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://www.amazon.com/",
            })
            resp = _ur.urlopen(req, timeout=20)
            html = resp.read().decode("utf-8", errors="replace")
            if len(html) > 80000 and "api.fls.doubleclick" not in html.lower()[:5000]:
                return html, "ok"
        except _uerr.HTTPError as e:
            if 400 <= e.code < 500:
                return "", "blocked"
            continue
        except Exception:
            continue
    return "", "blocked"


def detect_stock_status(html: str) -> str:
    """Amazon-specific stock detection. Target the primary-availability-message
    span inside #availability — the canonical in-stock/OOS label.
    Returns 'in_stock', 'out_of_stock', or 'check_failed'.
    """
    if not html or len(html) < 10000:
        return "check_failed"
    text_lower = html.lower()
    if any(x in text_lower for x in ["captcha", "robot check", "api.fls.doubleclick", "access denied"]):
        return "check_failed"

    # Primary signal: the span with class primary-availability-message.
    # Amazon renders both in-stock and OOS text here on desktop and mobile.
    prim_m = re.search(
        r'<span[^>]*primary-availability-message[^>]*>(.*?)</span>',
        html, re.IGNORECASE | re.DOTALL,
    )
    if prim_m:
        avail_text = normalize_whitespace(re.sub(r"<[^>]+>", " ", prim_m.group(1))).lower()
        if "in stock" in avail_text:
            return "in_stock"
        if "currently unavailable" in avail_text or "out of stock" in avail_text or "temporarily out of stock" in avail_text:
            return "out_of_stock"
        if "only" in avail_text and "left in stock" in avail_text:
            return "low_stock"

    # Secondary signal: the availability color-coded span class.
    for m in re.finditer(
        r'<span[^>]*a-color-(?:success|state|price)[^>]*>([^<]+)</span>',
        html, re.IGNORECASE,
    ):
        label = normalize_whitespace(m.group(1)).lower()
        if "in stock" in label:
            return "in_stock"
        if "currently unavailable" in label or "out of stock" in label:
            return "out_of_stock"

    if re.search(r'"availability"\s*:\s*"https://schema\.org/instock"', html, re.IGNORECASE):
        return "in_stock"
    if re.search(r'"availability"\s*:\s*"https://schema\.org/outofstock"', html, re.IGNORECASE):
        return "out_of_stock"

    return "check_failed"


def extract(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    """Amazon product extraction from HTML + parsed metadata."""
    title = ""
    for pattern in [
        r"<span[^>]*id=[\"']productTitle[\"'][^>]*>(.*?)</span>",
        r"<span[^>]*id=[\"']ebooksProductTitle[\"'][^>]*>(.*?)</span>",
        r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)[\"']",
    ]:
        m = re.search(pattern, html or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            title = _first_clean_text(_strip_html_tags(m.group(1)))
            if title:
                break

    description = ""
    bullets_m = re.search(
        r'<div[^>]*id=["\']feature-bullets["\'][^>]*>(.*?)</div>\s*</div>',
        html or "", re.IGNORECASE | re.DOTALL
    )
    if bullets_m:
        bullets_html = bullets_m.group(1)
        bullets = re.findall(r'<span[^>]*class="[^"]*a-list-item[^"]*"[^>]*>(.*?)</span>', bullets_html, re.DOTALL | re.IGNORECASE)
        if bullets:
            description = "\n".join(_strip_html_tags(b) for b in bullets if _strip_html_tags(b).strip())
    if not description:
        description = normalize_whitespace(
            html_lib.unescape(parser.meta.get("og:description") or parser.meta.get("description") or "")
        )

    price = "N/A"
    core_m = re.search(
        r'id=["\']corePriceDisplay_desktop_feature_div["\'][^>]*>.*?'
        r'class="[^"]*a-price-whole[^"]*"[^>]*>([0-9,]+).*?'
        r'class="[^"]*a-price-fraction[^"]*"[^>]*>([0-9]{2})',
        html or "", re.IGNORECASE | re.DOTALL
    )
    if core_m:
        price = f"{core_m.group(1).replace(',', '')}.{core_m.group(2)}"
    if price == "N/A":
        wp_m = re.search(
            r'class="[^"]*a-price-whole[^"]*"[^>]*>([0-9,]+)[^<]*</span>'
            r'.*?class="[^"]*a-price-fraction[^"]*"[^>]*>([0-9]{2})',
            html or "", re.IGNORECASE | re.DOTALL
        )
        if wp_m:
            price = f"{wp_m.group(1).replace(',', '')}.{wp_m.group(2)}"
    if price == "N/A":
        for pattern in [
            r'"priceToPay"[^\{]*\{[^\}]*"priceAmount"\s*:\s*(\d+(?:\.\d+)?)',
            r'"displayPrice"\s*:\s*"\$?([0-9]{1,6}(?:\.[0-9]{2})?)"',
            r'<span[^>]*class="[^"]*a-price-whole[^"]*"[^>]*>([0-9,]+)',
            r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)",
        ]:
            m = re.search(pattern, html or "", flags=re.IGNORECASE | re.DOTALL)
            if m:
                price = m.group(1).replace(",", "")
                break

    # ── Image extraction: PRODUCT images only ────────────────────────────────
    # Excludes (truncated by _strip_ugc_sections markers in scrapers/core.py):
    #   - #customer-reviews / #customer-reviews-content
    #   - .cr-lightbox-image / .review-image-container
    #   - [data-hook="review"] / [data-hook="review-image-tile"]
    #   - #ask-a-question / #qa-section / #ask-btf-container
    # Sources we DO read: #imageBlockThumbs, #altImages, #imgTagWrapperId,
    # data-a-dynamic-image, colorImages JSON. If the supplier ever returns
    # review photos in the main image set, audit the truncate markers in
    # scrapers/core.py before relaxing the filters here.
    product_html = _strip_ugc_sections(html, supplier="amazon")

    images: list[str] = []
    images.extend(_extract_images_from_keyed_json(url, product_html, ["hiRes", "large", "mainUrl", "thumb", "image", "images"]))
    for img in _extract_known_image_hosts(url, product_html):
        low = img.lower()
        if "m.media-amazon.com" in low or "images-amazon.com" in low or "ssl-images-amazon" in low:
            images.append(img)
    if not images:
        for img in _extract_image_urls_from_html(url, product_html):
            low = img.lower()
            if "m.media-amazon.com" in low or "images-amazon.com" in low or "ssl-images-amazon" in low:
                images.append(img)
    if not images:
        m = re.search(r'data-a-dynamic-image=["\'](\{.*?\})["\']', product_html, flags=re.IGNORECASE | re.DOTALL)
        if m:
            try:
                blob = html_lib.unescape(m.group(1))
                js = json.loads(blob)
                if isinstance(js, dict):
                    images = [normalize_img_url(url, str(k)) for k in js.keys()]
            except Exception:
                pass

    in_stock = _detect_stock_status(html, parser)

    # Amazon variations (color/size) with per-variant image awareness.
    # Color→images map lives in "colorImages" or "imagesByColor" JSON.
    color_images: dict[str, list[str]] = {}
    for key in ["colorImages", "imagesByColor"]:
        ci_m = re.search(rf'"{re.escape(key)}"\s*:\s*(\{{.*?\}})', html or "", re.DOTALL | re.IGNORECASE)
        if ci_m:
            try:
                ci_data = json.loads(ci_m.group(1))
                for color_name, img_list in (ci_data or {}).items():
                    if isinstance(img_list, list):
                        color_imgs = []
                        for img_obj in img_list:
                            if isinstance(img_obj, dict):
                                src = img_obj.get("hiRes") or img_obj.get("large") or img_obj.get("thumb") or ""
                            else:
                                src = str(img_obj)
                            if src:
                                color_imgs.append(normalize_img_url(url, src))
                        if color_imgs:
                            color_images[color_name.lower()] = color_imgs
            except Exception:
                pass
            break

    variations: list[dict[str, Any]] = []
    dim_m = re.search(
        r'"dimensionValuesDisplayData"\s*:\s*(\{.*?\})',
        html or "", re.DOTALL | re.IGNORECASE
    )
    if dim_m:
        try:
            dim_data = json.loads(dim_m.group(1))
            for asin, vals in (dim_data or {}).items():
                if isinstance(vals, list):
                    label = " / ".join(str(v) for v in vals if v)
                    if label:
                        var_imgs: list[str] = []
                        label_lower = label.lower()
                        for color_key, imgs in color_images.items():
                            if color_key in label_lower or label_lower in color_key:
                                var_imgs = imgs
                                break
                        variations.append({
                            "name": label,
                            "sku": asin,
                            "options": {},
                            "inStock": True,
                            "images": var_imgs,
                        })
        except Exception:
            pass

    return {
        "title": title,
        "description": description,
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
        "inStock": in_stock,
        "variations": variations,
    }
