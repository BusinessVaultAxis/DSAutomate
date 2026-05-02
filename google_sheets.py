"""
Google Sheets sync for DSAutomate.

Syncs published product data to a Google Sheet as backup and for sharing.
Uses a service account (GOOGLE_CREDENTIALS_PATH) and a target sheet (GOOGLE_SHEET_ID).
Both env vars are optional — all functions fail gracefully if not configured.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "")
GOOGLE_CREDENTIALS_PATH = os.getenv("GOOGLE_CREDENTIALS_PATH", "")


def _is_configured() -> bool:
    return bool(GOOGLE_SHEET_ID and GOOGLE_CREDENTIALS_PATH and os.path.isfile(GOOGLE_CREDENTIALS_PATH))


def _get_service():
    """Build and return a Google Sheets service object, or None if unavailable."""
    if not _is_configured():
        return None
    try:
        from google.oauth2 import service_account  # type: ignore
        from googleapiclient.discovery import build  # type: ignore

        creds = service_account.Credentials.from_service_account_file(
            GOOGLE_CREDENTIALS_PATH,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        return build("sheets", "v4", credentials=creds, cache_discovery=False)
    except Exception:
        return None


def _product_to_row(product: dict[str, Any]) -> list[str]:
    """Convert a product dict to a flat list of values for one sheet row."""
    return [
        str(product.get("id") or ""),
        str(product.get("ebayTitle") or product.get("title") or ""),
        str(product.get("originalUrl") or ""),
        str(product.get("supplierPrice") or ""),
        str(product.get("listingPrice") or ""),
        str(product.get("totalCost") or ""),
        str(product.get("profit") or ""),
        str(product.get("profitMargin") or ""),
        str(product.get("demandScore") or ""),
        str(product.get("ebayStatus") or ""),
        str(product.get("ebayListingId") or ""),
        str(product.get("ebaySku") or ""),
        str(product.get("categoryName") or product.get("categoryId") or ""),
        str(product.get("brand") or ""),
        str(product.get("inStock") if product.get("inStock") is not None else "True"),
        str(product.get("quantity") or ""),
        str(int(time.time())),
    ]


_HEADER_ROW = [
    "ID", "eBay Title", "Supplier URL", "Supplier Price", "List Price",
    "Total Cost", "Profit", "Margin", "Demand", "eBay Status",
    "eBay Listing ID", "SKU", "Category", "Brand", "In Stock", "Quantity",
    "Updated At",
]


def ensure_header(sheet_id: str, service: Any) -> None:
    """Write the header row if the sheet is empty."""
    resp = service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range="Sheet1!A1:Q1",
    ).execute()
    existing = resp.get("values") or []
    if not existing or existing[0] != _HEADER_ROW:
        service.spreadsheets().values().update(
            spreadsheetId=sheet_id,
            range="Sheet1!A1",
            valueInputOption="RAW",
            body={"values": [_HEADER_ROW]},
        ).execute()


def sync_product_to_sheet(product: dict[str, Any]) -> dict[str, Any]:
    """
    Append or update a product row in the configured Google Sheet.
    Returns {"success": True/False, "row": int | None, "error": str | None}
    """
    sheet_id = GOOGLE_SHEET_ID
    if not sheet_id:
        return {"success": False, "error": "GOOGLE_SHEET_ID not configured"}

    service = _get_service()
    if service is None:
        return {"success": False, "error": "Google Sheets API not available (check GOOGLE_CREDENTIALS_PATH)"}

    try:
        ensure_header(sheet_id, service)

        product_id = str(product.get("id") or "")
        row_data = _product_to_row(product)

        # Check if this product already has a row (search column A for matching ID)
        existing_resp = service.spreadsheets().values().get(
            spreadsheetId=sheet_id,
            range="Sheet1!A:A",
        ).execute()
        existing_ids = [r[0] if r else "" for r in (existing_resp.get("values") or [])]

        if product_id and product_id in existing_ids:
            row_idx = existing_ids.index(product_id) + 1  # 1-based
            service.spreadsheets().values().update(
                spreadsheetId=sheet_id,
                range=f"Sheet1!A{row_idx}",
                valueInputOption="RAW",
                body={"values": [row_data]},
            ).execute()
            return {"success": True, "row": row_idx, "action": "updated"}
        else:
            result = service.spreadsheets().values().append(
                spreadsheetId=sheet_id,
                range="Sheet1!A1",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": [row_data]},
            ).execute()
            updated_range = result.get("updates", {}).get("updatedRange", "")
            row_num = None
            if updated_range:
                import re
                m = re.search(r":?A(\d+)", updated_range)
                if m:
                    row_num = int(m.group(1))
            return {"success": True, "row": row_num, "action": "appended"}
    except Exception as e:
        return {"success": False, "error": str(e)[:300]}


def sync_products_batch(products: list[dict[str, Any]]) -> dict[str, Any]:
    """Sync multiple products to the sheet. Returns summary."""
    if not products:
        return {"success": True, "synced": 0, "failed": 0}

    service = _get_service()
    if service is None:
        return {"success": False, "error": "Google Sheets not configured", "synced": 0, "failed": len(products)}

    sheet_id = GOOGLE_SHEET_ID
    if not sheet_id:
        return {"success": False, "error": "GOOGLE_SHEET_ID not configured", "synced": 0, "failed": len(products)}

    synced = 0
    failed = 0
    errors: list[str] = []

    try:
        ensure_header(sheet_id, service)

        existing_resp = service.spreadsheets().values().get(
            spreadsheetId=sheet_id,
            range="Sheet1!A:A",
        ).execute()
        existing_ids = [r[0] if r else "" for r in (existing_resp.get("values") or [])]

        for product in products:
            try:
                product_id = str(product.get("id") or "")
                row_data = _product_to_row(product)

                if product_id and product_id in existing_ids:
                    row_idx = existing_ids.index(product_id) + 1
                    service.spreadsheets().values().update(
                        spreadsheetId=sheet_id,
                        range=f"Sheet1!A{row_idx}",
                        valueInputOption="RAW",
                        body={"values": [row_data]},
                    ).execute()
                else:
                    service.spreadsheets().values().append(
                        spreadsheetId=sheet_id,
                        range="Sheet1!A1",
                        valueInputOption="RAW",
                        insertDataOption="INSERT_ROWS",
                        body={"values": [row_data]},
                    ).execute()
                    # Add to known IDs to avoid duplicate appends
                    existing_ids.append(product_id)

                synced += 1
            except Exception as e:
                failed += 1
                errors.append(str(e)[:100])

    except Exception as e:
        return {"success": False, "error": str(e)[:300], "synced": synced, "failed": failed}

    return {"success": True, "synced": synced, "failed": failed, "errors": errors[:5]}


def sheets_configured() -> bool:
    """Return True if Google Sheets integration is fully configured."""
    return _is_configured()
