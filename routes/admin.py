from __future__ import annotations

from flask import Blueprint, request, jsonify

from db import load_monitor_rows, set_monitor_ebay_listing_id
from ebay import get_active_listings_trading_api, set_listing_custom_label
from routes import context
from routes.context import MONITOR_SEED

bp = Blueprint("admin", __name__)

# Keyword fingerprints for matching eBay listing titles to monitor SKUs.
_SYNC_TITLE_KEYWORDS: dict[str, set[str]] = {
    "BRC-0004": {"cuban", "9.5mm", "moissanite", "bracelet", "miami", "iced"},
    "RNG-0004": {"eternity", "square", "moissanite", "ring", "band", "diamond tester"},
    "BRC-0001": {"tennis", "bracelet", "moissanite", "vvs", "gra certified"},
    "BRC-0002": {"4mm", "tennis", "bracelet", "moissanite", "round cut"},
    "BRC-0003": {"bracelet", "moissanite", "cuban", "full"},
    "BRC-0005": {"2.5mm", "bracelet", "vvs1"},
    "EAR-0001": {"stud", "earring", "moissanite", "7.5mm", "3ct"},
    "EAR-0002": {"square", "stud", "earring", "moissanite", "halo"},
    "EAR-0003": {"stud", "earring", "vvs", "gra", "6.5mm"},
    "EAR-0004": {"stud", "earring", "classic", "silver", "screw"},
    "EAR-0005": {"halo", "earring", "moissanite", "pave"},
    "EAR-0006": {"oval", "solitaire", "stud", "earring", "white gold"},
    "EAR-0007": {"solitaire", "stud", "earring", "yellow gold"},
    "EAR-0008": {"gemqueen", "stud", "moissanite"},
    "EAR-0009": {"gemqueen", "stud", "moissanite"},
    "EAR-0010": {"solitaire", "stud", "certified", "d color", "screwback"},
    "RNG-0001": {"eternity", "ring", "5 carat", "5ct"},
    "RNG-0002": {"sterling", "silver", "moissanite", "ring", "gra", "wedding"},
    "RNG-0003": {"princess", "engagement", "ring", "moissanite"},
    "NEC-0001": {"necklace", "pendant", "solitaire", "moissanite"},
    "PDT-0001": {"pendant", "cross", "iced", "sterling", "hip hop"},
    "WCH-0001": {"watch", "moissanite", "iced", "luxury", "hip hop"},
}


@bp.route("/api/admin/sync-skus", methods=["GET"])
def admin_sync_skus_state():
    """Read-only view of current monitor/eBay listing bindings."""
    rows = load_monitor_rows()
    return jsonify({
        "monitor": [
            {
                "sku": r["sku"],
                "ebay_listing_id": r.get("ebay_listing_id") or "",
                "monitor_variant": r.get("monitor_variant") or "",
                "last_status": r.get("last_status"),
            }
            for r in rows
        ],
        "bound": sum(1 for r in rows if r.get("ebay_listing_id")),
        "total": len(rows),
    }), 200


@bp.route("/api/admin/sync-skus", methods=["POST"])
def admin_sync_skus():
    """One-time sync: match live eBay listings to monitor SKUs by title keywords,
    set CustomLabel on eBay via ReviseItem, and bind ebay_listing_id in the DB.
    """
    store = request.args.get("store") or context.CURRENT_STORE

    try:
        listings = get_active_listings_trading_api(store_key=store)
    except Exception as e:
        return jsonify({"message": f"Failed to fetch listings: {e}"}), 500

    matched_and_set: list[dict] = []
    ambiguous: list[dict] = []
    already_had_sku: list[dict] = []
    unmatched: list[dict] = []

    _STOP_WORDS = {"the", "and", "for", "with", "new", "real", "from", "over", "out"}
    def _significant_words(text: str) -> set[str]:
        return {w for w in text.lower().split() if len(w) > 3 and w not in _STOP_WORDS}

    seed_names = {s["sku"]: s.get("name", "") for s in MONITOR_SEED}

    bound_skus: set[str] = set()

    for listing in listings:
        item_id = str(listing.get("listingId") or "")
        title = str(listing.get("title") or "")
        existing_sku = str(listing.get("sku") or "").strip()

        if existing_sku:
            try:
                set_monitor_ebay_listing_id(existing_sku, item_id)
            except Exception:
                pass
            bound_skus.add(existing_sku)
            already_had_sku.append({"itemId": item_id, "sku": existing_sku})
            continue

        title_lower = title.lower()
        title_words = _significant_words(title)

        name_matches: list[tuple[str, int]] = []
        for sku, seed_name in seed_names.items():
            if sku in bound_skus:
                continue
            if seed_name:
                seed_words = _significant_words(seed_name)
                overlap = len(title_words & seed_words)
                if overlap >= 3:
                    name_matches.append((sku, overlap))

        keyword_matches: list[tuple[str, int]] = []
        for sku, keywords in _SYNC_TITLE_KEYWORDS.items():
            if sku in bound_skus:
                continue
            hits = sum(1 for k in keywords if k in title_lower)
            if hits >= 2:
                keyword_matches.append((sku, hits))

        matches = name_matches if name_matches else keyword_matches
        matches.sort(key=lambda x: -x[1])

        confident = (
            len(matches) == 1
            or (len(matches) > 1 and matches[0][1] > matches[1][1])
        )

        if confident:
            sku = matches[0][0]
            bound_skus.add(sku)
            ebay_result = set_listing_custom_label(item_id, sku, store_key=store)
            try:
                set_monitor_ebay_listing_id(sku, item_id)
            except Exception:
                pass
            matched_and_set.append({
                "itemId": item_id,
                "title": title,
                "sku": sku,
                "ebay_success": ebay_result.get("success"),
                "ebay_errors": ebay_result.get("errors") or [],
            })
        elif matches:
            ambiguous.append({
                "itemId": item_id,
                "title": title,
                "candidates": [{"sku": s, "hits": h} for s, h in matches],
            })
        else:
            unmatched.append({"itemId": item_id, "title": title})

    return jsonify({
        "matched_and_set": matched_and_set,
        "ambiguous": ambiguous,
        "already_had_sku": already_had_sku,
        "unmatched": unmatched,
        "total_listings": len(listings),
    }), 200
