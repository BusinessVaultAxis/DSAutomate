"""
DSAutomate — eBay Listing Automator
Flask application entry point.

Kept here (too complex or sensitive to move):
  /api/analyze              — scrape + analyze supplier URLs
  /api/ebay/callback        — OAuth callback

All other routes live in routes/ modules.
"""
from __future__ import annotations

import os
import re
import threading
import datetime as _dt
from typing import Any

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass

import requests
from flask import Flask, request, jsonify, Response
from flask_cors import CORS

import random
import time

from db import (
    save_product,
    load_all_products,
    load_product,
    delete_product as db_delete_product,
    save_published_listing,
    upsert_monitor,
    load_monitor_rows,
    update_monitor_check,
    update_monitor_url,
    clear_monitor_alert,
    set_monitor_ebay_listing_id,
    set_monitor_variant,
    get_next_sku,
    get_sku_prefix_for_type,
)
from images import collect_image_urls, MAX_IMAGES, remove_bg_from_url
from scrapers import extract_product_data
from ebay import (
    _EBAY_DEFAULT_STORE,
    _ebay_auth_base,
    _ebay_decode_auth_code,
    _ebay_default_store,
    _ebay_exchange_user_code,
    _ebay_marketplace_id,
    _ebay_request,
    _ebay_runame,
    _get_connected_store_tokens,
    _get_ebay_scope_token,
    _get_ebay_user_access_token,
    _load_ebay_user_tokens,
    _normalize_browse_titles,
    _save_connected_store_tokens,
    browse_active_titles,
    get_business_policies,
    get_orders,
    get_ad_campaigns,
    get_ads_for_campaign,
    update_ad_rate,
    update_campaign,
    create_campaign_with_ad,
    get_active_listings_trading_api,
    get_all_offers,
    set_listing_custom_label,
    update_offer_price,
    update_offer_quantity,
    end_listing,
    auto_categorize,
    get_category_suggestions,
    publish_product_to_ebay,
    upload_image_to_ebay,
    get_seller_summary,
)
from pricing import (
    DEFAULT_SHIPPING_COST,
    CAT_OTHER,
    EBAY_FEE_RATE,
    EBAY_FEE_FIXED,
    EBAY_PROMOTED_DEFAULT_RATE,
    baseline_title_and_price,
    choose_ebay_title_and_price,
    choose_seo_title,
    compute_demand,
    compute_price_breakdown,
    generate_listing_description,
    generate_seo_queries,
    infer_brand,
    infer_color,
    infer_connectivity,
    infer_type_and_category,
    min_price_for_profit_margin,
    money2,
    parse_price_to_float,
    playwright_sold_titles,
    smart_truncate_title,
    strip_brand_words,
    strip_sku_suffix,
)

# Shared state — single source of truth for all route modules
from routes import context

# ---------------------------------------------------------------------------
# Flask setup
# ---------------------------------------------------------------------------

app = Flask(__name__)
CORS(app)

# ---------------------------------------------------------------------------
# In-memory product store (seeded from SQLite on startup)
# ---------------------------------------------------------------------------


def _seed_from_db() -> None:
    """Load persisted products into memory at startup.

    Also resets any 'Running' or bare 'Pending' SEO/demand states that were
    left over from a previous server session whose background threads no longer
    exist — otherwise the frontend polls indefinitely waiting for them to finish.
    """
    try:
        stored = load_all_products()
        for p in stored:
            seo = (p.get("seoTitleStatus") or "").lower()
            if seo in ("running", "pending"):
                p["seoTitleStatus"] = "Error"
            demand = (p.get("demandScore") or "").lower()
            if demand == "pending":
                p["demandScore"] = "Pending"  # keep as Pending — user can re-analyze
        with context.PRODUCTS_LOCK:
            context.PRODUCTS[:] = stored
    except Exception:
        pass


_seed_from_db()


# ---------------------------------------------------------------------------
# Stock & price monitoring — background thread, checks every 6 hours
# ---------------------------------------------------------------------------


def _supplier_name_for(host: str) -> str:
    """Return a short supplier tag used for monitor log lines."""
    if "etsy.com" in host:
        return "etsy"
    if "walmart." in host:
        return "walmart"
    if "amazon." in host or "amzn." in host:
        return "amazon"
    if "silverpalaceinc" in host or "silverpalace" in host:
        return "silverpalace"
    if "alibaba.com" in host or "aliexpress.com" in host:
        return "alibaba"
    return "unknown"


def _parse_price_from_monitor_html(url: str, html: str, prev_cost: float | None = None) -> float | None:
    """Cheap, HTML-only price parse for the monitor (no extra HTTP fetch).

    ``prev_cost`` is used only by the Alibaba branch to sanity-check candidate
    prices against the previously-observed cost — a rendered page can contain
    a dozen money numbers (sample pricing, ad rotators, volume tiers) and a
    first-match regex sometimes grabs one that's wrong by 10-100x. Other
    suppliers don't need this because their scrapers already target a
    specific selector.
    """
    import logging
    from pricing import parse_price_to_float
    from scrapers.core import SimpleHTMLCollector
    from urllib.parse import urlparse as _urlparse
    host = (_urlparse(url or "").netloc or "").lower()
    parser = SimpleHTMLCollector()
    try:
        parser.feed(html or "")
    except Exception:
        pass
    try:
        if "walmart." in host:
            from scrapers import walmart
            data = walmart.extract(url, html, parser)
        elif "amazon." in host or "amzn." in host:
            from scrapers import amazon
            data = amazon.extract(url, html, parser)
        elif "silverpalaceinc" in host or "silverpalace" in host:
            from scrapers import silverpalace
            data = silverpalace.extract(url, html, parser)
        elif "alibaba.com" in host or "aliexpress.com" in host:
            log = logging.getLogger("monitor")
            patterns = [
                r'"minPrice"\s*:\s*"?(\d+(?:\.\d+)?)"?',
                r'"formattedPrice"\s*:\s*"([^"]+)"',
                r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?',
                r'\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)',
            ]
            candidates: list[float] = []
            for pat in patterns:
                for _m in re.finditer(pat, html or "", re.IGNORECASE):
                    val = parse_price_to_float(_m.group(1))
                    if val is None:
                        continue
                    if val < 0.10:
                        log.info("Alibaba price reject (<$0.10): %s from %s", val, pat[:30])
                        continue
                    if prev_cost and prev_cost > 0:
                        if val > prev_cost * 10:
                            log.info(
                                "Alibaba price reject (>10x prev $%.2f): %s",
                                prev_cost, val,
                            )
                            continue
                        if val < prev_cost * 0.1:
                            log.info(
                                "Alibaba price reject (<0.1x prev $%.2f): %s",
                                prev_cost, val,
                            )
                            continue
                    candidates.append(val)
            if not candidates:
                return None
            return min(candidates)
        elif "etsy.com" in host:
            for pat in [r'"price"\s*:\s*\{[^}]*"amount"\s*:\s*"?(\d+(?:\.\d+)?)"?', r'\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)']:
                _m = re.search(pat, html or "", re.IGNORECASE)
                if _m:
                    return parse_price_to_float(_m.group(1))
            return None
        else:
            return None
    except Exception:
        return None
    return parse_price_to_float(str(data.get("supplierPrice") or ""))


_ALIBABA_SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*mm|\d+(?:\.\d+)?\s*(?:inch|in)\b)",
    re.IGNORECASE,
)
_ALIBABA_METAL_SHAPE_RE = re.compile(
    r"\b(silver|gold|rose|yellow|white|black|square|round|cross|cuban|halo)\b",
    re.IGNORECASE,
)


def _extract_alibaba_variant_hint(text: str) -> str:
    """Pull variant-identifying tokens out of any listing text (title, or title+description).

    Alibaba variants are distinguished by physical size first (e.g. "7.5mm",
    "3mm 7 Inch", or ring "US 6") and, when size isn't in the text, by
    metal/color/shape (e.g. "Silver", "White Gold", "Square"). Size tokens
    are the strongest signal so they lead. Order within the returned string
    drives match priority in ``check_variant_stock``.

    Ring sizes are extracted only when "ring" or "band" appears in the text,
    so that "Size 7 Inch" on a bracelet doesn't produce a bogus ring-size
    token. They're normalized to Alibaba's label format ("US 6").

    "CT" (carat) is deliberately excluded — it describes stone weight, not
    a per-variant attribute, so every variant on the same product shares it.
    """
    if not text:
        return ""
    tokens: list[str] = []
    seen: set[str] = set()

    # Ring size (high signal) — requires ring/band context to disambiguate from
    # non-ring uses of "size" (e.g. "Size 7 Inch" for bracelets).
    if re.search(r"\b(?:ring|band)\b", text, re.IGNORECASE):
        ring_size_patterns = (
            re.compile(r"\bus\s*(?:size)?\s*:?\s*(\d{1,2}(?:\.\d)?)\b(?!\s*(?:mm|cm|inch|in))", re.IGNORECASE),
            re.compile(r"\b(?:ring\s+)?size\s*:?\s*(\d{1,2}(?:\.\d)?)\b(?!\s*(?:mm|cm|inch|in))", re.IGNORECASE),
        )
        for pat in ring_size_patterns:
            for m in pat.finditer(text):
                try:
                    n = float(m.group(1))
                except ValueError:
                    continue
                if not (1 <= n <= 15):
                    continue
                norm = str(int(n)) if n.is_integer() else m.group(1)
                token = f"US {norm}"
                key = token.lower()
                if key not in seen:
                    seen.add(key)
                    tokens.append(token)

    for m in _ALIBABA_SIZE_RE.findall(text):
        token = re.sub(r"\s+", " ", m).strip()
        key = token.lower()
        if key and key not in seen:
            seen.add(key)
            tokens.append(token)

    if not tokens:
        # Fall back to metal/color/shape only when no size present — otherwise
        # size carries enough signal and extra words dilute matching.
        for m in _ALIBABA_METAL_SHAPE_RE.findall(text):
            key = m.lower()
            if key not in seen:
                seen.add(key)
                tokens.append(m.title() if key in {"silver","gold","rose","yellow","white","black"} else m.title())

    return " ".join(tokens)


def _build_sku_info_map() -> dict[str, dict[str, str]]:
    """SKU → {title, description}. Used to seed monitor_variant for Alibaba SKUs.

    Description is included so generic SEO titles (which strip size/metal tokens)
    still have a fallback source for variant-matching hints.
    """
    try:
        offers = get_all_offers()
    except Exception:
        return {}
    m: dict[str, dict[str, str]] = {}
    for o in offers or []:
        sku = str(o.get("sku") or "").strip()
        title = str(o.get("title") or "").strip()
        description = str(o.get("listingDescription") or o.get("description") or "").strip()
        if sku and title and sku not in m:
            m[sku] = {"title": title, "description": description}
    return m


def _run_monitor_check() -> None:
    """Check each monitored SKU for price/stock changes."""
    import logging
    import math
    from urllib.parse import urlparse as _urlparse
    from scrapers import detect_stock_status_for_monitor, fetch_html_for_monitor
    from scrapers import silverpalace as _silverpalace_mod
    from scrapers import alibaba as _alibaba_mod

    log = logging.getLogger("monitor")
    rows = load_monitor_rows()
    now = time.time()
    sku_info = _build_sku_info_map()

    for idx, row in enumerate(rows):
        if idx > 0:
            time.sleep(random.uniform(3, 5))

        sku = row["sku"]
        url = row["supplier_url"]
        margin = float(row["margin_rate"] or 0.35)
        prev_cost = float(row["last_cost"] or 0)
        host = (_urlparse(url).netloc or "").lower()
        supplier = _supplier_name_for(host)
        stored_variant = (row.get("monitor_variant") or "").strip()

        try:
            html, fetch_method = fetch_html_for_monitor(url)

            if fetch_method not in ("ok", "captcha") or not html:
                log.warning("Monitor [%s] %s fetch failed: %s", supplier, sku, fetch_method)
                update_monitor_check(
                    sku=sku,
                    last_checked=now,
                    last_cost=prev_cost,
                    last_status="check_failed",
                    alert_type=None,
                    alert_message=None,
                )
                continue

            stock_result: str = ""
            variant_price: float | None = None
            if "silverpalaceinc.com" in url or "silverpalace" in host:
                variant_status, variant_title = _silverpalace_mod.check_variant_stock(url)
                if variant_status:
                    stock_result = variant_status
                    if variant_title and variant_title != stored_variant:
                        try:
                            set_monitor_variant(sku, variant_title)
                            stored_variant = variant_title
                        except Exception as e:
                            log.warning("Monitor [%s] %s set_monitor_variant failed: %s", supplier, sku, e)
                    log.info(
                        "Monitor [%s] %s variant=%r stock=%s",
                        supplier, sku, variant_title or stored_variant, stock_result,
                    )
                else:
                    stock_result = detect_stock_status_for_monitor(url, html)
                    log.info("Monitor [%s] %s stock=%s (no variant id in url)", supplier, sku, stock_result)

            elif "alibaba.com" in host or "aliexpress.com" in host:
                hint = stored_variant
                if not hint:
                    info = sku_info.get(sku) or {}
                    combined = f"{info.get('title', '')} {info.get('description', '')}".strip()
                    hint = _extract_alibaba_variant_hint(combined)
                    if hint:
                        try:
                            set_monitor_variant(sku, hint)
                            stored_variant = hint
                        except Exception as e:
                            log.warning("Monitor [%s] %s set_monitor_variant failed: %s", supplier, sku, e)
                # Pull the per-variant status AND price from the same JSON pass so
                # the monitor's last_cost is the matched variant's price, not the
                # min() of every money number on the page.
                variant_status, variant_price = _alibaba_mod.check_variant_stock(html, hint or "")
                if variant_status:
                    # Variant matched — use the confirmed result
                    stock_result = variant_status
                else:
                    # No variant match — run fallback detection
                    fallback = detect_stock_status_for_monitor(url, html, variant_hint=hint or None)
                    prev_status = (row.get("last_status") or "").strip()
                    if (fallback == "in_stock"
                            and prev_status in ("low_stock", "out_of_stock")):
                        # Fallback only found generic in_stock signal.
                        # Previous status was a confirmed specific signal.
                        # Preserve it rather than overwriting with a weaker
                        # fallback — the supplier page is still live, the
                        # variant JSON just didn't parse this fetch.
                        log.info(
                            "Monitor [%s] %s variant parse miss — "
                            "preserving prev status %r over fallback in_stock",
                            supplier, sku, prev_status,
                        )
                        stock_result = prev_status
                    else:
                        stock_result = fallback
                log.info(
                    "Monitor [%s] %s variant=%r stock=%s price=%s",
                    supplier, sku, hint, stock_result, variant_price,
                )

            else:
                stock_result = detect_stock_status_for_monitor(url, html)
                log.info("Monitor [%s] %s stock=%s", supplier, sku, stock_result)

            is_alibaba_host = "alibaba.com" in host or "aliexpress.com" in host
            if is_alibaba_host:
                # Variant price from skuInfoMap is authoritative — never fall back
                # to the page-wide number scan. Bulk-tier numbers ($1, $2, $20)
                # live alongside the real per-variant cost, and min() always
                # picks the wrong one.
                if variant_price is not None and variant_price > 5.0:
                    new_cost = variant_price
                    if (
                        prev_cost > 10
                        and abs(new_cost - prev_cost) / prev_cost > 0.80
                    ):
                        log.warning(
                            "Monitor [%s] %s Alibaba variant price delta >80%% "
                            "($%.2f → $%.2f) — rejecting, preserving prev cost",
                            supplier, sku, prev_cost, new_cost,
                        )
                        new_cost = None
                else:
                    log.info(
                        "Monitor [%s] %s Alibaba variant price unavailable — "
                        "preserving prev cost $%.2f",
                        supplier, sku, prev_cost,
                    )
                    new_cost = None
            else:
                new_cost = _parse_price_from_monitor_html(url, html, prev_cost=prev_cost)

            alert_type: str | None = None
            alert_msg: str | None = None

            if stock_result == "out_of_stock":
                alert_type = "out_of_stock"
                alert_msg = f"Supplier confirms OUT OF STOCK for {sku} — {url}"
                log.warning(alert_msg)
            elif stock_result == "low_stock":
                alert_type = "low_stock"
                alert_msg = f"LOW STOCK warning for {sku} — check supplier before next order"
                log.info(alert_msg)
            elif stock_result == "in_stock" and new_cost is not None and prev_cost:
                pct_change = abs(new_cost - prev_cost) / prev_cost
                if pct_change > 0.05:
                    denom = 1.0 - margin
                    new_list_99 = math.floor(new_cost / denom) + 0.99
                    direction = "UP" if new_cost > prev_cost else "DOWN"
                    alert_type = "price_change"
                    alert_msg = (
                        f"Cost {direction}: ${prev_cost:.2f} → ${new_cost:.2f} "
                        f"for {sku}. Suggested new list price: ${new_list_99:.2f} "
                        f"(margin {margin*100:.0f}%)"
                    )
                    log.info(alert_msg)

            update_monitor_check(
                sku=sku,
                last_checked=now,
                last_cost=new_cost if new_cost is not None else prev_cost,
                last_status=stock_result,
                alert_type=alert_type,
                alert_message=alert_msg,
            )
        except Exception as exc:
            log.warning("Monitor [%s] %s error: %s", supplier, sku, exc)


def _monitor_loop() -> None:
    """Background loop: interval and on/off read from settings each pass."""
    import logging
    from routes.diagnostics import _load_settings
    log = logging.getLogger("monitor")
    time.sleep(60)
    while True:
        try:
            settings = _load_settings()
        except Exception as exc:
            log.warning("Monitor loop: could not load settings: %s", exc)
            settings = {}

        if not bool(settings.get("monitoring_enabled", True)):
            log.info("Monitor loop: monitoring disabled, skipping run")
            time.sleep(60)
            continue

        try:
            log.info("Running stock/price monitor check...")
            _run_monitor_check()
            log.info("Monitor check complete.")
        except Exception as exc:
            log.warning("Monitor loop error: %s", exc)

        try:
            interval = int(float(settings.get("monitor_interval_hours", 24))) * 3600
        except (ValueError, TypeError):
            interval = 24 * 3600
        if interval < 60:
            interval = 60
        time.sleep(interval)


def _seed_monitor() -> None:
    """Seed monitor table from MONITOR_SEED — the canonical source of truth.

    Supplier URLs and eBay listing IDs are hardcoded per SKU. Every startup
    reconciles the live DB back to these values so bindings survive rebuilds
    and cannot drift via fuzzy matching.
    """
    existing = {r["sku"]: r for r in load_monitor_rows()}
    for row in context.MONITOR_SEED:
        sku = row["sku"]
        if sku not in existing:
            upsert_monitor(
                sku=sku,
                supplier_url=row["url"],
                last_cost=round(row["cost"], 2),
                margin_rate=row["margin"],
                list_price=row["list"],
            )
        else:
            stored_url = existing[sku].get("supplier_url") or ""
            if stored_url != row["url"]:
                update_monitor_url(sku, row["url"])

        hardcoded_id = row.get("ebay_listing_id") or ""
        if hardcoded_id:
            stored_id = (existing.get(sku) or {}).get("ebay_listing_id") or ""
            if stored_id != hardcoded_id:
                set_monitor_ebay_listing_id(sku, hardcoded_id)


def _start_monitor() -> None:
    _seed_monitor()
    t = threading.Thread(target=_monitor_loop, daemon=True, name="monitor")
    t.start()


# Make _run_monitor_check available to routes/monitor.py
context.run_monitor_check = _run_monitor_check


def _predownload_bg_model() -> None:
    """Pre-download isnet-general-use at startup so Remove BG requests
    never trigger a model download causing a timeout crash."""
    try:
        from rembg import new_session as _ns
        # rembg stores models in .u2net under the user data dir
        alt_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".local", "share", ".u2net", "isnet-general-use.onnx")
        path = os.path.expanduser("~/.u2net/isnet-general-use.onnx")
        if not os.path.exists(path) and not os.path.exists(alt_path):
            print("[startup] Downloading isnet-general-use (~170MB)...", flush=True)
            _ns("isnet-general-use")
            print("[startup] isnet-general-use ready", flush=True)
        else:
            print("[startup] isnet-general-use already downloaded", flush=True)
    except Exception as e:
        print(f"[startup] BG model pre-download failed: {e}", flush=True)


_predownload_bg_model()
_start_monitor()


# ---------------------------------------------------------------------------
# Product state helpers — called from background threads
# ---------------------------------------------------------------------------

def to_frontend_product(url: str, extracted: dict) -> dict:
    """Build the initial product dict that is sent to the frontend immediately."""
    raw_title = extracted.get("title") or ""
    supplier_title = strip_sku_suffix(raw_title)
    supplier_price = extracted.get("supplierPrice", "N/A")
    supplier_desc = extracted.get("description", "")
    images = extracted.get("images") or []
    if not isinstance(images, list):
        images = []
    from images import dedupe_keep_order
    images = dedupe_keep_order(images)

    supplier_cost = parse_price_to_float(supplier_price)
    sold_logic = baseline_title_and_price(supplier_title, supplier_cost)
    ebay_title = strip_sku_suffix(sold_logic.get("ebayTitle") or supplier_title)
    final_price = sold_logic.get("finalPrice")

    inferred_type, category_id = infer_type_and_category(ebay_title, supplier_desc)
    brand = infer_brand(ebay_title, supplier_desc)
    connectivity = infer_connectivity(ebay_title, supplier_desc)
    color = infer_color(ebay_title, supplier_desc)

    ebay_title = strip_brand_words(ebay_title, brand)
    ebay_title = strip_sku_suffix(ebay_title) or ebay_title

    variations = extracted.get("variations") or []
    in_stock = extracted.get("inStock", True)

    demand_score = "Pending"
    demand_details: dict[str, Any] = {
        "sold7d": 0, "sold30d": 0, "avgPrice": "",
        "debug": {"methodUsed": "async_pending", "note": "Demand is being fetched in the background."},
        "priceNotes": [],
    }

    true_cost = sold_logic.get("trueCost")
    profit = margin = None
    breakdown: dict[str, Any] = {}
    if final_price is not None and true_cost is not None:
        breakdown = compute_price_breakdown(float(final_price), float(true_cost))
        profit = breakdown["profit"]
        margin = breakdown["margin"] / 100.0

    return {
        "id": 0,
        "originalUrl": url,
        "title": strip_sku_suffix(raw_title),
        "ebayTitle": ebay_title,
        "seoTitleStatus": "Pending",
        "seoTitleLastUpdated": "",
        "seoTitleDebug": {},
        "supplierPrice": supplier_price,
        "listingPrice": money2(final_price) if final_price is not None else "",
        "supplierCost": money2(supplier_cost) if supplier_cost is not None else "",
        "shippingCost": money2(DEFAULT_SHIPPING_COST) if supplier_cost is not None else "",
        "totalCost": money2(true_cost) if true_cost is not None else "",
        "profit": money2(profit) if profit is not None else "",
        "profitMargin": f"{(margin * 100):.1f}%" if margin is not None else "",
        "priceBreakdown": breakdown,
        "supplierDescription": supplier_desc,
        "description": generate_listing_description(
            strip_sku_suffix(ebay_title), brand, inferred_type, connectivity, color,
            supplier_description=supplier_desc, variations=variations,
        ),
        "images": images,
        "coverImageProcessed": "",
        "imageDebug": extracted.get("imageDebug") or {},
        "variations": variations,
        "inStock": in_stock,
        "type": inferred_type,
        "categoryId": category_id,
        "categoryName": "",
        "brand": brand,
        "connectivity": connectivity,
        "color": color,
        "demandScore": demand_score,
        "demandDetails": demand_details,
        "status": "pending",
        "ebayStatus": "",
        "ebayListingId": "",
        "ebaySku": "",
        "quantity": context.DEFAULT_QUANTITY,
        "promotedRate": EBAY_PROMOTED_DEFAULT_RATE * 100,
        "skipRecommended": False,
        "skipReasons": [],
        "storeKey": context.CURRENT_STORE,
    }


def _update_product_demand(product_id: int, demand_score: str, demand_details: dict) -> None:
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                p["demandScore"] = demand_score
                p["demandDetails"] = demand_details
                p["status"] = "ready"
                save_product(p)
                break


def _update_product_pricing(product_id: int, ebay_title: str, listing_price: float | None, true_cost: float | None) -> None:
    profit = margin = None
    bd: dict[str, Any] = {}
    if listing_price is not None and true_cost is not None:
        bd = compute_price_breakdown(float(listing_price), float(true_cost))
        profit = bd["profit"]
        margin = bd["margin"] / 100.0

    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                if ebay_title:
                    cleaned = strip_sku_suffix(ebay_title)
                    p["ebayTitle"] = cleaned
                    p["description"] = generate_listing_description(
                        cleaned,
                        p.get("brand") or "Unbranded",
                        p.get("type") or "Accessory",
                        p.get("connectivity") or "Does Not Apply",
                        p.get("color") or "Does Not Apply",
                        supplier_description=p.get("supplierDescription") or "",
                        variations=p.get("variations") or [],
                    )
                if listing_price is not None:
                    p["listingPrice"] = money2(listing_price)
                if true_cost is not None:
                    p["totalCost"] = money2(true_cost)
                if profit is not None:
                    p["profit"] = money2(profit)
                if margin is not None:
                    p["profitMargin"] = f"{(margin * 100):.1f}%"
                if bd:
                    p["priceBreakdown"] = bd
                save_product(p)
                break


def _set_seo_status(product_id: int, status: str) -> None:
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                p["seoTitleStatus"] = status
                p["seoTitleLastUpdated"] = _dt.datetime.utcnow().isoformat() + "Z"
                break


def _update_product_seo_title(product_id: int, new_title: str, title_debug: dict | None = None) -> None:
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") != product_id:
                continue
            if new_title and isinstance(new_title, str):
                p["ebayTitle"] = new_title
                p["description"] = generate_listing_description(
                    strip_sku_suffix(new_title),
                    p.get("brand") or "",
                    p.get("type") or "",
                    p.get("connectivity") or "",
                    p.get("color") or "",
                    supplier_description=p.get("supplierDescription") or "",
                    variations=p.get("variations") or [],
                )
                p["seoTitleLastUpdated"] = _dt.datetime.utcnow().isoformat() + "Z"

            if title_debug is not None:
                if isinstance(title_debug, dict):
                    p["seoTitleDebug"] = title_debug
                    method_used = str(title_debug.get("methodUsed") or "").lower()
                    blocked = (
                        bool(title_debug.get("blockedDetected"))
                        or "blocked" in method_used
                        or "timeout" in method_used
                    )
                    if title_debug.get("error") or blocked:
                        p["seoTitleStatus"] = "Error"
                    else:
                        if bool(title_debug.get("selectedFromSold")):
                            p["seoTitleStatus"] = "Ready"
                        else:
                            p["seoTitleStatus"] = (
                                "Error"
                                if str(title_debug.get("reason", "")).lower() == "all_queries_timed_out"
                                else "No results"
                            )
                    p["seoTitleLastUpdated"] = _dt.datetime.utcnow().isoformat() + "Z"
                else:
                    p["seoTitleDebug"] = {"value": title_debug}
            save_product(p)
            break


def _update_product_category(product_id: int, category_id: str, category_name: str) -> None:
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                p["categoryId"] = category_id
                p["categoryName"] = category_name
                save_product(p)
                break


# ---------------------------------------------------------------------------
# Background async tasks
# ---------------------------------------------------------------------------

def _compute_pricing_async(product_id: int, supplier_title: str, supplier_cost: float | None) -> None:
    try:
        sold_logic = choose_ebay_title_and_price(supplier_title, supplier_cost)
        _update_product_pricing(
            product_id,
            sold_logic.get("ebayTitle") or supplier_title,
            sold_logic.get("finalPrice"),
            sold_logic.get("trueCost"),
        )
    except Exception:
        pass


_DATA_SOURCE_LABELS: dict[str, str] = {
    "sold_listings":                "via eBay sold listings",
    "sold_rss":                     "via eBay sold RSS feed",
    "browse_sold_quantity":         "via eBay sold quantity (Browse API)",
    "active_listings_competition":  "via Browse API (active listings — competition proxy, not confirmed sales)",
    "marketplace_insights":         "via Marketplace Insights API",
    "sold_listings_playwright":     "via eBay sold listings (browser fallback)",
}


def _supplier_scrape_was_blocked(ebay_title: str) -> bool:
    t = (ebay_title or "").strip().lower()
    if not t:
        return True
    if t in ("unknown product", "fetch failed", "n/a", "no description found"):
        return True
    if "brand unknown" in t:
        return True
    if "unknown product" in t:
        return True
    meaningful = [w for w in t.split() if len(w) > 3]
    if len(meaningful) < 3:
        return True
    return False


def _compute_demand_async(product_id: int, ebay_title: str) -> None:
    if _supplier_scrape_was_blocked(ebay_title):
        _update_product_demand(product_id, "Pending", {
            "sold7d": 0, "sold30d": 0, "avgPrice": "", "countMatch": "",
            "exampleTitles": [],
            "dataSource": "supplier_blocked",
            "debug": {
                "methodUsed": "skipped_supplier_blocked",
                "sourceLabel": "Unable to assess demand — supplier page blocked from this server",
                "blockedDetected": True,
            },
            "priceNotes": [],
        })
        return

    try:
        demand = compute_demand(ebay_title)
        score = demand.get("demandScore") or "Low"
        data_source = demand.get("dataSource") or ""
        source_label = _DATA_SOURCE_LABELS.get(data_source) or "via eBay sold listings"
        details = {
            "sold7d": int(demand.get("sold7d") or 0),
            "sold30d": int(demand.get("sold30d") or 0),
            "marketTotalSold": int(demand.get("marketTotalSold") or demand.get("sold30d") or 0),
            "activeListingCount": int(demand.get("activeListingCount") or 0),
            "avgPrice": demand.get("avgPrice") or "",
            "countMatch": demand.get("countMatch") or "",
            "exampleTitles": list(demand.get("exampleTitles") or [])[:5],
            "dataSource": data_source,
            "debug": {
                "methodUsed": (demand.get("debug") or {}).get("methodUsed") or demand.get("methodUsed") or "",
                "fetchMode": (demand.get("debug") or {}).get("fetchMode") or demand.get("fetchMode") or "",
                "sourceLabel": source_label,
                "blockedDetected": False,
                "queryUsed": (demand.get("debug") or {}).get("queryUsed") or "",
            },
            "priceNotes": demand.get("priceNotes") or [],
        }
        _update_product_demand(product_id, score, details)
    except Exception as e:
        _update_product_demand(product_id, "Pending", {
            "sold7d": 0, "sold30d": 0, "avgPrice": "", "countMatch": "",
            "exampleTitles": [],
            "dataSource": "error",
            "debug": {
                "methodUsed": "async_error",
                "error": str(e),
                "sourceLabel": "Demand check failed — try re-analyzing",
            },
            "priceNotes": [],
        })


def _compute_seo_title_async(product_id: int, base_title: str, brand: str = "") -> None:
    _set_seo_status(product_id, "Running")
    try:
        from pricing import strip_process_descriptors

        attempts: list[dict] = []
        clean_base = strip_brand_words(base_title, brand)
        clean_base = strip_process_descriptors(clean_base)
        clean_base = strip_sku_suffix(clean_base)
        chosen_title = clean_base
        chosen_dbg: dict[str, Any] = {}

        for q in generate_seo_queries(clean_base):
            titles: list[str] = []
            fetch_meta: dict[str, Any] = {}

            try:
                from demand.scraper import scrape_sold_listings
                sold = scrape_sold_listings(q)
                if sold and sold.get("titles"):
                    titles = sold.get("titles") or []
                    fetch_meta = {
                        "fetchMode": sold.get("fetchMode"),
                        "methodUsed": "sold_listings_primary",
                    }
            except Exception as e:
                fetch_meta = {"primaryError": str(e)[:200]}

            if not titles:
                try:
                    res = playwright_sold_titles(q, limit=50, timeout=75.0)
                    if res.get("titles") and not res.get("blockedDetected"):
                        titles = res.get("titles") or []
                        fetch_meta = {
                            "fetchMode": "playwright_chromium",
                            "methodUsed": "playwright_sold_secondary",
                        }
                except Exception as e:
                    fetch_meta.setdefault("secondaryError", str(e)[:200])

            if not titles:
                try:
                    res = browse_active_titles(q, limit=50)
                    titles = res.get("titles") or []
                    if titles:
                        fetch_meta = {
                            "fetchMode": "browse_api",
                            "methodUsed": "browse_active_fallback",
                            "note": "active listings only — not confirmed sales",
                        }
                except Exception as e:
                    fetch_meta.setdefault("tertiaryError", str(e)[:200])

            attempts.append({
                "query": q,
                "titlesParsed": len(titles),
                **fetch_meta,
            })

            if not titles:
                continue

            chosen_title, chosen_dbg = choose_seo_title(clean_base, titles)
            chosen_dbg["queryUsed"] = q
            chosen_dbg["queryAttempts"] = attempts
            chosen_dbg["fetch"] = fetch_meta
            break

        if not chosen_dbg:
            chosen_dbg = {
                "baseTitle": clean_base,
                "reason": "no_titles_all_queries",
                "queryAttempts": attempts,
                "selectedFromSold": False,
                "selectedTitle": clean_base,
            }

        clean_title = strip_brand_words(chosen_title, brand)
        clean_title = strip_process_descriptors(clean_title)
        clean_title = strip_sku_suffix(clean_title)
        if not clean_title:
            clean_title = clean_base

        _NOISE_WORDS = {
            "rhodium", "plated", "plating", "jeenmata", "gemqueen",
            "silverpalace", "uswel", "jeen", "brand unknown", "warehouse",
        }
        has_noise = any(w in clean_title.lower() for w in _NOISE_WORDS)
        no_sold = not chosen_dbg.get("selectedFromSold")

        if has_noise or no_sold:
            from titles.generator import generate_ai_seo_title
            ai_title = generate_ai_seo_title(base_title)
            if ai_title:
                clean_title = ai_title
                chosen_dbg["aiGenerated"] = True
                chosen_dbg["reason"] = "ai_replaced_noise" if has_noise else "ai_no_sold_data"

        _update_product_seo_title(product_id, clean_title, chosen_dbg)
    except Exception as e:
        _update_product_seo_title(product_id, base_title, {"error": str(e)[:300]})


def _compute_category_async(product_id: int, title: str, description: str) -> None:
    try:
        result = auto_categorize(title, description)
        _update_product_category(product_id, result["categoryId"], result["categoryName"])
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Routes — kept in app.py (exempt from move)
# ---------------------------------------------------------------------------

@app.route("/api/analyze", methods=["POST"])
def analyze_products():
    payload = request.get_json(silent=True) or {}
    urls = payload.get("urls", [])

    if not isinstance(urls, list) or not urls:
        return jsonify({"message": "No URLs provided"}), 400

    created: list[dict] = []
    for url in urls:
        url = (url or "").strip()
        if not url:
            continue

        with context.PRODUCTS_LOCK:
            existing_urls = {p.get("originalUrl", "").strip() for p in context.PRODUCTS}
        if url in existing_urls:
            continue

        _scrape_result: dict = {}

        def _scrape(u=url, out=_scrape_result):
            try:
                out.update(extract_product_data(u))
            except Exception:
                pass

        t = threading.Thread(target=_scrape, daemon=True)
        t.start()
        t.join(timeout=8)
        extracted = _scrape_result if _scrape_result else {
            "title": "", "supplierPrice": "N/A",
            "images": [], "inStock": True,
            "variations": [], "description": "",
        }

        product = to_frontend_product(url, extracted)
        with context.PRODUCTS_LOCK:
            existing_ids = {p.get("id", 0) for p in context.PRODUCTS}
            new_id = max(existing_ids, default=0) + 1
            product["id"] = new_id
            context.PRODUCTS.append(product)
        save_product(product)

        supplier_title = extracted.get("title") or product.get("title") or ""
        raw_supplier_price = extracted.get("supplierPrice", "")
        supplier_cost = parse_price_to_float(raw_supplier_price)
        print(
            f"[analyze] url={url!r} | "
            f"title={supplier_title[:60]!r} | "
            f"supplierPrice raw={raw_supplier_price!r} | "
            f"parse_price_to_float={supplier_cost!r} | "
            f"inStock={extracted.get('inStock')} | "
            f"images={len(extracted.get('images') or [])}",
            flush=True,
        )

        _vars = extracted.get("variations") or []
        if _vars:
            counts = [{(v.get("name") or f"#{i}"): len(v.get("images") or [])}
                      for i, v in enumerate(_vars)]
            print(f"[variations] {counts}", flush=True)
        ebay_title = product.get("ebayTitle") or product.get("title") or ""

        product_brand = product.get("brand") or ""
        threading.Thread(target=_compute_pricing_async, args=(product["id"], supplier_title, supplier_cost), daemon=True).start()
        threading.Thread(target=_compute_demand_async, args=(product["id"], ebay_title), daemon=True).start()
        threading.Thread(target=_compute_seo_title_async, args=(product["id"], ebay_title, product_brand), daemon=True).start()
        threading.Thread(target=_compute_category_async, args=(product["id"], ebay_title, extracted.get("description", "")), daemon=True).start()

        created.append(product)

    if not created:
        return jsonify({"message": "No valid URLs"}), 400

    return jsonify(created[0] if len(created) == 1 else created), 200


@app.route("/api/ebay/callback", methods=["GET"])
def ebay_callback():
    raw_code = (request.args.get("code") or "").strip()
    code = _ebay_decode_auth_code(raw_code)
    if not code:
        return Response("Missing eBay code", status=400)
    state = request.args.get("state") or _ebay_default_store()
    try:
        tokens = _ebay_exchange_user_code(code)
        _save_connected_store_tokens(tokens, state)
        return Response(
            "eBay store connected. You can close this tab and return to the tool.",
            mimetype="text/plain",
        )
    except Exception as e:
        return Response(f"eBay connect failed: {e}", status=500, mimetype="text/plain")


# ---------------------------------------------------------------------------
# Register route blueprints
# ---------------------------------------------------------------------------

from routes.products import bp as products_bp
from routes.images import bp as images_bp
from routes.ebay import bp as ebay_bp
from routes.admin import bp as admin_bp
from routes.monitor import bp as monitor_bp
from routes.stores import bp as stores_bp
from routes.export import bp as export_bp
from routes.sheets import bp as sheets_bp
from routes.diagnostics import bp as diagnostics_bp

app.register_blueprint(products_bp)
app.register_blueprint(images_bp)
app.register_blueprint(ebay_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(monitor_bp)
app.register_blueprint(stores_bp)
app.register_blueprint(export_bp)
app.register_blueprint(sheets_bp)
app.register_blueprint(diagnostics_bp)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True, use_reloader=False)
