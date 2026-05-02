"""eBay scraping infrastructure for demand signals.

Owns the actual data-collection layer for demand:
  - Shared eBay HTTP session, cookies, headers, UA rotation, rate limiter
  - sold-listing HTML fetch (with Jina proxy fallback)
  - sold-listing HTML parsing (prices, card counts, sold dates)
  - RSS feed parsing for sold-listing pubdates
  - Browse API active-listing count proxy
  - Playwright worker pool (Chromium fallback when HTTP is blocked)

Other modules import these helpers — `titles/scraper.py` reuses the HTTP
plumbing here so we never hit eBay twice for what is logically one search.
"""
from __future__ import annotations
import datetime
import email.utils
import html as html_lib
import json
import os
import queue
import re
import shutil
import threading
import time
from typing import Any
from urllib.parse import quote_plus

import requests

from utils import normalize_whitespace
from ebay import _ebay_get_app_token, _ebay_base_url, _ebay_marketplace_id
from pricing.core import money2

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError
except Exception:
    sync_playwright = None  # type: ignore


# ---------------------------------------------------------------------------
# Module state
# ---------------------------------------------------------------------------

_EBAY_SESSION: requests.Session | None = None
_EBAY_SESSION_PRIMED = False
_EBAY_RATE_LOCK = threading.Lock()
_EBAY_LAST_REQ_TS = 0.0
_DEMAND_CACHE: dict[str, Any] = {}
_DEMAND_CACHE_TTL_SEC = 20 * 60  # 20 minutes

STOP_WORDS = {
    "the", "and", "or", "for", "with", "to", "of", "a", "an", "in", "on", "at",
    "new", "listing", "sale", "best", "fast", "free", "shipping",
}


# ---------------------------------------------------------------------------
# HTTP session, cookies, rate limiting, UA rotation
# ---------------------------------------------------------------------------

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
    ua = _next_ebay_ua()
    try:
        s.get(
            "https://www.ebay.com/",
            timeout=20,
            headers=_ebay_request_headers(ua),
            allow_redirects=True,
        )
        time.sleep(0.3)
    except Exception:
        pass
    _EBAY_SESSION_PRIMED = True


_EBAY_CHROME_UAS = [
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
]
_EBAY_UA_INDEX = 0
_EBAY_UA_LOCK = threading.Lock()


def _next_ebay_ua() -> str:
    global _EBAY_UA_INDEX
    with _EBAY_UA_LOCK:
        ua = _EBAY_CHROME_UAS[_EBAY_UA_INDEX % len(_EBAY_CHROME_UAS)]
        _EBAY_UA_INDEX += 1
    return ua


def _ebay_request_headers(ua: str) -> dict:
    return {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Referer": "https://www.ebay.com/",
        "Connection": "keep-alive",
        "Cache-Control": "no-cache",
        "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "same-origin",
        "Upgrade-Insecure-Requests": "1",
    }


# ---------------------------------------------------------------------------
# eBay sold-search URL builder + HTML fetcher
# ---------------------------------------------------------------------------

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
      'direct_session', 'jina_proxy', 'retry_session', 'failed'
    """
    _prime_ebay_cookies()
    s = _ebay_session()

    def _looks_like_results(h: str) -> bool:
        hl = (h or "").lower()
        return any(x in hl for x in ["s-item", "srp-results", "srp-river-results", "srp-controls__count-heading"])

    ua1 = _next_ebay_ua()
    headers1 = _ebay_request_headers(ua1)

    direct_html = ""
    try:
        r = s.get(url, timeout=10, headers=headers1, allow_redirects=True)
        direct_html = r.text or ""
        if direct_html.strip() and (not looks_like_ebay_block(direct_html)) and _looks_like_results(direct_html):
            return direct_html, "direct_session"
    except Exception:
        direct_html = ""

    ua2 = _next_ebay_ua()
    try:
        proxy_url = "https://r.jina.ai/https://" + url.replace("https://", "").replace("http://", "")
        r2 = requests.get(proxy_url, timeout=12, headers={"User-Agent": ua2, "Referer": "https://r.jina.ai/"})
        proxy_html = r2.text or ""
        if proxy_html.strip() and (not looks_like_ebay_block(proxy_html)) and _looks_like_results(proxy_html):
            return proxy_html, "jina_proxy"
    except Exception:
        pass

    ua3 = _next_ebay_ua()
    headers3 = _ebay_request_headers(ua3)
    try:
        time.sleep(0.5)
        r3 = s.get(url, timeout=10, headers=headers3, allow_redirects=True)
        retry_html = r3.text or ""
        if retry_html.strip() and (not looks_like_ebay_block(retry_html)) and _looks_like_results(retry_html):
            return retry_html, "retry_session"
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
        r = requests.get(url, headers=headers, timeout=8)
        if r.status_code == 200 and (r.text or "").strip():
            return r.text, "rss_direct"
    except Exception:
        pass

    try:
        _ebay_rate_limit()
        jurl = "https://r.jina.ai/http://" + url.replace("https://", "").replace("http://", "")
        r2 = requests.get(jurl, headers=headers, timeout=12)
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

    if sold30 >= 15:
        score = "High"
    elif sold30 >= 5:
        score = "Medium"
    elif sold30 >= 1:
        score = "Low"
    else:
        score = "No Demand"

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
        "exampleTitles": [],
        "dataSource": "sold_rss",
    }
    _DEMAND_CACHE[cache_key] = {"ts": now, "val": val}
    return json.loads(json.dumps(val))


def _is_query_too_generic(q: str) -> bool:
    q2 = normalize_whitespace(q.lower())
    if len(q2.split()) < 2:
        return True
    generic = {"cable", "charger", "headphones", "earbuds", "case", "adapter", "power", "bank"}
    if q2 in generic:
        return True
    return False


def _parse_sold_titles_from_html(html: str, max_items: int = 25) -> list[str]:
    """Extract SOLD listing titles from eBay search HTML.

    Centralised here so both `compute_demand_from_sold_html` and
    `titles.scraper.ebay_sold_search` get titles from the SAME page fetch
    instead of duplicating the request.
    """
    raw_titles = re.findall(
        r"s-item__title[^>]*>\s*(?:<span[^>]*>.*?</span>\s*)?([^<]+)\s*<",
        html or "",
        flags=re.IGNORECASE,
    )
    out: list[str] = []
    seen: set[str] = set()
    for t in raw_titles:
        t = html_lib.unescape(t).strip()
        if not t:
            continue
        if t.lower() in ("new listing", "shop on ebay"):
            continue
        # Strip "New Listing" prefix that some cards prepend
        t = re.sub(r"^new\s+listing\s*:?:?\s*", "", t, flags=re.I).strip()
        key = t.lower()
        if not t or key in seen:
            continue
        seen.add(key)
        out.append(t)
        if len(out) >= max_items:
            break
    return out


_SOLD_LISTINGS_CACHE: dict[str, dict[str, Any]] = {}
_SOLD_LISTINGS_CACHE_TTL_SEC = 20 * 60


def scrape_sold_listings(query: str) -> dict[str, Any] | None:
    """Single source of truth for eBay sold-listing data.

    Fetches one eBay completed/sold search page and extracts everything
    downstream consumers need:
      - sold card count
      - parsed sold dates (when visible)
      - sold prices
      - example sold titles (top 25)
      - fetch mode

    Both `compute_demand_from_sold_html` and `titles.scraper.ebay_sold_search`
    consume this — one HTTP request serves both demand scoring and SEO title
    candidates so we never hit eBay twice for the same query.

    Returns None if the fetch failed or the page came back blocked.
    """
    cache_key = f"sold::{query.lower().strip()}"
    now_ts = time.time()
    cached = _SOLD_LISTINGS_CACHE.get(cache_key)
    if cached and (now_ts - cached["ts"]) < _SOLD_LISTINGS_CACHE_TTL_SEC:
        return json.loads(json.dumps(cached["val"]))

    url = (
        "https://www.ebay.com/sch/i.html"
        f"?_nkw={quote_plus(query)}"
        "&LH_Sold=1&LH_Complete=1&_sacat=0&_sop=13&_ipg=200"
    )
    html, fetch_mode = fetch_ebay_html(url)
    if not html or fetch_mode == "failed":
        return None
    if looks_like_ebay_block(html):
        return None

    card_count = count_sold_item_cards(html)
    if card_count == 0:
        return None

    sold_dates: list[datetime.datetime] = []
    for m in re.finditer(r"\bSold\s+([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{4})\b", html):
        mon, day, year = m.group(1), m.group(2), m.group(3)
        for fmt in ("%b %d %Y", "%B %d %Y"):
            try:
                sold_dates.append(datetime.datetime.strptime(f"{mon} {day} {year}", fmt))
                break
            except Exception:
                continue

    prices = parse_ebay_sold_prices_from_html(html, max_items=60)
    titles = _parse_sold_titles_from_html(html, max_items=25)

    val: dict[str, Any] = {
        "query": query,
        "fetchMode": fetch_mode,
        "cardCount": int(card_count),
        "soldDates": sold_dates,
        "prices": prices,
        "titles": titles,
    }
    _SOLD_LISTINGS_CACHE[cache_key] = {"ts": now_ts, "val": val}
    return val


def compute_demand_from_sold_html(query: str) -> dict | None:
    """Score demand from real eBay completed/sold listings.

    PRIMARY demand signal — the only source that proves buyer intent.
    Consumes the cached `scrape_sold_listings` payload so the same fetch
    also serves the SEO-title generator (one scrape, two features).

    Scoring thresholds (sold in last 30 days):
      High      ≥ 15 sold
      Medium     5–14 sold
      Low        1–4 sold
      No Demand     0 sold

    Returns None if the page is unreachable or shows zero sold cards;
    callers should fall through to the next demand tier.
    """
    scrape = scrape_sold_listings(query)
    if scrape is None:
        return None

    card_count = int(scrape.get("cardCount") or 0)
    sold_dates = scrape.get("soldDates") or []
    prices = scrape.get("prices") or []
    titles = scrape.get("titles") or []

    now_dt = datetime.datetime.utcnow()
    if sold_dates:
        sold30 = sum(1 for d in sold_dates if (now_dt - d).days <= 30)
        sold7 = sum(1 for d in sold_dates if (now_dt - d).days <= 7)
        method = "html_sold_dates"
    else:
        sold30 = card_count
        sold7 = min(card_count, max(1, int(card_count * 0.22)))
        method = "html_card_count"

    avg_price = money2(sum(prices) / len(prices)) if prices else ""

    if sold30 >= 15:
        score = "High"
    elif sold30 >= 5:
        score = "Medium"
    elif sold30 >= 1:
        score = "Low"
    else:
        score = "No Demand"

    return {
        "sold7d": int(sold7),
        "sold30d": int(sold30),
        "avgPrice": avg_price,
        "demandScore": score,
        "fetchMode": scrape.get("fetchMode", ""),
        "methodUsed": method,
        "pagesChecked": 1,
        "titlesParsed": len(sold_dates) if sold_dates else card_count,
        "pricesParsed": len(prices),
        "blockedDetected": False,
        "countMatch": str(card_count),
        "query": query,
        "exampleTitles": titles[:5],
        "dataSource": "sold_listings",
    }


def compute_demand_from_browse_api(query: str) -> dict | None:
    """Demand signal via eBay Browse API item_summary/search.

    Fetches up to 50 active listings, sums any available quantitySold
    fields, averages prices, and collects example titles. The Browse API
    does not expose a per-item totalSoldQuantity in all regions, so we
    also derive a demand score from the total active-listing count:
    >=100 total = High, >=30 = Medium, >=5 = Low, <5 = No Demand.

    Tagged with dataSource: 'browse_sold_quantity' and honest sourceLabel.
    """
    cache_key = f"browse::{query.lower().strip()}"
    now_ts = time.time()
    cached = _DEMAND_CACHE.get(cache_key)
    if cached and (now_ts - cached["ts"]) < _DEMAND_CACHE_TTL_SEC:
        try:
            return json.loads(json.dumps(cached["val"]))
        except Exception:
            return cached["val"]

    try:
        token = _ebay_get_app_token(["https://api.ebay.com/oauth/api_scope"])
        url = f"{_ebay_base_url()}/buy/browse/v1/item_summary/search"
        resp = requests.get(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "X-EBAY-C-MARKETPLACE-ID": _ebay_marketplace_id(),
                "Content-Type": "application/json",
            },
            params={
                "q": query,
                "limit": 50,
                "filter": "buyingOptions:{FIXED_PRICE}",
            },
            timeout=15,
        )
        if resp.status_code >= 400:
            return None
        js = resp.json()
        total = int(js.get("total") or 0)
        items = js.get("itemSummaries") or []

        # Sum quantitySold across returned items (where available)
        total_sold = 0
        prices: list[float] = []
        example_titles: list[str] = []
        for item in items:
            sold_qty = 0
            # eBay may return quantitySold or totalSoldQuantity
            for key in ("quantitySold", "totalSoldQuantity"):
                v = item.get(key)
                if v is not None:
                    try:
                        sold_qty = int(v)
                    except (ValueError, TypeError):
                        pass
                    break
            total_sold += sold_qty

            price_obj = item.get("price") or {}
            try:
                prices.append(float(price_obj.get("value") or 0))
            except (ValueError, TypeError):
                pass

            t = (item.get("title") or "").strip()
            if t and len(example_titles) < 5:
                example_titles.append(t)

        # Demand score based on active listing count (competition signal)
        if total >= 500:
            score = "High"
        elif total >= 100:
            score = "Medium"
        elif total >= 20:
            score = "Low"
        else:
            score = "No Demand"

        avg_price = ""
        if prices:
            avg = sum(prices) / len(prices)
            avg_price = f"{avg:.2f}"

        val = {
            "marketTotalSold": total_sold,
            "activeListingCount": total,
            "avgPrice": avg_price,
            "demandScore": score,
            "fetchMode": "browse_api",
            "methodUsed": "browse_sold_quantity",
            "pagesChecked": 1,
            "titlesParsed": len(items),
            "pricesParsed": len(prices),
            "blockedDetected": False,
            "countMatch": str(total),
            "query": query,
            "exampleTitles": example_titles,
            "dataSource": "browse_sold_quantity",
        }
        _DEMAND_CACHE[cache_key] = {"ts": now_ts, "val": val}
        return json.loads(json.dumps(val))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Playwright browser worker (Chromium fallback)
# ---------------------------------------------------------------------------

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
                score = "Pending"
            else:
                if sold30 >= 15:
                    score = "High"
                elif sold30 >= 5:
                    score = "Medium"
                elif sold30 >= 1:
                    score = "Low"
                else:
                    score = "No Demand"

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
                "sold7d": 0, "sold30d": 0, "demandScore": "Pending",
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


_PW_WORKERS: list[_PlaywrightWorker] = []
_PW_RR = 0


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
            "sold7d": 0, "sold30d": 0, "demandScore": "Pending",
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
