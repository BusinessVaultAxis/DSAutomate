# Image URL collection, deduplication, quality-ranking, and background removal.
#
# URL functions operate purely on URL strings — no HTTP requests.
# Background removal (remove_bg_from_url) does make HTTP requests and uses rembg.
from __future__ import annotations
import base64
import io
import re
import html as html_lib
from urllib.parse import urljoin

import requests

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
        "._rc|",  # Amazon resource-collector bundles (e.g. image._RC|file.js,...)
        "closed-captions",  # Amazon video closed-caption artifacts
        "vse-vms",  # Amazon video metadata
    ]
    if any(x in low for x in junk_bits):
        return True
    if ".svg" in low:
        return True
    # Reject URLs whose path (before query string) ends with a non-image extension
    import os as _os
    path_part = low.split("?")[0].split("|")[0]  # strip Amazon RC bundle suffix
    ext = _os.path.splitext(path_part)[1]
    if ext and ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".tiff", ".tif"}:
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


# ---------------------------------------------------------------------------
# Background removal (rembg + white background fill)
# ---------------------------------------------------------------------------

def _remove_bg_pillow_fallback(image_bytes: bytes) -> str:
    """
    Simple Pillow-based background removal.
    Samples the four corners to detect background colour, then replaces
    all pixels within a tolerance with transparency, composites on white.
    Works for clean product-on-white (or light) backgrounds without rembg.
    """
    try:
        from PIL import Image as PILImage
        img = PILImage.open(io.BytesIO(image_bytes)).convert("RGBA")
        data = img.load()
        w, h = img.size

        # Sample background from the four corners
        corners = [
            data[0, 0], data[w - 1, 0],
            data[0, h - 1], data[w - 1, h - 1],
        ]
        # Use the most common corner colour as bg reference
        bg_r = int(sum(c[0] for c in corners) / 4)
        bg_g = int(sum(c[1] for c in corners) / 4)
        bg_b = int(sum(c[2] for c in corners) / 4)

        tolerance = 30
        for y in range(h):
            for x in range(w):
                r, g, b, a = data[x, y]
                if (abs(r - bg_r) <= tolerance and
                        abs(g - bg_g) <= tolerance and
                        abs(b - bg_b) <= tolerance):
                    data[x, y] = (r, g, b, 0)  # make transparent

        # Composite onto white
        white_bg = PILImage.new("RGBA", img.size, (255, 255, 255, 255))
        combined = PILImage.alpha_composite(white_bg, img).convert("RGB")
        out_buf = io.BytesIO()
        combined.save(out_buf, format="PNG", optimize=True)
        b64 = base64.b64encode(out_buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Pillow BG removal fallback failed: %s", exc)
        return ""


def _rembg_postprocess(fg_rgba_image: "PILImage.Image") -> "PILImage.Image":  # type: ignore[name-defined]
    """Post-process a rembg RGBA result:
    1. Remove floating background fragments (keep only largest connected foreground blob).
    2. Apply slight alpha-channel edge feathering to soften harsh cutout edges.
    3. Composite onto pure white.
    Returns an RGB PIL image on white background.
    """
    try:
        from PIL import Image as PILImage, ImageFilter
        import numpy as np

        rgba = fg_rgba_image
        alpha = np.array(rgba.split()[3])  # alpha channel

        # --- Connected component analysis: keep only the largest foreground blob ---
        binary = (alpha > 30).astype(np.uint8)
        # Simple flood-fill via scipy if available, else skip
        try:
            from scipy import ndimage as _ndi
            labelled, num_features = _ndi.label(binary)
            if num_features > 1:
                sizes = _ndi.sum(binary, labelled, range(1, num_features + 1))
                largest_label = int(np.argmax(sizes)) + 1
                mask = (labelled == largest_label).astype(np.uint8)
                # Feather the mask by slight gaussian blur
                mask_img = PILImage.fromarray((mask * 255).astype(np.uint8), mode="L")
                mask_feathered = mask_img.filter(ImageFilter.GaussianBlur(radius=1))
                # Recombine: zero out alpha where mask says background
                r, g, b, a = rgba.split()
                a_arr = np.array(a)
                mask_arr = np.array(mask_feathered)
                # Only keep alpha where the largest component lives
                new_alpha = np.minimum(a_arr, mask_arr)
                new_a = PILImage.fromarray(new_alpha.astype(np.uint8), mode="L")
                rgba = PILImage.merge("RGBA", (r, g, b, new_a))
        except ImportError:
            # scipy not available — apply just gentle feathering
            r, g, b, a = rgba.split()
            a_feathered = a.filter(ImageFilter.GaussianBlur(radius=0.5))
            rgba = PILImage.merge("RGBA", (r, g, b, a_feathered))

        # --- Composite onto pure white ---
        bg = PILImage.new("RGBA", rgba.size, (255, 255, 255, 255))
        result = PILImage.alpha_composite(bg, rgba).convert("RGB")
        return result
    except Exception:
        # If post-processing fails, fall back to simple white composite
        from PIL import Image as PILImage
        bg = PILImage.new("RGBA", fg_rgba_image.size, (255, 255, 255, 255))
        return PILImage.alpha_composite(bg, fg_rgba_image).convert("RGB")


def _rembg_quality_score(rgba_image: "PILImage.Image") -> float:  # type: ignore[name-defined]
    """Estimate quality of a rembg result. Returns 0.0 (bad) to 1.0 (good).
    Poor results have too many transparent pixels scattered throughout, or huge
    opaque blobs where the background should be transparent.
    """
    try:
        import numpy as np
        alpha = np.array(rgba_image.split()[3])
        total = alpha.size
        opaque = int((alpha > 200).sum())
        near_transparent = int((alpha < 30).sum())
        foreground_ratio = opaque / total if total > 0 else 0
        # Good result: 5-70% of pixels are foreground, rest transparent
        if 0.05 <= foreground_ratio <= 0.70:
            return 1.0
        # Very little foreground = almost everything was erased = bad
        if foreground_ratio < 0.03:
            return 0.0
        # Almost nothing was erased = background barely touched = bad
        if near_transparent / total < 0.10:
            return 0.2
        return 0.6
    except Exception:
        return 0.5


def remove_bg_from_url(image_url: str) -> str:
    """
    Download image_url, remove background with rembg (preferred) or Pillow
    fallback, fill with white, and return a base64-encoded PNG data URI.
    Returns empty string on failure. Returns original image if removal is poor.
    """
    import logging
    log = logging.getLogger(__name__)

    # 1) Download the image
    try:
        resp = requests.get(image_url, timeout=(5, 20), headers={
            "User-Agent": "Mozilla/5.0 (compatible; DSAutomate/1.0)"
        })
        resp.raise_for_status()
        input_bytes = resp.content
    except Exception as exc:
        log.warning("remove_bg_from_url: download failed for %s — %s", image_url, exc)
        return ""

    # 2) Try Remove.bg API (premium, best quality) if API key is set
    import os as _os
    _remove_bg_key = _os.getenv("REMOVE_BG_API_KEY")
    if _remove_bg_key:
        try:
            api_resp = requests.post(
                "https://api.remove.bg/v1.0/removebg",
                files={"image_file": ("image.jpg", input_bytes, "image/jpeg")},
                data={"size": "auto", "type": "product", "bg_color": "ffffff"},
                headers={"X-Api-Key": _remove_bg_key},
                timeout=30,
            )
            if api_resp.status_code == 200:
                from PIL import Image as PILImage
                fg = PILImage.open(io.BytesIO(api_resp.content)).convert("RGBA")
                bg = PILImage.new("RGBA", fg.size, (255, 255, 255, 255))
                combined = PILImage.alpha_composite(bg, fg).convert("RGB")
                out_buf = io.BytesIO()
                combined.save(out_buf, format="PNG", optimize=True)
                b64 = base64.b64encode(out_buf.getvalue()).decode("ascii")
                print("[bg_removal] method=remove.bg_api quality=1.00", flush=True)
                return f"data:image/png;base64,{b64}"
        except Exception as exc:
            log.info("remove_bg_from_url: Remove.bg API failed (%s), falling back to rembg", exc)

    # 3) Try rembg (neural-network)
    try:
        from rembg import remove as rembg_remove, new_session as rembg_new_session
        from PIL import Image as PILImage

        def _try_model(model_name: str) -> "PILImage.Image | None":  # type: ignore[name-defined]
            try:
                session = rembg_new_session(model_name)
                result_bytes = rembg_remove(input_bytes, session=session)
                fg = PILImage.open(io.BytesIO(result_bytes)).convert("RGBA")
                return fg
            except Exception:
                return None

        best_fg = None
        best_quality = 0.0
        best_model = ""

        # Model priority: isnet-general-use (170MB) > u2net (168MB)
        # birefnet-general (928MB) and bria-rmbg (977MB) both crash Flask
        # on Replit — too large for ONNX runtime in-request.
        for model_name in ["isnet-general-use", "u2net"]:
            fg = _try_model(model_name)
            if fg is not None:
                quality = _rembg_quality_score(fg)
                if quality > best_quality:
                    best_fg = fg
                    best_quality = quality
                    best_model = model_name
                if quality >= 0.8:
                    break  # good enough, no need to try more

        if best_fg is not None and best_quality >= 0.4:
            result_img = _rembg_postprocess(best_fg)
            out_buf = io.BytesIO()
            result_img.save(out_buf, format="PNG", optimize=True)
            b64 = base64.b64encode(out_buf.getvalue()).decode("ascii")
            print(f"[bg_removal] method={best_model} quality={best_quality:.2f}", flush=True)
            return f"data:image/png;base64,{b64}"
        elif best_fg is not None:
            # Quality too low — return original rather than a bad removal
            log.info("remove_bg_from_url: rembg quality %.2f too low, returning original for %s", best_quality, image_url)
            b64 = base64.b64encode(input_bytes).decode("ascii")
            mime = "image/png" if image_url.lower().endswith(".png") else "image/jpeg"
            return f"data:{mime};base64,{b64}"

    except ImportError:
        log.info("remove_bg_from_url: rembg not available, using Pillow fallback")
    except Exception as exc:
        log.warning("remove_bg_from_url: rembg failed (%s), using Pillow fallback", exc)

    # 3) Pillow fallback — corner-based colour removal
    result = _remove_bg_pillow_fallback(input_bytes)
    if result:
        log.debug("remove_bg_from_url: Pillow fallback succeeded for %s", image_url)
    else:
        log.warning("remove_bg_from_url: all methods failed for %s", image_url)
    return result


def remove_bg_from_bytes(image_bytes: bytes) -> str:
    """
    Remove background from raw image bytes.
    Returns base64-encoded PNG data URI, or empty string on failure.
    """
    try:
        from rembg import remove as rembg_remove
        from PIL import Image as PILImage
    except ImportError:
        return ""

    try:
        result_bytes = rembg_remove(image_bytes)
        fg = PILImage.open(io.BytesIO(result_bytes)).convert("RGBA")
        bg = PILImage.new("RGBA", fg.size, (255, 255, 255, 255))
        combined = PILImage.alpha_composite(bg, fg).convert("RGB")
        out_buf = io.BytesIO()
        combined.save(out_buf, format="PNG", optimize=True)
        b64 = base64.b64encode(out_buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except Exception:
        return ""
