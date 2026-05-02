from __future__ import annotations

import threading

from flask import Blueprint, request, jsonify

from db import (
    save_product,
    delete_product as db_delete_product,
)
from pricing import (
    compute_price_breakdown,
    money2,
    parse_price_to_float,
)
from scrapers import extract_product_data
from routes import context

bp = Blueprint("products", __name__)


@bp.route("/api/products", methods=["GET"])
def get_products():
    with context.PRODUCTS_LOCK:
        snapshot = list(context.PRODUCTS)
    return jsonify(snapshot), 200


@bp.route("/api/products/<int:product_id>", methods=["GET"])
def get_product(product_id: int):
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                return jsonify(p), 200
    return jsonify({"message": "Not found"}), 404


@bp.route("/api/products/<int:product_id>", methods=["PUT"])
def update_product(product_id: int):
    payload = request.get_json(silent=True) or {}
    with context.PRODUCTS_LOCK:
        for p in context.PRODUCTS:
            if p.get("id") == product_id:
                # Allow updating specific fields
                allowed = [
                    "ebayTitle", "title", "description", "listingPrice", "quantity",
                    "brand", "color", "type", "connectivity", "categoryId", "categoryName",
                    "promotedRate", "coverImageProcessed",
                ]
                for field in allowed:
                    if field in payload:
                        p[field] = payload[field]
                # Recompute price breakdown + profit/margin when price changes
                if "listingPrice" in payload:
                    lp = parse_price_to_float(payload["listingPrice"])
                    tc = parse_price_to_float(p.get("totalCost") or "")
                    if lp and tc:
                        bd = compute_price_breakdown(lp, tc)
                        p["priceBreakdown"] = bd
                        p["profit"] = money2(bd["profit"])
                        p["profitMargin"] = f"{bd['margin']:.1f}%"
                save_product(p)
                return jsonify(p), 200
    return jsonify({"message": "Not found"}), 404


@bp.route("/api/products/<int:product_id>", methods=["DELETE"])
def delete_product_route(product_id: int):
    with context.PRODUCTS_LOCK:
        idx = next((i for i, p in enumerate(context.PRODUCTS) if p.get("id") == product_id), None)
        if idx is None:
            return jsonify({"message": "Not found"}), 404
        context.PRODUCTS.pop(idx)
    db_delete_product(product_id)
    return jsonify({"deleted": True}), 200


@bp.route("/api/products/delete", methods=["POST"])
def bulk_delete_products():
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids", [])
    if not isinstance(ids, list):
        return jsonify({"message": "ids must be a list"}), 400
    ids_set = set(int(i) for i in ids if isinstance(i, (int, float)) or str(i).isdigit())
    with context.PRODUCTS_LOCK:
        to_keep = [p for p in context.PRODUCTS if p.get("id") not in ids_set]
        context.PRODUCTS[:] = to_keep
    for pid in ids_set:
        db_delete_product(pid)
    return jsonify({"deleted": len(ids_set)}), 200


@bp.route("/api/products/recheck-stock", methods=["POST"])
def recheck_stock():
    """Re-scrape stock status for all tracked products."""
    with context.PRODUCTS_LOCK:
        to_check = [dict(p) for p in context.PRODUCTS if p.get("originalUrl")]

    def _recheck():
        for p in to_check:
            try:
                extracted = extract_product_data(p["originalUrl"])
                in_stock = extracted.get("inStock", True)
                pid = p.get("id")
                if pid:
                    with context.PRODUCTS_LOCK:
                        for prod in context.PRODUCTS:
                            if prod.get("id") == pid:
                                prod["inStock"] = in_stock
                                save_product(prod)
                                break
            except Exception:
                pass

    threading.Thread(target=_recheck, daemon=True).start()
    return jsonify({"message": f"Stock recheck started for {len(to_check)} products"}), 200
