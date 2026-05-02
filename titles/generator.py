"""SEO title generation, scoring, and product attribute inference.

This module owns ONE concern: turning a supplier's product title into the best
possible eBay listing title. It strips brand/process noise, scores candidates
from sold listings, and falls back to a constructed title when no comps exist.

It also hosts product-attribute inference (brand/color/connectivity/category)
and the structured listing-description generator, since both rely on the same
title-tokenisation logic.
"""
from __future__ import annotations
import html as html_lib
import re
from statistics import median
from typing import Any

from utils import normalize_whitespace

# NOTE: pricing.core is imported lazily inside the only function that needs it
# (`choose_ebay_title_and_price` / `baseline_title_and_price`) to avoid a
# circular import. `pricing/__init__.py` is a facade that re-exports symbols
# from `titles.generator`; importing `from pricing.core import …` at module
# load time triggers `pricing/__init__.py`, which tries to import this file
# while it's still being loaded → ImportError.


# ---------------------------------------------------------------------------
# Title constants
# ---------------------------------------------------------------------------

STOP_WORDS = {
    "the", "and", "or", "for", "with", "to", "of", "a", "an", "in", "on", "at",
    "new", "listing", "sale", "best", "fast", "free", "shipping",
}
WEAK_END_WORDS = {"in", "for", "with", "to", "and", "or", "of", "a", "an", "the", "&", "-", "|"}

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


# ---------------------------------------------------------------------------
# Tokenisation + truncation utilities
# ---------------------------------------------------------------------------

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

    sold_titles = _filter_brand_words_from_titles(sold_titles, threshold=0.30)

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


# ---------------------------------------------------------------------------
# Listing description generator
# ---------------------------------------------------------------------------

def generate_listing_description(
    title: str,
    brand: str,
    inferred_type: str,
    connectivity: str,
    color: str,
    supplier_description: str = "",
    variations: list | None = None,
    variation_mode: str = "all",
    selected_variation: dict | None = None,
) -> str:
    """Generate a structured eBay listing description matching the house style.

    variation_mode:
      'all'   — Single listing covering all variations (spec range in What You Will Receive)
      'single' — Single listing for one specific variation (selected_variation's specs)
      'each'  — Per-variation listing (selected_variation's specs only)
    """
    safe_title = normalize_whitespace(title or "") or "Premium Quality Item"
    raw_desc = normalize_whitespace(html_lib.unescape(supplier_description or ""))

    _brand_words: list[str] = [w for w in (brand or "").split() if len(w) >= 3
                                and (brand or "").lower() not in ("unbranded", "does not apply", "")]

    def _clean(text: str) -> str:
        t = text
        for bw in _brand_words:
            t = re.sub(rf"\b{re.escape(bw)}\b\s*", "", t, flags=re.IGNORECASE).strip()
        return normalize_whitespace(t) or text

    bullets: list[str] = []
    if raw_desc and raw_desc.lower() not in ("no description found", ""):
        parts = re.split(r"[\n\r•\-–—|]+|(?<=[.!?])\s+", raw_desc)
        seen: set[str] = set()
        for part in parts:
            p = normalize_whitespace(part).strip("*•-–. ")
            if len(p) < 12 or len(p) > 220:
                continue
            key = p.lower()
            if key in seen:
                continue
            if any(x in key for x in [
                "cookie", "privacy policy", "subscribe", "newsletter",
                "©", "copyright", "terms of", "add to cart", "click here",
                "free shipping", "ships from", "sold by",
            ]):
                continue
            seen.add(key)
            p = _clean(p) or p
            bullets.append(p)
            if len(bullets) >= 8:
                break

    show_color = (color or "").lower() not in ("", "does not apply")
    show_type = (inferred_type or "").lower() not in ("", "accessory", "does not apply")
    show_connectivity = (connectivity or "").lower() not in ("", "does not apply", "wired")

    spec_rows: list[tuple[str, str]] = []
    if show_type:
        spec_rows.append(("Type", inferred_type))
    if show_color:
        spec_rows.append(("Color / Finish", color))
    if show_connectivity:
        spec_rows.append(("Connectivity", connectivity))

    if selected_variation and isinstance(selected_variation, dict):
        opts = selected_variation.get("options") or {}
        for k, v in opts.items():
            if v and k and k.lower() not in ("", "none", "default"):
                spec_rows.append((str(k).title(), str(v)))

    spec_rows.append(("Condition", "Brand New"))

    features: list[str] = []
    if bullets:
        features = bullets[:5]

    if variation_mode in ("single", "each") and selected_variation:
        var_name = selected_variation.get("name") or ""
        receive_items = [f"1× {safe_title}" + (f" ({var_name})" if var_name else "")]
    elif variation_mode == "all" and variations:
        var_names = sorted({v.get("name", "") for v in (variations or []) if v.get("name")})
        receive_suffix = f" — available in {', '.join(var_names[:4])}" if var_names else ""
        receive_items = [f"1× {safe_title}{receive_suffix}"]
    else:
        receive_items = [f"1× {safe_title}"]
    receive_items += [
        "Secure Protective Packaging",
    ]

    product_lower = safe_title.lower()
    if any(w in product_lower for w in ["ring", "necklace", "bracelet", "earring", "pendant", "watch", "jewelry", "jewellery"]):
        occasion = "Makes an exceptional gift for birthdays, anniversaries, and special occasions."
    elif any(w in product_lower for w in ["headphone", "earphone", "speaker", "audio"]):
        occasion = "Perfect for music lovers and everyday listening."
    else:
        occasion = "A great choice for everyday use or as a thoughtful gift."

    lines: list[str] = []

    lines.append(safe_title)
    lines.append("")

    if bullets:
        intro = bullets[0]
        lines.append(intro)
        if len(bullets) > 1:
            lines.append(bullets[1])
    else:
        lines.append(f"Premium quality {inferred_type.lower() if show_type else 'item'} crafted for lasting style and durability.")

    lines.append("")

    lines.append("Product Specifications:")
    for label, value in spec_rows:
        lines.append(f"* {label}: {value}")
    lines.append("")

    if features:
        lines.append("Features:")
        feature_bullets = features[2:] if len(features) > 2 else []
        if not feature_bullets:
            feature_bullets = features
        for f in feature_bullets[:5]:
            lines.append(f"* {f}")
        lines.append(f"* Ideal for everyday wear and special occasions")
        lines.append("")

    seo_terms: list[str] = []
    if show_type:
        seo_terms.append(inferred_type.lower())
    if show_color:
        seo_terms.append(color.lower())
    seo_terms.append(safe_title.lower()[:40])
    lines.append(" ".join([
        "Whether you're looking for a",
        seo_terms[0] if seo_terms else "quality item",
        "or a meaningful gift,",
        "this listing delivers exceptional value.",
        "Shop with confidence — all items are inspected before shipment.",
    ]))
    lines.append("")

    lines.append("What You Will Receive:")
    for item in receive_items:
        lines.append(f"* {item}")
    lines.append("")

    lines.append("Quality Assurance:")
    lines.append("* Carefully inspected before shipment")
    lines.append("* In stock and ready to ship")
    lines.append("")

    lines.append(occasion)

    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# SEO title selection — strip non-buyer terms, score candidates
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


# Supplier/dropship brand names that buyers don't search for. Stripped from
# every title regardless of position. Add new suppliers here when discovered.
SUPPLIER_BRANDS: set[str] = {
    "jeen", "jeenmata", "gemqueen", "silverpalace", "silverpalaceinc",
    "uswel",
}


def _strip_process_descriptors(title: str) -> str:
    """Strip plating process descriptors that buyers never search for.

    Buyers search "18K White Gold" or "Sterling Silver" — not the plating
    process that was applied to achieve that finish. Keeping these terms
    hurts SEO because they don't match actual buyer search queries.

    Handles three patterns we see in the wild:

    1. ``Rhodium Plated`` / ``Rhodium-Plating`` (with optional ``Over``) —
       SilverPalace style. ``Rhodium`` alone is left intact (it's a metal
       a buyer could legitimately search for).

    2. ``<anything> Plating Over <substrate>`` —  JeenMata / Walmart style.
       Walmart titles often read ``18K White Gold Plating Over Silver``;
       stripping ``Plating Over Silver`` leaves the buyer-search-friendly
       ``18K White Gold``.

    3. ``Plated In <metal>`` — Amazon/Etsy variant of the same idea.
    """
    t = title or ""

    # 1) Rhodium Plated / Rhodium Plating, optionally followed by "Over <substrate>".
    #    Also consume the substrate so "Rhodium Plating Over Silver" → "" (silver
    #    in this context is the underlying base metal, not what the buyer searches).
    #    "Rhodium" alone (a metal a buyer might legitimately search for) is preserved.
    t = re.sub(
        r"\bRhodium[-\s]?Plat(?:ed|ing)(?:\s+Over\s+(?:Sterling\s+)?[A-Za-z]+)?\b",
        "",
        t,
        flags=re.IGNORECASE,
    )

    # 2) "Plating Over <substrate>" / "Plated Over <substrate>" — strip the
    #    process descriptor and the substrate it's applied to. Allows an
    #    optional "Sterling" qualifier on the substrate ("Plating Over
    #    Sterling Silver").
    t = re.sub(
        r"\s*\bPlat(?:ed|ing)\s+Over\s+(?:Sterling\s+)?[A-Za-z]+\b",
        "",
        t,
        flags=re.IGNORECASE,
    )

    # 3) "Plated In <metal>" — same idea, different preposition.
    t = re.sub(
        r"\s*\bPlated\s+In\s+(?:Sterling\s+)?[A-Za-z]+\b",
        "",
        t,
        flags=re.IGNORECASE,
    )

    t = re.sub(r"\s{2,}", " ", t).strip().strip("-|,;: ")
    return t


def _filter_brand_words_from_titles(titles: list[str], threshold: float = 0.30) -> list[str]:
    """Strip supplier/brand CamelCase words from candidate titles unless they appear
    in >= threshold fraction of all titles (indicating a genuine high-demand brand).
    """
    if not titles:
        return titles

    from collections import Counter
    brand_word_counts: Counter = Counter()
    for t in titles:
        words = (t or "").split()
        if words and _is_camelcase_brand(words[0]):
            brand_word_counts[words[0].lower()] += 1

    total = len(titles)
    genuine_brands: set[str] = {
        w for w, cnt in brand_word_counts.items()
        if cnt / total >= threshold
    }

    cleaned: list[str] = []
    for t in titles:
        t = _strip_process_descriptors(t)
        words = (t or "").split()
        if words and _is_camelcase_brand(words[0]) and words[0].lower() not in genuine_brands:
            t = " ".join(words[1:]).strip().strip("-|,;:") or t
        cleaned.append(t)
    return cleaned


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

    sold_titles = _filter_brand_words_from_titles(sold_titles, threshold=0.30)

    banned_substrings = [
        "lot of", "bundle", "for parts", "not working", "broken", "read description",
        "case only", "empty box", "damaged", "refurb", "used", "as is",
        "parts only", "no returns", "read desc",
    ]

    def is_bad(title: str) -> bool:
        tl = title.lower()
        return any(b in tl for b in banned_substrings)

    base_stripped = _maybe_drop_brand_prefix(base)
    base_toks_stripped = _title_tokens(base_stripped)

    best = ""
    best_score = -1e9

    for i, t in enumerate((sold_titles or [])[:50]):
        t = (t or "").strip()
        if not t or len(t) < 12:
            continue
        if len(t) > 80:
            t = t[:80].rstrip()
        if is_bad(t):
            continue

        t_for_scoring = _maybe_drop_brand_prefix(t)
        toks = _title_tokens(t_for_scoring)
        if not toks:
            continue

        cand_attrs = _extract_title_attributes(t)
        overlap_set = set(toks).intersection(base_toks_stripped or base_toks)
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
        # Build a spec-based fallback from the base title's extracted attributes.
        # Order: carat, cut/shape, stone, metal, product type, style — the
        # priority a buyer would naturally type into eBay search.
        fallback = _build_spec_fallback_title(base, base_attrs)
        debug["reason"] = "no_good_match_used_spec_fallback"
        debug["selectedTitle"] = fallback
        return fallback, debug

    debug["selectedFromSold"] = True
    debug["reason"] = "selected"
    debug["selectedTitle"] = best
    debug["selectedScore"] = best_score
    return best, debug


def _build_spec_fallback_title(base: str, attrs: dict[str, set[str]]) -> str:
    """Construct a buyer-search-friendly title from already-extracted attributes
    when no sold-listing candidate cleared the scoring threshold.

    The base title is already brand-stripped and process-stripped by the time
    we get here, so we can mine it for carat / size / stone keywords without
    re-introducing supplier noise. Targets 60–80 chars.
    """
    base = (base or "").strip()
    base_lc = base.lower()

    parts: list[str] = []

    # 1) Carat weight
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:carat|ct|ctw)\b", base_lc)
    if m:
        parts.append(f"{m.group(1)} Carat")

    # 2) Cut / shape (princess, round, etc.)
    if attrs.get("cuts"):
        parts.append(next(iter(attrs["cuts"])).title())

    # 3) Stone — moissanite / diamond / cz / sapphire
    for stone in ("moissanite", "diamond", "sapphire", "ruby", "emerald", "cz"):
        if re.search(rf"\b{stone}\b", base_lc):
            parts.append(stone.title())
            break

    # 4) Product type
    for ptype in (
        "bracelet", "necklace", "earring", "earrings", "ring", "pendant",
        "watch", "chain", "bangle", "stud",
    ):
        if re.search(rf"\b{ptype}\b", base_lc):
            parts.append(ptype.title())
            break

    # 5) Metal
    if attrs.get("metals"):
        parts.append(next(iter(attrs["metals"])).title())
    elif "925" in base_lc or "sterling" in base_lc:
        parts.append("925 Sterling Silver")

    # 6) Style keyword
    if attrs.get("styles"):
        parts.append(next(iter(attrs["styles"])).title())

    # 7) Size token (mm)
    m = re.search(r"(\d+(?:\.\d+)?)\s*mm\b", base_lc)
    if m:
        parts.append(f"{m.group(1)}mm")

    # Dedupe in order, target length 60-80 chars
    seen: set[str] = set()
    deduped: list[str] = []
    for p in parts:
        k = p.lower()
        if k in seen:
            continue
        seen.add(k)
        deduped.append(p)

    candidate = " ".join(deduped).strip()
    if len(candidate) < 24:
        # Spec extraction came up too thin — fall back to the cleaned base.
        return base
    if len(candidate) > 80:
        candidate = candidate[:80].rstrip()
    return candidate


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


def _is_camelcase_brand(word: str) -> bool:
    """Return True if a word looks like a CamelCase brand name (e.g. JeenMata)."""
    if not word or len(word) < 4:
        return False
    if not re.search(r'[a-z][A-Z]', word):
        return False
    common_product_words = {
        "round", "oval", "princess", "cushion", "radiant", "pear", "marquise",
        "heart", "emerald", "asscher", "white", "yellow", "rose", "black",
        "silver", "gold", "platinum", "sterling", "diamond", "moissanite",
        "brilliant", "solitaire", "vintage", "halo", "pave", "twisted",
        "stud", "drop", "hoop", "bracelet", "necklace", "ring", "earring",
        "pendant", "choker", "anklet", "carat", "karat", "prong",
        "iphone", "ipad", "ipod", "imac", "macbook", "airpods", "airpod",
        "airtag", "appletv", "homepod",
        "microsd", "microusb", "typec",
    }
    if word.lower() in common_product_words:
        return False
    return True


def strip_brand_words(title: str, brand: str) -> str:
    """Remove brand/store name words from a title.

    Strips three classes of supplier noise:
      1. The explicit `brand` parameter and its individual words.
      2. Any token in SUPPLIER_BRANDS, regardless of position (catches
         all-caps suppliers like USWEL that the CamelCase heuristic misses).
      3. A leading CamelCase brand word (JeenMata, GemQueen, etc.).
    """
    if not title:
        return title
    t = normalize_whitespace(title).strip()

    if brand and brand.lower() not in ("unbranded", "does not apply", ""):
        brand_escaped = re.escape(brand.strip())
        t = re.sub(rf"\b{brand_escaped}\b\s*", "", t, flags=re.IGNORECASE).strip()
        for bw in brand.split():
            if len(bw) >= 4:
                t = re.sub(rf"\b{re.escape(bw)}\b\s*", "", t, flags=re.IGNORECASE).strip()

    # Strip known supplier brand tokens from anywhere in the title.
    toks = [w for w in t.split() if w.lower() not in SUPPLIER_BRANDS]
    t = " ".join(toks)

    if toks and _is_camelcase_brand(toks[0]):
        t = " ".join(toks[1:]).strip()

    t = re.sub(r"\s+", " ", t).strip().strip("-|,;:").strip()
    t = _strip_process_descriptors(t)
    return t or title


# Public alias — used by app.py and any future caller that wants to apply
# the strip pipeline directly without going through strip_brand_words.
strip_process_descriptors = _strip_process_descriptors


def generate_seo_queries(base_title: str) -> list[str]:
    """Generate 1–3 eBay search queries from a product title for SEO title lookup."""
    base = _strip_process_descriptors((base_title or "").strip())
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


# ---------------------------------------------------------------------------
# Title + price chooser (uses sold-comp data from titles/scraper.py)
# ---------------------------------------------------------------------------

def choose_ebay_title_and_price(supplier_title: str, supplier_cost: float | None) -> dict:
    # Imported here to avoid a top-level circular dependency at module load
    from titles.scraper import ebay_sold_search
    from pricing.core import (
        DEFAULT_SHIPPING_COST,
        TARGET_PROFIT_MARGIN,
        min_price_for_profit_margin,
        round_up_to_99,
    )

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
    from pricing.core import (
        DEFAULT_SHIPPING_COST,
        TARGET_PROFIT_MARGIN,
        min_price_for_profit_margin,
        round_up_to_99,
    )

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
# AI SEO title generation via Anthropic Claude API
# ---------------------------------------------------------------------------

def generate_ai_seo_title(
    supplier_title: str,
    product_type: str = "",
    specs: dict | None = None,
) -> str | None:
    """Generate an optimized eBay listing title using Claude.

    Returns a clean 60-80 character title with buyer-search keywords only,
    or None if the API is unavailable or returns an unusable result.
    Requires ANTHROPIC_API_KEY in environment.
    """
    import os
    api_key = os.getenv("ANTHROPIC_API_KEY") or ""
    if not api_key:
        return None
    try:
        import requests as _req
        specs_str = ", ".join(
            f"{k}: {v}" for k, v in (specs or {}).items() if v
        )
        prompt = f"""You are an eBay listing expert. Generate one optimized eBay title.

Product: {supplier_title}
{f"Type: {product_type}" if product_type else ""}
{f"Specs: {specs_str}" if specs_str else ""}

Rules:
- 60 to 80 characters, use the full budget
- Only keywords real buyers search on eBay
- Include: material/stone, carat/weight, cut/shape, metal, product type, style, certification
- Remove completely: brand names, supplier names, Rhodium Plated, Rhodium Plating,
  Plating Over, process words, model numbers, warehouse terms
- Remove completely: Premium, Quality, Best, New, Hot Sale, Fast Ship
- Order: [Stone/Material] [Carat] [Cut] [Metal] [Product Type] [Style] [Cert]

Examples of correct output:
2.4ct Princess Cut Moissanite Stud Earrings 18K White Gold 925 Sterling Silver VVS1 GRA
VVS Moissanite Miami Cuban Link Bracelet 925 Sterling Silver 9.5mm Iced Out Hip Hop
1ct Round Moissanite Halo Engagement Ring 18K White Gold 925 Silver D Color GRA Cert

Return ONLY the title. No quotes. No explanation. Nothing else."""

        resp = _req.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            json={
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": 100,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=15,
        )
        if resp.status_code == 200:
            content = resp.json().get("content", [])
            if content and content[0].get("type") == "text":
                title = content[0]["text"].strip().strip('"').strip("'")
                if 30 <= len(title) <= 80:
                    return title
                if len(title) > 80:
                    title = title[:80].rstrip()
                    if len(title) >= 30:
                        return title
        else:
            print(f"[ai-seo] API error {resp.status_code}: {resp.text[:200]}", flush=True)
    except Exception as e:
        print(f"[ai-seo] Exception: {e}", flush=True)
    return None
