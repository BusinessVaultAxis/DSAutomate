"""
eBay Listing Automator — Flask application entry point.

This file contains only:
  - Flask app setup and global product state
  - Background async helpers that update product state
  - All HTTP route handlers

Business logic lives in the sibling modules:
  scrapers/  — supplier HTML extraction
  ebay/      — eBay OAuth, token management, and API calls
  images/    — image URL processing
  pricing/   — demand scoring, pricing math, title utilities
"""
from __future__ import annotations

import csv
import io
import os
import threading
import datetime as _dt
from typing import Any
from urllib.parse import quote_plus, urlencode, urlparse, parse_qs

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass

from flask import Flask, request, jsonify, Response
from flask_cors import CORS

from images import collect_image_urls, MAX_IMAGES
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
    _normalize_browse_titles,
    _save_connected_store_tokens,
    browse_active_titles,
)
from pricing import (
    DEFAULT_SHIPPING_COST,
    CAT_OTHER,
    baseline_title_and_price,
    choose_ebay_title_and_price,
    choose_seo_title,
    compute_demand,
    generate_listing_description,
    generate_seo_queries,
    infer_brand,
    infer_color,
    infer_connectivity,
    infer_type_and_category,
    money2,
    parse_price_to_float,
    playwright_sold_titles,
    smart_truncate_title,
    strip_sku_suffix,
)

import time

# ---------------------------------------------------------------------------
# Flask setup
# ---------------------------------------------------------------------------

app = Flask(__name__)
CORS(app)

# ---------------------------------------------------------------------------
# In-memory product store (single process, no persistence needed for now)
# ---------------------------------------------------------------------------

PRODUCTS: list[dict[str, Any]] = []
PRODUCTS_LOCK = threading.Lock()
DEFAULT_QUANTITY = 10

EBAY_TEMPLATE_PATH = os.path.join(os.path.dirname(__file__), "ebay_template.csv")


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

    demand_score = "Pending"
    demand_details: dict[str, Any] = {
        "sold7d": 0,
        "sold30d": 0,
        "avgPrice": "",
        "debug": {
            "methodUsed": "async_pending",
            "blockedDetected": False,
            "note": "Demand is being fetched in the background. It will populate shortly.",
        },
        "priceNotes": [],
    }

    skip_recommended = False
    reasons: list[str] = []
    if demand_score in ["Low", "Blocked by eBay"]:
        skip_recommended = True
        reasons.append("Low demand (or demand estimate unavailable)")
    if sold_logic.get("marketSupportsMin") is False:
        skip_recommended = True
        reasons.append("Market price below your margin floor")

    true_cost = sold_logic.get("trueCost")
    profit = margin = None
    if final_price is not None and true_cost is not None:
        profit = float(final_price) - float(true_cost)
        if final_price > 0:
            margin = profit / float(final_price)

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
        "supplierDescription": supplier_desc,
        "description": generate_listing_description(
            strip_sku_suffix(ebay_title), brand, inferred_type, connectivity, color
        ),
        "images": images,
        "imageDebug": extracted.get("imageDebug") or {},
        "variations": extracted.get("variations") or [],
        "type": inferred_type,
        "categoryId": category_id,
        "brand": brand,
        "connectivity": connectivity,
        "color": color,
        "demandScore": demand_score.replace("Blocked by eBay", "Blocked"),
        "demandDetails": demand_details,
        "status": "pending",
        "quantity": DEFAULT_QUANTITY,
        "skipRecommended": skip_recommended,
        "skipReasons": reasons,
    }


def _update_product_demand(product_id: int, demand_score: str, demand_details: dict) -> None:
    with PRODUCTS_LOCK:
        for p in PRODUCTS:
            if p.get("id") == product_id:
                p["demandScore"] = demand_score
                p["demandDetails"] = demand_details
                p["status"] = "ready"
                break


def _update_product_pricing(product_id: int, ebay_title: str, listing_price: float | None, true_cost: float | None) -> None:
    profit = margin = None
    if listing_price is not None and true_cost is not None:
        profit = float(listing_price) - float(true_cost)
        if listing_price > 0:
            margin = profit / float(listing_price)

    with PRODUCTS_LOCK:
        for p in PRODUCTS:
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
                    )
                if listing_price is not None:
                    p["listingPrice"] = money2(listing_price)
                if true_cost is not None:
                    p["totalCost"] = money2(true_cost)
                if profit is not None:
                    p["profit"] = money2(profit)
                if margin is not None:
                    p["profitMargin"] = f"{(margin * 100):.1f}%"
                break


def _set_seo_status(product_id: int, status: str) -> None:
    with PRODUCTS_LOCK:
        for p in PRODUCTS:
            if p.get("id") == product_id:
                p["seoTitleStatus"] = status
                p["seoTitleLastUpdated"] = _dt.datetime.utcnow().isoformat() + "Z"
                break


def _update_product_seo_title(product_id: int, new_title: str, title_debug: dict | None = None) -> None:
    with PRODUCTS_LOCK:
        for p in PRODUCTS:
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
            break


# ---------------------------------------------------------------------------
# Background async tasks — spawned from /api/analyze
# ---------------------------------------------------------------------------

def _compute_pricing_async(product_id: int, supplier_title: str, supplier_cost: float | None) -> None:
    """Fetch eBay sold comps in the background so /api/analyze stays fast."""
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


def _compute_demand_async(product_id: int, ebay_title: str) -> None:
    try:
        demand = compute_demand(ebay_title)
        score = demand.get("demandScore") or "Low"
        details = {
            "sold7d": int(demand.get("sold7d") or 0),
            "sold30d": int(demand.get("sold30d") or 0),
            "avgPrice": demand.get("avgPrice") or "",
            "debug": demand.get("debug") or {},
            "priceNotes": demand.get("priceNotes") or [],
        }
        _update_product_demand(product_id, score, details)
    except Exception as e:
        _update_product_demand(product_id, "Blocked", {
            "sold7d": 0, "sold30d": 0, "avgPrice": "",
            "debug": {"methodUsed": "async_error", "error": str(e)},
            "priceNotes": [],
        })


def _compute_seo_title_async(product_id: int, base_title: str) -> None:
    """Fetch comparable listing titles and select the best SEO title."""
    _set_seo_status(product_id, "Running")
    try:
        attempts: list[dict] = []
        chosen_title = base_title
        chosen_dbg: dict[str, Any] = {}

        for q in generate_seo_queries(base_title):
            titles: list[str] = []
            res: dict[str, Any] = {}
            try:
                res = browse_active_titles(q, limit=18)
                titles = res.get("titles") or []
            except Exception as e:
                res = playwright_sold_titles(q, limit=18, timeout=75.0)
                res["apiError"] = str(e)[:200]
                titles = res.get("titles") or []

            blocked = bool(res.get("blockedDetected"))
            attempts.append({
                "query": q,
                "blockedDetected": blocked,
                "timedOut": bool(res.get("timedOut")),
                "titlesParsed": len(titles),
                "fetchMode": res.get("fetchMode"),
                "methodUsed": res.get("methodUsed"),
                **({"apiError": res.get("apiError")} if res.get("apiError") else {}),
            })

            if blocked or not titles:
                continue

            chosen_title, chosen_dbg = choose_seo_title(base_title, titles)
            chosen_dbg["queryUsed"] = q
            chosen_dbg["queryAttempts"] = attempts
            chosen_dbg["fetch"] = {
                k: res.get(k)
                for k in ("fetchMode", "methodUsed", "blockedDetected", "query", "rawCount")
            }
            break

        if not chosen_dbg:
            any_timed_out = any(bool(a.get("timedOut")) for a in attempts)
            all_timed_out = any_timed_out and all(bool(a.get("timedOut")) for a in attempts)
            chosen_dbg = {
                "baseTitle": (base_title or "").strip(),
                "reason": "all_queries_timed_out" if all_timed_out else "no_titles_all_queries",
                "queryAttempts": attempts,
                "selectedFromSold": False,
                "selectedTitle": (base_title or "").strip(),
            }

        _update_product_seo_title(product_id, chosen_title, chosen_dbg)
    except Exception as e:
        _update_product_seo_title(product_id, base_title, {"error": str(e)[:300]})


# ---------------------------------------------------------------------------
# CSV export helpers
# ---------------------------------------------------------------------------

def load_ebay_template_rows() -> tuple[list[str], list[str]]:
    with open(EBAY_TEMPLATE_PATH, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.reader(f)
        info_row = next(reader, None)
        header_row = next(reader, None)
    if not info_row or not header_row:
        raise ValueError("Template missing Info row or Header row.")
    return info_row, header_row


def has_col(header: list[str], col: str) -> bool:
    return col in header


def find_col(header: list[str], startswith: str) -> str | None:
    s = (startswith or "").lower()
    for col in header:
        if isinstance(col, str) and col.lower().startswith(s):
            return col
    return None


def set_if_present(row: dict, header: list[str], col: str | None, value: str):
    if col and col in header:
        row[col] = value


# ---------------------------------------------------------------------------
# Routes — product analysis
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
        extracted = extract_product_data(url)
        product = to_frontend_product(url, extracted)
        with PRODUCTS_LOCK:
            product["id"] = len(PRODUCTS) + 1
            PRODUCTS.append(product)

        supplier_title = extracted.get("title") or product.get("title") or ""
        supplier_cost = parse_price_to_float(extracted.get("supplierPrice", ""))
        ebay_title = product.get("ebayTitle") or product.get("title") or ""

        threading.Thread(
            target=_compute_pricing_async, args=(product["id"], supplier_title, supplier_cost), daemon=True
        ).start()
        threading.Thread(
            target=_compute_demand_async, args=(product["id"], ebay_title), daemon=True
        ).start()
        threading.Thread(
            target=_compute_seo_title_async, args=(product["id"], ebay_title), daemon=True
        ).start()

        created.append(product)

    if not created:
        return jsonify({"message": "No valid URLs"}), 400

    return jsonify(created[0] if len(created) == 1 else created), 200


@app.route("/api/products", methods=["GET"])
def get_products():
    with PRODUCTS_LOCK:
        snapshot = list(PRODUCTS)
    return jsonify(snapshot), 200


# ---------------------------------------------------------------------------
# Routes — eBay connection
# ---------------------------------------------------------------------------

@app.route("/api/ebay/status", methods=["GET"])
def ebay_status():
    tokens = _get_connected_store_tokens()
    connected = bool(tokens and tokens.get("refresh_token"))
    expires_at = float(tokens.get("expires_at") or 0) if isinstance(tokens, dict) else 0.0
    return jsonify({
        "connected": connected,
        "store": _ebay_default_store(),
        "runameConfigured": bool(_ebay_runame()),
        "hasCredentials": bool(
            (os.getenv("EBAY_CLIENT_ID") or "").strip()
            and (os.getenv("EBAY_CLIENT_SECRET") or "").strip()
        ),
        "accessTokenReady": bool(tokens and tokens.get("access_token") and expires_at > time.time()),
        "updatedAt": tokens.get("updated_at") if isinstance(tokens, dict) else None,
    }), 200


@app.route("/api/ebay/connect", methods=["POST"])
def ebay_connect():
    runame = _ebay_runame()
    if not runame:
        return jsonify({"message": "Missing EBAY_RUNAME in .env"}), 500
    payload = request.get_json(silent=True) or {}
    store = (payload.get("store") or _ebay_default_store()).strip() or _ebay_default_store()
    state = quote_plus(store)
    scope = " ".join([
        "https://api.ebay.com/oauth/api_scope",
        "https://api.ebay.com/oauth/api_scope/sell.account",
        "https://api.ebay.com/oauth/api_scope/sell.inventory",
    ])
    url = f"{_ebay_auth_base()}?" + urlencode({
        "client_id": (os.getenv("EBAY_CLIENT_ID") or "").strip(),
        "redirect_uri": runame,
        "response_type": "code",
        "prompt": "login",
        "scope": scope,
        "state": state,
    })
    return jsonify({"url": url}), 200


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


@app.route("/api/ebay/connect/manual", methods=["POST"])
def ebay_connect_manual():
    payload = request.get_json(silent=True) or {}
    callback_url = str(payload.get("callbackUrl") or "").strip()
    manual_code = str(payload.get("code") or "").strip()
    store = str(payload.get("store") or _ebay_default_store()).strip() or _ebay_default_store()

    code = manual_code
    if callback_url:
        try:
            parsed = urlparse(callback_url)
            qs = parse_qs(parsed.query)
            code = str((qs.get("code") or [""])[0] or "").strip()
            store = str((qs.get("state") or [store])[0] or store).strip() or store
        except Exception:
            code = manual_code

    code = _ebay_decode_auth_code(code)
    if not code:
        return jsonify({"message": "Paste the full eBay success URL or a valid code."}), 400

    try:
        tokens = _ebay_exchange_user_code(code)
        _save_connected_store_tokens(tokens, store)
        return jsonify({"connected": True, "store": store, "updatedAt": tokens.get("updated_at")}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


# ---------------------------------------------------------------------------
# Routes — eBay API helpers
# ---------------------------------------------------------------------------

@app.route("/api/ebay/category-suggestions", methods=["POST"])
def ebay_category_suggestions():
    payload = request.get_json(silent=True) or {}
    query = (payload.get("query") or "").strip()
    if not query:
        return jsonify({"message": "Missing query"}), 400
    try:
        token = _get_ebay_scope_token(["https://api.ebay.com/oauth/api_scope"])
        resp = _ebay_request(
            "GET",
            "/commerce/taxonomy/v1/category_tree/0/get_category_suggestions",
            token=token,
            params={"q": query},
            marketplace=_ebay_marketplace_id(),
        )
        return jsonify(resp.json()), resp.status_code
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@app.route("/api/ebay/browse-titles", methods=["POST"])
def ebay_browse_titles():
    payload = request.get_json(silent=True) or {}
    query = (payload.get("query") or "").strip()
    limit = int(payload.get("limit") or 8)
    if not query:
        return jsonify({"message": "Missing query"}), 400
    try:
        token = _get_ebay_scope_token(["https://api.ebay.com/oauth/api_scope"])
        resp = _ebay_request(
            "GET",
            "/buy/browse/v1/item_summary/search",
            token=token,
            params={"q": query, "limit": max(1, min(limit, 20))},
            marketplace=_ebay_marketplace_id(),
        )
        js = resp.json()
        return jsonify({
            "titles": _normalize_browse_titles(js.get("itemSummaries") or []),
            "rawCount": int(js.get("total") or 0),
            "itemSummaries": js.get("itemSummaries") or [],
        }), resp.status_code
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@app.route("/api/ebay/policies", methods=["GET"])
def ebay_policies():
    try:
        token = _get_ebay_user_access_token()
        out: dict[str, Any] = {}
        for key, path in {
            "fulfillmentPolicies": "/sell/account/v1/fulfillment_policy",
            "paymentPolicies": "/sell/account/v1/payment_policy",
            "returnPolicies": "/sell/account/v1/return_policy",
        }.items():
            resp = _ebay_request("GET", path, token=token, marketplace=_ebay_marketplace_id())
            try:
                out[key] = resp.json().get(key) or []
            except Exception:
                out[key] = []
        return jsonify(out), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


# ---------------------------------------------------------------------------
# Routes — CSV export
# ---------------------------------------------------------------------------

@app.route("/api/export", methods=["POST"])
def export_products():
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids", [])

    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        return jsonify({"message": "Invalid ids"}), 400

    selected = [p for p in PRODUCTS if p.get("id") in ids]
    if not selected:
        return jsonify({"message": "No products found for ids"}), 404

    try:
        info_row, header = load_ebay_template_rows()
    except Exception as e:
        return jsonify({"message": str(e)}), 500

    action_col = find_col(header, "*Action")
    category_col = "*Category" if has_col(header, "*Category") else None
    title_col = "*Title" if has_col(header, "*Title") else None
    desc_col = "*Description" if has_col(header, "*Description") else None
    condition_col = "*ConditionID" if has_col(header, "*ConditionID") else None
    format_col = "*Format" if has_col(header, "*Format") else None
    duration_col = "*Duration" if has_col(header, "*Duration") else None
    startprice_col = "*StartPrice" if has_col(header, "*StartPrice") else None
    qty_col = "*Quantity" if has_col(header, "*Quantity") else None
    picurl_col = "PicURL" if has_col(header, "PicURL") else None

    brand_col = "*C:Brand" if has_col(header, "*C:Brand") else None
    type_col = "*C:Type" if has_col(header, "*C:Type") else None
    conn_col = "*C:Connectivity" if has_col(header, "*C:Connectivity") else None
    color_col = "*C:Color" if has_col(header, "*C:Color") else None

    shipping_type_col = "ShippingType" if has_col(header, "ShippingType") else None
    ship_opt_col = "ShippingService-1:Option" if has_col(header, "ShippingService-1:Option") else None
    ship_cost_col = "ShippingService-1:Cost" if has_col(header, "ShippingService-1:Cost") else None
    ship_free_col = "ShippingService-1:FreeShipping" if has_col(header, "ShippingService-1:FreeShipping") else None

    returns_col = "*ReturnsAcceptedOption" if has_col(header, "*ReturnsAcceptedOption") else None
    returns_within_col = "ReturnsWithinOption" if has_col(header, "ReturnsWithinOption") else None
    return_ship_paid_by_col = "ShippingCostPaidByOption" if has_col(header, "ShippingCostPaidByOption") else None

    dispatch_col = "*DispatchTimeMax" if has_col(header, "*DispatchTimeMax") else None
    location_col = "*Location" if has_col(header, "*Location") else None

    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(info_row)
    writer.writerow(header)

    for p in selected:
        title = smart_truncate_title((p.get("ebayTitle") or p.get("title") or "").strip(), 80)
        desc = p.get("description", "") or ""
        price = p.get("listingPrice", "") or ""
        qty = p.get("quantity", DEFAULT_QUANTITY)
        imgs = collect_image_urls(p)
        picurl = "|".join(imgs)

        row = {col: "" for col in header}

        set_if_present(row, header, action_col, "Add")
        set_if_present(row, header, category_col, p.get("categoryId") or CAT_OTHER)
        set_if_present(row, header, title_col, title)
        set_if_present(row, header, desc_col, desc)
        set_if_present(row, header, condition_col, "1000")
        set_if_present(row, header, format_col, "FixedPriceItem")
        set_if_present(row, header, duration_col, "GTC")
        set_if_present(row, header, startprice_col, price)
        set_if_present(row, header, qty_col, str(qty))
        set_if_present(row, header, picurl_col, picurl)
        set_if_present(row, header, location_col, "United States")
        set_if_present(row, header, returns_col, "ReturnsAccepted")
        set_if_present(row, header, returns_within_col, "Days_30")
        set_if_present(row, header, return_ship_paid_by_col, "Buyer")
        set_if_present(row, header, dispatch_col, "3")
        set_if_present(row, header, brand_col, p.get("brand") or "Unbranded")
        set_if_present(row, header, type_col, p.get("type") or "Accessory")
        set_if_present(row, header, conn_col, p.get("connectivity") or "Wired")
        set_if_present(row, header, color_col, p.get("color") or "Does Not Apply")
        set_if_present(row, header, shipping_type_col, "Flat")
        set_if_present(row, header, ship_opt_col, "USPSFirstClass")
        if ship_free_col:
            set_if_present(row, header, ship_free_col, "1")
            if ship_cost_col:
                set_if_present(row, header, ship_cost_col, "")
        else:
            set_if_present(row, header, ship_cost_col, "0.00")

        writer.writerow([row.get(col, "") for col in header])

    csv_bytes = output.getvalue().encode("utf-8")
    output.close()

    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="ebay_export.csv"',
            "Cache-Control": "no-store",
        },
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True, use_reloader=False)
