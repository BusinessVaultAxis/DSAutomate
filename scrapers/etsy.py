"""Etsy supplier extraction.

This module owns ONE concern: pulling product data from etsy.com pages.
Etsy aggressively blocks plain HTTP requests, so we render the page with
Playwright when no usable HTML has already been fetched.
"""
from __future__ import annotations
import html as html_lib
import json
import re
from typing import Any

from utils import normalize_whitespace
from images import finalize_image_urls

from scrapers.core import (
    SimpleHTMLCollector,
    _detect_stock_status,
    _extract_h1_title,
    _extract_image_urls_from_html,
    _extract_images_from_keyed_json,
    _extract_json_ld_objects,
    _extract_known_image_hosts,
    _flatten_json_ld_products,
    _strip_html_tags,
    _strip_ugc_sections,
)


def fetch_for_monitor(url: str) -> tuple[str, str]:
    """Fetch Etsy product page for monitor stock checks.

    ScraperAPI residential IPs bypass Etsy's bot detection when configured;
    otherwise we fall back to Playwright.
    """
    import os as _os
    if _os.environ.get("SCRAPER_API_KEY"):
        from scrapers.core import fetch_with_scraperapi
        html, _method = fetch_with_scraperapi(url)
        if html:
            return html, "ok"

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
                "args": ["--no-sandbox", "--disable-dev-shm-usage"],
            }
            if chromium_path:
                launch_kwargs["executable_path"] = chromium_path
            browser = pw.chromium.launch(**launch_kwargs)
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
                viewport={"width": 1280, "height": 800},
                locale="en-US",
            )
            page = ctx.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                html = page.content()
            finally:
                try:
                    page.close(); ctx.close(); browser.close()
                except Exception:
                    pass
        if html and len(html) > 5000:
            print(f"[etsy] fetch ok for {url[:60]}", flush=True)
            return html, "ok"
        print(f"[etsy] fetch blocked for {url[:60]}", flush=True)
        return "", "blocked"
    except Exception:
        print(f"[etsy] fetch blocked for {url[:60]}", flush=True)
        return "", "blocked"


def detect_stock_status(html: str) -> str:
    """Etsy-specific stock detection. Returns 'in_stock', 'out_of_stock', or 'check_failed'."""
    if not html or len(html) < 5000:
        return "check_failed"
    text_lower = html.lower()
    # "captcha" substring is a false positive on real pages (CSP references
    # www.recaptcha.net). Only trust concrete block-page signals.
    if "access denied" in text_lower:
        return "check_failed"

    # JSON-LD availability — handle both raw "/" and escaped "\/" slashes.
    if re.search(r'"availability"\s*:\s*"https:(?:\\?/){2}schema\.org(?:\\?/)instock"', html, re.IGNORECASE):
        low_stock_m = re.search(r'only\s+(\d+)\s+left', html, re.IGNORECASE)
        if low_stock_m:
            qty = int(low_stock_m.group(1))
            if qty <= 5:
                return "low_stock"
        return "in_stock"
    if re.search(r'"availability"\s*:\s*"https:(?:\\?/){2}schema\.org(?:\\?/)outofstock"', html, re.IGNORECASE):
        return "out_of_stock"
    if re.search(r'"sold_out"\s*:\s*true', html, re.IGNORECASE):
        return "out_of_stock"
    if re.search(r'"sold_out"\s*:\s*false', html, re.IGNORECASE):
        return "in_stock"
    if re.search(r'add to cart', text_lower):
        return "in_stock"

    return "check_failed"


def _extract_variations_from_etsy(html: str) -> list[dict[str, Any]]:
    """Extract Etsy listing variations."""
    variations: list[dict[str, Any]] = []
    m = re.search(r'"variations"\s*:\s*(\[.*?\])', html or "", re.DOTALL | re.IGNORECASE)
    if m:
        try:
            items = json.loads(m.group(1))
            for item in (items or [])[:30]:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("formatted_name") or item.get("property_name") or "")
                values = item.get("values_on_property") or item.get("values") or []
                for val in (values or [])[:20]:
                    val_name = str(
                        (val.get("formatted_value") if isinstance(val, dict) else val) or ""
                    )
                    if val_name:
                        variations.append({"name": f"{name}: {val_name}", "options": {name: val_name}})
        except Exception:
            pass
    return variations


def _extract_from_html(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    """Parse Etsy product data from already-fetched HTML."""
    title = ""
    for src in (parser.meta.get("og:title"), _extract_h1_title(html)):
        cand = normalize_whitespace(html_lib.unescape(src or ""))
        if cand:
            title = cand
            break
    # Strip " - shop name" suffix common on Etsy og:title
    title = re.sub(r"\s*-\s*[^-]{5,40}$", "", title or "").strip()

    description = normalize_whitespace(
        html_lib.unescape(parser.meta.get("og:description") or parser.meta.get("description") or "")
    )
    json_ld_objs = _extract_json_ld_objects(html)
    for obj in json_ld_objs:
        for prod in _flatten_json_ld_products(obj):
            if prod.get("description"):
                description = _strip_html_tags(str(prod["description"]))
                break

    price = "N/A"
    meta_price = parser.meta.get("product:price:amount") or parser.meta.get("og:price:amount") or ""
    if re.fullmatch(r"\d+(?:\.\d+)?", normalize_whitespace(meta_price)):
        price = normalize_whitespace(meta_price)
    else:
        for pattern in [
            r'"salePrice"\s*:\s*(\d+(?:\.\d+)?)',
            r'"price"\s*:\s*(\d+(?:\.\d+)?)',
            r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)",
        ]:
            m = re.search(pattern, html or "", re.IGNORECASE)
            if m:
                price = m.group(1)
                break

    # ── Image extraction: PRODUCT images only ────────────────────────────────
    # Excludes (truncated by _strip_ugc_sections markers in scrapers/core.py):
    #   - #reviews / [data-region="review"]
    #   - .review-image / .listing-review img
    #   - .review-photo-carousel img
    # Sources we DO read: [data-listing-carousel] img, .wt-media-card-large
    # img, .listing-page-image-carousel img — official seller media only.
    product_html = _strip_ugc_sections(html, supplier="etsy")

    images: list[str] = []
    for img in _extract_known_image_hosts(url, product_html):
        if "etsystatic.com" in img.lower():
            images.append(img)
    if not images:
        images = _extract_images_from_keyed_json(url, product_html, ["fullxfull", "570xN", "listing_image", "images"])
    if not images:
        images = _extract_image_urls_from_html(url, product_html)
    etsy_images = [img for img in images if "etsystatic.com" in img.lower()]
    if etsy_images:
        images = etsy_images

    in_stock = _detect_stock_status(html, parser)
    variations = _extract_variations_from_etsy(html)

    return {
        "title": title,
        "description": description,
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
        "inStock": in_stock,
        "variations": variations,
    }


def extract(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    """Named extractor for Etsy — ScraperAPI-first, Playwright fallback."""
    if html and len(html) > 5000 and "etsy" in html.lower():
        return _extract_from_html(url, html, parser)

    import os as _os
    if _os.environ.get("SCRAPER_API_KEY"):
        from scrapers.core import fetch_with_scraperapi
        scraped_html, _method = fetch_with_scraperapi(url)
        if scraped_html and len(scraped_html) > 5000:
            parser2 = SimpleHTMLCollector()
            try:
                parser2.feed(scraped_html)
            except Exception:
                pass
            return _extract_from_html(url, scraped_html, parser2)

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
                "args": ["--no-sandbox", "--disable-dev-shm-usage"],
            }
            if chromium_path:
                launch_kwargs["executable_path"] = chromium_path
            browser = pw.chromium.launch(**launch_kwargs)
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
                viewport={"width": 1280, "height": 800},
                locale="en-US",
            )
            page = ctx.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                html = page.content()
            finally:
                try:
                    page.close(); ctx.close(); browser.close()
                except Exception:
                    pass
    except Exception as e:
        return {"title": "Etsy (fetch blocked)", "description": str(e)[:200], "supplierPrice": "N/A", "images": [], "inStock": True, "variations": []}

    parser2 = SimpleHTMLCollector()
    try:
        parser2.feed(html)
    except Exception:
        pass
    return _extract_from_html(url, html, parser2)
