# Supplier product-page scraping.
#
# Responsibilities:
#   - Fetch raw HTML from supplier URLs (Shopify, Walmart, Amazon, generic)
#   - Extract title, price, description, and image URLs from that HTML
#   - Return a normalised product dict ready for downstream use
#
# This module does NOT perform eBay lookups, pricing, or demand analysis.
from __future__ import annotations
import json
import re
import time
import html as html_lib
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from typing import Any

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
        _SUPPLIER_SESSION = requests.Session()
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


def fetch_text(url: str) -> str:
    """Fetch raw HTML for a supplier URL, with caching and short timeouts."""
    url = (url or "").strip()
    if not url:
        return ""
    cached = _supplier_cache_get(url)
    if cached is not None:
        return cached
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    s = _supplier_session()
    resp = s.get(url, headers=headers, timeout=(4, 10))
    resp.raise_for_status()
    html = resp.text or ""
    _supplier_cache_set(url, html)
    return html


# ---------------------------------------------------------------------------
# Minimal HTML parser — collects title, meta, img src, and link href tags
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
        attrs = dict(attrs or [])
        if tag.lower() == "title":
            self.in_title = True
        if tag.lower() == "img":
            src = attrs.get("src") or attrs.get("data-src") or attrs.get("data-original")
            if src:
                self.img_srcs.append(src)
        if tag.lower() == "a":
            href = attrs.get("href")
            if href:
                self.link_hrefs.append(href)
        if tag.lower() == "meta":
            prop = (attrs.get("property") or attrs.get("name") or "").lower()
            content = attrs.get("content") or ""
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
# Image-extraction helpers for raw HTML
# ---------------------------------------------------------------------------

def _extract_known_image_hosts(url: str, html: str) -> list[str]:
    """Extract ecommerce image URLs even when they don't end with jpg/png/webp."""
    patterns = [
        r"https?:\/\/[^\"'\s<>]+walmartimages\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+scene7\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+m\.media-amazon\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+images-na\.ssl-images-amazon\.com[^\"'\s<>]*",
        r"https?:\/\/[^\"'\s<>]+ssl-images-amazon\.com[^\"'\s<>]*",
        r"\/\/i5\.walmartimages\.com[^\"'\s<>]*",
        r"\/\/m\.media-amazon\.com[^\"'\s<>]*",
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
# Site-specific extractors
# ---------------------------------------------------------------------------

def _extract_walmart_data(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    title = _extract_h1_title(html)
    if not title:
        title = _first_clean_text(parser.meta.get("og:title"))
    description = normalize_whitespace(
        html_lib.unescape(parser.meta.get("og:description") or parser.meta.get("description") or "")
    )
    price = "N/A"
    for pattern in [
        r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?',
        r'"currentPrice"\s*:\s*\{[^\}]*"price"\s*:\s*(\d+(?:\.\d+)?)',
        r"Now\s*\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)",
        r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)\s*\$\s*[0-9]{1,6}(?:\.[0-9]{2})?",
    ]:
        m = re.search(pattern, html or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            price = m.group(1)
            break

    images: list[str] = []
    images.extend(_extract_images_from_keyed_json(url, html, ["imageInfo", "allImages", "thumbnailUrl", "image", "images"]))
    for img in _extract_known_image_hosts(url, html):
        low = img.lower()
        if "walmartimages.com" in low or "scene7.com" in low:
            images.append(img)
    if not images:
        for img in _extract_image_urls_from_html(url, html):
            if "walmartimages.com" in img.lower() or "scene7.com" in img.lower():
                images.append(img)
    if not images:
        images.extend(_extract_image_urls_from_parser_links(url, parser))
    if not images:
        images = _extract_image_urls_from_html(url, html)

    return {
        "title": title,
        "description": description,
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
    }


def _extract_amazon_data(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    title = ""
    for pattern in [
        r"<span[^>]*id=[\"']productTitle[\"'][^>]*>(.*?)</span>",
        r"<span[^>]*id=[\"']ebooksProductTitle[\"'][^>]*>(.*?)</span>",
        r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)[\"']",
    ]:
        m = re.search(pattern, html or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            title = _first_clean_text(_strip_html_tags(m.group(1)))
            if title:
                break

    description = normalize_whitespace(
        html_lib.unescape(parser.meta.get("og:description") or parser.meta.get("description") or "")
    )
    price = "N/A"
    for pattern in [
        r'"priceToPay"[^\{]*\{[^\}]*"priceAmount"\s*:\s*(\d+(?:\.\d+)?)',
        r'"displayPrice"\s*:\s*"\$?([0-9]{1,6}(?:\.[0-9]{2})?)"',
        r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)",
    ]:
        m = re.search(pattern, html or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            price = m.group(1)
            break

    images: list[str] = []
    images.extend(_extract_images_from_keyed_json(url, html, ["hiRes", "large", "mainUrl", "thumb", "image", "images"]))
    for img in _extract_known_image_hosts(url, html):
        low = img.lower()
        if "m.media-amazon.com" in low or "images-amazon.com" in low or "ssl-images-amazon" in low:
            images.append(img)
    if not images:
        for img in _extract_image_urls_from_html(url, html):
            low = img.lower()
            if "m.media-amazon.com" in low or "images-amazon.com" in low or "ssl-images-amazon" in low:
                images.append(img)
    if not images:
        m = re.search(r'data-a-dynamic-image=["\'](\{.*?\})["\']', html or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            try:
                blob = html_lib.unescape(m.group(1))
                js = json.loads(blob)
                if isinstance(js, dict):
                    images = [normalize_img_url(url, str(k)) for k in js.keys()]
            except Exception:
                pass

    return {
        "title": title,
        "description": description,
        "supplierPrice": price,
        "images": finalize_image_urls(url, images),
    }


def _site_specific_extract(url: str, html: str, parser: SimpleHTMLCollector) -> dict[str, Any]:
    host = (urlparse(url).netloc or "").lower()
    if "walmart." in host:
        return _extract_walmart_data(url, html, parser)
    if "amazon." in host or "amzn." in host:
        return _extract_amazon_data(url, html, parser)
    return {"title": "", "description": "", "supplierPrice": "N/A", "images": []}


# ---------------------------------------------------------------------------
# Shopify extractor (uses product.js endpoint)
# ---------------------------------------------------------------------------

def looks_like_shopify_product_url(url: str) -> bool:
    return "/products/" in (url or "").lower()


def shopify_extract(url: str) -> dict | None:
    try:
        base = (url or "").split("?")[0].rstrip("/")
        js_url = base + ".js"
        html = fetch_text(js_url)
        data = json.loads(html)
    except Exception:
        return None

    title = normalize_whitespace(data.get("title") or "Unknown Product")
    body_html = data.get("body_html") or ""
    description = normalize_whitespace(re.sub(r"<[^>]+>", " ", body_html))

    supplier_price = "N/A"
    variants = data.get("variants") or []
    if isinstance(variants, list) and variants:
        supplier_price = str(variants[0].get("price") or "N/A")

    imgs: list[str] = []
    for im in data.get("images") or []:
        if isinstance(im, dict):
            src = im.get("src") or ""
        else:
            src = str(im)
        if src:
            imgs.append(src)

    images = finalize_image_urls(url, imgs)
    return {
        "title": title,
        "description": description,
        "supplierPrice": supplier_price,
        "images": images,
    }


# ---------------------------------------------------------------------------
# Universal extractor — tries JSON-LD first, then site-specific, then fallbacks
# ---------------------------------------------------------------------------

def universal_extract(url: str, html: str) -> dict:
    parser = SimpleHTMLCollector()
    try:
        parser.feed(html or "")
    except Exception:
        pass

    json_ld_objects = _extract_json_ld_objects(html)
    product_nodes: list[dict[str, Any]] = []
    for obj in json_ld_objects:
        product_nodes.extend(_flatten_json_ld_products(obj))

    site_data = _site_specific_extract(url, html, parser)

    title = ""
    description = ""
    supplier_price = "N/A"
    images: list[str] = []
    image_debug: dict[str, Any] = {
        "rawSources": {
            "jsonLdImages": [],
            "siteImages": [],
            "metaImages": [],
            "htmlImages": [],
            "parserImages": [],
        },
        "normalizedBySource": {
            "jsonLdImages": [],
            "siteImages": [],
            "metaImages": [],
            "htmlImages": [],
            "parserImages": [],
        },
        "filteredOut": [],
        "finalImages": [],
    }

    for product in product_nodes:
        title = _first_clean_text(product.get("name"), product.get("headline")) or title
        if not description:
            description = normalize_whitespace(html_lib.unescape(str(product.get("description") or "")))
        if supplier_price == "N/A":
            supplier_price = _extract_price_from_json_ld(product)
        if not images:
            image_debug["rawSources"]["jsonLdImages"] = _extract_images_from_json_ld(url, product)
            image_debug["normalizedBySource"]["jsonLdImages"], dbg = finalize_image_urls_with_debug(
                url, image_debug["rawSources"]["jsonLdImages"]
            )
            image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
            images = image_debug["normalizedBySource"]["jsonLdImages"]
        if title and images:
            break

    if not title:
        title = _first_clean_text(
            site_data.get("title"),
            parser.meta.get("og:title"),
            parser.meta.get("twitter:title"),
            _extract_h1_title(html),
            parser.title.strip(),
        )
    if not description:
        description = normalize_whitespace(
            html_lib.unescape(
                site_data.get("description")
                or parser.meta.get("og:description")
                or parser.meta.get("description")
                or ""
            )
        )
    if supplier_price == "N/A":
        site_price = normalize_whitespace(str(site_data.get("supplierPrice") or ""))
        if re.fullmatch(r"\d+(?:\.\d+)?", site_price):
            supplier_price = site_price
    if supplier_price == "N/A":
        meta_price = normalize_whitespace(
            str(parser.meta.get("product:price:amount") or parser.meta.get("og:price:amount") or "")
        )
        if re.fullmatch(r"\d+(?:\.\d+)?", meta_price):
            supplier_price = meta_price
        else:
            m2 = re.search(r'"price"\s*:\s*"?(\d+(?:\.\d+)?)"?', html or "", flags=re.IGNORECASE)
            if not m2:
                m2 = re.search(r"\$\s*([0-9]{1,6}(?:\.[0-9]{2})?)", html or "")
            if m2:
                supplier_price = m2.group(1)

    image_debug["rawSources"]["siteImages"] = [
        x for x in (site_data.get("images") or []) if isinstance(x, str) and x.strip()
    ]
    image_debug["normalizedBySource"]["siteImages"], dbg = finalize_image_urls_with_debug(
        url, image_debug["rawSources"]["siteImages"]
    )
    image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
    if image_debug["normalizedBySource"]["siteImages"]:
        images = finalize_image_urls(url, (images or []) + image_debug["normalizedBySource"]["siteImages"])

    if not images:
        meta_imgs = [parser.meta.get("og:image"), parser.meta.get("twitter:image")]
        image_debug["rawSources"]["metaImages"] = [x for x in meta_imgs if isinstance(x, str) and x.strip()]
        image_debug["normalizedBySource"]["metaImages"], dbg = finalize_image_urls_with_debug(
            url, image_debug["rawSources"]["metaImages"]
        )
        image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
        images = image_debug["normalizedBySource"]["metaImages"]

    if not images:
        image_debug["rawSources"]["htmlImages"] = _extract_image_urls_from_html(url, html)
        image_debug["normalizedBySource"]["htmlImages"], dbg = finalize_image_urls_with_debug(
            url, image_debug["rawSources"]["htmlImages"]
        )
        image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
        images = image_debug["normalizedBySource"]["htmlImages"]

    if not images:
        image_debug["rawSources"]["parserImages"] = list(
            (parser.img_srcs or []) + (getattr(parser, "link_hrefs", None) or [])
        )
        image_debug["normalizedBySource"]["parserImages"], dbg = finalize_image_urls_with_debug(
            url, image_debug["rawSources"]["parserImages"]
        )
        image_debug["filteredOut"].extend(dbg.get("filteredOut") or [])
        images = image_debug["normalizedBySource"]["parserImages"]

    images = finalize_image_urls(url, images)
    image_debug["finalImages"] = list(images)

    title = title or _extract_url_slug_title(url) or "Unknown Product"
    if _text_is_garbage_title(title):
        title = _extract_url_slug_title(url) or "Unknown Product"

    return {
        "title": title,
        "description": description if description else "No description found",
        "supplierPrice": supplier_price,
        "images": images,
        "imageDebug": image_debug,
    }


def extract_product_data(url: str) -> dict:
    """Entry point: extract product data from any supplier URL."""
    if looks_like_shopify_product_url(url):
        shop = shopify_extract(url)
        if shop:
            return {**shop, "blocked": False}
    try:
        html = fetch_text(url)
    except Exception as e:
        return {"title": "Fetch Failed", "description": str(e), "supplierPrice": "N/A", "images": [], "blocked": False}
    data = universal_extract(url, html)
    return {**data, "blocked": False}
