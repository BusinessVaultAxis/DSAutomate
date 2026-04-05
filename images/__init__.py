# Image URL collection, deduplication, and quality-ranking for eBay listings.
#
# All functions here operate purely on URL strings — no HTTP requests, no HTML
# parsing.  This module has no dependencies on other project modules.
from __future__ import annotations
import re
import html as html_lib
from urllib.parse import urljoin

from utils import is_valid_http_url

MAX_IMAGES = 12


# ---------------------------------------------------------------------------
# Walmart SEO image filter (used when a Walmart page yields many candidates)
# ---------------------------------------------------------------------------

def extract_walmart_seo_images(candidates: list[str], product_title: str) -> list[str]:
    """Return Walmart /seo/ image URLs whose filename overlaps the product title."""
    def normalize(text: str) -> str:
        return text.lower().replace("-", " ").replace("_", " ")

    title_tokens = set(normalize(product_title).split())
    valid: list[tuple[int, str]] = []

    for url in candidates:
        u = url.lower()
        if "i5.walmartimages.com" not in u:
            continue
        if "/seo/" not in u:
            continue
        if not any(ext in u for ext in [".jpg", ".jpeg", ".png", ".webp"]):
            continue
        try:
            filename = u.split("/seo/")[1]
        except Exception:
            continue
        filename = normalize(filename)
        overlap = sum(1 for t in title_tokens if t in filename)
        if overlap >= 5:
            clean_url = url.split("?")[0]
            valid.append((overlap, clean_url))

    valid.sort(reverse=True, key=lambda x: x[0])
    return [v[1] for v in valid]


# ---------------------------------------------------------------------------
# URL normalisation helpers
# ---------------------------------------------------------------------------

def normalize_img_url(base: str, src: str) -> str:
    """Resolve *src* relative to *base*, handling protocol-relative and escaped URLs."""
    if not src:
        return ""
    src = html_lib.unescape(str(src)).replace("\\/", "/").strip().strip('"').strip("'")
    if not src:
        return ""
    if src.startswith("//"):
        src = "https:" + src
    if src.startswith("http://") or src.startswith("https://"):
        return src
    return urljoin(base, src)


def _image_is_junk(u: str) -> bool:
    """Return True for URLs that are clearly not product images."""
    low = (u or "").lower()
    if not low:
        return True
    if low.startswith("data:") or low.startswith("javascript:"):
        return True
    junk_bits = [
        "sprite", "icon", "logo", "favicon", "placeholder", "blank.", "spacer",
        "tracking", "pixel", "loader", "spinner", "avatar", "swatch",
    ]
    if any(x in low for x in junk_bits):
        return True
    if ".svg" in low:
        return True
    return False


def _image_sort_score(u: str) -> tuple:
    """Higher score = better quality / larger image from a trusted CDN."""
    low = (u or "").lower()
    host_bonus = 0
    if any(x in low for x in ["walmartimages.com", "scene7.com", "media-amazon.com", "ssl-images-amazon.com"]):
        host_bonus = 4
    elif any(x in low for x in ["/products/", "/product/", "/image/", "/images/"]):
        host_bonus = 2

    size_bonus = 0
    for pat, _val in [
        (r"(?<!\d)(?:[?&_/=-]|^)(?:w|width|h|height|s|size)(\d{3,4})(?=[^\d]|$)", 1),
        (r"(?:_AC_|_SL)(\d{3,4})", 1),
    ]:
        m = re.search(pat, low)
        if m:
            try:
                n = int(m.group(1))
                if n >= 600:
                    size_bonus = max(size_bonus, 2)
                elif n >= 300:
                    size_bonus = max(size_bonus, 1)
            except Exception:
                pass

    thumb_penalty = -3 if any(x in low for x in ["thumb", "thumbnail", "small", "tiny"]) else 0
    query_penalty = (
        -1 if "?" in low and all(x not in low for x in ["walmartimages.com", "scene7.com", "media-amazon.com"])
        else 0
    )
    return (host_bonus + size_bonus + thumb_penalty + query_penalty, len(u or ""))


def _image_dedupe_key(u: str) -> str:
    """Normalise a URL to a key suitable for deduplication (strips size params)."""
    low = (u or "").strip().lower()
    low = re.sub(r"^https?://", "", low)
    low = low.split("#", 1)[0]
    low = re.sub(r"([?&])(w|width|h|height|s|size|crop|fit|format|quality|q)=[^&]+", "", low)
    low = low.strip("?&")
    return low


# ---------------------------------------------------------------------------
# Finalisation: dedupe + rank + cap
# ---------------------------------------------------------------------------

def finalize_image_urls(base: str, urls: list[str], max_images: int = MAX_IMAGES) -> list[str]:
    """Normalise, deduplicate, quality-rank, and cap a list of image URL candidates."""
    normalized: list[str] = []
    for raw in urls or []:
        img = normalize_img_url(base, raw)
        if not img or not is_valid_http_url(img) or _image_is_junk(img):
            continue
        normalized.append(img)

    best_by_key: dict[str, str] = {}
    for img in normalized:
        key = _image_dedupe_key(img)
        prev = best_by_key.get(key)
        if prev is None or _image_sort_score(img) > _image_sort_score(prev):
            best_by_key[key] = img

    ordered = sorted(best_by_key.values(), key=_image_sort_score, reverse=True)
    return ordered[:max_images]


def finalize_image_urls_with_debug(
    base: str, urls: list[str], max_images: int = MAX_IMAGES
) -> tuple[list[str], dict]:
    """Same as finalize_image_urls but also returns a debug dict explaining every decision."""
    raw_inputs: list[str] = []
    normalized_kept: list[str] = []
    filtered_out: list[dict[str, str]] = []

    for raw in urls or []:
        if raw is None:
            continue
        raw_str = str(raw).strip()
        if not raw_str:
            continue
        raw_inputs.append(raw_str)
        img = normalize_img_url(base, raw_str)
        if not img:
            filtered_out.append({"url": raw_str, "reason": "normalize_failed"})
            continue
        if not is_valid_http_url(img):
            filtered_out.append({"url": img, "reason": "invalid_http_url"})
            continue
        if _image_is_junk(img):
            filtered_out.append({"url": img, "reason": "junk_asset"})
            continue
        normalized_kept.append(img)

    best_by_key: dict[str, str] = {}
    for img in normalized_kept:
        key = _image_dedupe_key(img)
        prev = best_by_key.get(key)
        if prev is None:
            best_by_key[key] = img
        elif _image_sort_score(img) > _image_sort_score(prev):
            filtered_out.append({"url": prev, "reason": "duplicate_weaker"})
            best_by_key[key] = img
        else:
            filtered_out.append({"url": img, "reason": "duplicate_weaker"})

    ordered = sorted(best_by_key.values(), key=_image_sort_score, reverse=True)
    final_images = ordered[:max_images]
    for img in ordered[max_images:]:
        filtered_out.append({"url": img, "reason": "max_images_limit"})

    debug = {
        "rawInputs": raw_inputs,
        "normalizedImages": normalized_kept,
        "filteredOut": filtered_out,
        "finalImages": final_images,
    }
    return final_images, debug


# ---------------------------------------------------------------------------
# Helpers for collecting image URLs from mixed product dicts
# ---------------------------------------------------------------------------

def dedupe_keep_order(urls: list[str]) -> list[str]:
    """Remove duplicate URLs while preserving insertion order, capped at MAX_IMAGES."""
    seen: set[str] = set()
    out: list[str] = []
    for u in urls or []:
        u = (u or "").strip()
        if not u or u in seen:
            continue
        seen.add(u)
        out.append(u)
        if len(out) >= MAX_IMAGES:
            break
    return out


def collect_image_urls(p: dict) -> list[str]:
    """Collect image URLs from the various keys a product dict might use."""
    candidates: list[str] = []

    # Primary key
    imgs = p.get("images")
    if isinstance(imgs, list):
        candidates.extend(imgs)
    elif isinstance(imgs, str) and imgs.strip():
        candidates.append(imgs)

    # Alternate list keys
    for k in ["imageUrls", "image_urls", "imgUrls", "img_urls"]:
        v = p.get(k)
        if isinstance(v, list):
            candidates.extend(v)
        elif isinstance(v, str) and v.strip():
            candidates.append(v)

    # Single-URL keys
    for k in ["imageUrl", "image_url", "imgUrl", "img_url", "thumbnail", "thumb", "photoUrl", "photo_url"]:
        v = p.get(k)
        if isinstance(v, str) and v.strip():
            candidates.append(v)

    cleaned: list[str] = []
    for u in candidates:
        u = (u or "").strip()
        if not u:
            continue
        u = u.strip('"').strip("'").strip()
        if u.startswith("//"):
            u = "https:" + u
        if is_valid_http_url(u):
            cleaned.append(u)

    return dedupe_keep_order(cleaned)
