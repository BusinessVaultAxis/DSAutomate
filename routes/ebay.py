from __future__ import annotations

import os
import time

from flask import Blueprint, request, jsonify
from urllib.parse import quote_plus, urlencode, urlparse, parse_qs

from db import (
    save_product,
    save_published_listing,
    load_monitor_rows,
    set_monitor_ebay_listing_id,
    set_monitor_variant,
    get_next_sku,
    get_sku_prefix_for_type,
)
from images import collect_image_urls
from pricing import (
    CAT_OTHER,
    parse_price_to_float,
)
from ebay import (
    _ebay_auth_base,
    _ebay_default_store,
    _ebay_marketplace_id,
    _ebay_request,
    _ebay_runame,
    _get_connected_store_tokens,
    _get_ebay_scope_token,
    _get_ebay_user_access_token,
    _normalize_browse_titles,
    browse_active_titles,
    get_business_policies,
    get_orders,
    get_ad_campaigns,
    get_ads_for_campaign,
    update_ad_rate,
    update_campaign,
    create_campaign_with_ad,
    get_all_offers,
    update_offer_price,
    update_offer_quantity,
    end_listing,
    auto_categorize,
    get_category_suggestions,
    publish_product_to_ebay,
    upload_image_to_ebay,
    get_seller_summary,
)
from routes import context

bp = Blueprint("ebay", __name__)

# Scopes required for Orders, Campaigns, and Analytics APIs.
_REQUIRED_USER_SCOPES = [
    "https://api.ebay.com/oauth/api_scope/sell.fulfillment.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.marketing.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.analytics.readonly",
]


@bp.route("/api/ebay/status", methods=["GET"])
def ebay_status():
    store = request.args.get("store") or context.CURRENT_STORE
    tokens = _get_connected_store_tokens(store)
    connected = bool(tokens and tokens.get("refresh_token"))
    expires_at = float(tokens.get("expires_at") or 0) if isinstance(tokens, dict) else 0.0
    stored_scope = str(tokens.get("scope") or "") if isinstance(tokens, dict) else ""
    needs_scope_upgrade = (
        connected
        and bool(stored_scope.strip())
        and not all(s in stored_scope for s in _REQUIRED_USER_SCOPES)
    )
    return jsonify({
        "connected": connected,
        "store": store,
        "runameConfigured": bool(_ebay_runame()),
        "hasCredentials": bool(
            (os.getenv("EBAY_CLIENT_ID") or "").strip()
            and (os.getenv("EBAY_CLIENT_SECRET") or "").strip()
        ),
        "accessTokenReady": bool(tokens and tokens.get("access_token") and expires_at > time.time()),
        "updatedAt": tokens.get("updated_at") if isinstance(tokens, dict) else None,
        "needsScopeUpgrade": needs_scope_upgrade,
    }), 200


@bp.route("/api/ebay/connect", methods=["POST"])
def ebay_connect():
    runame = _ebay_runame()
    if not runame:
        return jsonify({"message": "Missing EBAY_RUNAME in .env"}), 500
    payload = request.get_json(silent=True) or {}
    store = (payload.get("store") or _ebay_default_store()).strip() or _ebay_default_store()
    state = quote_plus(store)
    scope = " ".join([
        "https://api.ebay.com/oauth/api_scope",
        "https://api.ebay.com/oauth/api_scope/sell.fulfillment.readonly",
        "https://api.ebay.com/oauth/api_scope/sell.marketing.readonly",
        "https://api.ebay.com/oauth/api_scope/sell.analytics.readonly",
        "https://api.ebay.com/oauth/api_scope/sell.account.readonly",
        "https://api.ebay.com/oauth/api_scope/sell.inventory.readonly",
        "https://api.ebay.com/oauth/api_scope/sell.account",
        "https://api.ebay.com/oauth/api_scope/sell.inventory",
        "https://api.ebay.com/oauth/api_scope/sell.marketing",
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


@bp.route("/api/ebay/connect/manual", methods=["POST"])
def ebay_connect_manual():
    from ebay import _ebay_decode_auth_code, _ebay_exchange_user_code, _save_connected_store_tokens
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


@bp.route("/api/ebay/publish", methods=["POST"])
def ebay_publish():
    payload = request.get_json(silent=True) or {}
    product_id = int(payload.get("productId") or 0)
    store = str(payload.get("store") or context.CURRENT_STORE).strip() or context.CURRENT_STORE
    promoted_rate = float(payload.get("promotedRate") or 0) / 100.0
    variation_mode = str(payload.get("variationMode") or "single").strip()
    selected_variation_index = payload.get("selectedVariationIndex")

    product = None
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                product = dict(p)
                break

    if not product:
        return jsonify({"message": f"Product {product_id} not found"}), 404

    title = (product.get("ebayTitle") or product.get("title") or "")[:80]
    description = product.get("description") or ""
    price_str = product.get("listingPrice") or ""
    price = parse_price_to_float(price_str)
    if not price:
        return jsonify({"message": "Invalid listing price"}), 400

    quantity = int(product.get("quantity") or context.DEFAULT_QUANTITY)
    images = collect_image_urls(product)
    # If cover image has been bg-removed (data URI), upload to eBay Media API
    processed_cover = product.get("coverImageProcessed") or ""
    if processed_cover and processed_cover.startswith("data:"):
        try:
            hosted_url = upload_image_to_ebay(processed_cover, store_key=store)
            if hosted_url:
                images = [hosted_url] + [u for u in images if u != hosted_url]
        except Exception:
            pass

    category_id = str(product.get("categoryId") or CAT_OTHER)
    brand = product.get("brand") or "Unbranded"
    variations = product.get("variations") or []

    def _auto_sku(product_type: str, existing_sku: str = "") -> str:
        if existing_sku and existing_sku.strip():
            return existing_sku.strip()
        prefix = get_sku_prefix_for_type(product_type)
        return get_next_sku(prefix)

    product_type = product.get("type") or product.get("categoryName") or ""
    auto_sku = _auto_sku(product_type, product.get("ebaySku") or "")

    # ── "each" mode: publish every variation as its own individual eBay listing ──
    if variation_mode == "each" and variations:
        results = []
        errors = []
        for i, var in enumerate(variations):
            var_name = (var.get("name") or f"Variation {i+1}")[:50]
            var_price = parse_price_to_float(str(var.get("price") or "")) or price
            var_title = f"{title} — {var_name}"[:80]
            var_sku = _auto_sku(product_type, var.get("sku") or "")
            var_images = var.get("images") or []
            if var_images:
                from images import finalize_image_urls as _fin
                var_images = _fin("", var_images)
            var_image_urls = var_images if var_images else images
            try:
                r = publish_product_to_ebay(
                    product_id=product_id,
                    title=var_title,
                    description=description,
                    price=var_price,
                    quantity=quantity,
                    image_urls=var_image_urls,
                    category_id=category_id,
                    brand=brand,
                    store_key=store,
                    promoted_rate=promoted_rate,
                    sku=var_sku,
                )
                if r.get("error"):
                    errors.append({"variation": var_name, "error": r["error"]})
                else:
                    results.append(r)
                    save_published_listing(
                        product_id=product_id,
                        store_key=store,
                        ebay_sku=r.get("sku") or var_sku,
                        ebay_listing_id=r.get("listingId") or "",
                        data=r,
                    )
                    published_sku = r.get("sku") or var_sku
                    try:
                        set_monitor_ebay_listing_id(
                            published_sku,
                            r.get("listingId") or "",
                        )
                    except Exception:
                        pass
                    if var_name:
                        try:
                            set_monitor_variant(published_sku, var_name)
                        except Exception:
                            pass
            except Exception as e:
                errors.append({"variation": var_name, "error": str(e)})

        if results:
            with context.PRODUCTS_LOCK:
                for p in context.PRODUCTS:
                    if p.get("id") == product_id:
                        p["ebayStatus"] = "published"
                        p["ebayListingId"] = results[0].get("listingId") or ""
                        p["ebaySku"] = results[0].get("sku") or auto_sku
                        p["status"] = "published"
                        save_product(p)
                        break
        return jsonify({
            "published": len(results),
            "errors": errors,
            "listings": results,
            "listingId": results[0].get("listingId") if results else None,
        }), 200 if results else 400

    # ── Default: single listing ──
    try:
        result = publish_product_to_ebay(
            product_id=product_id,
            title=title,
            description=description,
            price=price,
            quantity=quantity,
            image_urls=images,
            category_id=category_id,
            brand=brand,
            store_key=store,
            promoted_rate=promoted_rate,
            sku=auto_sku,
        )
    except Exception as e:
        return jsonify({"message": str(e)}), 500

    if result.get("error"):
        return jsonify({"message": result["error"]}), 400

    final_sku = result.get("sku") or auto_sku

    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                p["ebayStatus"] = "published"
                p["ebayListingId"] = result.get("listingId") or ""
                p["ebaySku"] = final_sku
                p["status"] = "published"
                save_product(p)
                break

    save_published_listing(
        product_id=product_id,
        store_key=store,
        ebay_sku=final_sku,
        ebay_listing_id=result.get("listingId") or "",
        data=result,
    )

    try:
        set_monitor_ebay_listing_id(final_sku, result.get("listingId") or "")
    except Exception:
        pass

    try:
        if variation_mode == "single" and selected_variation_index is not None and variations:
            idx = int(selected_variation_index)
            if 0 <= idx < len(variations):
                vname = (variations[idx].get("name") or "").strip()
                if vname:
                    set_monitor_variant(final_sku, vname)
    except Exception:
        pass

    return jsonify({**result, "sku": final_sku}), 200


@bp.route("/api/ebay/listings", methods=["GET"])
def ebay_listings():
    store = request.args.get("store") or context.CURRENT_STORE
    try:
        offers = get_all_offers(store_key=store)

        monitor_rows = load_monitor_rows()
        monitor_by_lid = {
            str(r["ebay_listing_id"]): r["sku"]
            for r in monitor_rows
            if r.get("ebay_listing_id")
        }
        for offer in offers:
            if not offer.get("sku"):
                lid = str(offer.get("listingId") or "")
                if lid in monitor_by_lid:
                    offer["sku"] = monitor_by_lid[lid]

        skus_found = sum(1 for o in offers if o.get("sku"))
        print(f"[listings] {skus_found}/{len(offers)} offers have SKUs after enrichment", flush=True)

        return jsonify({"offers": offers}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/listings/<offer_id>", methods=["PUT"])
def update_listing(offer_id: str):
    payload = request.get_json(silent=True) or {}
    store = str(payload.get("store") or context.CURRENT_STORE)
    try:
        if "price" in payload:
            update_offer_price(offer_id, float(payload["price"]), store_key=store)
        if "quantity" in payload and "sku" in payload:
            update_offer_quantity(payload["sku"], int(payload["quantity"]), store_key=store)
        return jsonify({"updated": True}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/listings/<offer_id>/end", methods=["POST"])
def end_ebay_listing(offer_id: str):
    payload = request.get_json(silent=True) or {}
    store = str(payload.get("store") or context.CURRENT_STORE)
    try:
        result = end_listing(offer_id, store_key=store)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/orders", methods=["GET"])
def ebay_orders():
    store = request.args.get("store") or context.CURRENT_STORE
    status = request.args.get("status") or None
    limit = int(request.args.get("limit") or 50)
    try:
        orders = get_orders(order_status=status, limit=limit, store_key=store)
        return jsonify({"orders": orders}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/campaigns", methods=["GET"])
def ebay_campaigns():
    store = request.args.get("store") or context.CURRENT_STORE
    try:
        campaigns = get_ad_campaigns(store_key=store)
        return jsonify({"campaigns": campaigns}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/campaigns/<campaign_id>/ads", methods=["GET"])
def campaign_ads(campaign_id: str):
    store = request.args.get("store") or context.CURRENT_STORE
    try:
        ads = get_ads_for_campaign(campaign_id, store_key=store)
        return jsonify({"ads": ads}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/campaigns/<campaign_id>/ads/<ad_id>", methods=["PUT"])
def update_campaign_ad(campaign_id: str, ad_id: str):
    payload = request.get_json(silent=True) or {}
    store = str(payload.get("store") or context.CURRENT_STORE)
    bid = float(payload.get("bidPercentage") or 8.0)
    try:
        result = update_ad_rate(campaign_id, ad_id, bid, store_key=store)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/campaigns/<campaign_id>", methods=["PUT"])
def update_campaign_route(campaign_id: str):
    """Update campaign name, bid rate, or pause/resume status."""
    payload = request.get_json(silent=True) or {}
    store = str(payload.get("store") or context.CURRENT_STORE)
    name = payload.get("name")
    bid = payload.get("bidPercentage")
    status = payload.get("status")
    try:
        result = update_campaign(
            campaign_id=campaign_id,
            name=name,
            bid_percentage=float(bid) if bid is not None else None,
            status=status,
            store_key=store,
        )
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/campaigns", methods=["POST"])
def create_campaign_route():
    """Create a new promoted listing campaign."""
    payload = request.get_json(silent=True) or {}
    store = str(payload.get("store") or context.CURRENT_STORE)
    name = str(payload.get("name") or "").strip()
    bid = float(payload.get("bidPercentage") or 8.0)
    listing_ids = payload.get("listingIds") or []
    if not name:
        return jsonify({"message": "Campaign name required"}), 400
    try:
        result = create_campaign_with_ad(
            title=name,
            bid_percentage=bid,
            listing_ids=[str(lid) for lid in listing_ids if lid],
            store_key=store,
        )
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/analytics", methods=["POST"])
def ebay_analytics():
    payload = request.get_json(silent=True) or {}
    listing_ids = payload.get("listingIds") or []
    store = str(payload.get("store") or context.CURRENT_STORE)
    start_date = payload.get("start_date") or None
    end_date = payload.get("end_date") or None
    try:
        from ebay import get_listing_performance
        result = get_listing_performance(listing_ids, store_key=store, date_start=start_date, date_end=end_date)
        return jsonify({
            "reports": result.get("reports") or [],
            "errors": result.get("errors") or [],
        }), 200
    except Exception as e:
        return jsonify({"message": str(e), "reports": [], "errors": []}), 200


@bp.route("/api/ebay/seller-summary", methods=["GET"])
def ebay_seller_summary():
    store = request.args.get("store") or context.CURRENT_STORE
    try:
        data = get_seller_summary(store_key=store)
        return jsonify(data), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/category", methods=["POST"])
def ebay_auto_category():
    payload = request.get_json(silent=True) or {}
    title = (payload.get("title") or "").strip()
    description = (payload.get("description") or "").strip()
    if not title:
        return jsonify({"message": "title required"}), 400
    try:
        result = auto_categorize(title, description)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/category-suggestions", methods=["POST"])
def ebay_category_suggestions():
    payload = request.get_json(silent=True) or {}
    query = (payload.get("query") or "").strip()
    if not query:
        return jsonify({"message": "Missing query"}), 400
    try:
        suggestions = get_category_suggestions(query)
        return jsonify({"categorySuggestions": suggestions}), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500


@bp.route("/api/ebay/browse-titles", methods=["POST"])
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


@bp.route("/api/ebay/policies", methods=["GET"])
def ebay_policies():
    store = request.args.get("store") or context.CURRENT_STORE
    try:
        policies = get_business_policies(store_key=store)
        return jsonify(policies), 200
    except Exception as e:
        return jsonify({"message": str(e)}), 500
