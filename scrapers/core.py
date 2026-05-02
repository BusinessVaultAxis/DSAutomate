"""Shared scraper utilities — fetching, parsing, JSON-LD, image extraction.

This module owns ONE concern: the cross-supplier plumbing every site-specific
extractor relies on. Per-supplier logic lives in walmart.py, amazon.py, etc.
"""
from __future__ import annotations
import html as html_lib
import json
import os
import re
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import requests

from utils import normalize_whitespace
from images import (
    finalize_image_urls,
    finalize_image_urls_with_debug,
    normalize_img_url,
)


# ---------------------------------------------------------------------------
# Supplier HTTP session with simple in-memory cache
# ---------------------------------------------------------------------------

SUPPLIER_CACHE: dict[str, tuple[float, str]] = {}
SUPPLIER_CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours

_SUPPLIER_SESSION: requests.Session | None = None


def _supplier_session() -> requests.Session:
    global _SUPPLIER_SESSION
    if _SUPPLIER_SESSION is None:
        s = requests.Session()
        # NOTE: Do NOT set Accept-Encoding here — requests auto-manages decompression
        # when it controls that header. Setting it manually breaks brotli/gzip handling.
        s.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        })
        _SUPPLIER_SESSION = s
    return _SUPPLIER_SESSION


def _supplier_cache_get(url: str) -> str | None:
    item = SUPPLIER_CACHE.get(url)
    if not item:
        return None
    ts, html = item
    if time.time() - ts > SUPPLIER_CACHE_TTL_SECONDS:
        try:
            del SUPPLIER_CACHE[url]
        except Exception:
            pass
        return None
    return html


def _supplier_cache_set(url: str, html: str) -> None:
    SUPPLIER_CACHE[url] = (time.time(), html)


_SCRAPER_API_KEY: str | None = os.getenv("SCRAPER_API_KEY") or None


def _scraper_api_url(target_url: str) -> str:
    """Build a ScraperAPI proxied URL for the given target URL."""
    from urllib.parse import urlencode
    params = urlencode({
        "api_key": _SCRAPER_API_KEY,
        "url": target_url,
        "render": "true",
    })
    return f"https://api.scraperapi.com?{params}"


def _should_use_scraperapi(url: str) -> bool:
    """Return True if ScraperAPI should be used for this URL."""
    if not os.environ.get("SCRAPER_API_KEY"):
        return False
    host = (urlparse(url or "").netloc or "").lower()
    return (
        "walmart." in host
        or "amazon." in host
        or "amzn." in host
        or "alibaba.com" in host
        or "aliexpress.com" in host
        or "etsy.com" in host
    )


def fetch_with_scraperapi(url: str, render: bool = True, premium: bool = False) -> tuple[str, str]:
    """Fetch any URL through ScraperAPI residential proxy.

    Returns (html, method) where method is 'scraperapi', 'failed', or 'no_key'.
    Retries twice on transient 5xx errors — ScraperAPI occasionally returns
    500 under proxy contention, and the same request succeeds seconds later.

    ``premium=True`` routes through residential IPs (10 credits/request vs 1).
    Required for Walmart, which rejects the standard tier.
    """
    api_key = os.environ.get("SCRAPER_API_KEY", "")
    if not api_key:
        return "", "no_key"

    scraper_url = "https://api.scraperapi.com"
    params = {
        "api_key": api_key,
        "url": url,
        "render": "true" if render else "false",
    }
    if premium:
        params["premium"] = "true"
    last_status = 0
    max_attempts = 3
    for attempt in range(max_attempts):
        try:
            resp = requests.get(scraper_url, params=params, timeout=90)
            last_status = resp.status_code
            if resp.status_code == 200 and len(resp.text) > 1000:
                print(f"[scraperapi] fetch ok for {url[:60]}", flush=True)
                return resp.text, "scraperapi"
            if 500 <= resp.status_code < 600 and attempt < max_attempts - 1:
                print(f"[scraperapi] transient {resp.status_code} — retrying {url[:60]}", flush=True)
                time.sleep(3)
                continue
            break
        except Exception as e:
            if attempt < max_attempts - 1:
                print(f"[scraperapi] error for {url[:60]}: {e} — retrying", flush=True)
                time.sleep(3)
                continue
            print(f"[scraperapi] error for {url[:60]}: {e}", flush=True)
            return "", "failed"
    print(f"[scraperapi] fetch failed {last_status} for {url[:60]}", flush=True)
    return "", "failed"


def fetch_text(url: str, extra_headers: dict | None = None, timeout: tuple = (6, 15)) -> str:
    """Fetch raw HTML for a supplier URL, with caching.

    If SCRAPER_API_KEY is set and the URL is an Amazon or Walmart page,
    the request is routed through ScraperAPI to bypass bot detection.
    """
    url = (url or "").strip()
    if not url:
        return ""
    cached = _supplier_cache_get(url)
    if cached is not None:
        return cached

    if _should_use_scraperapi(url):
        try:
            proxy_url = _scraper_api_url(url)
            resp = requests.get(proxy_url, timeout=(10, 45))
            resp.raise_for_status()
            html = resp.text or ""
            if html:
                _supplier_cache_set(url, html)
                return html
        except Exception:
            pass  # Fall through to direct fetch

    s = _supplier_session()
    headers = {}
    if extra_headers:
        headers.update(extra_headers)
    resp = s.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    html = resp.text or ""
    _supplier_cache_set(url, html)
    return html


# ---------------------------------------------------------------------------
# Minimal HTML parser
# ---------------------------------------------------------------------------

class SimpleHTMLCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.title = ""
        self.text_chunks: list[str] = []
        self.img_srcs: list[str] = []
        self.link_hrefs: list[str] = []
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs):
        attrs_dict = dict(attrs or [])
        tag = tag.lower()
        if tag == "title":
            self.in_title = True
        if tag == "img":
            src = (
                attrs_dict.get("src")
                or attrs_dict.get("data-src")
                or attrs_dict.get("data-lazy-src")
                or attrs_dict.get("data-original")
                or attrs_dict.get("data-zoom-image")
            )
            if src:
                self.img_srcs.append(src)
        if tag == "a":
            href = attrs_dict.get("href")
            if href:
                self.link_hrefs.append(href)
        if tag == "meta":
            prop = (attrs_dict.get("property") or attrs_dict.get("name") or "").lower()
            content = attrs_dict.get("content") or ""
            if prop and content:
                self.meta[prop] = content

    def handle_endtag(self, tag: str):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data: str):
        if self.in_title:
            self.title += data
        else:
            txt = (data or "").strip()
            if txt:
                self.text_chunks.append(txt)


# ---------------------------------------------------------------------------
# Text-cleaning helpers
# ---------------------------------------------------------------------------

def _strip_html_tags(value: str) -> str:
    return normalize_whitespace(html_lib.unescape(re.sub(r"<[^>]+>", " ", value or "")))


def _text_is_garbage_title(s: str) -> bool:
    t = normalize_whitespace(html_lib.unescape(s or ""))
    if not t:
        return True
    low = t.lower()
    bad_phrases = [
        "robot or human", "verify you are human", "verify you are human too", "access denied",
        "are you a robot", "captcha", "enable javascript", "walmart.com", "amazon.com",
        "sign in", "please enable cookies", "press & hold", "pardon our interruption",
    ]
    if any(p in low for p in bad_phrases):
        return True
    if len(t) < 6:
        return True
    if len(t.split()) <= 2 and "?" in t:
        return True
    return False


def _first_clean_text(*values: Any) -> str:
    for v in values:
        if not isinstance(v, str):
            continue
        cleaned = normalize_whitespace(html_lib.unescape(v))
        if cleaned and not _text_is_garbage_title(cleaned):
            return cleaned
    return ""


def _extract_h1_title(html: str) -> str:
    m = re.search(r"<h1[^>]*>(.*?)</h1>", html or "", flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    return _first_clean_text(_strip_html_tags(m.group(1)))


def _extract_url_slug_title(url: str) -> str:
    try:
        parts = urlparse(url).path.strip("/").split("/")
    except Exception:
        parts = []
    slug = ""
    if "/ip/" in (url or "") and len(parts) >= 2:
        slug = parts[-2]
    elif parts:
        slug = parts[-1]
    slug = slug.replace("-", " ").replace("_", " ")
    slug = re.sub(r"\b(?:dp|gp|product|products|ip)\b", " ", slug, flags=re.IGNORECASE)
    slug = normalize_whitespace(html_lib.unescape(slug))
    if re.search(r"\b\d{6,}\b", slug):
        slug = normalize_whitespace(re.sub(r"\b\d{6,}\b", " ", slug))
    return _first_clean_text(slug)


# ---------------------------------------------------------------------------
# JSON-LD helpers
# ---------------------------------------------------------------------------

def _extract_json_ld_objects(html: str) -> list[dict[str, Any]]:
    objs: list[dict[str, Any]] = []
    for m in re.finditer(
        r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
        html or "",
        flags=re.IGNORECASE | re.DOTALL,
    ):
        raw = (m.group(1) or "").strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except Exception:
            try:
                parsed = json.loads(raw.replace("\t", " ").replace("\r", " ").replace("\n", " "))
            except Exception:
                continue
        if isinstance(parsed, list):
            objs.extend([x for x in parsed if isinstance(x, dict)])
        elif isinstance(parsed, dict):
            objs.append(parsed)
    return objs


def _flatten_json_ld_products(obj: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(obj, list):
        for item in obj:
            out.extend(_flatten_json_ld_products(item))
        return out
    if not isinstance(obj, dict):
        return out
    type_val = obj.get("@type")
    type_list = (
        [type_val] if isinstance(type_val, str)
        else (type_val if isinstance(type_val, list) else [])
    )
    if any(str(t).lower() == "product" for t in type_list):
        out.append(obj)
    for key in ("@graph", "mainEntity", "itemListElement", "subjectOf"):
        if key in obj:
            out.extend(_flatten_json_ld_products(obj.get(key)))
    return out


def _extract_price_from_json_ld(product: dict[str, Any]) -> str:
    offers = product.get("offers")
    offer_items = (
        [offers] if isinstance(offers, dict)
        else ([x for x in offers if isinstance(x, dict)] if isinstance(offers, list) else [])
    )
    for offer in offer_items:
        for key in ("price", "lowPrice", "highPrice"):
            v = offer.get(key)
            if v is None:
                continue
            s = normalize_whitespace(str(v))
            if re.fullmatch(r"\d+(?:\.\d+)?", s):
                return s
    return "N/A"


def _extract_stock_from_json_ld(product: dict[str, Any]) -> bool:
    """Returns True if in stock based on JSON-LD data."""
    offers = product.get("offers")
    offer_items = (
        [offers] if isinstance(offers, dict)
        else ([x for x in offers if isinstance(x, dict)] if isinstance(offers, list) else [])
    )
    for offer in offer_items:
        avail = str(offer.get("availability") or "").lower()
        if "instock" in avail or "limitedavailability" in avail or "presale" in avail:
            return True
        if "outofstock" in avail or "soldout" in avail or "discontinued" in avail:
            return False
    return True  # default assume in stock


def _extract_images_from_json_ld(url: str, product: dict[str, Any]) -> list[str]:
    raw_imgs: list[str] = []
    img_val = product.get("image")
    if isinstance(img_val, str):
        raw_imgs.append(img_val)
    elif isinstance(img_val, list):
        for item in img_val:
            if isinstance(item, str):
                raw_imgs.append(item)
            elif isinstance(item, dict):
                u = item.get("url") or item.get("contentUrl")
                if isinstance(u, str):
                    raw_imgs.append(u)
    return finalize_image_urls(url, [x for x in raw_imgs if x])


# ---------------------------------------------------------------------------
# UGC / review section stripping — only capture official product images
# ---------------------------------------------------------------------------

def _strip_ugc_sections(html: str, supplier: str = "") -> str:
    """Strip review photos, Q&A sections, and all UGC containers from HTML
    before image extraction, so we only capture official product listing images.

    Each supplier has different markers — apply correct exclusion per supplier.
    Returns the cleaned HTML.
    """
    if not html:
        return html

    truncate_markers: list[str] = []
    exclude_div_ids: list[str] = []

    if "amazon" in supplier:
        # Truncate at the FIRST occurrence of any of these markers — Amazon
        # injects review images, customer photos, Q&A, and "from the brand"
        # tiles after the main image carousel. We never want any of those.
        truncate_markers = [
            "id=\"ask-btf-container\"",
            "id=\"askContent\"",
            "id=\"ap-questions-and-answers\"",
            "id=\"ask-a-question\"",
            "id=\"qa-section\"",
            "id=\"customer-reviews\"",
            "id=\"customer-reviews-content\"",
            "id=\"reviews-medley-footer\"",
            "id=\"cr-dp-summarization-attributes\"",
            "class=\"cr-lightbox-image\"",
            "class=\"review-image-container\"",
            "data-hook=\"review\"",
            "data-hook=\"review-image-tile\"",
        ]
    elif "walmart" in supplier:
        truncate_markers = [
            "\"customer-reviews\"",
            "id=\"customer-reviews\"",
            "data-testid=\"reviews-section\"",
            "data-testid=\"review-image\"",
            "class=\"customer-review\"",
            "class=\"ugc-image\"",
            "class=\"review-media\"",
        ]
    elif "etsy" in supplier:
        truncate_markers = [
            "id=\"reviews\"",
            "data-appears-component-name=\"reviews\"",
            "data-region=\"review\"",
            "class=\"review-image\"",
            "class=\"listing-review\"",
            "class=\"review-photo-carousel\"",
        ]
    elif "alibaba" in supplier:
        truncate_markers = [
            "\"feedback\"",
            "id=\"j-feedback\"",
        ]
    elif "silverpalace" in supplier or "shopify" in supplier:
        truncate_markers = [
            "id=\"shopify-product-reviews\"",
            "class=\"spr-container\"",
            "data-section-type=\"product-reviews\"",
        ]

    cleaned = html
    if truncate_markers:
        html_lower = cleaned.lower()
        min_idx = len(cleaned)
        for marker in truncate_markers:
            idx = html_lower.find(marker.lower())
            if 0 < idx < min_idx:
                min_idx = idx
        if min_idx < len(cleaned):
            cleaned = cleaned[:min_idx]

    return cleaned


# ---------------------------------------------------------------------------
# Image-extraction helpers for raw HTML
# ---------------------------------------------------------------------------

def _extract_known_image_hosts(url: str, html: str) -> list[str]:
    patterns = [
        r"https?:\/\/[^\"'\s<>]+walmartimages\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+scene7\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+m\.media-amazon\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+images-na\.ssl-images-amazon\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+ssl-images-amazon\.com[^\"'\s<>]*",
        r"\/\/i5\.walmartimages\.com[^\"'\s<>]*",
        r"\/\/m\.media-amazon\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+etsystatic\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+etsy\.com\/listing[^\"'\s<>]*",
    ]
    found: list[str] = []
    for pattern in patterns:
        for m in re.finditer(pattern, html or "", flags=re.IGNORECASE):
            raw = (m.group(0) or "").replace("\\/", "/").strip('"').strip("'")
            img = normalize_img_url(url, raw)
            if not img:
                continue
            low = img.lower()
            if any(x in low for x in ["sprite", "icon", "logo", "favicon", "data:image", "svg"]):
                continue
            found.append(img)
    return finalize_image_urls(url, found)


def _extract_images_from_keyed_json(url: str, html: str, keys: list[str]) -> list[str]:
    found: list[str] = []
    for key in keys:
        for m in re.finditer(
            rf'"{re.escape(key)}"\s*:\s*(".*?"|\[.*?\])',
            html or "",
            flags=re.IGNORECASE | re.DOTALL,
        ):
            blob = (m.group(1) or "").replace("\\/", "/")
            for um in re.finditer(r"https?://[^\"'\s<>]+|//[^\"'\s<>]+", blob, flags=re.IGNORECASE):
                raw = (um.group(0) or "").strip('"').strip("'")
                img = normalize_img_url(url, raw)
                if img:
                    low = img.lower()
                    if any(x in low for x in ["sprite", "icon", "logo", "favicon", "data:image", "svg"]):
                        continue
                    found.append(img)
    return finalize_image_urls(url, found)


def _extract_image_urls_from_html(url: str, html: str) -> list[str]:
    patterns = [
        r"https?://[^\"'\s<>]+(?:jpg|jpeg|png|webp)(?:\?[^\"'\s<>]*)?",
        r"https?:\\/\\/[^\"'\s<>]+(?:jpg|jpeg|png|webp)(?:\\/[^\"'\s<>]*)?",
    ]
    found: list[str] = []
    for pattern in patterns:
        for m in re.finditer(pattern, html or "", flags=re.IGNORECASE):
            raw = (m.group(0) or "").replace("\\/", "/")
            img = normalize_img_url(url, raw)
            if not img:
                continue
            low = img.lower()
            if any(x in low for x in ["sprite", "icon", "logo", "favicon", "data:image"]):
                continue
            found.append(img)
    return finalize_image_urls(url, found)


def _extract_image_urls_from_parser_links(url: str, parser: SimpleHTMLCollector) -> list[str]:
    found: list[str] = []
    for raw in getattr(parser, "link_hrefs", None) or []:
        img = normalize_img_url(url, raw)
        if not img:
            continue
        low = img.lower()
        if not ("walmartimages.com" in low or "scene7.com" in low):
            continue
        if any(x in low for x in ["sprite", "icon", "logo", "favicon", "data:image"]):
            continue
        found.append(img)
    return finalize_image_urls(url, found)


# ---------------------------------------------------------------------------
# Generic variation extraction (Shopify-style)
# ---------------------------------------------------------------------------

def _extract_variations_from_json(html: str) -> list[dict[str, Any]]:
    """Try to extract product variants/options from embedded JS JSON."""
    variations: list[dict[str, Any]] = []

    m = re.search(r'"variants"\s*:\s*(\[.*?\])', html or "", re.DOTALL | re.IGNORECASE)
    if m:
        try:
            variants = json.loads(m.group(1))
            for v in (variants or [])[:50]:
                if not isinstance(v, dict):
                    continue
                title = str(v.get("title") or v.get("name") or "")
                if not title or title.lower() == "default title":
                    continue
                price_raw = v.get("price") or v.get("compareAtPrice") or ""
                try:
                    price = float(str(price_raw).replace(",", "")) / 100.0
                except Exception:
                    price = None
                opts: dict[str, str] = {}
                for key in ("option1", "option2", "option3"):
                    val = v.get(key)
                    if val and str(val).lower() not in ("", "none", "default", "default title"):
                        opts[key] = str(val)
                avail = bool(v.get("available", True))
                variations.append({
                    "name": title,
                    "price": price,
                    "options": opts,
                    "inStock": avail,
                    "sku": str(v.get("sku") or ""),
                })
        except Exception:
            pass

    return variations


# ---------------------------------------------------------------------------
# Generic stock detection (used by named extractors as a fallback)
# ---------------------------------------------------------------------------

def _detect_stock_status(html: str, parser: SimpleHTMLCollector) -> bool:
    """Return True if product appears to be in stock (legacy boolean wrapper).
    Used by named extractors — does NOT set check_failed; that is handled by
    the monitor's per-URL detection instead.
    """
    text = (html or "").lower()

    oos_patterns = [
        r"\bout[\s-]of[\s-]stock\b",
        r"\bsold[\s-]out\b",
        r"\bcurrently unavailable\b",
        r'"availability"\s*:\s*"outofstock"',
        r'"availability"\s*:\s*"https://schema\.org/outofstock"',
        r'"instock"\s*:\s*false',
    ]
    for pat in oos_patterns:
        if re.search(pat, text, re.IGNORECASE):
            return False

    in_stock_patterns = [
        r'\bin[\s-]stock\b',
        r'"availability"\s*:\s*"instock"',
        r'"availability"\s*:\s*"https://schema\.org/instock"',
        r"add to (cart|bag|basket)",
        r'"instock"\s*:\s*true',
    ]
    for pat in in_stock_patterns:
        if re.search(pat, text, re.IGNORECASE):
            return True

    return True  # default: assume in stock
