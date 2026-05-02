"""Alibaba supplier extraction.

This module owns ONE concern: pulling product data from alibaba.com pages.
Alibaba is fully JS-rendered, so we use Playwright as the primary fetch and
fall back to plain requests if Playwright is unavailable.
"""
from __future__ import annotations
import html as html_lib
import re
from typing import Any

from utils import normalize_whitespace
from images import finalize_image_urls, normalize_img_url

from scrapers.core import (
    SimpleHTMLCollector,
    _detect_stock_status,
    _extract_h1_title,
    _extract_image_urls_from_html,
    _extract_variations_from_json,
    _first_clean_text,
    fetch_text,
)


def _is_captcha_page(html: str) -> bool:
    """Return True if the HTML is an Alibaba CAPTCHA challenge, not product content."""
    if not html:
        return True
    # CAPTCHA pages have nocaptcha scripts and nc_app_key but no product data
    has_captcha_markers = ("nocaptcha" in html or "nc_app_key" in html)
    has_product_data = any(
        kw in html for kw in ("minOrderQty", "offer-price", "product-title", "Start Order")
    )
    return has_captcha_markers and not has_product_data


def _is_product_page(html: str) -> bool:
    """Return True only when html contains confirmed Alibaba product detail signals.

    Stricter than ``not _is_captcha_page``: requires POSITIVE evidence of a
    product detail page rather than just absence of captcha markers. Promo /
    bulk-pricing pages, search results, and login walls all lack the
    product-specific JSON blobs and CTA strings, so they fail this check —
    which keeps the monitor's price parser from latching onto stray numbers
    on those pages.

    Requires at least TWO of:
      * ``skuInventory``  — variant stock JSON
      * ``skuAttrs``      — variant attribute JSON
      * ``skuInfoMap``    — variant combo mapping
      * ``minOrderQty``   — B2B product signal
      * ``Start Order``   — purchase CTA
      * ``product-title`` — product page marker
    """
    if not html or len(html) < 5000:
        return False
    signals = ("skuInventory", "skuAttrs", "skuInfoMap", "minOrderQty", "Start Order", "product-title")
    return sum(1 for s in signals if s in html) >= 2


def fetch_for_monitor(url: str) -> tuple[str, str]:
    """Fetch Alibaba product page for monitor stock checks.

    Alibaba aggressively blocks automated access with CAPTCHA challenges.
    ScraperAPI residential IPs bypass the block when configured; otherwise
    we fall back to Playwright. When a CAPTCHA is detected we return the
    HTML with method "captcha" so detect_stock_status() can handle it
    appropriately for B2B wholesale listings.
    """
    import os as _os
    if _os.environ.get("SCRAPER_API_KEY"):
        from scrapers.core import fetch_with_scraperapi
        # render=true + premium=true is required: standard render returns
        # promo/bulk-pricing pages without variant JSON, and the price parser
        # then grabs a stray bulk-tier number. Premium residential routing
        # returns the real product detail HTML with skuInventory / skuAttrs /
        # skuInfoMap, which variant-level stock detection depends on.
        html, _method = fetch_with_scraperapi(url, render=True, premium=True)
        if html:
            if _is_captcha_page(html):
                print(f"[alibaba] scraperapi captcha for {url[:60]}", flush=True)
                return html, "captcha"
            return html, "ok"

    try:
        from playwright.sync_api import sync_playwright
        import shutil
        with sync_playwright() as pw:
            chromium_path = (
                shutil.which("chromium") or
                shutil.which("chromium-browser") or
                shutil.which("google-chrome") or
                shutil.which("google-chrome-stable")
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
                    page.close()
                    ctx.close()
                    browser.close()
                except Exception:
                    pass
        if not html or len(html) < 5000:
            print(f"[alibaba] fetch blocked for {url[:60]}", flush=True)
            return "", "blocked"
        if _is_captcha_page(html):
            print(f"[alibaba] fetch captcha for {url[:60]}", flush=True)
            return html, "captcha"
        print(f"[alibaba] fetch ok for {url[:60]}", flush=True)
        return html, "ok"
    except Exception as e:
        print(f"[alibaba] fetch blocked for {url[:60]}", flush=True)
        return "", "blocked"


def _extract_balanced_json(html: str, key: str) -> str:
    """Return the `"<key>": {...}` or `"<key>": [...]` blob with matched braces.

    The rendered Alibaba page embeds several JSON objects back-to-back inside
    a larger script; a plain non-greedy regex either under-reads or runs past
    the closing brace. This walks brace/bracket depth from the key's opener
    to its matching close, so we get exactly one object/array.
    """
    m = re.search(rf'"{re.escape(key)}"\s*:\s*([\{{\[])', html or "")
    if not m:
        return ""
    start = m.end() - 1
    open_c = html[start]
    close_c = "}" if open_c == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(html)):
        c = html[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return html[m.start():i + 1]
    return ""


def _extract_variant_entries(html: str) -> list[dict[str, Any]]:
    """Pull per-variant (label, qty, price) entries from a rendered Alibaba product page.

    The rendered page embeds three linked JSON blobs:
      * ``skuAttrs``     — attributes and their value objects (``id`` + ``name``)
      * ``skuInfoMap``   — "<attrId>:<valueId>[;<attrId>:<valueId>]" → ``{id, price, dollarPrice, ...}``
      * ``skuInventory`` — ``<skuId>`` → ``warehouseInventoryList[].inventoryCount``

    We walk skuInfoMap once, translate each composite key to a human label via
    skuAttrs, and pair the SKU's total inventory from skuInventory and the
    per-variant price from the same skuInfoMap entry. ``price`` is ``None``
    when the entry has no parseable price field — the monitor never uses
    that as a cost write.
    """
    entries: list[dict[str, Any]] = []
    if not html:
        return entries

    # 1) attr-value id → human label (e.g. 3331116 → "Gold")
    #    Attribute-level ids (like 191288010 → "Color") get captured too, but
    #    they only appear on the left of ':' in skuInfoMap keys — we pull
    #    label IDs from the right side only, so the extras are inert.
    value_labels: dict[str, str] = {}
    attrs_blob = _extract_balanced_json(html, "skuAttrs")
    if attrs_blob:
        # ids can be negative (e.g. -11, -12) on products whose variants were
        # migrated from an older catalog system.
        for m in re.finditer(
            r'"id"\s*:\s*(-?\d+)[^{}]*?"name"\s*:\s*"([^"]{1,100})"',
            attrs_blob,
        ):
            value_labels[m.group(1)] = m.group(2).strip()

    # 2) sku_id → qty (sum across warehouses; present stock wherever it ships from)
    sku_qty: dict[str, int] = {}
    inv_blob = _extract_balanced_json(html, "skuInventory")
    if inv_blob:
        for m in re.finditer(
            r'"(\d{6,})"\s*:\s*\{\s*"warehouseInventoryList"\s*:\s*(\[[^\[\]]*\])',
            inv_blob,
        ):
            sku_id = m.group(1)
            total = 0
            for qm in re.finditer(r'"inventoryCount"\s*:\s*(\d+)', m.group(2)):
                total += int(qm.group(1))
            sku_qty[sku_id] = total
    if not sku_qty:
        # repoSkuInventory → skuMap is a flatter alternate shape on some pages
        map_blob = _extract_balanced_json(html, "skuMap")
        if map_blob:
            for m in re.finditer(
                r'"(\d{6,})"\s*:\s*\{[^{}]*?"inventoryCount"\s*:\s*(\d+)',
                map_blob,
            ):
                sku_qty[m.group(1)] = int(m.group(2))

    # 3) join via skuInfoMap: key encodes the attr-value combination, value has the sku id and price
    info_blob = _extract_balanced_json(html, "skuInfoMap")
    if not info_blob or not sku_qty or not value_labels:
        return entries

    # Capture the entire entry body so price can appear in any order relative to id.
    for m in re.finditer(
        r'"((?:-?\d+:-?\d+;)+)"\s*:\s*\{([^{}]*)\}',
        info_blob,
    ):
        combo_key = m.group(1)
        body = m.group(2)
        id_m = re.search(r'"id"\s*:\s*(\d+)', body)
        if not id_m:
            continue
        sku_id = id_m.group(1)
        qty = sku_qty.get(sku_id)
        if qty is None:
            continue
        # Per-variant price lives next to id in the same entry. Prefer ``dollarPrice``
        # (always USD) over ``price`` (matches the seller's chosen currency, but
        # for our US-warehouse moissanite suppliers the two are equal).
        price: float | None = None
        p_m = re.search(r'"(?:dollarPrice|price)"\s*:\s*([\d.]+)', body)
        if p_m:
            try:
                price = float(p_m.group(1))
            except ValueError:
                price = None
        value_ids = re.findall(r":(-?\d+)", combo_key)
        label = " ".join(
            value_labels[vid] for vid in value_ids if vid in value_labels
        ).strip()
        if label:
            entries.append({"label": label, "qty": qty, "price": price})

    return entries


def _tokenize_variant_hint(variant_hint: str) -> list[str]:
    """Break a hint like "4mm 7 Inch Silver" or "US 6 Silver" into match tokens, strongest first.

    Size/spec tokens (mm/inch/ct, and ring-size "US N") are the most
    discriminating, so they come first. Color/metal/shape words are weaker —
    many variants share them — but they're all we have for hints without a size.
    """
    if not variant_hint:
        return []
    h = variant_hint.lower()
    tokens: list[str] = []
    # Size & spec tokens (highest signal)
    for m in re.finditer(r"\d+(?:\.\d+)?\s*(?:mm|cm|inch|in|ct)\b", h):
        tokens.append(m.group(0).strip())
    # Ring-size tokens (same signal class as mm/inch) — Alibaba labels them "US N"
    for m in re.finditer(r"\bus\s*\d{1,2}(?:\.\d)?\b", h):
        tok = re.sub(r"\s+", " ", m.group(0)).strip()
        if tok not in tokens:
            tokens.append(tok)
    # Color/metal/shape tokens (fallback signal)
    for word in re.findall(
        r"\b(silver|gold|rose|yellow|white|black|square|round|cross|cuban|halo)\b",
        h,
    ):
        if word not in tokens:
            tokens.append(word)
    return tokens


def check_variant_stock(html: str, variant_hint: str) -> tuple[str, float | None]:
    """Return ``(status, price)`` for the Alibaba variant matching ``variant_hint``.

    ``variant_hint`` is a size/spec/color fragment extracted from the eBay
    listing title (e.g. "7.5mm", "3mm 7 Inch", "Silver"). We match the
    strongest token against variant labels in the page JSON, then fall back
    to weaker tokens. An ``Only N pieces left`` text signal produces
    ``low_stock`` on its own (with price ``None`` since no specific variant
    is selected).

    Thresholds: qty > 10 → in_stock, 1-10 → low_stock, 0 → out_of_stock.

    ``price`` is the matched variant's per-unit price from the page JSON, or
    ``None`` when no variant matches or the JSON has no price field. The
    monitor uses this directly as ``last_cost`` rather than scanning the
    page for stray money numbers.

    Returns ``('', None)`` when no variant data is present (e.g. CAPTCHA
    page) — caller falls back to overall product stock detection.
    """
    if not html:
        return "", None

    # "Only N pieces left" — surfaces regardless of variant matching
    only_left = re.search(r"only\s+(\d+)\s+piece", html, re.IGNORECASE)
    only_left_qty: int | None = int(only_left.group(1)) if only_left else None

    entries = _extract_variant_entries(html)
    if entries and variant_hint:
        for token in _tokenize_variant_hint(variant_hint):
            matched = next((e for e in entries if token in e["label"].lower()), None)
            if matched:
                qty = matched["qty"]
                price = matched.get("price")
                if qty == 0:
                    return "out_of_stock", price
                if qty <= 10:
                    return "low_stock", price
                return "in_stock", price

    if only_left_qty is not None:
        if only_left_qty == 0:
            return "out_of_stock", None
        if only_left_qty <= 10:
            return "low_stock", None
        return "in_stock", None

    return "", None


def detect_stock_status(html: str, variant_hint: str | None = None) -> str:
    """Alibaba stock detection. Returns 'in_stock', 'out_of_stock', 'low_stock', or 'check_failed'.

    Alibaba is a B2B wholesale marketplace where listings are factory-direct
    supply with MOQs (minimum order quantities). Unlike retail sites, Alibaba
    listings represent ongoing factory production capacity — they don't "sell out"
    in the retail sense. When a CAPTCHA blocks real page content, we default to
    in_stock because the listing existing on alibaba.com means the factory is
    still accepting orders.

    If we DO get real page content (past the CAPTCHA) and a ``variant_hint`` is
    supplied, we first attempt variant-specific stock detection; falling back
    to overall product signals when the variant isn't found.
    """
    if not html or len(html) < 5000:
        return "check_failed"

    if variant_hint:
        variant_result, _variant_price = check_variant_stock(html, variant_hint)
        if variant_result:
            return variant_result

    # If we got real product data, check actual stock signals
    qty_m = re.search(r'"availableQuantity"\s*:\s*(\d+)', html, re.IGNORECASE)
    if qty_m:
        qty = int(qty_m.group(1))
        if qty == 0:
            return "out_of_stock"
        if qty <= 10:
            return "low_stock"
        return "in_stock"
    if re.search(r'"availability"\s*:\s*"https://schema\.org/instock"', html, re.IGNORECASE):
        return "in_stock"
    if re.search(r'"availability"\s*:\s*"https://schema\.org/outofstock"', html, re.IGNORECASE):
        return "out_of_stock"
    if re.search(r'"minOrderQty"\s*:\s*\d+', html):
        return "in_stock"

    # CAPTCHA page: no product data available, but the listing URL resolved
    # successfully (HTTP 200). On Alibaba's B2B platform this means the factory
    # listing is still active and accepting orders.
    if _is_captcha_page(html):
        return "in_stock"

    # Full product page present (non-captcha) but JS-only stock data is missing
    # from the initial HTML — when core product markers exist, the factory
    # listing is active on B2B, so treat as in_stock by default.
    has_product_markers = any(
        kw in html for kw in ("product-title", "Start Order", "minOrderQty", "offer-price")
    )
    if has_product_markers:
        return "in_stock"

    return "check_failed"


def _extract_from_html(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    """Parse Alibaba product data from already-fetched HTML."""
    title = _first_clean_text(
        _extract_h1_title(html),
        parser.meta.get("og:title"),
        parser.title.strip(),
    )

    description = normalize_whitespace(
        html_lib.unescape(parser.meta.get("og:description") or parser.meta.get("description") or "")
    )

    price = "N/A"
    for pattern in [
        r'"minPrice"\s*:\s*(\d+(?:\.\d+)?)',
        r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?',
        r'\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)\s*-',
        r'\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)',
    ]:
        m = re.search(pattern, html or "", re.IGNORECASE)
        if m:
            price = m.group(1)
            break

    images: list[str] = []
    for m in re.finditer(r'https?://[^"\'<>\s]+alicdn\.com[^"\'<>\s]*(?:jpg|jpeg|png|webp)[^"\'<>\s]*', html, re.IGNORECASE):
        raw = m.group(0).replace("\\/", "/")
        img = normalize_img_url(url, raw)
        if img:
            images.append(img)
    if not images:
        images = _extract_image_urls_from_html(url, html)

    in_stock = _detect_stock_status(html, parser)
    variations = _extract_variations_from_json(html)

    return {
        "title": title or "Unknown Product",
        "description": description or "No description found",
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
        "inStock": in_stock,
        "variations": variations,
        "blocked": False,
    }


def extract(url: str) -> dict[str, Any]:
    """Alibaba extractor — ScraperAPI-first, Playwright fallback, requests last."""
    import os as _os
    html = ""

    if _os.environ.get("SCRAPER_API_KEY"):
        from scrapers.core import fetch_with_scraperapi
        # Alibaba's render=true endpoint 500s (needs premium). render=false
        # still returns the product HTML with skuProps JSON intact.
        scraped_html, _method = fetch_with_scraperapi(url, render=False)
        if scraped_html and not _is_captcha_page(scraped_html):
            html = scraped_html

    if not html:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                import shutil
                chromium_path = (
                    shutil.which("chromium") or
                    shutil.which("chromium-browser") or
                    shutil.which("google-chrome") or
                    shutil.which("google-chrome-stable")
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
                        page.close()
                        ctx.close()
                        browser.close()
                    except Exception:
                        pass
        except Exception:
            try:
                html = fetch_text(url)
            except Exception as e:
                return {
                    "title": "Fetch Failed",
                    "description": str(e),
                    "supplierPrice": "N/A",
                    "images": [],
                    "inStock": True,
                    "variations": [],
                    "blocked": True,
                }

    parser = SimpleHTMLCollector()
    try:
        parser.feed(html)
    except Exception:
        pass

    return _extract_from_html(url, html, parser)
