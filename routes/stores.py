from __future__ import annotations

from flask import Blueprint, request, jsonify

from ebay import _load_ebay_user_tokens
from routes import context

bp = Blueprint("stores", __name__)


@bp.route("/api/stores", methods=["GET"])
def list_stores():
    """Return all connected eBay stores."""
    tokens = _load_ebay_user_tokens()
    stores = []
    for key, data in tokens.items():
        if isinstance(data, dict):
            stores.append({
                "key": key,
                "connected": bool(data.get("refresh_token")),
                "updatedAt": data.get("updated_at"),
            })
    return jsonify({"stores": stores, "current": context.CURRENT_STORE}), 200


@bp.route("/api/stores/current", methods=["PUT"])
def set_current_store():
    payload = request.get_json(silent=True) or {}
    store = (payload.get("store") or "").strip()
    if not store:
        return jsonify({"message": "store required"}), 400
    context.CURRENT_STORE = store
    return jsonify({"current": context.CURRENT_STORE}), 200
