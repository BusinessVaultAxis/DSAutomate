from __future__ import annotations

import csv
import io

from flask import Blueprint, request, jsonify, Response

from images import collect_image_urls
from pricing import CAT_OTHER, parse_price_to_float
from pricing import smart_truncate_title
from routes import context

bp = Blueprint("export", __name__)


def load_ebay_template_rows() -> tuple[list[str], list[str]]:
    with open(context.EBAY_TEMPLATE_PATH, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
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


@bp.route("/api/export", methods=["POST"])
def export_products():
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids", [])

    if not isinstance(ids, list) or not all(isinstance(i, (int, float)) for i in ids):
        return jsonify({"message": "Invalid ids"}), 400

    ids_set = {int(i) for i in ids}
    with context.PRODUCTS_LOCK:
        selected = [p for p in context.PRODUCTS if p.get("id") in ids_set]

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
        qty = p.get("quantity", context.DEFAULT_QUANTITY)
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
