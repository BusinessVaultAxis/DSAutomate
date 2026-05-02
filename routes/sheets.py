from __future__ import annotations

import os

from flask import Blueprint, request, jsonify

from routes import context

bp = Blueprint("sheets", __name__)


@bp.route("/api/sheets/status", methods=["GET"])
def sheets_status():
    """Return Google Sheets integration configuration status."""
    sheet_id = os.getenv("GOOGLE_SHEET_ID", "")
    creds_path = os.getenv("GOOGLE_CREDENTIALS_PATH", "")
    configured = bool(sheet_id and creds_path and os.path.isfile(creds_path))
    return jsonify({
        "configured": configured,
        "hasSheetId": bool(sheet_id),
        "hasCredentials": bool(creds_path and os.path.isfile(creds_path)),
        "sheetId": sheet_id if sheet_id else None,
    }), 200


@bp.route("/api/sheets/sync", methods=["POST"])
def sheets_sync():
    """Sync selected products to the configured Google Sheet."""
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids", [])
    sheet_id = os.getenv("GOOGLE_SHEET_ID") or str(payload.get("sheetId") or "")
    creds_path = os.getenv("GOOGLE_CREDENTIALS_PATH", "")

    if not sheet_id:
        return jsonify({"message": "GOOGLE_SHEET_ID not configured in .env"}), 400

    if ids:
        ids_set = {int(i) for i in ids if isinstance(i, (int, float)) or str(i).isdigit()}
        with context.PRODUCTS_LOCK:
            selected = [p for p in context.PRODUCTS if p.get("id") in ids_set]
    else:
        # Sync all published products
        with context.PRODUCTS_LOCK:
            selected = [p for p in context.PRODUCTS if p.get("ebayStatus") == "published"]

    if not selected:
        return jsonify({"message": "No products to sync"}), 400

    try:
        from google_sheets import sync_products_batch
        result = sync_products_batch(selected)
        if not result.get("success") and result.get("error"):
            return jsonify({"message": result["error"]}), 500

        from db import log_google_sync
        for p in selected:
            log_google_sync(p.get("id", 0), sheet_id, 0)

        return jsonify({"synced": result.get("synced", 0), "failed": result.get("failed", 0)}), 200
    except ImportError:
        return jsonify({"message": "google-api-python-client not installed. Run: pip install google-api-python-client google-auth"}), 500
    except Exception as e:
        return jsonify({"message": str(e)}), 500
