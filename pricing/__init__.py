# Demand scoring and pricing logic for eBay listings.
#
# Responsibilities:
#   - Price math (margin targets, .99 rounding)
#   - Title utilities (truncation, SKU-stripping, token overlap)
#   - Product attribute inference (brand, color, connectivity, category)
#   - eBay demand computation via three-tier fallback:
#       1. Marketplace Insights API  (via ebay/)
#       2. eBay RSS feed
#       3. Playwright / Chromium browser engine
#   - SEO title selection from comparable sold listings
from __future__ import annotations
import datetime
import email.utils
import html as html_lib
import json
import math
import os
import queue
import re
import shutil
import statistics
import threading
import time
from statistics import median
from typing import Any
from urllib.parse import quote_plus

import requests

from utils import normalize_whitespace
from ebay import compute_demand_from_marketplace_insights

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError
except Exception:
    sync_playwright = None  # type: ignore


# ---------------------------------------------------------------------------
# Pricing constants
# ---------------------------------------------------------------------------

TARGET_PROFIT_MARGIN = 0.30
DEFAULT_SHIPPING_COST = 6.50


# ---------------------------------------------------------------------------
# Price math utilities
# ---------------------------------------------------------------------------

def min_price_for_profit_margin(cost: float, margin: float) -> float:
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


# ---------------------------------------------------------------------------
# Title utilities
# ---------------------------------------------------------------------------

STOP_WORDS = {
    "the", "and", "or", "for", "with", "to", "of", "a", "an", "in", "on", "at",
    "new", "listing", "sale", "best", "fast", "free", "shipping",
}
WEAK_END_WORDS = {"in", "for", "with", "to", "and", "or", "of", "a", "an", "the", "&", "-", "|"}


def title_tokens(s: str) -> set[str]:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9\s\-]", " ", s)
    parts = re.split(r"[\s\-]+", s)
    toks: set[str] = set()
    for p in parts:
        p = p.strip()
        if not p or len(p) < 2:
            continue
        if p in STOP_WORDS:
            continue
        toks.add(p)
    return toks


def _strip_weak_ending_words(t: str, min_len_keep: int = 45) -> str:
    t = normalize_whitespace(t)
    if not t:
        return t
    while True:
        parts = t.split(" ")
        if len(parts) <= 1:
            return t
        last = parts[-1].strip().lower()
        if last in WEAK_END_WORDS or re.fullmatch(r"[-|&]+", last or ""):
            candidate = " ".join(parts[:-1]).strip()
            if len(candidate) >= min_len_keep:
                t = candidate
                continue
        break
    return t.rstrip(" -|,:;./")


def smart_truncate_title(title: str, max_len: int = 80) -> str:
    t = normalize_whitespace(title)
    if len(t) <= max_len:
        return _strip_weak_ending_words(t)
    cut = t[:max_len].rstrip()
    if max_len < len(t) and max_len > 10 and t[max_len - 1] != " " and t[max_len : max_len + 1].isalnum():
        last_space = cut.rfind(" ")
        if last_space > 40:
            cut = cut[:last_space].rstrip()
    cut = cut.rstrip(" -|,:;./")
    cut = _strip_weak_ending_words(cut)
    return cut


def ends_with_weak_word(t: str) -> bool:
    t = normalize_whitespace(t)
    if not t:
        return True
    last = t.split(" ")[-1].lower()
    return last in WEAK_END_WORDS


def pick_best_sold_title(supplier_title: str, sold_titles: list[str], max_considered: int = 25) -> str:
    sup = normalize_whitespace(supplier_title)
    sup_tokens = title_tokens(sup)
    if not sold_titles:
        return smart_truncate_title(sup, 80)

    best = None
    best_score = -1
    for i, t in enumerate(sold_titles[:max_considered]):
        t_norm = normalize_whitespace(t)
        t_80 = smart_truncate_title(t_norm, 80)
        overlap = len(sup_tokens & title_tokens(t_norm))
        recency_bonus = max(0, (max_considered - i)) / max_considered
        length_bonus = min(len(t_80), 80) / 80.0
        weak_penalty = 2.5 if ends_with_weak_word(t_80) else 0.0
        score = overlap * 10 + recency_bonus * 2 + length_bonus - weak_penalty
        if score > best_score:
            best_score = score
            best = t_80

    return best or smart_truncate_title(sold_titles[0], 80)


def strip_sku_suffix(title: str) -> str:
    """Remove trailing SKU / model codes often appended by suppliers."""
    if not title:
        return title
    t = (title or "").strip()
    t = t.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    t = re.sub(r"\s*\|\s*SKU\s*[:#]?\s*[A-Z0-9][A-Z0-9\-_/]{3,}\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*SKU\s*[:#]?\s*[A-Z0-9][A-Z0-9\-_/]{3,}\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*[-]\s*[A-Z0-9][A-Z0-9\-_/]{5,}\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*\(\s*(SKU\s*)?[A-Z0-9][A-Z0-9\-_/]{4,}\s*\)\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip()
    return t


# ---------------------------------------------------------------------------
# Product attribute inference
# ---------------------------------------------------------------------------

KNOWN_BRANDS = [
    "reiko", "apple", "iphone", "ipad", "samsung", "galaxy", "google", "pixel",
    "motorola", "moto", "oneplus", "lg", "sony", "nokia", "xiaomi", "huawei",
    "anker", "belkin", "otterbox", "spigen",
]
COLORS = [
    "black", "white", "blue", "red", "green", "pink", "purple", "yellow",
    "gray", "grey", "silver", "gold", "orange", "brown", "clear", "transparent",
]

# Category IDs for the eBay listing template
CAT_CABLES_ADAPTERS = "123422"
CAT_CASES = "20349"
CAT_HEADSETS = "80077"
CAT_MOUNTS = "35190"
CAT_OTHER = "42425"


def infer_brand(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    for b in KNOWN_BRANDS:
        if b in text:
            if b in ["iphone", "ipad", "apple"]:
                return "Apple"
            if b in ["galaxy", "samsung"]:
                return "Samsung"
            if b in ["google", "pixel"]:
                return "Google"
            if b == "reiko":
                return "Reiko"
            return b.capitalize()
    return "Unbranded"


def infer_connectivity(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    is_wireless = any(k in text for k in ["wireless", "bluetooth", "wifi", "wi-fi"])
    is_wired = any(k in text for k in ["usb", "cable", "wired", "lightning", "type-c", "type c", "aux", "3.5mm", "pd "])
    if is_wireless and is_wired:
        return "Both"
    if is_wireless:
        return "Wireless"
    if is_wired:
        return "Wired"
    return "Wired"


def infer_color(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    for c in COLORS:
        if c in text:
            if c == "grey":
                return "Gray"
            return c.capitalize()
    return "Does Not Apply"


def infer_type_and_category(title: str, desc: str) -> tuple[str, str]:
    t = f"{title} {desc}".lower()
    if any(k in t for k in ["case", "cover", "protector", "otterbox", "spigen", "bumper"]):
        return "Case", CAT_CASES
    if any(k in t for k in ["headset", "earbuds", "earphones", "airpods", "headphones"]):
        return "Headset", CAT_HEADSETS
    if any(k in t for k in ["mount", "holder", "stand", "car mount", "dashboard"]):
        return "Mount", CAT_MOUNTS
    if any(k in t for k in ["cable", "charger", "charging", "adapter", "usb", "type c", "type-c", "lightning", "pd", "power delivery"]):
        return "Cable/Adapter", CAT_CABLES_ADAPTERS
    return "Accessory", CAT_OTHER


def generate_listing_description(
    title: str,
    brand: str,
    inferred_type: str,
    connectivity: str,
    color: str,
) -> str:
    """Generate a consistent, CSV-safe plain-text eBay listing description."""
    safe_title = (title or "").strip()
    safe_brand = (brand or "").strip()
    safe_type = (inferred_type or "").strip()
    safe_conn = (connectivity or "").strip()
    safe_color = (color or "").strip()

    kw_parts = []
    if safe_brand and safe_brand.lower() not in safe_title.lower():
        kw_parts.append(safe_brand)
    if safe_type and safe_type.lower() not in safe_title.lower():
        kw_parts.append(safe_type)
    if safe_conn and safe_conn.lower() not in safe_title.lower():
        kw_parts.append(safe_conn)
    if safe_color and safe_color.lower() not in safe_title.lower():
        kw_parts.append(safe_color)

    lines: list[str] = []
    lines.append("ITEM DETAILS")
    lines.append(f"- Title: {safe_title}" if safe_title else "- Title: (see listing)")
    lines.append("- Condition: New")
    if safe_brand:
        lines.append(f"- Brand: {safe_brand}")
    if safe_type:
        lines.append(f"- Type: {safe_type}")
    if safe_conn:
        lines.append(f"- Connectivity: {safe_conn}")
    if safe_color:
        lines.append(f"- Color: {safe_color}")
    if kw_parts:
        lines.append(f"- Keywords: {safe_title} " + " ".join(kw_parts))
    lines.append("")
    lines.append("WHAT'S INCLUDED")
    lines.append("- 1x Item as shown")
    lines.append("")
    lines.append("SHIPPING")
    lines.append("- Fast shipping")
    lines.append("- Ships within 1 business day")
    lines.append("")
    lines.append("RETURNS")
    lines.append("- 30-day returns accepted")
    lines.append("")
    lines.append("NOTES")
    lines.append("- Please review photos and item specifics before purchase.")

    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# Playwright browser worker (eBay sold-listing scraper, demand engine fallback)
# ---------------------------------------------------------------------------

_PW_WORKERS: list[_PlaywrightWorker] = []
_PW_RR = 0


class _PWTaskBase:
    def __init__(self):
        self.done = threading.Event()
        self.result: dict[str, Any] = {}


class _PWDemandTask(_PWTaskBase):
    def __init__(self, query: str):
        super().__init__()
        self.kind = "demand"
        self.query = query


class _PWTitleTask(_PWTaskBase):
    def __init__(self, query: str, limit: int = 10):
        super().__init__()
        self.kind = "titles"
        self.query = query
        self.limit = limit


class _PlaywrightWorker(threading.Thread):
    """Long-lived daemon thread that owns a single Chromium browser instance.

    Accepts tasks from a queue so the browser is reused across requests rather
    than launched fresh each time (which would be very slow on Replit).
    """

    def __init__(self):
        super().__init__(daemon=True)
        self.q: "queue.Queue[_PWTaskBase]" = queue.Queue()
        self._stop = False
        self._pw = None
        self._browser = None
        self._last_nav = 0.0

    def stop(self):
        self._stop = True
        try:
            self.q.put_nowait(_PWDemandTask("__STOP__"))
        except Exception:
            pass

    def _ensure_browser(self):
        if sync_playwright is None:
            raise RuntimeError("playwright not installed in python env")
        if self._pw is None:
            self._pw = sync_playwright().start()
        if self._browser is None:
            chromium_path = (
                os.environ.get("CHROMIUM_PATH")
                or shutil.which("chromium")
                or shutil.which("chromium-browser")
                or shutil.which("google-chrome")
                or shutil.which("google-chrome-stable")
            )
            if not chromium_path:
                raise RuntimeError("System Chromium not found. Install 'chromium' in Replit System Dependencies.")
            self._browser = self._pw.chromium.launch(
                headless=True,
                executable_path=chromium_path,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )

    def _warmup(self):
        """One-time warmup per run to reduce bot sensitivity."""
        now = time.time()
        if now - self._last_nav < 8.0:
            return
        self._last_nav = now
        ctx = self._browser.new_context(
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            viewport={"width": 1280, "height": 720},
            locale="en-US",
        )
        page = ctx.new_page()
        try:
            page.goto("https://www.ebay.com", wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_timeout(400)
            except Exception:
                pass
        except Exception:
            pass
        try:
            page.close()
        except Exception:
            pass
        try:
            ctx.close()
        except Exception:
            pass

    @staticmethod
    def _looks_blocked(text: str) -> bool:
        t = (text or "").lower()
        markers = [
            "verify you're a human", "verify you are a human", "robot check",
            "access denied", "pardon our interruption", "unusual activity",
            "press and hold", "enable cookies", "security measure", "/oops", "captcha",
        ]
        return any(m in t for m in markers)

    def _dismiss_ebay_overlays(self, page) -> None:
        """Best-effort close cookie / consent / modal overlays."""
        frames = []
        try:
            frames = [page] + list(page.frames)
        except Exception:
            frames = [page]

        button_names = ["Accept all", "Accept All", "Accept", "I accept", "Agree", "I agree", "Got it", "OK"]
        for fr in frames:
            for name in button_names:
                try:
                    btn = fr.get_by_role("button", name=name)
                    if btn and btn.count() > 0:
                        btn.first.click(timeout=900)
                        try:
                            page.wait_for_timeout(200)
                        except Exception:
                            pass
                        break
                except Exception:
                    pass

        selectors = [
            "button#gdpr-banner-accept", "button[data-testid='gdpr-banner-accept']",
            "button[data-test-id='gdpr-banner-accept']", "button[aria-label='Accept all']",
            "button[aria-label='Accept']", "button[title='Accept']", "button[aria-label='Close']",
            "button[aria-label='close']", "button[title='Close']", "button[aria-label='Dismiss']",
            "button[aria-label='dismiss']", "button[data-close-dialog]", "button[class*='close']",
        ]
        for sel in selectors:
            try:
                el = page.query_selector(sel)
                if el:
                    el.click(timeout=900)
                    try:
                        page.wait_for_timeout(150)
                    except Exception:
                        pass
            except Exception:
                pass

        try:
            page.keyboard.press("Escape")
        except Exception:
            pass

        try:
            page.evaluate(
                """() => {
                    const killers = ['[role="dialog"]','[aria-modal="true"]','#gdpr-banner',
                                     '#consent_banner','.banner','.overlay','.modal'];
                    for (const sel of killers) {
                        document.querySelectorAll(sel).forEach(el => {
                            const st = window.getComputedStyle(el);
                            if (st && (st.position === 'fixed' || st.position === 'sticky')
                                    && (parseFloat(st.zIndex||'0') >= 100)) {
                                el.style.display = 'none';
                                el.style.visibility = 'hidden';
                            }
                        });
                    }
                }"""
            )
        except Exception:
            pass

    def _wait_for_results(self, page, timeout_ms: int = 12000) -> None:
        """Wait for eBay result cards or a clear empty state."""
        try:
            page.wait_for_selector("ul.srp-results", timeout=timeout_ms)
        except Exception:
            pass
        try:
            page.wait_for_selector("li.s-item", timeout=timeout_ms)
        except Exception:
            pass
        try:
            page.wait_for_timeout(450)
        except Exception:
            pass

    def _extract_sold_titles_from_page(self, page, limit: int = 10) -> list[str]:
        """Extract SOLD listing titles from an eBay search result page."""
        titles: list[str] = []

        def add_title(t: str):
            t = (t or "").strip()
            if not t:
                return
            low = t.lower().strip()
            if low in ("shop on ebay",):
                return
            t2 = re.sub(r"^new\s+listing\s*:?:?\s*", "", t, flags=re.I).strip()
            if not t2:
                return
            titles.append(t2)

        try:
            cards = page.query_selector_all("li.s-item")
        except Exception:
            cards = []

        title_selectors = [
            "h3.s-item__title",
            "div.s-item__title span[role='heading']",
            "div.s-item__title span",
            "span.s-item__title",
        ]

        for c in cards:
            if len(titles) >= limit:
                break
            txt = ""
            for sel in title_selectors:
                try:
                    el = c.query_selector(sel)
                    if el:
                        txt = (el.inner_text() or "").strip()
                        if txt:
                            break
                except Exception:
                    continue
            if not txt:
                try:
                    a = c.query_selector("a.s-item__link[aria-label]")
                    if a:
                        txt = (a.get_attribute("aria-label") or "").strip()
                except Exception:
                    pass
            add_title(txt)

        seen: set[str] = set()
        out: list[str] = []
        for t in titles:
            key = t.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
            if len(out) >= limit:
                break
        return out

    def _count_result_cards(self, page) -> int:
        """Count listing cards as a fallback when sold dates are not visible."""
        count = 0
        try:
            cards = page.query_selector_all("li.s-item")
        except Exception:
            cards = []
        for c in cards:
            try:
                t_el = c.query_selector("h3.s-item__title") or c.query_selector("div.s-item__title")
                t = (t_el.inner_text() if t_el else "").strip()
                if not t or t.lower() in ("shop on ebay",):
                    continue
                count += 1
            except Exception:
                continue
        return count

    def _extract_sold_dates(self, text: str) -> list[datetime.datetime]:
        """Parse 'Sold Jan 13, 2026' style dates from page text."""
        if not text:
            return []
        dates = []
        for m in re.finditer(r"\bSold\s+([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{4})\b", text):
            mon, day, year = m.group(1), m.group(2), m.group(3)
            try:
                dt = datetime.datetime.strptime(f"{mon} {day} {year}", "%b %d %Y")
            except Exception:
                try:
                    dt = datetime.datetime.strptime(f"{mon} {day} {year}", "%B %d %Y")
                except Exception:
                    continue
            dates.append(dt)
        return dates

    def scrape_demand(self, query: str) -> dict[str, Any]:
        self._ensure_browser()
        self._warmup()
        time.sleep(0.25)

        url = "https://www.ebay.com/sch/i.html?_nkw=" + quote_plus(query) + "&LH_Sold=1&LH_Complete=1&rt=nc&_ipg=25"
        ctx = self._browser.new_context(
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            viewport={"width": 1280, "height": 720},
            locale="en-US",
        )
        try:
            ctx.route(
                "**/*",
                lambda route, request: route.abort()
                if request.resource_type in ("image", "media", "font")
                else route.continue_(),
            )
        except Exception:
            pass

        page = ctx.new_page()
        try:
            try:
                page.set_default_navigation_timeout(45000)
                page.set_default_timeout(20000)
            except Exception:
                pass

            pages_checked = 1
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                page.goto(url, wait_until="commit", timeout=45000)

            self._wait_for_results(page)
            self._dismiss_ebay_overlays(page)

            body_text = ""
            html_text = ""
            try:
                body_text = page.inner_text("body")
            except Exception:
                body_text = ""
            try:
                html_text = page.content()
            except Exception:
                html_text = ""

            combined = (body_text or "") + "\n" + (html_text or "")
            blocked = self._looks_blocked(combined) or ("/oops" in (page.url or "").lower())

            sold_markers: list[str] = []
            if not blocked:
                try:
                    for el in page.query_selector_all("span:has-text('Sold')"):
                        try:
                            txt = (el.inner_text() or "").strip()
                            if txt.startswith("Sold"):
                                sold_markers.append(txt)
                        except Exception:
                            pass
                except Exception:
                    pass

            sold_dates = self._extract_sold_dates("\n".join(sold_markers) + "\n" + combined)
            now = datetime.datetime.utcnow()
            sold7 = sum(1 for d in sold_dates if (now - d).days <= 7)
            sold30 = sum(1 for d in sold_dates if (now - d).days <= 30)

            fallback_cardcount = False
            if (not blocked) and len(sold_dates) == 0:
                fallback_cardcount = True
                c1 = self._count_result_cards(page)
                c2 = 0
                try:
                    url2 = url + "&_pgn=2"
                    pages_checked = 2
                    page.goto(url2, wait_until="domcontentloaded", timeout=45000)
                    self._wait_for_results(page)
                    self._dismiss_ebay_overlays(page)
                    c2 = self._count_result_cards(page)
                except Exception:
                    c2 = 0
                sold30 = int(max(0, c1 + c2))
                sold7 = int(max(0, min(sold30, c1)))

            if sold7 > sold30:
                sold7 = sold30

            if blocked:
                method = "playwright_blocked"
            elif len(sold_dates) > 0:
                method = "playwright_sold_dates"
            elif fallback_cardcount:
                method = "playwright_cardcount"
            else:
                method = "playwright_no_dates"

            if blocked:
                score = "Blocked"
            else:
                if sold30 >= 60 or sold7 >= 25:
                    score = "High"
                elif sold30 >= 20 or sold7 >= 10:
                    score = "Medium"
                else:
                    score = "Low"

            return {
                "sold7d": int(sold7),
                "sold30d": int(sold30),
                "demandScore": score,
                "blockedDetected": bool(blocked),
                "fetchMode": "playwright_chromium",
                "methodUsed": method,
                "pagesChecked": int(pages_checked),
                "titlesParsed": int(len(sold_dates)),
                "pricesParsed": 0,
                "countMatch": "",
                "debugBodySample": (body_text[:500] if blocked else ""),
                "engineVersion": "pw-worker-v3",
            }

        except PWTimeoutError:
            return {
                "sold7d": 0, "sold30d": 0, "demandScore": "Blocked",
                "blockedDetected": False, "timedOut": True,
                "fetchMode": "playwright_chromium", "methodUsed": "playwright_timeout",
                "pagesChecked": 1, "titlesParsed": 0, "pricesParsed": 0,
                "countMatch": "", "engineVersion": "pw-worker-v3",
            }
        finally:
            try:
                page.close()
            except Exception:
                pass
            try:
                ctx.close()
            except Exception:
                pass

    def scrape_sold_titles(self, query: str, limit: int = 10) -> dict[str, Any]:
        """Fetch SOLD listing titles for SEO title optimisation."""
        self._ensure_browser()
        self._warmup()
        time.sleep(0.25)

        url = "https://www.ebay.com/sch/i.html?_nkw=" + quote_plus(query) + "&LH_Sold=1&LH_Complete=1&rt=nc&_ipg=25"
        ctx = self._browser.new_context(
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            viewport={"width": 1280, "height": 720},
            locale="en-US",
        )
        try:
            ctx.route(
                "**/*",
                lambda route, request: route.abort()
                if request.resource_type in ("image", "media", "font")
                else route.continue_(),
            )
        except Exception:
            pass

        page = ctx.new_page()
        try:
            try:
                page.set_default_navigation_timeout(45000)
                page.set_default_timeout(20000)
            except Exception:
                pass
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                page.goto(url, wait_until="commit", timeout=45000)

            self._wait_for_results(page, timeout_ms=14000)
            self._dismiss_ebay_overlays(page)

            body_text = ""
            try:
                body_text = page.inner_text("body")
            except Exception:
                body_text = ""

            blocked = self._looks_blocked(body_text) or ("/oops" in (page.url or "").lower())
            if blocked:
                return {
                    "titles": [], "blockedDetected": True,
                    "fetchMode": "playwright_chromium", "methodUsed": "playwright_blocked", "query": query,
                }

            titles = self._extract_sold_titles_from_page(page, limit=max(1, int(limit or 10)))
            return {
                "titles": titles, "blockedDetected": False,
                "fetchMode": "playwright_chromium", "methodUsed": "playwright_sold_titles", "query": query,
            }
        except PWTimeoutError:
            return {
                "titles": [], "blockedDetected": False, "timedOut": True,
                "fetchMode": "playwright_chromium", "methodUsed": "playwright_timeout", "query": query,
            }
        except Exception as e:
            return {
                "titles": [], "blockedDetected": True,
                "fetchMode": "playwright_chromium", "methodUsed": "playwright_error",
                "error": str(e), "query": query,
            }
        finally:
            try:
                page.close()
            except Exception:
                pass
            try:
                ctx.close()
            except Exception:
                pass

    def run(self):
        while not self._stop:
            task = self.q.get()
            if getattr(task, "query", None) == "__STOP__":
                break
            try:
                kind = getattr(task, "kind", "demand")
                if kind == "titles":
                    limit = int(getattr(task, "limit", 10) or 10)
                    task.result = self.scrape_sold_titles(getattr(task, "query", ""), limit=limit)
                else:
                    task.result = self.scrape_demand(getattr(task, "query", ""))
            except Exception as e:
                task.result = {
                    "fetchMode": "playwright_chromium",
                    "blockedDetected": True,
                    "methodUsed": "playwright_error",
                    "error": str(e),
                }
            finally:
                try:
                    task.done.set()
                except Exception:
                    pass
                try:
                    self.q.task_done()
                except Exception:
                    pass


def _get_pw_worker() -> _PlaywrightWorker:
    """Return a worker from a small round-robin pool to avoid queue backlogs."""
    global _PW_WORKERS, _PW_RR
    if not _PW_WORKERS:
        for _ in range(2):
            w = _PlaywrightWorker()
            w.start()
            _PW_WORKERS.append(w)
    w = _PW_WORKERS[_PW_RR % len(_PW_WORKERS)]
    _PW_RR += 1
    return w


def playwright_demand(query: str, timeout: float = 120.0) -> dict[str, Any]:
    w = _get_pw_worker()
    task = _PWDemandTask(query)
    w.q.put(task)
    ok = task.done.wait(timeout)
    if not ok:
        return {
            "sold7d": 0, "sold30d": 0, "demandScore": "Blocked",
            "blockedDetected": True, "fetchMode": "playwright_chromium",
            "methodUsed": "playwright_timeout", "engineVersion": "pw-worker-v2",
        }
    return task.result


def playwright_sold_titles(query: str, limit: int = 10, timeout: float = 120.0) -> dict[str, Any]:
    """Fetch recent SOLD listing titles for SEO title optimisation via Playwright."""
    w = _get_pw_worker()
    task = _PWTitleTask(query, limit=limit)
    w.q.put(task)
    ok = task.done.wait(timeout)
    if not ok:
        return {
            "titles": [], "blockedDetected": False, "timedOut": True,
            "fetchMode": "playwright_chromium", "methodUsed": "playwright_timeout", "query": query,
        }
    return task.result


# ---------------------------------------------------------------------------
# eBay demand via HTTP/HTML and RSS (no browser, no API)
# ---------------------------------------------------------------------------

_EBAY_SESSION: requests.Session | None = None
_EBAY_SESSION_PRIMED = False
_EBAY_RATE_LOCK = threading.Lock()
_EBAY_LAST_REQ_TS = 0.0
_DEMAND_CACHE: dict[str, Any] = {}
_DEMAND_CACHE_TTL_SEC = 20 * 60  # 20 minutes


def _ebay_rate_limit(min_interval_sec: float = 1.1) -> None:
    """Global throttle to reduce eBay blocks when analysing many products quickly."""
    global _EBAY_LAST_REQ_TS
    with _EBAY_RATE_LOCK:
        now = time.time()
        wait = (_EBAY_LAST_REQ_TS + min_interval_sec) - now
        if wait > 0:
            time.sleep(wait)
        _EBAY_LAST_REQ_TS = time.time()


def _ebay_session() -> requests.Session:
    global _EBAY_SESSION
    if _EBAY_SESSION is None:
        _EBAY_SESSION = requests.Session()
    return _EBAY_SESSION


def _prime_ebay_cookies() -> None:
    global _EBAY_SESSION_PRIMED
    if _EBAY_SESSION_PRIMED:
        return
    s = _ebay_session()
    try:
        s.get(
            "https://www.ebay.com/",
            timeout=20,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
    except Exception:
        pass
    _EBAY_SESSION_PRIMED = True


def ebay_sold_search_url(query: str, page: int = 1) -> str:
    return (
        "https://www.ebay.com/sch/i.html"
        f"?_nkw={quote_plus(query)}"
        "&LH_Sold=1&LH_Complete=1&_sop=13&_ipg=200"
        f"&_pgn={page}"
    )


def looks_like_ebay_block(html: str) -> bool:
    h = (html or "").lower()
    if any(x in h for x in ["s-item", "srp-results", "srp-controls__count-heading", "srp-river-results"]):
        return False
    block_markers = [
        "captcha", "are you a robot", "robot check", "distil", "verify",
        "pardon our interruption", "access denied", "unusual activity",
        "security measure", "temporarily unavailable", "sign in to ebay",
        "signin", "consent", "privacy choices",
    ]
    if any(k in h for k in block_markers):
        return True
    return True


def fetch_ebay_html(url: str) -> tuple[str, str]:
    """Fetch eBay search HTML via direct session or Jina proxy fallback.

    Returns (html, fetchMode) where fetchMode is one of:
      'direct_session', 'jina_proxy', 'failed'
    """
    _prime_ebay_cookies()
    s = _ebay_session()
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.ebay.com/",
        "Connection": "keep-alive",
    }

    def _looks_like_results(h: str) -> bool:
        hl = (h or "").lower()
        return any(x in hl for x in ["s-item", "srp-results", "srp-river-results", "srp-controls__count-heading"])

    direct_html = ""
    try:
        r = s.get(url, timeout=18, headers=headers, allow_redirects=True)
        direct_html = r.text or ""
        if direct_html.strip() and (not looks_like_ebay_block(direct_html)) and _looks_like_results(direct_html):
            return direct_html, "direct_session"
    except Exception:
        direct_html = ""

    try:
        proxy_url = "https://r.jina.ai/https://" + url.replace("https://", "").replace("http://", "")
        r2 = requests.get(proxy_url, timeout=18, headers={"User-Agent": ua, "Referer": "https://r.jina.ai/"})
        proxy_html = r2.text or ""
        if proxy_html.strip() and (not looks_like_ebay_block(proxy_html)) and _looks_like_results(proxy_html):
            return proxy_html, "jina_proxy"
    except Exception:
        pass

    if direct_html.strip():
        return direct_html, "direct_session"
    return "", "failed"


def parse_ebay_sold_prices_from_html(html: str, max_items: int = 60) -> list[float]:
    """Extract sold listing prices from eBay sold search HTML."""
    if not html:
        return []

    h = html
    prices: list[float] = []

    def _push_price(txt: str):
        if len(prices) >= max_items:
            return
        t = html_lib.unescape(txt or "")
        m = re.search(r"(?:US\s*)?\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", t)
        if not m:
            m = re.search(r"([0-9]{1,6}(?:\.[0-9]{1,2})?)", t.replace(",", " "))
            if not m:
                return
        try:
            prices.append(float(m.group(1).replace(",", "")))
        except Exception:
            return

    block_patterns = [
        r"s-item__price[^>]*>\s*([^<]+)\s*<",
        r"data-testid=[\"']s-item__price[\"'][^>]*>\s*([^<]+)\s*<",
        r"class=[\"'][^\"']*price[^\"']*[\"'][^>]*>\s*(?:<span[^>]*>)?\s*([^<]+)\s*<",
    ]
    blocks: list[str] = []
    for pat in block_patterns:
        blocks.extend(re.findall(pat, h, flags=re.IGNORECASE))
    for b in blocks:
        if len(prices) >= max_items:
            break
        _push_price(b)

    if len(prices) == 0:
        chunks = re.split(r"s-item__wrapper|\bclass=[\"'][^\"']*\bs-item\b", h, flags=re.IGNORECASE)
        for ch in chunks[1:]:
            if len(prices) >= max_items:
                break
            m = re.search(r"(?:US\s*)?\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", ch)
            if not m:
                continue
            _push_price(m.group(0))

    if len(prices) == 0:
        for m in re.finditer(r"(?:US\s*)?\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", h):
            if len(prices) >= max_items:
                break
            try:
                prices.append(float(m.group(1).replace(",", "")))
            except Exception:
                continue

    return prices


def count_sold_item_cards(html: str) -> int:
    h = html or ""
    c1 = len(re.findall(r"class=[\"'][^\"']*s-item__link[^\"']*[\"']", h, flags=re.IGNORECASE))
    c2 = len(re.findall(r"class=[\"'][^\"']*\bs-item\b[^\"']*[\"']", h, flags=re.IGNORECASE))
    c3 = len(re.findall(r"s-item__wrapper", h, flags=re.IGNORECASE))
    return max(c1, c2, c3)


def build_ebay_queries(title: str) -> list[str]:
    t = (title or "").lower()
    t = t.replace("usb-c", "usb c").replace("usbc", "usb c")
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    t = normalize_whitespace(t)

    stop = set(STOP_WORDS) | {
        "premium", "quality", "genuine", "original", "authentic", "brand",
        "lot", "bundle", "set", "pack", "packs", "pcs", "pc", "pieces",
        "compatible", "universal", "model", "version",
    }
    toks = [x for x in t.split(" ") if x and x not in stop]
    toks2 = toks[1:] if len(toks) >= 5 else []

    def join(tokens: list[str], n: int) -> str:
        return normalize_whitespace(" ".join(tokens[:n]))

    queries: list[str] = []
    if toks2:
        queries.append(join(toks2, 4))
        queries.append(join(toks2, 6))
    if toks:
        queries.append(join(toks, 4))
        queries.append(join(toks, 6))
        queries.append(join(toks, 8))
        queries.append(join(toks, 10))
    raw = normalize_whitespace(" ".join(t.split(" ")[:10]))
    if raw:
        queries.append(raw)

    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        if not q or q in seen:
            continue
        seen.add(q)
        out.append(q)
    return out or [normalize_whitespace(title)[:80]]


# ---------------------------------------------------------------------------
# RSS demand fallback
# ---------------------------------------------------------------------------

def ebay_sold_rss_url(query: str) -> str:
    q = quote_plus(query)
    return f"https://www.ebay.com/sch/i.html?_nkw={q}&_sacat=0&LH_Sold=1&LH_Complete=1&rt=nc&_rss=1"


def _parse_rss_pubdate(pub: str) -> float | None:
    try:
        dt = email.utils.parsedate_to_datetime(pub)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _extract_prices_from_rss(xml_text: str, max_items: int = 200) -> list[float]:
    prices: list[float] = []
    for m in re.finditer(r"(?:US\s*)?\$\s*([0-9]+(?:\.[0-9]{1,2})?)", xml_text):
        try:
            prices.append(float(m.group(1)))
            if len(prices) >= max_items:
                break
        except Exception:
            continue
    return prices


def fetch_ebay_rss_xml(url: str) -> tuple[str | None, str]:
    """Fetch RSS/Atom XML. Returns (xml_text, fetch_mode)."""
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
    try:
        _ebay_rate_limit()
        r = requests.get(url, headers=headers, timeout=12)
        if r.status_code == 200 and (r.text or "").strip():
            return r.text, "rss_direct"
    except Exception:
        pass

    try:
        _ebay_rate_limit()
        jurl = "https://r.jina.ai/http://" + url.replace("https://", "").replace("http://", "")
        r2 = requests.get(jurl, headers=headers, timeout=15)
        if r2.status_code != 200 or not (r2.text or "").strip():
            return None, "rss_failed"
        txt = r2.text
        idx = txt.find("<")
        if idx > 0:
            txt = txt[idx:]
        return txt, "rss_jina_proxy"
    except Exception:
        return None, "rss_failed"


def compute_demand_from_rss(query: str) -> dict | None:
    """Returns demand dict if RSS/Atom fetch succeeds, else None to trigger HTML fallback."""
    cache_key = f"rss::{query.lower().strip()}"
    now = time.time()
    cached = _DEMAND_CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < _DEMAND_CACHE_TTL_SEC:
        try:
            return json.loads(json.dumps(cached["val"]))
        except Exception:
            return cached["val"]

    url = ebay_sold_rss_url(query)
    txt, fetch_mode = fetch_ebay_rss_xml(url)
    if not txt:
        return None

    low = txt.lower()
    if "captcha" in low or "robot check" in low or "verify you are human" in low:
        return None

    pub_dates = re.findall(r"<pubDate>(.*?)</pubDate>", txt)
    if not pub_dates:
        pub_dates = re.findall(r"<updated>(.*?)</updated>", txt)
    if not pub_dates:
        pub_dates = re.findall(r"<dc:date>(.*?)</dc:date>", txt)

    item_count = len(re.findall(r"<item\b", txt))
    entry_count = len(re.findall(r"<entry\b", txt))
    n_items = max(item_count, entry_count)

    now_ts = time.time()
    day7 = now_ts - 7 * 86400
    day30 = now_ts - 30 * 86400
    sold7 = sold30 = 0

    def _parse_any_date(s: str) -> float | None:
        s = (s or "").strip()
        if not s:
            return None
        ts = _parse_rss_pubdate(s)
        if ts is not None:
            return ts
        try:
            s2 = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.datetime.fromisoformat(s2)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except Exception:
            return None

    if pub_dates:
        for d in pub_dates:
            ts = _parse_any_date(d)
            if ts is None:
                continue
            if ts >= day30:
                sold30 += 1
                if ts >= day7:
                    sold7 += 1
    else:
        if n_items <= 0:
            return None
        sold30 = n_items
        sold7 = int(round(n_items * 0.22))

    prices = _extract_prices_from_rss(txt, max_items=200)
    prices_parsed = len(prices)
    avg_price = money2(sum(prices) / prices_parsed) if prices_parsed else ""

    if sold30 >= 80 or sold7 >= 25:
        score = "High"
    elif sold30 >= 20 or sold7 >= 7:
        score = "Medium"
    else:
        score = "Low"

    val = {
        "sold7d": int(sold7),
        "sold30d": int(sold30),
        "avgPrice": avg_price,
        "demandScore": score,
        "fetchMode": fetch_mode,
        "methodUsed": "rss_pubdate_count" if pub_dates else "rss_item_count_proxy",
        "pagesChecked": 1,
        "titlesParsed": int(len(pub_dates) if pub_dates else n_items),
        "pricesParsed": int(prices_parsed),
        "blockedDetected": False,
        "countMatch": "",
        "query": query,
    }
    _DEMAND_CACHE[cache_key] = {"ts": now, "val": val}
    return json.loads(json.dumps(val))


# ---------------------------------------------------------------------------
# Demand orchestration — three-tier with query expansion
# ---------------------------------------------------------------------------

def _is_query_too_generic(q: str) -> bool:
    q2 = normalize_whitespace(q.lower())
    if len(q2.split()) < 2:
        return True
    generic = {"cable", "charger", "headphones", "earbuds", "case", "adapter", "power", "bank"}
    if q2 in generic:
        return True
    return False


def compute_demand_single(query: str) -> dict:
    """Compute demand for a single query using a three-tier fallback strategy."""
    mi_err = ""

    # 1) Marketplace Insights API
    try:
        mi = compute_demand_from_marketplace_insights(query)
        if mi is not None:
            score = str(mi.get("score") or "Blocked")
            avg_price = mi.get("avgPrice")
            return {
                "sold7d": int((mi.get("signals") or {}).get("recent7_qty") or 0),
                "sold30d": int((mi.get("signals") or {}).get("recent30_qty") or 0),
                "avgPrice": (money2(float(avg_price)) if isinstance(avg_price, (int, float)) else ""),
                "demandScore": score,
                "blockedDetected": score == "Blocked",
                "fetchMode": "api_marketplace_insights",
                "methodUsed": str(mi.get("methodUsed") or "marketplace_insights"),
                "pagesChecked": 1,
                "titlesParsed": int((mi.get("signals") or {}).get("recent30_items") or 0),
                "pricesParsed": 0,
                "countMatch": "",
                "engineVersion": "mi-v1",
            }
    except Exception as e:
        mi_err = str(e)

    # 2) RSS feed
    rss = compute_demand_from_rss(query)
    if rss is not None:
        return {
            "sold7d": int(rss.get("sold7d") or 0),
            "sold30d": int(rss.get("sold30d") or 0),
            "avgPrice": rss.get("avgPrice", ""),
            "demandScore": rss.get("demandScore", "Low"),
            "blockedDetected": False,
            "fetchMode": "rss",
            "methodUsed": "rss_feed_fallback",
            "pagesChecked": 1,
            "titlesParsed": int(rss.get("titlesParsed") or 0),
            "pricesParsed": int(rss.get("pricesParsed") or 0),
            "countMatch": "",
            "engineVersion": "rss-v1",
            **({"apiError": mi_err[:200]} if mi_err else {}),
        }

    # 3) Playwright
    res = playwright_demand(query)
    return {
        "sold7d": res.get("sold7d", 0),
        "sold30d": res.get("sold30d", 0),
        "avgPrice": res.get("avgPrice", ""),
        "demandScore": res.get("demandScore", "Blocked"),
        "blockedDetected": res.get("blockedDetected", True),
        "fetchMode": res.get("fetchMode", "playwright_chromium"),
        "methodUsed": res.get("methodUsed", "playwright_unknown"),
        "pagesChecked": res.get("pagesChecked", 1),
        "titlesParsed": res.get("titlesParsed", 0),
        "pricesParsed": res.get("pricesParsed", 0),
        "countMatch": res.get("countMatch", ""),
        "engineVersion": res.get("engineVersion", "pw-worker-v2"),
        **({"apiError": mi_err[:200]} if mi_err else {}),
        **({"error": res.get("error")} if res.get("error") else {}),
    }


def compute_demand(query_title: str) -> dict:
    """Compute demand, trying multiple query variants and returning the best signal."""
    tried = build_ebay_queries(query_title)
    attempts: list[dict] = []
    best = None

    for q in tried:
        r = compute_demand_single(q)
        attempts.append({
            "query": q,
            "sold7d": int(r.get("sold7d") or 0),
            "sold30d": int(r.get("sold30d") or 0),
            "demandScore": r.get("demandScore"),
            "methodUsed": r.get("methodUsed"),
            "fetchMode": r.get("fetchMode"),
            "blockedDetected": bool(r.get("blockedDetected")),
            "pagesChecked": int(r.get("pagesChecked") or 0),
            "titlesParsed": int(r.get("titlesParsed") or 0),
            "pricesParsed": int(r.get("pricesParsed") or 0),
            "countMatch": r.get("countMatch") or "",
        })
        if r.get("demandScore") == "Blocked":
            continue
        if best is None or int(r.get("sold30d") or 0) > int(best.get("sold30d") or 0):
            best = r

    if best is None:
        return {
            "sold7d": 0, "sold30d": 0, "avgPrice": "", "demandScore": "Blocked",
            "debug": {
                "queryUsed": tried[0] if tried else query_title,
                "triedQueries": tried,
                "queryAttempts": attempts,
                "methodUsed": "blocked",
                "fetchMode": attempts[0].get("fetchMode") if attempts else "failed",
                "blockedDetected": True,
                "pagesChecked": attempts[0].get("pagesChecked") if attempts else 1,
                "titlesParsed": 0, "pricesParsed": 0, "countMatch": "", "totalSoldResults": "",
            },
        }

    return {
        "sold7d": int(best.get("sold7d") or 0),
        "sold30d": int(best.get("sold30d") or 0),
        "avgPrice": "",
        "demandScore": best.get("demandScore") or "Low",
        "debug": {
            "queryUsed": best.get("query"),
            "triedQueries": tried,
            "queryAttempts": attempts,
            "methodUsed": best.get("methodUsed"),
            "fetchMode": best.get("fetchMode"),
            "blockedDetected": False,
            "pagesChecked": best.get("pagesChecked"),
            "titlesParsed": best.get("titlesParsed"),
            "pricesParsed": best.get("pricesParsed"),
            "countMatch": best.get("countMatch") or "",
            "totalSoldResults": "",
            "note": "Demand is estimated from eBay sold search (no API). If total results missing, counts sold cards across pages 1–3.",
        },
    }


# ---------------------------------------------------------------------------
# eBay sold comps + pricing (uses HTML scraping, not API)
# ---------------------------------------------------------------------------

def ebay_sold_search(query: str, max_items: int = 40) -> dict:
    html1, _fm = fetch_ebay_html(ebay_sold_search_url(query, 1))
    if not html1:
        return {"titles": [], "prices": [], "html": ""}

    raw_titles = re.findall(
        r"s-item__title[^>]*>\s*(?:<span[^>]*>.*?</span>\s*)?([^<]+)\s*<",
        html1,
        flags=re.IGNORECASE,
    )
    titles: list[str] = []
    for t in raw_titles:
        t = html_lib.unescape(t).strip()
        if not t or t.lower() in ["new listing", "shop on ebay"]:
            continue
        titles.append(t)

    raw_prices = re.findall(
        r"s-item__price[^>]*>\s*\$?\s*([0-9]{1,6}(?:\.[0-9]{2})?)",
        html1,
        flags=re.IGNORECASE,
    )
    prices: list[float] = []
    for p in raw_prices:
        try:
            prices.append(float(p))
        except Exception:
            continue

    return {"titles": titles[:max_items], "prices": prices[:max_items], "html": html1}


def choose_ebay_title_and_price(supplier_title: str, supplier_cost: float | None) -> dict:
    comps = ebay_sold_search(supplier_title, max_items=40)
    sold_titles = comps.get("titles") or []
    sold_prices = comps.get("prices") or []

    chosen_title = pick_best_sold_title(supplier_title, sold_titles, max_considered=25)

    market_price = avg_sold = med_sold = None
    if sold_prices:
        avg_sold = sum(sold_prices) / max(1, len(sold_prices))
        med_sold = median(sold_prices)
        market_price = med_sold * 0.97

    true_cost = min_price = None
    if supplier_cost is not None:
        true_cost = supplier_cost + DEFAULT_SHIPPING_COST
        min_price = min_price_for_profit_margin(true_cost, TARGET_PROFIT_MARGIN)

    final_price = market_supports = None
    if min_price is not None and market_price is not None:
        market_supports = market_price >= min_price
        final_price = market_price if market_supports else min_price
    elif min_price is not None:
        final_price = min_price
    elif market_price is not None:
        final_price = market_price

    final_price = round_up_to_99(final_price)

    return {
        "ebayTitle": chosen_title,
        "supplierCost": supplier_cost,
        "shippingCost": DEFAULT_SHIPPING_COST if supplier_cost is not None else None,
        "trueCost": true_cost,
        "minPrice": min_price,
        "marketPrice": market_price,
        "marketSupportsMin": market_supports,
        "avgSoldPrice": avg_sold,
        "medianSoldPrice": med_sold,
        "soldSamples": len(sold_prices),
        "finalPrice": final_price,
    }


def baseline_title_and_price(supplier_title: str, supplier_cost: float | None) -> dict:
    """Fast pricing that does NOT hit eBay. Uses margin math and .99 rounding."""
    chosen_title = normalize_whitespace(supplier_title) or "Unknown Product"

    true_cost = min_price = final_price = None
    if supplier_cost is not None:
        true_cost = float(supplier_cost) + float(DEFAULT_SHIPPING_COST)
        min_price = min_price_for_profit_margin(true_cost, TARGET_PROFIT_MARGIN)
        final_price = round_up_to_99(min_price)

    return {
        "ebayTitle": chosen_title,
        "supplierCost": supplier_cost,
        "shippingCost": DEFAULT_SHIPPING_COST if supplier_cost is not None else None,
        "trueCost": true_cost,
        "minPrice": min_price,
        "marketPrice": None,
        "marketSupportsMin": None,
        "avgSoldPrice": None,
        "medianSoldPrice": None,
        "soldSamples": 0,
        "finalPrice": final_price,
    }


# ---------------------------------------------------------------------------
# SEO title selection
# ---------------------------------------------------------------------------

def _clean_sold_title(t: str) -> str:
    t = (t or "").strip()
    if not t:
        return ""
    t = re.sub(r"^new\s+listing\s*:?\s*", "", t, flags=re.I).strip()
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _title_tokens(s: str) -> set[str]:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    toks = [w for w in s.split() if len(w) >= 3]
    stop = {
        "with", "from", "this", "that", "your", "for", "and", "the",
        "new", "brand", "genuine", "original", "authentic", "fast", "shipping",
    }
    return {w for w in toks if w not in stop}


def _extract_title_attributes(title: str) -> dict[str, set[str]]:
    tl = normalize_whitespace((title or "").lower())
    attrs: dict[str, set[str]] = {"cuts": set(), "styles": set(), "metals": set()}

    cut_patterns = {
        "princess": [r"\bprincess\b", r"\bsquare\b"],
        "oval": [r"\boval\b"],
        "round": [r"\bround\b"],
        "pear": [r"\bpear\b", r"\bteardrop\b"],
        "radiant": [r"\bradiant\b"],
        "cushion": [r"\bcushion\b"],
        "emerald": [r"\bemerald\b"],
        "marquise": [r"\bmarquise\b"],
        "heart": [r"\bheart\b"],
        "asscher": [r"\basscher\b"],
    }
    style_patterns = {
        "double halo": [r"\bdouble\s+halo\b"],
        "halo": [r"\bhalo\b"],
        "twisted": [r"\btwist(?:ed)?\b"],
        "pave": [r"\bpav[eé]\b", r"\bmicro\s+pav[eé]\b"],
        "vintage": [r"\bvintage\b", r"\bvintage\s+inspired\b"],
        "solitaire": [r"\bsolitaire\b"],
        "bridal set": [r"\bbridal\s+set\b"],
        "wedding set": [r"\bwedding\s+(?:ring\s+)?set\b"],
        "milgrain": [r"\bmilgrain\b"],
        "cluster": [r"\bcluster\b"],
    }
    metal_patterns = {
        "white gold": [r"\bwhite\s+gold\b"],
        "yellow gold": [r"\byellow\s+gold\b"],
        "rose gold": [r"\brose\s+gold\b"],
        "silver": [r"\bsterling\s+silver\b", r"\bsilver\b"],
        "platinum": [r"\bplatinum\b"],
    }

    for key, patterns in cut_patterns.items():
        if any(re.search(p, tl, flags=re.IGNORECASE) for p in patterns):
            attrs["cuts"].add(key)
    for key, patterns in style_patterns.items():
        if any(re.search(p, tl, flags=re.IGNORECASE) for p in patterns):
            attrs["styles"].add(key)
    for key, patterns in metal_patterns.items():
        if any(re.search(p, tl, flags=re.IGNORECASE) for p in patterns):
            attrs["metals"].add(key)
    return attrs


def choose_seo_title(base_title: str, sold_titles: list[str]) -> tuple[str, dict]:
    """Choose the best SEO title from recently sold titles.

    Prefers the most recent sold title that still matches the product.
    Returns (chosen_title, debug_dict).
    """
    base = (base_title or "").strip()
    base_toks = _title_tokens(base)
    base_attrs = _extract_title_attributes(base)
    debug: dict[str, Any] = {
        "baseTitle": base,
        "baseTokens": sorted(list(base_toks))[:40],
        "baseAttributes": {k: sorted(list(v)) for k, v in base_attrs.items()},
        "selectedFromSold": False,
        "reason": "",
        "candidates": [],
    }

    if not sold_titles:
        debug["reason"] = "no_titles"
        debug["selectedTitle"] = base
        return base, debug

    banned_substrings = [
        "lot of", "bundle", "for parts", "not working", "broken", "read description",
        "case only", "empty box", "damaged", "refurb", "used", "as is",
        "parts only", "no returns", "read desc",
    ]

    def is_bad(title: str) -> bool:
        tl = title.lower()
        return any(b in tl for b in banned_substrings)

    best = ""
    best_score = -1e9

    for i, t in enumerate((sold_titles or [])[:25]):
        t = (t or "").strip()
        if not t or len(t) < 12:
            continue
        if len(t) > 80:
            t = t[:80].rstrip()
        if is_bad(t):
            continue

        toks = _title_tokens(t)
        if not toks:
            continue

        cand_attrs = _extract_title_attributes(t)
        overlap_set = set(toks).intersection(base_toks)
        overlap = len(overlap_set)

        recency_bonus = max(0.0, 6.0 - (i * 0.25))
        overlap_score = overlap * 8.0
        length_penalty = max(0, len(t) - 72) * 0.15

        cut_match = len(base_attrs["cuts"].intersection(cand_attrs["cuts"]))
        cut_conflict = (
            len(cand_attrs["cuts"])
            if base_attrs["cuts"] and cand_attrs["cuts"] and not cut_match
            else 0
        )
        style_match = len(base_attrs["styles"].intersection(cand_attrs["styles"]))
        metal_match = len(base_attrs["metals"].intersection(cand_attrs["metals"]))

        attribute_score = (cut_match * 22.0) + (style_match * 4.0) + (metal_match * 2.0) - (cut_conflict * 26.0)
        score = overlap_score + recency_bonus + attribute_score - length_penalty

        debug["candidates"].append({
            "title": t, "index": i, "overlap": overlap,
            "overlapTokens": sorted(list(overlap_set))[:12],
            "candidateTokens": sorted(list(toks))[:40],
            "candidateAttributes": {k: sorted(list(v)) for k, v in cand_attrs.items()},
            "cutMatch": cut_match, "cutConflict": cut_conflict,
            "styleMatch": style_match, "metalMatch": metal_match,
            "attributeScore": attribute_score, "score": score,
        })

        if score > best_score and overlap >= 2:
            best_score = score
            best = t

    if not best:
        debug["reason"] = "no_good_match"
        debug["selectedTitle"] = base
        return base, debug

    debug["selectedFromSold"] = True
    debug["reason"] = "selected"
    debug["selectedTitle"] = best
    debug["selectedScore"] = best_score
    return best, debug


def _strip_dimensions_tokens(s: str) -> str:
    """Remove size/dimension tokens that make eBay searches too specific."""
    toks = []
    for t in (s or "").split():
        tl = t.lower()
        if (
            any(x in tl for x in ["inch", "inches", "mm", "cm"])
            or re.search(r"\d+\s*x\s*\d+", tl)
            or re.search(r"\d+(?:\.\d+)?x\d+(?:\.\d+)?", tl)
        ):
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", tl):
            if float(tl) >= 100:
                continue
        toks.append(t)
    return " ".join(toks).strip()


def _maybe_drop_brand_prefix(title: str) -> str:
    """Return a more generic query by dropping a likely brand prefix (conservative)."""
    t = (title or "").strip()
    toks = t.split()
    if len(toks) < 3:
        return t

    first_raw = toks[0]
    first = first_raw.lower()

    if re.search(r"\d", first_raw):
        return t
    if re.search(r"\b\d+(?:\.\d+)?x\d+(?:\.\d+)?", first, re.IGNORECASE):
        return t

    protected_first = {
        "usb", "type", "power", "wireless", "bluetooth", "charging", "charger",
        "adapter", "cable", "cord", "headphones", "earbuds", "case", "cover",
        "iphone", "samsung", "galaxy", "ipad", "macbook", "android", "pd", "qc",
        "fast", "rapid", "sync", "data", "audio", "aux", "lightning",
        "black", "white", "red", "blue", "green", "gray", "silver", "gold",
        "clear", "pink", "purple", "yellow", "orange", "male", "female",
    }
    if first in protected_first:
        return t
    if first_raw.isupper() and len(first_raw) <= 4:
        return t
    if re.fullmatch(r"[A-Za-z][A-Za-z\-]{2,}", first_raw) and first not in {"for", "with", "and", "the", "a", "an"}:
        return " ".join(toks[1:]).strip()
    return t


def generate_seo_queries(base_title: str) -> list[str]:
    """Generate 1–3 eBay search queries from a product title for SEO title lookup."""
    base = (base_title or "").strip()
    q1 = _strip_dimensions_tokens(base)
    q2 = _strip_dimensions_tokens(_maybe_drop_brand_prefix(base))
    stop = {"with", "and", "for", "the", "a", "an", "in", "on", "of", "to"}
    toks = [t for t in re.split(r"\s+", q2.lower()) if t and t not in stop]
    q3 = " ".join(toks[:4]).strip()
    out: list[str] = []
    for q in [q2, q1, q3]:
        q = re.sub(r"\s+", " ", (q or "")).strip()
        if q and q not in out:
            out.append(q)
    return out
