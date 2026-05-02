"""Pure pricing math: margin tiers, fee calculations, price breakdown.

This module owns ONE concern: the math behind list-price/profit calculations.
No HTTP, no scraping, no title logic — just numbers.
"""
from __future__ import annotations
import math
import re


# ---------------------------------------------------------------------------
# Pricing constants
# ---------------------------------------------------------------------------

# Tiered margin targets:
#   cost < $200  → 35% margin floor
#   cost >= $200 → 30% margin floor
TARGET_PROFIT_MARGIN = 0.35         # default / low-cost tier
TARGET_PROFIT_MARGIN_HIGH = 0.30    # high-cost tier ($200+)
MARGIN_TIER_THRESHOLD = 200.0       # cost at which tier switches

# eBay fee constants (used in pricing breakdown)
EBAY_FEE_RATE = 0.136               # 13.6% final value fee
EBAY_FEE_FIXED = 0.40               # $0.40 per order
EBAY_PROMOTED_DEFAULT_RATE = 0.08   # 8% default promoted ad rate

DEFAULT_SHIPPING_COST = 6.50


def _margin_for_cost(cost: float) -> float:
    """Return the appropriate margin floor for a given supplier cost."""
    if cost >= MARGIN_TIER_THRESHOLD:
        return TARGET_PROFIT_MARGIN_HIGH
    return TARGET_PROFIT_MARGIN


def compute_price_breakdown(
    list_price: float,
    total_cost: float,
    promoted_rate: float = EBAY_PROMOTED_DEFAULT_RATE,
) -> dict:
    """
    Compute full margin breakdown for a listing.
    Returns dict with: ebayFee, promotedFee, totalFees, profit, margin, netAfterFees
    """
    ebay_fee = list_price * EBAY_FEE_RATE + EBAY_FEE_FIXED
    promoted_fee = list_price * promoted_rate
    total_fees = ebay_fee + promoted_fee
    net = list_price - total_fees
    profit = net - total_cost
    margin = (profit / list_price * 100) if list_price > 0 else 0.0
    return {
        "listPrice": round(list_price, 2),
        "totalCost": round(total_cost, 2),
        "ebayFee": round(ebay_fee, 2),
        "promotedFee": round(promoted_fee, 2),
        "promotedRate": round(promoted_rate * 100, 1),
        "totalFees": round(total_fees, 2),
        "netAfterFees": round(net, 2),
        "profit": round(profit, 2),
        "margin": round(margin, 1),
    }


def min_price_for_profit_margin(cost: float, margin: float | None = None) -> float:
    """Return minimum list price to achieve margin floor, using tiered logic if margin not given."""
    if margin is None:
        margin = _margin_for_cost(cost)
    denom = 1.0 - margin
    if denom <= 0:
        return cost
    return cost / denom


def money2(x: float | None) -> str:
    if x is None:
        return ""
    return f"{x:.2f}"


def parse_price_to_float(price_str: str):
    """Parse price strings like '$12.99', '12.99', or '1299' (cents) to float."""
    if price_str is None:
        return None
    raw = str(price_str).strip()
    if raw.lower() in ["n/a", "na", "none", ""]:
        return None
    had_decimal = "." in raw
    s = re.sub(r"[^0-9.]", "", raw)
    if not s:
        return None
    try:
        val = float(s)
    except Exception:
        return None
    # Supplier sometimes sends cents (e.g. 1299 → $12.99)
    if (not had_decimal) and val >= 1000:
        val = val / 100.0
    return val


def round_up_to_99(price: float | None) -> float | None:
    if price is None:
        return None
    base = math.floor(price)
    target = base + 0.99
    if price <= target + 1e-9:
        return round(target, 2)
    return round(base + 1 + 0.99, 2)
