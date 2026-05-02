# eBay API client: OAuth, token management, and all eBay API integrations.
#
# Responsibilities:
#   - Application-level OAuth (client_credentials grant)
#   - User-level OAuth (authorization_code + refresh_token grants)
#   - Persisting user tokens to a local JSON file
#   - Marketplace Insights API (sold-item signals)
#   - Browse API (active listing titles)
#   - Inventory API (create/update/publish listings)
#   - Account API (business policies)
#   - Fulfillment API (orders)
#   - Marketing API (promoted listings)
#   - Analytics API (listing performance)
#   - Taxonomy API (category suggestions, item aspects)
#
# This module makes no HTML scraping or Playwright calls; those live in pricing/.
from __future__ import annotations
import base64
import datetime as _dt
import json
import math
import os
import re
import statistics
import time
from typing import Any
from urllib.parse import unquote

import requests


# ---------------------------------------------------------------------------
# Environment helpers
# ---------------------------------------------------------------------------

def _ebay_base_url() -> str:
    env = (os.getenv("EBAY_ENV") or "production").strip().lower()
    return "https://api.sandbox.ebay.com" if env == "sandbox" else "https://api.ebay.com"


def _ebay_marketplace_id() -> str:
    return (os.getenv("EBAY_MARKETPLACE_ID") or "EBAY_US").strip() or "EBAY_US"


def _ebay_auth_base() -> str:
    env = (os.getenv("EBAY_ENV") or "production").strip().lower()
    return (
        "https://auth.sandbox.ebay.com/oauth2/authorize"
        if env == "sandbox"
        else "https://auth.ebay.com/oauth2/authorize"
    )


def _ebay_identity_base() -> str:
    env = (os.getenv("EBAY_ENV") or "production").strip().lower()
    return "https://api.sandbox.ebay.com" if env == "sandbox" else "https://api.ebay.com"


def _ebay_runame() -> str:
    return (os.getenv("EBAY_RUNAME") or "").strip()


def _ebay_basic_auth_header() -> str:
    client_id = (os.getenv("EBAY_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("EBAY_CLIENT_SECRET") or "").strip()
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _ebay_decode_auth_code(code: str) -> str:
    """URL-decode an eBay authorization code before posting it."""
    return unquote((code or "").strip())


# ---------------------------------------------------------------------------
# Application-level OAuth (client_credentials)
# ---------------------------------------------------------------------------

_EBAY_TOKEN_CACHE: dict[str, Any] = {
    "access_token": None,
    "expires_at": 0.0,
    "scope": "",
    "env": "",
}


def _ebay_get_app_token(scopes: list[str]) -> str:
    """Get (and cache) an application OAuth token using client_credentials."""
    client_id = (os.getenv("EBAY_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("EBAY_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        raise RuntimeError("Missing EBAY_CLIENT_ID/EBAY_CLIENT_SECRET environment variables")

    scope_str = " ".join([s for s in scopes if s])
    env = (os.getenv("EBAY_ENV") or "production").strip().lower()

    now = time.time()
    cached = _EBAY_TOKEN_CACHE
    if (
        cached.get("access_token")
        and float(cached.get("expires_at") or 0) - 30.0 > now
        and cached.get("scope") == scope_str
        and cached.get("env") == env
    ):
        return str(cached["access_token"])

    token_url = f"{_ebay_base_url()}/identity/v1/oauth2/token"
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    resp = requests.post(
        token_url,
        headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "client_credentials", "scope": scope_str},
        timeout=20,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"eBay OAuth token error {resp.status_code}: {resp.text[:300]}")
    js = resp.json()
    access_token = js.get("access_token")
    expires_in = float(js.get("expires_in") or 0)
    if not access_token:
        raise RuntimeError(f"eBay OAuth token response missing access_token: {js}")

    cached["access_token"] = access_token
    cached["expires_at"] = now + max(0.0, expires_in)
    cached["scope"] = scope_str
    cached["env"] = env
    return str(access_token)


def _get_ebay_scope_token(scopes: list[str]) -> str:
    return _ebay_get_app_token(scopes)


# ---------------------------------------------------------------------------
# User-level OAuth (authorization_code + refresh_token grants)
# ---------------------------------------------------------------------------

_EBAY_USER_TOKEN_FILE = os.getenv("EBAY_USER_TOKEN_FILE") or "ebay_user_tokens.json"
_EBAY_DEFAULT_STORE = os.getenv("EBAY_DEFAULT_STORE") or "moissanite"


def _ebay_default_store() -> str:
    """Return the configured default eBay store key (env-overridable)."""
    return (os.getenv("EBAY_DEFAULT_STORE") or "moissanite").strip() or "moissanite"


def _ebay_token_file_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", _EBAY_USER_TOKEN_FILE)


def _load_ebay_user_tokens() -> dict[str, Any]:
    path = _ebay_token_file_path()
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def _save_ebay_user_tokens(data: dict[str, Any]) -> None:
    path = _ebay_token_file_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def _get_connected_store_tokens(store_key: str | None = None) -> dict[str, Any] | None:
    store = (store_key or _EBAY_DEFAULT_STORE).strip()
    data = _load_ebay_user_tokens()
    tokens = data.get(store)
    return tokens if isinstance(tokens, dict) else None


def _save_connected_store_tokens(tokens: dict[str, Any], store_key: str | None = None) -> None:
    store = (store_key or _EBAY_DEFAULT_STORE).strip()
    data = _load_ebay_user_tokens()
    data[store] = tokens
    _save_ebay_user_tokens(data)


def _ebay_exchange_user_code(code: str) -> dict[str, Any]:
    """Exchange an authorization code for user access + refresh tokens."""
    code = _ebay_decode_auth_code(code)
    if not code:
        raise RuntimeError("Missing eBay authorization code")
    runame = _ebay_runame()
    if not runame:
        raise RuntimeError("Missing EBAY_RUNAME environment variable")
    token_url = f"{_ebay_identity_base()}/identity/v1/oauth2/token"
    resp = requests.post(
        token_url,
        headers={"Authorization": _ebay_basic_auth_header(), "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": runame},
        timeout=25,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"eBay user token exchange error {resp.status_code}: {resp.text[:400]}")
    js = resp.json()
    access_token = js.get("access_token")
    refresh_token = js.get("refresh_token")
    if not access_token or not refresh_token:
        raise RuntimeError(f"eBay user token response missing required fields: {js}")
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": time.time() + float(js.get("expires_in") or 0),
        "refresh_expires_at": time.time() + float(js.get("refresh_token_expires_in") or 0),
        "scope": js.get("scope") or "",
        "token_type": js.get("token_type") or "User Access Token",
        "updated_at": _dt.datetime.utcnow().isoformat() + "Z",
    }


def _ebay_refresh_user_access_token(store_key: str | None = None) -> dict[str, Any]:
    tokens = _get_connected_store_tokens(store_key) or {}
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if not refresh_token:
        raise RuntimeError("No eBay refresh token saved. Connect the store first.")
    token_url = f"{_ebay_identity_base()}/identity/v1/oauth2/token"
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
    resp = requests.post(
        token_url,
        headers={"Authorization": _ebay_basic_auth_header(), "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "refresh_token", "refresh_token": refresh_token, "scope": scope},
        timeout=25,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"eBay refresh token error {resp.status_code}: {resp.text[:400]}")
    js = resp.json()
    access_token = js.get("access_token")
    if not access_token:
        raise RuntimeError(f"eBay refresh response missing access_token: {js}")
    tokens["access_token"] = access_token
    tokens["expires_at"] = time.time() + float(js.get("expires_in") or 0)
    if js.get("refresh_token"):
        tokens["refresh_token"] = js.get("refresh_token")
        tokens["refresh_expires_at"] = time.time() + float(js.get("refresh_token_expires_in") or 0)
    tokens["scope"] = js.get("scope") or tokens.get("scope") or ""
    tokens["updated_at"] = _dt.datetime.utcnow().isoformat() + "Z"
    _save_connected_store_tokens(tokens, store_key)
    return tokens


def _get_ebay_user_access_token(store_key: str | None = None) -> str:
    tokens = _get_connected_store_tokens(store_key) or {}
    if tokens.get("access_token") and float(tokens.get("expires_at") or 0) - 60 > time.time():
        return str(tokens["access_token"])
    refreshed = _ebay_refresh_user_access_token(store_key)
    return str(refreshed["access_token"])


# ---------------------------------------------------------------------------
# Generic eBay API request helper
# ---------------------------------------------------------------------------

def _ebay_request(
    method: str,
    path: str,
    *,
    token: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    marketplace: str | None = None,
) -> requests.Response:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if marketplace:
        headers["X-EBAY-C-MARKETPLACE-ID"] = marketplace
    return requests.request(
        method,
        f"{_ebay_identity_base()}{path}",
        headers=headers,
        params=params,
        json=json_body,
        timeout=30,
    )


def _normalize_browse_titles(items: list[dict[str, Any]]) -> list[str]:
    titles: list[str] = []
    seen: set[str] = set()
    for item in items or []:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        key = title.lower()
        if key in seen:
            continue
        seen.add(key)
        titles.append(title)
    return titles


# ---------------------------------------------------------------------------
# Marketplace Insights API (sold-item signals)
# ---------------------------------------------------------------------------

def _parse_iso_dt(s: str) -> _dt.datetime | None:
    try:
        if not s:
            return None
        return _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def marketplace_insights_item_sales_search(
    query: str,
    category_ids: list[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Call Marketplace Insights item_sales/search and return parsed JSON."""
    q = (query or "").strip()
    if not q:
        return {"itemSales": [], "total": 0, "limit": limit, "offset": offset}

    token = _ebay_get_app_token(["https://api.ebay.com/oauth/api_scope/buy.marketplace.insights"])
    url = f"{_ebay_base_url()}/buy/marketplace_insights/v1_beta/item_sales/search"
    params: dict[str, Any] = {
        "q": q,
        "limit": int(max(1, min(200, limit))),
        "offset": int(max(0, offset)),
    }
    if category_ids:
        params["category_ids"] = ",".join([str(c).strip() for c in category_ids if str(c).strip()])

    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": _ebay_marketplace_id(),
    }
    resp = requests.get(url, headers=headers, params=params, timeout=25)
    if resp.status_code >= 400:
        raise RuntimeError(f"Marketplace Insights error {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def compute_demand_from_marketplace_insights(query: str) -> dict[str, Any] | None:
    """Compute demand score + average price from Marketplace Insights sold signals."""
    q = (query or "").strip()
    if not q:
        return None

    js = marketplace_insights_item_sales_search(q, limit=50)
    items = js.get("itemSales") or []
    if not items:
        return {
            "score": "Blocked",
            "soldCount": 0,
            "avgPrice": None,
            "signals": {"recent7_qty": 0, "recent30_qty": 0, "recent30_items": 0},
            "methodUsed": "marketplace_insights_empty",
        }

    now = _dt.datetime.utcnow().replace(tzinfo=_dt.timezone.utc)
    qty_7 = qty_30 = items_30 = 0
    prices_30: list[float] = []
    raw_prices: list[float] = []

    for it in items:
        sold_qty = int(it.get("totalSoldQuantity") or 0)
        sold_dt = _parse_iso_dt(str(it.get("lastSoldDate") or ""))
        price_obj = it.get("lastSoldPrice") or {}
        price_val = None
        try:
            price_val = float(price_obj.get("value")) if price_obj.get("value") is not None else None
        except Exception:
            price_val = None

        if price_val is not None:
            raw_prices.append(price_val)

        if not sold_dt:
            continue

        age_days = (now - sold_dt).total_seconds() / 86400.0
        if age_days <= 30.0:
            items_30 += 1
            qty_30 += max(0, sold_qty)
            if price_val is not None:
                prices_30.append(price_val)
        if age_days <= 7.0:
            qty_7 += max(0, sold_qty)

    avg_price = None
    if prices_30:
        avg_price = float(statistics.median(prices_30))
    elif raw_prices:
        avg_price = float(statistics.median(raw_prices))

    if items_30 == 0 and qty_30 == 0 and qty_7 == 0:
        score = "Blocked"
    elif qty_7 >= 6 or qty_30 >= 20 or items_30 >= 15:
        score = "High"
    elif qty_7 >= 2 or qty_30 >= 6 or items_30 >= 5:
        score = "Medium"
    else:
        score = "Low"

    return {
        "score": score,
        "soldCount": int(qty_30),
        "avgPrice": avg_price,
        "signals": {"recent7_qty": int(qty_7), "recent30_qty": int(qty_30), "recent30_items": int(items_30)},
        "methodUsed": "marketplace_insights",
    }


def seo_titles_from_marketplace_insights(query: str, limit: int = 18) -> dict[str, Any]:
    """Fetch sold listing titles via Marketplace Insights for SEO title optimisation."""
    q = (query or "").strip()
    if not q:
        return {"titles": [], "methodUsed": "marketplace_insights_empty_query"}

    js = marketplace_insights_item_sales_search(q, limit=max(10, min(50, limit)))
    items = js.get("itemSales") or []

    now = _dt.datetime.utcnow().replace(tzinfo=_dt.timezone.utc)
    scored: list[tuple[float, str, dict[str, Any]]] = []

    for it in items:
        title = str(it.get("title") or "").strip()
        if not title:
            continue
        sold_qty = int(it.get("totalSoldQuantity") or 0)
        sold_dt = _parse_iso_dt(str(it.get("lastSoldDate") or ""))
        age_days = 9999.0
        if sold_dt:
            age_days = max(0.0, (now - sold_dt).total_seconds() / 86400.0)

        len_penalty = max(0.0, (len(title) - 80) / 40.0)
        recency = max(0.0, 1.0 - min(1.0, age_days / 30.0))
        score = (math.log1p(max(0, sold_qty)) * 2.0) + (recency * 3.0) - len_penalty
        scored.append((score, title, {"soldQty": sold_qty, "ageDays": age_days, "lastSoldDate": it.get("lastSoldDate")}))

    scored.sort(key=lambda x: x[0], reverse=True)
    titles = [t for _, t, _ in scored]
    meta = [{"title": t, **m, "score": s} for s, t, m in scored[: max(1, min(10, len(scored)))]]
    return {
        "titles": titles[:limit],
        "debug": {"top": meta, "totalCandidates": len(scored)},
        "methodUsed": "marketplace_insights",
    }


# ---------------------------------------------------------------------------
# Browse API — active listing titles (used for SEO title selection)
# ---------------------------------------------------------------------------

def browse_active_titles(query: str, limit: int = 12) -> dict[str, Any]:
    """Fetch active listing titles from the Browse API."""
    token = _get_ebay_scope_token(["https://api.ebay.com/oauth/api_scope"])
    resp = _ebay_request(
        "GET",
        "/buy/browse/v1/item_summary/search",
        token=token,
        params={"q": query, "limit": max(1, min(int(limit or 12), 20))},
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json()
    return {
        "titles": _normalize_browse_titles(js.get("itemSummaries") or [])[:limit],
        "rawCount": int(js.get("total") or 0),
        "methodUsed": "browse_active_titles",
        "fetchMode": "api_browse",
    }


# ---------------------------------------------------------------------------
# Taxonomy API
# ---------------------------------------------------------------------------

def get_category_suggestions(query: str, marketplace_id: str | None = None) -> list[dict[str, Any]]:
    """Return eBay category suggestions for a search query."""
    token = _ebay_get_app_token(["https://api.ebay.com/oauth/api_scope"])
    mid = marketplace_id or _ebay_marketplace_id()
    # Tree 0 = EBAY_US
    tree_id = {"EBAY_US": "0", "EBAY_GB": "3", "EBAY_AU": "15"}.get(mid, "0")
    resp = _ebay_request(
        "GET",
        f"/commerce/taxonomy/v1/category_tree/{tree_id}/get_category_suggestions",
        token=token,
        params={"q": query},
        marketplace=mid,
    )
    js = resp.json()
    return js.get("categorySuggestions") or []


def get_item_aspects_for_category(category_id: str, marketplace_id: str | None = None) -> list[dict[str, Any]]:
    """Return required + recommended item aspects for an eBay category."""
    token = _ebay_get_app_token(["https://api.ebay.com/oauth/api_scope"])
    mid = marketplace_id or _ebay_marketplace_id()
    tree_id = {"EBAY_US": "0", "EBAY_GB": "3", "EBAY_AU": "15"}.get(mid, "0")
    resp = _ebay_request(
        "GET",
        f"/commerce/taxonomy/v1/category_tree/{tree_id}/get_item_aspects_for_category",
        token=token,
        params={"category_id": category_id},
        marketplace=mid,
    )
    js = resp.json()
    return js.get("aspects") or []


def auto_categorize(title: str, description: str = "") -> dict[str, Any]:
    """
    Use Taxonomy API to auto-detect the best category and return item aspects.
    Returns: {categoryId, categoryName, aspects}
    """
    query = (title or "").strip()[:80]
    if not query:
        return {"categoryId": "42425", "categoryName": "Other", "aspects": []}
    try:
        suggestions = get_category_suggestions(query)
        if not suggestions:
            return {"categoryId": "42425", "categoryName": "Other", "aspects": []}
        best = suggestions[0]
        cat = best.get("category") or {}
        cat_id = str(cat.get("categoryId") or "42425")
        cat_name = str(cat.get("categoryName") or "Other")
        # Fetch aspects for this category
        try:
            aspects = get_item_aspects_for_category(cat_id)
        except Exception:
            aspects = []
        return {"categoryId": cat_id, "categoryName": cat_name, "aspects": aspects}
    except Exception:
        return {"categoryId": "42425", "categoryName": "Other", "aspects": []}


# ---------------------------------------------------------------------------
# Inventory API — create/update/publish listings
# ---------------------------------------------------------------------------

def _make_sku(product_id: int, title: str) -> str:
    """Generate a deterministic SKU for a product."""
    import hashlib
    slug = re.sub(r"[^a-z0-9]", "-", (title or "").lower())[:20].strip("-")
    h = hashlib.md5(f"{product_id}-{title}".encode()).hexdigest()[:6]
    return f"DSA-{product_id}-{slug}-{h}"


def create_or_replace_inventory_item(
    sku: str,
    title: str,
    description: str,
    price: float,
    quantity: int,
    image_urls: list[str],
    category_id: str,
    brand: str = "Unbranded",
    condition: str = "NEW",
    aspects: dict[str, list[str]] | None = None,
    store_key: str | None = None,
) -> dict[str, Any]:
    """
    Create or replace an inventory item (Inventory API).
    Returns the response dict.
    """
    token = _get_ebay_user_access_token(store_key)
    mid = _ebay_marketplace_id()

    # Build item specifics / aspects
    item_specifics = aspects or {}
    if brand and brand != "Unbranded":
        item_specifics.setdefault("Brand", [brand])
    if condition == "NEW":
        item_specifics.setdefault("Condition", ["New"])

    body: dict[str, Any] = {
        "product": {
            "title": title[:80],
            "description": description,
            "imageUrls": image_urls[:12],
            "aspects": item_specifics,
        },
        "condition": condition,
        "availability": {
            "shipToLocationAvailability": {
                "quantity": max(1, int(quantity))
            }
        },
    }

    resp = _ebay_request(
        "PUT",
        f"/sell/inventory/v1/inventory_item/{sku}",
        token=token,
        json_body=body,
        marketplace=mid,
    )
    return {"status": resp.status_code, "body": resp.text[:500] if resp.status_code >= 400 else ""}


def create_offer(
    sku: str,
    price: float,
    category_id: str,
    fulfillment_policy_id: str,
    payment_policy_id: str,
    return_policy_id: str,
    quantity: int = 10,
    store_key: str | None = None,
) -> dict[str, Any]:
    """
    Create an eBay offer for an inventory item.
    Returns: {offerId, status}
    """
    token = _get_ebay_user_access_token(store_key)
    mid = _ebay_marketplace_id()

    body: dict[str, Any] = {
        "sku": sku,
        "marketplaceId": mid,
        "format": "FIXED_PRICE",
        "listingDescription": "",
        "pricingSummary": {
            "price": {
                "value": f"{price:.2f}",
                "currency": "USD",
            }
        },
        "quantityLimitPerBuyer": 10,
        "categoryId": category_id,
        "merchantLocationKey": "default",
        "listingPolicies": {
            "fulfillmentPolicyId": fulfillment_policy_id,
            "paymentPolicyId": payment_policy_id,
            "returnPolicyId": return_policy_id,
        },
    }

    resp = _ebay_request(
        "POST",
        "/sell/inventory/v1/offer",
        token=token,
        json_body=body,
        marketplace=mid,
    )
    js = resp.json() if resp.content else {}
    return {
        "offerId": js.get("offerId"),
        "status": resp.status_code,
        "body": js,
    }


def publish_offer(offer_id: str, store_key: str | None = None) -> dict[str, Any]:
    """Publish an offer to make it live on eBay."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "POST",
        f"/sell/inventory/v1/offer/{offer_id}/publish",
        token=token,
        json_body={},
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json() if resp.content else {}
    return {
        "listingId": js.get("listingId"),
        "status": resp.status_code,
        "body": js,
    }


def _extract_trading_api_sku(item_xml: str) -> str:
    """Extract a listing's SKU from a Trading API <Item> XML fragment.

    eBay's GetMyeBaySelling response can carry the SKU in any of these
    locations depending on how the listing was created:
      - <SKU>X</SKU>                                        — top-level (Trading API publish, manual seller-hub entry with custom label)
      - <ApplicationData>X</ApplicationData>                — alternate custom-label slot
      - <Variations>…<Variation><SKU>X</SKU></Variation>    — variation listings (we take the first variation's SKU)

    Returns the first non-empty SKU found, or "".
    """
    # 1) Top-level <SKU> (must NOT match SellerSKU or other elements ending in SKU)
    m = re.search(r"<SKU>([^<]+)</SKU>", item_xml)
    if m and m.group(1).strip():
        return m.group(1).strip()

    # 2) Top-level <ApplicationData> — eBay's "custom label" shows up here on
    #    listings created outside the seller hub.
    m = re.search(r"<ApplicationData>([^<]+)</ApplicationData>", item_xml)
    if m and m.group(1).strip():
        return m.group(1).strip()

    # 3) First variation SKU on a multi-variation listing
    var_block = re.search(r"<Variations>(.*?)</Variations>", item_xml, re.DOTALL)
    if var_block:
        m = re.search(r"<SKU>([^<]+)</SKU>", var_block.group(1))
        if m and m.group(1).strip():
            return m.group(1).strip()

    return ""


def get_active_listings_trading_api(store_key: str | None = None, entries_per_page: int = 100) -> list[dict[str, Any]]:
    """
    Fetch active listings via the Trading API (GetMyeBaySelling).
    Returns listings in normalised Offer shape so Hub can render them identically.
    Used as fallback when Inventory API returns 0 results (listings created outside the API).
    """
    import logging as _log
    log = _log.getLogger("ebay.trading")
    token = _get_ebay_user_access_token(store_key)
    xml_body = f"""<?xml version="1.0" encoding="utf-8"?>
<GetMyeBaySellingRequest xmlns="urn:ebay:apis:eBLBaseComponents">
  <RequesterCredentials>
    <eBayAuthToken>{token}</eBayAuthToken>
  </RequesterCredentials>
  <ActiveList>
    <Include>true</Include>
    <Pagination>
      <EntriesPerPage>{min(200, entries_per_page)}</EntriesPerPage>
      <PageNumber>1</PageNumber>
    </Pagination>
  </ActiveList>
  <DetailLevel>ReturnAll</DetailLevel>
</GetMyeBaySellingRequest>"""

    base = _ebay_base_url()
    headers = {
        "X-EBAY-API-CALL-NAME": "GetMyeBaySelling",
        "X-EBAY-API-SITEID": "0",
        "X-EBAY-API-COMPATIBILITY-LEVEL": "967",
        "Content-Type": "text/xml",
    }
    try:
        resp = requests.post(
            f"{base}/ws/api.dll",
            headers=headers,
            data=xml_body.encode("utf-8"),
            timeout=30,
        )
        xml = resp.text or ""
    except Exception as e:
        raise RuntimeError(f"Trading API request failed: {e}")

    offers: list[dict[str, Any]] = []
    items = re.findall(r"<Item>(.*?)</Item>", xml, re.DOTALL)
    for item_xml in items:
        def _tag(tag: str) -> str:
            m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", item_xml, re.DOTALL)
            return (m.group(1) if m else "").strip()

        item_id = _tag("ItemID")
        title = _tag("Title")
        price_val = _tag("CurrentPrice") or _tag("BuyItNowPrice") or "0"
        qty_avail = _tag("QuantityAvailable") or _tag("Quantity") or "0"
        sku = _extract_trading_api_sku(item_xml)

        try:
            price_float = float(re.sub(r"[^0-9.]", "", price_val))
        except Exception:
            price_float = 0.0
        try:
            qty_int = int(re.sub(r"[^0-9]", "", qty_avail))
        except Exception:
            qty_int = 0

        if item_id:
            offers.append({
                "offerId": f"trading-{item_id}",
                "listingId": item_id,
                "sku": sku,
                "title": title,
                "status": "ACTIVE",
                "price": {"value": f"{price_float:.2f}", "currency": "USD"},
                "availableQuantity": qty_int,
                "inStock": qty_int > 0,
                "source": "trading_api",
            })

    # Diagnostic: count how many of the parsed listings carried a SKU.
    # If this is 0 the seller has not set custom-labels on their listings —
    # they need to add SKUs in the eBay seller hub for the monitor join to work.
    with_sku = sum(1 for o in offers if o.get("sku"))
    log.info("Trading API: %d/%d listings have SKUs", with_sku, len(offers))
    return offers


def set_listing_custom_label(item_id: str, sku: str,
                              store_key: str | None = None) -> dict[str, Any]:
    """Set CustomLabel (SKU) on an existing eBay listing via Trading API ReviseItem.

    Used by the one-time sync-skus admin endpoint to attach the canonical
    DSAutomate SKU to listings that were created manually on eBay before
    this tool existed. Does not modify any other listing field.
    """
    token = _get_ebay_user_access_token(store_key)
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<ReviseItemRequest xmlns="urn:ebay:apis:eBLBaseComponents">
  <RequesterCredentials>
    <eBayAuthToken>{token}</eBayAuthToken>
  </RequesterCredentials>
  <Item>
    <ItemID>{item_id}</ItemID>
    <SKU>{sku}</SKU>
  </Item>
</ReviseItemRequest>"""
    resp = requests.post(
        f"{_ebay_base_url()}/ws/api.dll",
        headers={
            "X-EBAY-API-CALL-NAME": "ReviseItem",
            "X-EBAY-API-SITEID": "0",
            "X-EBAY-API-COMPATIBILITY-LEVEL": "967",
            "Content-Type": "text/xml",
        },
        data=xml.encode("utf-8"),
        timeout=30,
    )
    body = resp.text or ""
    ack = re.search(r"<Ack>(.*?)</Ack>", body)
    errors = re.findall(r"<LongMessage>(.*?)</LongMessage>", body)
    success = (ack.group(1) if ack else "") in ("Success", "Warning")
    return {"success": success, "errors": errors, "itemId": item_id, "sku": sku}


def get_all_offers(store_key: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """
    Fetch all active offers/listings.
    Primary: Inventory API (listings created via API).
    Fallback: Trading API GetMyeBaySelling (all active listings including manually created ones).
    Merges and deduplicates by listingId.
    """
    token = _get_ebay_user_access_token(store_key)
    inv_offers: list[dict[str, Any]] = []
    try:
        resp = _ebay_request(
            "GET",
            "/sell/inventory/v1/offer",
            token=token,
            params={"limit": min(100, limit), "offset": 0},
            marketplace=_ebay_marketplace_id(),
        )
        js = resp.json() if resp.content else {}
        inv_offers = js.get("offers") or []
    except Exception:
        inv_offers = []

    # If Inventory API returned results use them; always also try Trading API
    # to pick up any listings not created via API.
    trading_offers: list[dict[str, Any]] = []
    try:
        trading_offers = get_active_listings_trading_api(store_key=store_key)
    except Exception:
        trading_offers = []

    # Merge: prefer Inventory API entries (richer data), deduplicate by listingId
    seen_listing_ids: set[str] = set()
    merged: list[dict[str, Any]] = []

    for o in inv_offers:
        lid = str(o.get("listingId") or "")
        merged.append(o)
        if lid:
            seen_listing_ids.add(lid)

    for o in trading_offers:
        lid = str(o.get("listingId") or "")
        if lid and lid in seen_listing_ids:
            continue  # already have it from Inventory API
        merged.append(o)
        if lid:
            seen_listing_ids.add(lid)

    return merged


def update_offer_price(offer_id: str, new_price: float, store_key: str | None = None) -> dict[str, Any]:
    """Update an offer's price."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "PUT",
        f"/sell/inventory/v1/offer/{offer_id}",
        token=token,
        json_body={
            "pricingSummary": {
                "price": {"value": f"{new_price:.2f}", "currency": "USD"}
            }
        },
        marketplace=_ebay_marketplace_id(),
    )
    return {"status": resp.status_code}


def update_offer_quantity(sku: str, quantity: int, store_key: str | None = None) -> dict[str, Any]:
    """Update inventory quantity for a SKU."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "POST",
        "/sell/inventory/v1/bulk_update_price_quantity",
        token=token,
        json_body={
            "requests": [{
                "sku": sku,
                "shipToLocationAvailability": {"quantity": max(0, int(quantity))},
            }]
        },
        marketplace=_ebay_marketplace_id(),
    )
    return {"status": resp.status_code}


def end_listing(offer_id: str, store_key: str | None = None) -> dict[str, Any]:
    """Withdraw (end) an active offer."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "POST",
        f"/sell/inventory/v1/offer/{offer_id}/withdraw",
        token=token,
        json_body={},
        marketplace=_ebay_marketplace_id(),
    )
    return {"status": resp.status_code}


# ---------------------------------------------------------------------------
# Account API — business policies
# ---------------------------------------------------------------------------

BUSINESS_POLICIES_OPT_IN_URL = "https://www.bizpolicies.ebay.com/"
BUSINESS_POLICIES_NOT_ENABLED_MESSAGE = (
    "Business Policies not enabled. Go to eBay Seller Hub → Account → "
    "Business Policies to opt in."
)


def get_business_policies(store_key: str | None = None) -> dict[str, Any]:
    """Fetch all business policies: fulfillment, payment, return.

    Returns notEligible=True (plus a helpful message + opt-in URL) when the
    seller account has not opted in to Business Policies. eBay returns 400
    with error 'User is not eligible' in that case — this is expected/normal
    and is not logged as an error.
    """
    token = _get_ebay_user_access_token(store_key)
    mid = _ebay_marketplace_id()
    out: dict[str, Any] = {}
    not_eligible_count = 0
    for key, path in {
        "fulfillmentPolicies": "/sell/account/v1/fulfillment_policy",
        "paymentPolicies": "/sell/account/v1/payment_policy",
        "returnPolicies": "/sell/account/v1/return_policy",
    }.items():
        try:
            resp = _ebay_request("GET", path, token=token, params={"marketplace_id": mid}, marketplace=mid)
            js = resp.json() if resp.content else {}
            if resp.status_code == 400:
                errors = js.get("errors") or []
                raw_msg = str(js).lower()
                if any("eligible" in str(e).lower() for e in errors) or "eligible" in raw_msg or "50010" in raw_msg:
                    not_eligible_count += 1
                    out[key] = []
                    continue
            out[key] = js.get(key) or []
        except Exception:
            out[key] = []
    if not_eligible_count == 3:
        out["notEligible"] = True
        out["message"] = BUSINESS_POLICIES_NOT_ENABLED_MESSAGE
        out["optInUrl"] = BUSINESS_POLICIES_OPT_IN_URL
    return out


def get_default_policy_ids(store_key: str | None = None) -> dict[str, str]:
    """Return the first available policy ID for each type."""
    policies = get_business_policies(store_key)
    result: dict[str, str] = {}
    for key, id_field in [
        ("fulfillmentPolicies", "fulfillmentPolicyId"),
        ("paymentPolicies", "paymentPolicyId"),
        ("returnPolicies", "returnPolicyId"),
    ]:
        items = policies.get(key) or []
        if items and isinstance(items[0], dict):
            result[id_field] = str(items[0].get(id_field) or "")
    return result


# ---------------------------------------------------------------------------
# Fulfillment API — orders
# ---------------------------------------------------------------------------

def get_orders(
    order_status: str | None = None,
    limit: int = 50,
    store_key: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch recent orders from the Fulfillment API (last 90 days)."""
    import logging as _log
    log = _log.getLogger("ebay.orders")
    token = _get_ebay_user_access_token(store_key)
    # Build date filter: last 90 days minimum
    from_dt = (_dt.datetime.utcnow() - _dt.timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    filters: list[str] = [f"creationdate:[{from_dt}..]"]
    if order_status:
        filters.append(f"orderfulfillmentstatus:{{{order_status}}}")
    params: dict[str, Any] = {
        "limit": min(50, limit),
        "filter": ",".join(filters),
    }
    resp = _ebay_request(
        "GET",
        "/sell/fulfillment/v1/order",
        token=token,
        params=params,
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json() if resp.content else {}
    log.info("eBay orders raw status=%s total=%s keys=%s", resp.status_code, js.get("total"), list(js.keys()))
    print(f"[ebay.orders] status={resp.status_code} total={js.get('total')} keys={list(js.keys())} raw={str(js)[:300]}", flush=True)
    return js.get("orders") or []


def get_order(order_id: str, store_key: str | None = None) -> dict[str, Any]:
    """Get a single order by ID."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "GET",
        f"/sell/fulfillment/v1/order/{order_id}",
        token=token,
        marketplace=_ebay_marketplace_id(),
    )
    return resp.json() if resp.content else {}


# ---------------------------------------------------------------------------
# Marketing API — promoted listings
# ---------------------------------------------------------------------------

def get_ad_campaigns(store_key: str | None = None) -> list[dict[str, Any]]:
    """Fetch all promoted listing campaigns (all types: CPS, CPC, etc.).

    eBay returns 400 (errorId 50176 StatusValuesRequired) when campaign_status
    is absent or null. Only RUNNING and PAUSED are accepted as a comma list —
    ENDED on its own is rejected by the marketing API.
    """
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "GET",
        "/sell/marketing/v1/ad_campaign",
        token=token,
        params={"limit": 200, "campaign_status": "RUNNING,PAUSED"},
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json() if resp.content else {}
    campaigns = js.get("campaigns") or js.get("adCampaigns") or []
    # Normalise: ensure each campaign has campaignStatus at top level
    out = []
    for c in campaigns:
        if not isinstance(c, dict):
            continue
        # Some versions nest status under fundingStrategy
        if not c.get("campaignStatus"):
            c["campaignStatus"] = c.get("status") or "UNKNOWN"
        out.append(c)
    return out


def get_ads_for_campaign(campaign_id: str, store_key: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Fetch ads (listings) within a campaign."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "GET",
        f"/sell/marketing/v1/ad_campaign/{campaign_id}/ad",
        token=token,
        params={"limit": min(100, limit)},
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json() if resp.content else {}
    return js.get("ads") or []


def update_ad_rate(campaign_id: str, ad_id: str, bid_percentage: float, store_key: str | None = None) -> dict[str, Any]:
    """Update a promoted listing's ad rate."""
    token = _get_ebay_user_access_token(store_key)
    resp = _ebay_request(
        "PUT",
        f"/sell/marketing/v1/ad_campaign/{campaign_id}/ad/{ad_id}",
        token=token,
        json_body={"bidPercentage": str(round(bid_percentage, 1))},
        marketplace=_ebay_marketplace_id(),
    )
    return {"status": resp.status_code}


def update_campaign(
    campaign_id: str,
    name: str | None = None,
    bid_percentage: float | None = None,
    status: str | None = None,
    store_key: str | None = None,
) -> dict[str, Any]:
    """Update a campaign: name, bid rate, or pause/resume status.

    status="PAUSED" → POST /pause
    status="RUNNING" → POST /resume
    name/bid updates → PUT /ad_campaign/{id}
    """
    token = _get_ebay_user_access_token(store_key)

    # Handle pause/resume via separate action endpoints
    if status:
        action = "pause" if status.upper() == "PAUSED" else "resume"
        resp = _ebay_request(
            "POST",
            f"/sell/marketing/v1/ad_campaign/{campaign_id}/{action}",
            token=token,
            json_body={},
            marketplace=_ebay_marketplace_id(),
        )
        return {"status": resp.status_code, "action": action}

    # Update name and/or bid rate
    body: dict[str, Any] = {}
    if name is not None:
        body["campaignName"] = str(name).strip()[:80]
    if bid_percentage is not None:
        body["fundingStrategy"] = {
            "bidPercentage": str(round(float(bid_percentage), 1)),
            "fundingModel": "COST_PER_SALE",
        }

    if not body:
        return {"status": 200, "note": "nothing_to_update"}

    resp = _ebay_request(
        "PUT",
        f"/sell/marketing/v1/ad_campaign/{campaign_id}",
        token=token,
        json_body=body,
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json() if resp.content else {}
    return {"status": resp.status_code, **js}


def create_campaign_with_ad(
    title: str,
    bid_percentage: float,
    listing_ids: list[str],
    store_key: str | None = None,
) -> dict[str, Any]:
    """Create a promoted listing campaign with ads for the given listing IDs."""
    import datetime as _dt
    token = _get_ebay_user_access_token(store_key)
    now_str = _dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
    body: dict[str, Any] = {
        "campaignName": title[:80],
        "campaignType": "COST_PER_SALE",
        "startDate": now_str,
        "fundingStrategy": {
            "bidPercentage": str(round(bid_percentage, 1)),
            "fundingModel": "COST_PER_SALE",
        },
        "marketplaceId": _ebay_marketplace_id(),
        "ads": [{"listingId": lid, "bidPercentage": str(round(bid_percentage, 1))} for lid in listing_ids],
    }
    resp = _ebay_request(
        "POST",
        "/sell/marketing/v1/ad_campaign",
        token=token,
        json_body=body,
        marketplace=_ebay_marketplace_id(),
    )
    js = resp.json() if resp.content else {}
    return {"campaignId": js.get("campaignId"), "status": resp.status_code, "body": js}


# ---------------------------------------------------------------------------
# Analytics API — listing performance
# ---------------------------------------------------------------------------

def _fetch_analytics_chunk(
    ids_chunk: list[str],
    token: str,
    date_start: str,
    date_end: str,
) -> dict[str, Any]:
    """Fetch analytics for a single chunk of up to 20 listing IDs."""
    ids_filter = "|".join(ids_chunk)
    start_fmt = date_start.replace("-", "")
    end_fmt = date_end.replace("-", "")
    params = {
        "dimension": "LISTING",
        "metric": "LISTING_IMPRESSION_TOTAL,LISTING_VIEWS_TOTAL",
        "filter": f"listing_ids:{{{ids_filter}}},date_range:[{start_fmt}..{end_fmt}]",
    }
    try:
        resp = _ebay_request(
            "GET",
            "/sell/analytics/v1/traffic_report",
            token=token,
            params=params,
            marketplace=_ebay_marketplace_id(),
        )
        js = resp.json() if resp.content else {}

        print(f"[analytics] params: {params}", flush=True)
        print(f"[analytics] HTTP status: {resp.status_code}", flush=True)
        print(f"[analytics] body: {js}", flush=True)
        if isinstance(js, dict) and js.get("errors"):
            print(f"[analytics] ERRORS: {js['errors']}", flush=True)

        # eBay traffic_report returns two possible formats:
        # Format A (current): {"header": {"metrics": [...]}, "records": [...]}
        #   records[].dimensionValues[0].value = listing ID
        #   records[].metricValues[i].value = metric (positional, keyed by header.metrics)
        # Format B (legacy docs): {"dimensionMetricValues": [...]}
        #   dimensionMetricValues[].dimension.value = listing ID
        #   dimensionMetricValues[].metricValues[].metricKey / .value
        api_errors = js.get("errors") if isinstance(js, dict) else None
        out = []

        # Format A: header + records
        records = js.get("records") or []
        if records:
            header_metrics = []
            header = js.get("header") or {}
            for m in header.get("metrics") or []:
                header_metrics.append(m.get("key") or "")
            for rec in records:
                dim_vals = rec.get("dimensionValues") or []
                listing_id = dim_vals[0].get("value") if dim_vals else ""
                if not listing_id:
                    continue
                metrics: dict[str, float] = {}
                for i, mv in enumerate(rec.get("metricValues") or []):
                    key = header_metrics[i] if i < len(header_metrics) else ""
                    val = mv.get("value")
                    try:
                        metrics[key] = float(val) if val is not None else 0.0
                    except (TypeError, ValueError):
                        metrics[key] = 0.0
                impressions = int(metrics.get("LISTING_IMPRESSION_TOTAL") or 0)
                views = int(metrics.get("LISTING_VIEWS_TOTAL") or 0)
                ctr = (views / impressions) if impressions > 0 else 0.0
                out.append({
                    "listingId": listing_id,
                    "impressions": impressions,
                    "clicks": views,
                    "ctr": ctr,
                })
        else:
            # Format B: dimensionMetricValues (legacy)
            for row in js.get("dimensionMetricValues") or []:
                dim = row.get("dimension") or {}
                listing_id = dim.get("value") or ""
                metrics = {}
                for mv in row.get("metricValues") or []:
                    key = mv.get("metricKey") or ""
                    val = mv.get("value")
                    try:
                        metrics[key] = float(val) if val is not None else 0.0
                    except (TypeError, ValueError):
                        metrics[key] = 0.0
                if not listing_id:
                    continue
                impressions = int(metrics.get("LISTING_IMPRESSION_TOTAL") or 0)
                views = int(metrics.get("LISTING_VIEWS_TOTAL") or 0)
                ctr = (views / impressions) if impressions > 0 else 0.0
                out.append({
                    "listingId": listing_id,
                    "impressions": impressions,
                    "clicks": views,
                    "ctr": ctr,
                })

        return {"reports": out, "errors": api_errors or []}
    except Exception as e:
        return {"reports": [], "errors": [{"message": str(e)}]}


def get_listing_performance(
    listing_ids: list[str],
    store_key: str | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
) -> dict[str, Any]:
    """Fetch impressions, views (clicks), and derived CTR from the Analytics API.

    GET /sell/analytics/v1/traffic_report
        dimension = LISTING
        metric    = LISTING_IMPRESSION_TOTAL,LISTING_VIEWS_TOTAL
        filter    = listing_ids:{id1|id2|id3}

    The Analytics API does not expose CLICK_THROUGH_RATE for the LISTING
    dimension (errorId 50002 'invalid metric'). Valid LISTING metrics are
    LISTING_IMPRESSION_TOTAL, LISTING_IMPRESSION_STORE, LISTING_VIEWS_TOTAL
    and the LISTING_VIEWS_SOURCE_* breakdowns. We treat a "view" (a buyer
    opening the listing detail page) as a click and derive CTR ourselves
    as views / impressions.

    Returns {reports: [...], errors: [...]} so the caller can distinguish
    between "API responded with no rows" (data not yet accumulated) and
    "API returned an error" (auth, scope, invalid filter, etc.).
    `ctr` is a fraction (0.025 = 2.5%) — the frontend multiplies by 100.
    """
    if not listing_ids:
        return {"reports": [], "errors": []}

    token = _get_ebay_user_access_token(store_key)

    # Clean IDs
    clean_ids = [lid for lid in listing_ids if lid]
    if not clean_ids:
        return {"reports": [], "errors": []}

    import datetime as _dt
    if not date_start:
        date_start = (_dt.date.today() - _dt.timedelta(days=30)).isoformat()
    if not date_end:
        date_end = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()

    # Split into chunks of 20 (eBay API limit per request)
    all_reports: list[dict] = []
    all_errors: list[dict] = []
    for i in range(0, len(clean_ids), 20):
        chunk = clean_ids[i:i + 20]
        result = _fetch_analytics_chunk(chunk, token, date_start, date_end)
        all_reports.extend(result.get("reports") or [])
        all_errors.extend(result.get("errors") or [])

    return {"reports": all_reports, "errors": all_errors}


def get_seller_summary(store_key: str | None = None) -> dict[str, Any]:
    """Get high-level seller performance metrics."""
    try:
        token = _get_ebay_user_access_token(store_key)
        resp = _ebay_request(
            "GET",
            "/sell/analytics/v1/seller_standards_profile",
            token=token,
            marketplace=_ebay_marketplace_id(),
        )
        return resp.json() if resp.content else {}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Image hosting — upload a base64 data URI to eBay Media API
# ---------------------------------------------------------------------------

def upload_image_to_ebay(data_uri: str, store_key: str | None = None) -> str | None:
    """Upload a base64-encoded image (data URI) to the eBay Media API.

    Returns the public image URL on success, or None on failure.
    eBay endpoint: POST /sell/media/v1_beta/media_file
    """
    if not data_uri or not data_uri.startswith("data:"):
        return None
    try:
        # Parse "data:<mime>;base64,<data>"
        header, b64data = data_uri.split(",", 1)
        mime = header.split(":")[1].split(";")[0]  # e.g. image/png
        img_bytes = base64.b64decode(b64data)
    except Exception:
        return None

    token = _get_ebay_user_access_token(store_key)
    if not token:
        return None

    base = _SANDBOX_BASE if _USE_SANDBOX else _PROD_BASE
    url = f"{base}/sell/media/v1_beta/media_file"

    # eBay requires multipart/form-data with a JSON metadata part + binary image part
    metadata = json.dumps({"mediaType": "IMAGE"})
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            files={
                "media": (None, metadata, "application/json"),
                "file": ("image.png", img_bytes, mime),
            },
            timeout=30,
        )
        if resp.status_code in (200, 201):
            body = resp.json()
            # Response: {"mediaId": "...", "mediaUrl": "https://..."}
            return body.get("mediaUrl") or body.get("imageUrl") or None
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Full publish flow (convenience wrapper)
# ---------------------------------------------------------------------------

def publish_product_to_ebay(
    product_id: int,
    title: str,
    description: str,
    price: float,
    quantity: int,
    image_urls: list[str],
    category_id: str,
    brand: str = "Unbranded",
    aspects: dict[str, list[str]] | None = None,
    store_key: str | None = None,
    promoted_rate: float = 0.0,
    sku: str | None = None,
) -> dict[str, Any]:
    """
    Full publish flow:
      1. Create/replace inventory item
      2. Get default business policies
      3. Create offer
      4. Publish offer
      5. Optionally create promoted listing campaign
    Returns: {sku, offerId, listingId, error}
    """
    # Use the provided SKU (auto-generated upstream) or fall back to the old hash-based SKU
    sku = (sku or "").strip() or _make_sku(product_id, title)

    # Step 1: Create inventory item
    inv_result = create_or_replace_inventory_item(
        sku=sku,
        title=title,
        description=description,
        price=price,
        quantity=quantity,
        image_urls=image_urls,
        category_id=category_id,
        brand=brand,
        aspects=aspects,
        store_key=store_key,
    )
    if inv_result["status"] >= 400:
        return {"error": f"Inventory item creation failed ({inv_result['status']}): {inv_result['body']}", "sku": sku}

    # Step 2: Get policies
    policies = get_default_policy_ids(store_key)
    fp_id = policies.get("fulfillmentPolicyId", "")
    pp_id = policies.get("paymentPolicyId", "")
    rp_id = policies.get("returnPolicyId", "")

    if not fp_id or not pp_id or not rp_id:
        return {"error": "Missing business policies. Configure fulfillment, payment, and return policies in eBay seller hub first.", "sku": sku}

    # Step 3: Create offer
    offer_result = create_offer(
        sku=sku,
        price=price,
        category_id=category_id,
        fulfillment_policy_id=fp_id,
        payment_policy_id=pp_id,
        return_policy_id=rp_id,
        quantity=quantity,
        store_key=store_key,
    )
    if offer_result["status"] >= 400:
        return {"error": f"Offer creation failed ({offer_result['status']}): {offer_result['body']}", "sku": sku}

    offer_id = offer_result.get("offerId")
    if not offer_id:
        return {"error": "No offerId returned from eBay", "sku": sku}

    # Step 4: Publish
    pub_result = publish_offer(offer_id, store_key=store_key)
    if pub_result["status"] >= 400:
        return {"error": f"Publish failed ({pub_result['status']}): {pub_result['body']}", "sku": sku, "offerId": offer_id}

    listing_id = pub_result.get("listingId")

    # Step 5: Promoted listing (optional)
    campaign_id = None
    if promoted_rate > 0 and listing_id:
        try:
            camp = create_campaign_with_ad(
                title=f"DSA Campaign - {title[:40]}",
                bid_percentage=promoted_rate,
                listing_ids=[listing_id],
                store_key=store_key,
            )
            campaign_id = camp.get("campaignId")
        except Exception:
            pass

    return {
        "sku": sku,
        "offerId": offer_id,
        "listingId": listing_id,
        "campaignId": campaign_id,
        "success": True,
    }
