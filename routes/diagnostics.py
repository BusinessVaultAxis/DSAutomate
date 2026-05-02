from __future__ import annotations

import os

from flask import Blueprint, request, jsonify

from ebay import _load_ebay_user_tokens
from routes import context

bp = Blueprint("diagnostics", __name__)

_SETTINGS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "settings.json")
_SETTINGS_DEFAULTS = {
    "margin_under_200": 0.35,
    "margin_over_200": 0.30,
    "ebay_fee_pct": 0.136,
    "default_promoted_rate": 0.08,
    "monitor_interval_hours": 24,
    "monitoring_enabled": True,
}

_SKU_PREFIX_MAP_DEFAULT = {
    "EAR": ["earring", "stud", "ear"],
    "RNG": ["ring", "band"],
    "BRC": ["bracelet", "bangle", "tennis"],
    "NEC": ["necklace", "chain", "choker"],
    "PDT": ["pendant"],
    "WCH": ["watch", "timepiece"],
}


def _load_settings() -> dict:
    import json as _json
    try:
        with open(_SETTINGS_PATH, "r") as f:
            stored = _json.load(f)
        merged = dict(_SETTINGS_DEFAULTS)
        merged.update(stored)
        if "sku_prefix_map" not in merged:
            merged["sku_prefix_map"] = _SKU_PREFIX_MAP_DEFAULT
        return merged
    except Exception:
        result = dict(_SETTINGS_DEFAULTS)
        result["sku_prefix_map"] = _SKU_PREFIX_MAP_DEFAULT
        return result


def _save_settings(data: dict) -> None:
    import json as _json
    merged = dict(_SETTINGS_DEFAULTS)
    for k, default in _SETTINGS_DEFAULTS.items():
        if k not in data:
            continue
        if isinstance(default, bool):
            merged[k] = bool(data[k])
        else:
            try:
                merged[k] = float(data[k])
            except (ValueError, TypeError):
                pass
    if "sku_prefix_map" in data and isinstance(data["sku_prefix_map"], dict):
        merged["sku_prefix_map"] = data["sku_prefix_map"]
    else:
        try:
            with open(_SETTINGS_PATH, "r") as f:
                existing = _json.load(f)
            if "sku_prefix_map" in existing:
                merged["sku_prefix_map"] = existing["sku_prefix_map"]
        except Exception:
            pass
    with open(_SETTINGS_PATH, "w") as f:
        _json.dump(merged, f, indent=2)


@bp.route("/api/diagnostics", methods=["GET"])
def diagnostics():
    from db import _connect, _DB_LOCK
    with _DB_LOCK:
        conn = _connect()
        product_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        pub_count = conn.execute("SELECT COUNT(*) FROM published_listings").fetchone()[0]
        mon_rows = conn.execute("SELECT sku, ebay_listing_id, last_status, last_checked FROM monitor").fetchall()
        conn.close()

    mon_total = len(mon_rows)
    mon_bound = sum(1 for r in mon_rows if r["ebay_listing_id"])
    mon_in_stock = sum(1 for r in mon_rows if r["last_status"] == "in_stock")
    mon_check_failed = sum(1 for r in mon_rows if r["last_status"] == "check_failed")
    last_checked = max((r["last_checked"] or 0 for r in mon_rows), default=0)

    ebay_connected = False
    try:
        tokens = _load_ebay_user_tokens()
        ebay_connected = bool(tokens.get(context.CURRENT_STORE, {}).get("access_token"))
    except Exception:
        pass

    scraper_key = os.getenv("SCRAPER_API_KEY", "")
    scraper_key_prefix = f"{scraper_key[:8]}..." if scraper_key else ""

    return jsonify({
        "db": {
            "products": product_count,
            "published_listings": pub_count,
            "monitor_total": mon_total,
            "monitor_bound": mon_bound,
            "monitor_in_stock": mon_in_stock,
            "monitor_check_failed": mon_check_failed,
        },
        "ebay_connected": ebay_connected,
        "scraper_api_configured": bool(scraper_key),
        "scraper_api_key_prefix": scraper_key_prefix,
        "remove_bg_configured": bool(os.getenv("REMOVE_BG_API_KEY")),
        "last_monitor_check": last_checked if last_checked > 0 else None,
        "monitor_rows": [
            {
                "sku": r["sku"],
                "ebay_listing_id": r["ebay_listing_id"] or "",
                "last_status": r["last_status"] or "",
                "last_checked": r["last_checked"],
            }
            for r in mon_rows
        ],
    }), 200


@bp.route("/api/debug-report", methods=["GET"])
def debug_report():
    """Compile a full debug report as plain text for clipboard sharing."""
    import time as _time
    import subprocess
    from db import _connect, _DB_LOCK
    from urllib.parse import urlparse as _urlparse

    lines: list[str] = []
    lines.append("--- DSAUTOMATE DEBUG REPORT ---")
    lines.append(f"Generated: {_time.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    lines.append("")

    # === VERIFY STATUS ===
    lines.append("=== VERIFY STATUS ===")
    try:
        verify_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERIFY.sh")
        result = subprocess.run(["bash", verify_path], capture_output=True, text=True, timeout=10)
        lines.append(result.stdout.strip())
    except Exception as e:
        lines.append(f"Could not run VERIFY.sh: {e}")
    lines.append("")

    # === EBAY CONNECTION ===
    lines.append("=== EBAY CONNECTION ===")
    lines.append(f"Store: {context.CURRENT_STORE}")
    try:
        tokens = _load_ebay_user_tokens()
        store_tokens = tokens.get(context.CURRENT_STORE, {})
        connected = bool(store_tokens.get("access_token"))
        lines.append(f"Connected: {'yes' if connected else 'no'}")
        expires = store_tokens.get("expires_at")
        if expires:
            lines.append(f"Token expires: {_time.strftime('%Y-%m-%d %H:%M:%S', _time.localtime(expires))}")
    except Exception:
        lines.append("Connected: no (token file missing)")
    lines.append("")

    # === SKU MONITOR STATUS ===
    lines.append("=== SKU MONITOR STATUS ===")
    with _DB_LOCK:
        conn = _connect()
        mon_rows = conn.execute(
            "SELECT sku, supplier_url, last_status, last_checked, ebay_listing_id FROM monitor ORDER BY sku"
        ).fetchall()
        product_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        conn.close()

    for r in mon_rows:
        url = r["supplier_url"] or ""
        host = (_urlparse(url).netloc or "").lower()
        supplier = "alibaba" if "alibaba" in host else \
                   "amazon" if "amazon" in host else \
                   "walmart" if "walmart" in host else \
                   "silverpalace" if "silverpalace" in host else \
                   "etsy" if "etsy" in host else "unknown"
        checked = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(r["last_checked"])) if r["last_checked"] else "never"
        lines.append(f"{r['sku']:12} | {supplier:12} | {(r['last_status'] or 'unknown'):15} | {checked} | {url[:70]}")
    lines.append("")

    # === UNBOUND SKUS ===
    lines.append("=== UNBOUND SKUS ===")
    unbound = [r for r in mon_rows if not r["ebay_listing_id"]]
    if unbound:
        for r in unbound:
            lines.append(f"  {r['sku']} — no ebay_listing_id")
    else:
        lines.append("  All SKUs bound to eBay listings")
    lines.append("")

    # === RECENT ERRORS ===
    lines.append("=== RECENT ERRORS ===")
    failed = [r for r in mon_rows if r["last_status"] == "check_failed"]
    if failed:
        for r in failed:
            url = r["supplier_url"] or ""
            lines.append(f"  {r['sku']}: check_failed — {url[:60]}")
    else:
        lines.append("  No check failures")
    lines.append("")

    # === DB COUNTS ===
    mon_bound = sum(1 for r in mon_rows if r["ebay_listing_id"])
    lines.append("=== DB COUNTS ===")
    lines.append(f"Products: {product_count}")
    lines.append(f"Monitor entries: {len(mon_rows)}")
    lines.append(f"Bound SKUs: {mon_bound}/{len(mon_rows)}")
    lines.append("")

    # === APP STATE ===
    lines.append("=== APP STATE ===")
    flask_running = "yes"
    try:
        app_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
        with open(app_path, "r") as f:
            route_count = sum(1 for line in f if "@app.route(" in line)
        lines.append(f"Flask running: {flask_running}")
        lines.append(f"Routes in app.py: {route_count}")
    except Exception:
        lines.append(f"Flask running: {flask_running}")
        lines.append("Routes in app.py: unknown")

    scraper_key = os.getenv("SCRAPER_API_KEY", "")
    if scraper_key:
        lines.append(f"ScraperAPI: connected ({scraper_key[:8]}...)")
    else:
        lines.append("ScraperAPI: not set")
    lines.append(f"Remove.bg: {'connected' if os.getenv('REMOVE_BG_API_KEY') else 'not set'}")

    u2net_dir = os.path.expanduser("~/.u2net")
    if os.path.isdir(u2net_dir):
        models = [f for f in os.listdir(u2net_dir) if os.path.isfile(os.path.join(u2net_dir, f))]
        lines.append(f"Models downloaded: {', '.join(models) if models else 'none'}")
    else:
        lines.append("Models downloaded: none (~/.u2net not found)")
    lines.append("")

    # === SETTINGS ===
    settings = _load_settings()
    lines.append("=== SETTINGS ===")
    lines.append(f"Margin under $200: {settings.get('margin_under_200', 'N/A')}")
    lines.append(f"Margin over $200: {settings.get('margin_over_200', 'N/A')}")
    lines.append(f"eBay fee: {settings.get('ebay_fee_pct', 'N/A')}")
    lines.append(f"Promoted rate: {settings.get('default_promoted_rate', 'N/A')}")
    lines.append("")

    lines.append("--- END DEBUG REPORT ---")

    return "\n".join(lines), 200, {"Content-Type": "text/plain; charset=utf-8"}


@bp.route("/api/settings", methods=["GET"])
def get_settings():
    return jsonify(_load_settings()), 200


@bp.route("/api/settings", methods=["PUT"])
def put_settings():
    payload = request.get_json(silent=True) or {}
    _save_settings(payload)
    return jsonify(_load_settings()), 200


_SCRAPER_CREDITS_CACHE: dict = {"ts": 0.0, "data": None}
_SCRAPER_CREDITS_TTL = 3600  # 1 hour


@bp.route("/api/settings/scraper-credits", methods=["GET"])
def scraper_credits():
    """Fetch remaining ScraperAPI credits. Cached 1hr."""
    import time as _time
    import requests as _requests

    key = os.getenv("SCRAPER_API_KEY", "").strip()
    if not key:
        return jsonify({"remaining": None, "error": "unavailable"}), 200

    force = (request.args.get("refresh") or "").lower() in ("1", "true", "yes")
    now = _time.time()
    cached = _SCRAPER_CREDITS_CACHE.get("data")
    if not force and cached and (now - _SCRAPER_CREDITS_CACHE["ts"]) < _SCRAPER_CREDITS_TTL:
        return jsonify({**cached, "cached": True}), 200

    try:
        r = _requests.get(
            "https://api.scraperapi.com/account",
            params={"api_key": key},
            timeout=10,
        )
        if r.status_code != 200:
            return jsonify({"remaining": None, "error": "unavailable"}), 200
        body = r.json() or {}
        request_count = int(body.get("requestCount") or 0)
        request_limit = int(body.get("requestLimit") or 0)
        remaining_raw = body.get("remainingApiCalls")
        if remaining_raw is None:
            remaining = max(request_limit - request_count, 0) if request_limit else None
        else:
            remaining = int(remaining_raw)
        data = {"remaining": remaining, "used": request_count}
        _SCRAPER_CREDITS_CACHE["data"] = data
        _SCRAPER_CREDITS_CACHE["ts"] = now
        return jsonify({**data, "cached": False}), 200
    except Exception:
        return jsonify({"remaining": None, "error": "unavailable"}), 200
