"""
SQLite persistence layer for DSAutomate.

All product, listing, and order data is persisted here so it survives
server restarts.  The in-memory PRODUCTS list in app.py is seeded from
this at startup and written back on every mutation.
"""
from __future__ import annotations
import json
import os
import re
import sqlite3
import threading
import time
from typing import Any

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dsautomate.db")
_DB_LOCK = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    """Create tables if they do not exist. Safe to call multiple times."""
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.executescript("""
        CREATE TABLE IF NOT EXISTS products (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            original_url    TEXT NOT NULL,
            data            TEXT NOT NULL,   -- full product dict as JSON
            store_key       TEXT NOT NULL DEFAULT 'default',
            created_at      REAL NOT NULL,
            updated_at      REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS published_listings (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id      INTEGER,
            store_key       TEXT NOT NULL,
            ebay_sku        TEXT,
            ebay_listing_id TEXT,
            ebay_status     TEXT DEFAULT 'active',
            data            TEXT,
            created_at      REAL NOT NULL,
            updated_at      REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS google_sync_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id  INTEGER,
            sheet_id    TEXT,
            row_index   INTEGER,
            synced_at   REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS monitor (
            sku             TEXT PRIMARY KEY,
            supplier_url    TEXT NOT NULL,
            last_checked    REAL,
            last_cost       REAL,
            last_status     TEXT DEFAULT 'active',
            alert_type      TEXT,          -- 'price_change' | 'out_of_stock' | null
            alert_message   TEXT,
            margin_rate     REAL NOT NULL DEFAULT 0.35,
            list_price      REAL,
            created_at      REAL NOT NULL
        );
        """)
        # Additive column migrations — safe to re-run
        for ddl in (
            "ALTER TABLE monitor ADD COLUMN ebay_listing_id TEXT",
            "ALTER TABLE monitor ADD COLUMN monitor_variant TEXT",
        ):
            try:
                conn.execute(ddl)
            except Exception:
                pass  # column already exists
        conn.commit()
        conn.close()


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------

def save_product(product: dict[str, Any], store_key: str = "default") -> int:
    """Insert or update a product. Returns the row id.

    Uses INSERT OR REPLACE so that a product with an explicit id is upserted
    correctly regardless of whether it already exists in the DB.
    """
    now = time.time()
    data_json = json.dumps(product)
    original_url = product.get("originalUrl", "")
    existing_id = product.get("id") or None

    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        if existing_id:
            # Upsert: preserves created_at if already present, else uses now
            cur.execute(
                """INSERT INTO products (id, original_url, data, store_key, created_at, updated_at)
                   VALUES (?, ?, ?, ?, COALESCE((SELECT created_at FROM products WHERE id=?), ?), ?)
                   ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at""",
                (existing_id, original_url, data_json, store_key, existing_id, now, now),
            )
            conn.commit()
            conn.close()
            return int(existing_id)
        else:
            cur.execute(
                "INSERT INTO products (original_url, data, store_key, created_at, updated_at) VALUES (?,?,?,?,?)",
                (original_url, data_json, store_key, now, now),
            )
            row_id = cur.lastrowid
            conn.commit()
            conn.close()
            return int(row_id or 0)


def load_all_products(store_key: str = "default") -> list[dict[str, Any]]:
    """Load all products for a store, ordered by creation time."""
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.execute(
            "SELECT id, data FROM products WHERE store_key=? ORDER BY created_at ASC",
            (store_key,),
        )
        rows = cur.fetchall()
        conn.close()
    out = []
    for row in rows:
        try:
            d = json.loads(row["data"])
            d["id"] = row["id"]
            out.append(d)
        except Exception:
            pass
    return out


def load_product(product_id: int) -> dict[str, Any] | None:
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.execute("SELECT id, data FROM products WHERE id=?", (product_id,))
        row = cur.fetchone()
        conn.close()
    if not row:
        return None
    try:
        d = json.loads(row["data"])
        d["id"] = row["id"]
        return d
    except Exception:
        return None


def delete_product(product_id: int) -> bool:
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.execute("DELETE FROM products WHERE id=?", (product_id,))
        changed = cur.rowcount > 0
        conn.commit()
        conn.close()
    return changed


# ---------------------------------------------------------------------------
# Published listings
# ---------------------------------------------------------------------------

def save_published_listing(
    product_id: int,
    store_key: str,
    ebay_sku: str,
    ebay_listing_id: str,
    data: dict[str, Any],
) -> int:
    now = time.time()
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO published_listings
               (product_id, store_key, ebay_sku, ebay_listing_id, data, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (product_id, store_key, ebay_sku, ebay_listing_id, json.dumps(data), now, now),
        )
        row_id = cur.lastrowid
        conn.commit()
        conn.close()
    return int(row_id or 0)


def load_published_listings(store_key: str = "default") -> list[dict[str, Any]]:
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM published_listings WHERE store_key=? ORDER BY created_at DESC",
            (store_key,),
        )
        rows = cur.fetchall()
        conn.close()
    out = []
    for row in rows:
        d = dict(row)
        try:
            d["data"] = json.loads(d.get("data") or "{}")
        except Exception:
            d["data"] = {}
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Google Sheets sync log
# ---------------------------------------------------------------------------

def log_google_sync(product_id: int, sheet_id: str, row_index: int) -> None:
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            "INSERT INTO google_sync_log (product_id, sheet_id, row_index, synced_at) VALUES (?,?,?,?)",
            (product_id, sheet_id, row_index, time.time()),
        )
        conn.commit()
        conn.close()


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------

def upsert_monitor(
    sku: str,
    supplier_url: str,
    last_cost: float,
    margin_rate: float,
    list_price: float | None = None,
) -> None:
    now = time.time()
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            """INSERT INTO monitor (sku, supplier_url, last_cost, margin_rate, list_price, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(sku) DO UPDATE SET
                 supplier_url=excluded.supplier_url,
                 last_cost=excluded.last_cost,
                 margin_rate=excluded.margin_rate,
                 list_price=COALESCE(excluded.list_price, monitor.list_price)
            """,
            (sku, supplier_url, last_cost, margin_rate, list_price, now),
        )
        conn.commit()
        conn.close()


def update_monitor_url(sku: str, supplier_url: str) -> None:
    """Update only the supplier_url for an existing monitor row (for URL slug changes)."""
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE monitor SET supplier_url=? WHERE sku=?",
            (supplier_url, sku),
        )
        conn.commit()
        conn.close()


def load_monitor_rows() -> list[dict[str, Any]]:
    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        cur.execute("SELECT * FROM monitor ORDER BY sku ASC")
        rows = cur.fetchall()
        conn.close()
    return [dict(r) for r in rows]


def update_monitor_check(
    sku: str,
    last_checked: float,
    last_cost: float,
    last_status: str,
    alert_type: str | None,
    alert_message: str | None,
) -> None:
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            """UPDATE monitor SET
               last_checked=?, last_cost=?, last_status=?,
               alert_type=?, alert_message=?
               WHERE sku=?""",
            (last_checked, last_cost, last_status, alert_type, alert_message, sku),
        )
        conn.commit()
        conn.close()


def set_monitor_ebay_listing_id(sku: str, ebay_listing_id: str) -> None:
    """Bind a monitor row to its eBay listing ID. Used by sync-skus and publish."""
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE monitor SET ebay_listing_id=? WHERE sku=?",
            (ebay_listing_id or "", sku),
        )
        conn.commit()
        conn.close()


def set_monitor_variant(sku: str, variant_name: str) -> None:
    """Bind a monitor row to a specific variant name (e.g. 'Size 7')."""
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE monitor SET monitor_variant=? WHERE sku=?",
            (variant_name or "", sku),
        )
        conn.commit()
        conn.close()


def clear_monitor_alert(sku: str) -> None:
    with _DB_LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE monitor SET alert_type=NULL, alert_message=NULL WHERE sku=?",
            (sku,),
        )
        conn.commit()
        conn.close()


# ---------------------------------------------------------------------------
# SKU generation
# ---------------------------------------------------------------------------

# Known prefixes and the corresponding product type keywords
_SKU_PREFIX_MAP: dict[str, list[str]] = {
    "EAR": ["earring", "stud", "ear"],
    "RNG": ["ring", "band"],
    "BRC": ["bracelet", "bangle", "tennis"],
    "NEC": ["necklace", "chain", "choker"],
    "PDT": ["pendant"],
    "WCH": ["watch", "timepiece"],
}
_SKU_DEFAULT_PREFIX = "GEN"


def _load_sku_prefix_map() -> dict[str, list[str]]:
    """Load SKU prefix map from settings.json, falling back to hardcoded defaults."""
    settings_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
    try:
        with open(settings_path, "r") as f:
            stored = json.load(f)
        custom_map = stored.get("sku_prefix_map")
        if isinstance(custom_map, dict) and custom_map:
            return {k: v if isinstance(v, list) else [v] for k, v in custom_map.items()}
    except Exception:
        pass
    return dict(_SKU_PREFIX_MAP)


def get_sku_prefix_for_type(product_type: str) -> str:
    """Return the SKU prefix for a given product type string."""
    t = (product_type or "").lower()
    prefix_map = _load_sku_prefix_map()
    for prefix, keywords in prefix_map.items():
        if any(k in t for k in keywords):
            return prefix
    return _SKU_DEFAULT_PREFIX


def get_next_sku(prefix: str) -> str:
    """Return the next available SKU for the given 3-letter prefix.

    Scans all products and published_listings tables to find the highest
    existing number for this prefix, then returns prefix-(number+1) zero-padded
    to 4 digits. E.g. prefix='EAR', highest used=10 → 'EAR-0011'.
    """
    prefix = (prefix or _SKU_DEFAULT_PREFIX).upper().strip()
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$", re.IGNORECASE)
    max_num = 0

    with _DB_LOCK:
        conn = _connect()
        cur = conn.cursor()
        # Scan published_listings.ebay_sku
        cur.execute("SELECT ebay_sku FROM published_listings WHERE ebay_sku LIKE ?", (f"{prefix}-%",))
        for row in cur.fetchall():
            m = pattern.match(row[0] or "")
            if m:
                max_num = max(max_num, int(m.group(1)))
        # Scan products.data for ebaySku field
        cur.execute("SELECT data FROM products")
        for row in cur.fetchall():
            try:
                d = json.loads(row[0] or "{}")
                sku = str(d.get("ebaySku") or "")
                m = pattern.match(sku)
                if m:
                    max_num = max(max_num, int(m.group(1)))
            except Exception:
                pass
        conn.close()

    # Also check the hardcoded monitor seeds — treat them as already used
    _SEED_SKUS = {
        "EAR": 10, "RNG": 4, "BRC": 5, "NEC": 1, "PDT": 1, "WCH": 1,
    }
    if prefix in _SEED_SKUS:
        max_num = max(max_num, _SEED_SKUS[prefix])

    next_num = max_num + 1
    return f"{prefix}-{next_num:04d}"


# Bootstrap on import
init_db()
