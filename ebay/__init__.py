# eBay API client: OAuth, token management, and API calls.
#
# Responsibilities:
#   - Application-level OAuth (client_credentials grant)
#   - User-level OAuth (authorization_code + refresh_token grants)
#   - Persisting user tokens to a local JSON file
#   - Marketplace Insights API (sold-item signals)
#   - Browse API (active listing titles)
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
        "https://api.ebay.com/oauth/api_scope/sell.account",
        "https://api.ebay.com/oauth/api_scope/sell.inventory",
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
