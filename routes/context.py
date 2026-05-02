"""Shared mutable state for route modules.

Both app.py and route blueprints import from here so there are no
circular-import issues.  Everything that is set once at startup
(PRODUCTS list, lock, store key) lives here; app.py populates the
list via _seed_from_db() and sets the run_monitor_check callback.
"""
from __future__ import annotations

import os
import threading
from typing import Any

# ---------------------------------------------------------------------------
# Shared mutable state
# ---------------------------------------------------------------------------

PRODUCTS: list[dict[str, Any]] = []
PRODUCTS_LOCK = threading.Lock()
DEFAULT_QUANTITY = 10
CURRENT_STORE = os.getenv("EBAY_DEFAULT_STORE") or "moissanite"
EBAY_TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "ebay_template.csv",
)

# ---------------------------------------------------------------------------
# Callback — set by app.py after defining the real function
# ---------------------------------------------------------------------------

run_monitor_check = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Monitor seed data — shared between app.py (_seed_monitor) and
# routes/admin.py (sync-skus title matching).
# ---------------------------------------------------------------------------

MONITOR_SEED: list[dict] = [
    {"sku": "EAR-0001", "ebay_listing_id": "366229304266", "name": "3CT VVS1 Moissanite Stud Earrings 925 Silver 18k White Gold Plated 7.5mm", "cost": 17.87 + 15,    "list": 79.99,  "margin": 0.35, "url": "https://www.alibaba.com/product-detail/Online-Store-Hot-Sale-USA-Warehouse_1601418396241.html"},
    {"sku": "RNG-0001", "ebay_listing_id": "366231805531", "name": "5CT Radiant Halo Pave Moissanite Engagement Ring 18K Gold Plate 925 Silver", "cost": 40.62 + 6,     "list": 109.99, "margin": 0.35, "url": "https://www.alibaba.com/product-detail/5-Carat-Moissanite-Eternity-Ring-925_1601487541045.html"},
    {"sku": "BRC-0001", "ebay_listing_id": "366234394890", "name": "Moissanite Tennis Bracelet VVS1 Silver 3mm 7 Inch Brand New", "cost": 46.0  + 10,    "list": 149.99, "margin": 0.35, "url": "https://www.alibaba.com/product-detail/US-in-Stock-VVS-Moissanite-Tennis_1601562144070.html"},
    {"sku": "RNG-0002", "ebay_listing_id": "366236394217", "name": "1CT VVS Moissanite Ring 925 Silver 18K Gold Plated GRA Wedding Women", "cost": 26.62,         "list": 79.99,  "margin": 0.35, "url": "https://www.alibaba.com/product-detail/Wholesale-Custom-925-Sterling-Silver-Moissanite_1601600577456.html"},
    {"sku": "EAR-0002", "ebay_listing_id": "366236364131", "name": "Real 925 Silver 11mm Moissanite Stud Earrings Screw Back 18K White Gold Plated", "cost": 27.9  + 15,    "list": 89.99,  "margin": 0.35, "url": "https://www.alibaba.com/product-detail/USA-Warehouse-Fast-Shipping-Square-Shape_1601456624667.html"},
    {"sku": "PDT-0001", "ebay_listing_id": "366239281519", "name": "Real 925 Silver Cross Iced Pendant MOISSANITE Necklace Passes Test Hip Hop GRA", "cost": 39.42 + 20,    "list": 129.99, "margin": 0.35, "url": "https://www.alibaba.com/product-detail/Hot-Sale-925-Sterling-Silver-Iced_1601472527910.html"},
    {"sku": "BRC-0002", "ebay_listing_id": "366239404444", "name": "Real Full Moissanite Tennis Bracelet S925 Silver Plated 18K White Gold Bracelet", "cost": 70.66,         "list": 169.99, "margin": 0.35, "url": "https://www.alibaba.com/product-detail/US-Warehouse-Ship-No-Tariffs-4mm_1601605392295.html"},
    {"sku": "EAR-0003", "ebay_listing_id": "366241942436", "name": "D/VVS1 Round Cut Moissanite Cluster Flower Stud Earrings 14K White Gold Plated", "cost": 25.44,         "list": 59.99,  "margin": 0.35, "url": "https://www.alibaba.com/product-detail/VVS-Moissanite-Diamond-Stud-GRA-Certified_1601527097729.html"},
    {"sku": "EAR-0004", "ebay_listing_id": "366241975846", "name": "Certified D Color VVS1 Moissanite Solitaire Stud Earrings Screwback", "cost": 14.06,         "list": 39.99,  "margin": 0.35, "url": "https://www.alibaba.com/product-detail/Classic-Rhodium-Plated-S925-Sterling-Silver_1601514329970.html"},
    {"sku": "EAR-0005", "ebay_listing_id": "366248660847", "name": "2CT 6.5mm VVS Moissanite Halo Stud Earrings 925 Silver 18K White Gold Plated GRA", "cost": 36.17,         "list": 89.99,  "margin": 0.35, "url": "https://www.amazon.com/Moissanite-Halo-Earrings-Studs-Hypoallergenic/dp/B0FR2ZNMBB/"},
    {"sku": "WCH-0001", "ebay_listing_id": "366249801904", "name": "11CT VVS1 Moissanite Diamond Iced Out Luxury Watch Bling Hip Hop", "cost": 492.22,        "list": 799.99, "margin": 0.30, "url": "https://www.amazon.com/USWEL-Moissanite-Automatic-Movement-Resistant/dp/B0FT2439NM/"},
    {"sku": "RNG-0003", "ebay_listing_id": "366251379123", "name": "Princess Cut Simulated Moissanite Engagement Ring 925 Silver 18K Gold Plated", "cost": 96.45,         "list": 219.99, "margin": 0.30, "url": "https://www.walmart.com/ip/JeenMata-Classic-1-Carat-Princess-Cut-Moissanite-Vintage-Beaded-Three-Stone-Victorian-Engagement-Ring-in-18K-White-Gold-over-Silver/678594036"},
    {"sku": "NEC-0001", "ebay_listing_id": "366251443844", "name": "925 Silver Real Moissanite Solitaire Pendant Necklace 18K Gold Plated GRA Gift", "cost": 28.17,         "list": 69.99,  "margin": 0.35, "url": "https://www.walmart.com/ip/JeenMata-Beautiful-1-Carat-Round-Cut-Moissanite-April-Birthstone-Solitaire-Pendant-Necklace-in-18K-White-Gold-over-Silver-Female-Adult/917151986"},
    {"sku": "BRC-0003", "ebay_listing_id": "366249970494", "name": "VVS Moissanite Tennis Bracelet Solid 925 Sterling Silver Men Women GRA certified", "cost": 236.24,        "list": 489.99, "margin": 0.30, "url": "https://www.amazon.com/gp/product/B0DXJXRQGN/"},
    {"sku": "EAR-0006", "ebay_listing_id": "366252720237", "name": "Real 2CT Moissanite Iced Round Stud Earrings 925 Silver 18K White Gold Plated", "cost": 74.78,         "list": 169.99, "margin": 0.35, "url": "https://www.walmart.com/ip/JeenMata-1-Carat-Round-Shaped-Moissanite-Solitaire-Stud-Earrings-4-Prong-In-18K-White-Gold-Plating-Over-Silver/5425209413"},
    {"sku": "EAR-0007", "ebay_listing_id": "366252645775", "name": "2 CT Oval Cut White Moissanite Solitaire Stud Earrings 18k White Gold Plated", "cost": 74.78,         "list": 169.99, "margin": 0.35, "url": "https://www.walmart.com/ip/JeenMata-1-Carat-Round-Shaped-Moissanite-Solitaire-Stud-Earrings-4-Prong-In-18K-White-Gold-Plating-Over-Silver/223809663"},
    {"sku": "BRC-0004", "ebay_listing_id": "366254170062", "name": "VVS1 Moissanite Miami Cuban Bracelet 925 Sterling Silver Iced Out 9.5mm 8in", "cost": 207.96+ 13.96, "list": 499.99, "margin": 0.30, "url": "https://silverpalaceinc.com/products/silver-925-rhodium-plated-moissanite-curb-9-5mm-bracelet-mgmb00089?variant=44163404169470"},
    {"sku": "RNG-0004", "ebay_listing_id": "366254370702", "name": "Square Moissanite Eternity Band Ring 925 Sterling Silver Pass Diamond Tester", "cost": 199.37+ 13.96, "list": 479.99, "margin": 0.30, "url": "https://silverpalaceinc.com/products/silver-925-rhodium-square-moissanite-stone-eternity-band-ring-mgmr00007?variant=44177007509758"},
    {"sku": "BRC-0005", "ebay_listing_id": "366259829685", "name": "4mm Moissanite Tennis Bracelet VVS1 925 Sterling Silver 7 Inch Round Cut", "cost": 186.96,        "list": 399.99, "margin": 0.30, "url": "https://www.etsy.com/listing/1727350371/2-5mm-certified-vvs1-round-cut"},
    {"sku": "EAR-0008", "ebay_listing_id": "366290178958", "name": "2.4Ct Princess Cut Moissanite Stud Earrings 925 Silver 18K White Gold Plated", "cost": 56.34,         "list": 129.99, "margin": 0.35, "url": "https://www.amazon.com/GEMQUEEN-Moissanite-Earrings-Studs-Women/dp/B0FSDXVHCC/"},
    {"sku": "EAR-0009", "ebay_listing_id": "366290197113", "name": "2.4Ct Princess Cut Moissanite Stud Earrings 925 Silver 18K Yellow Gold Plated", "cost": 57.42,         "list": 129.99, "margin": 0.35, "url": "https://www.amazon.com/GEMQUEEN-Moissanite-Earrings-Studs-Women/dp/B0FSF2RW7T/"},
    {"sku": "EAR-0010", "ebay_listing_id": "366252677194", "name": "Real 2CT Moissanite Square Halo Stud Earrings 925 Silver 18K White Gold Plated", "cost": 74.78,         "list": 169.99, "margin": 0.35, "url": "https://www.walmart.com/ip/JeenMata-1-Carat-Round-Shaped-Moissanite-Solitaire-Stud-Earrings-4-Prong-In-18K-White-Gold-Plating-Over-Silver/5413812861"},
]
