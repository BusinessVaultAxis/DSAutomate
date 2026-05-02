"""Demand orchestration and scoring.

This module owns ONE concern: deciding which signal source to trust and
producing a final demand score (High / Medium / Low / No Demand / Pending)
from the raw signals collected by `demand/scraper.py`.

Tier order (best → worst). The PRIMARY/SECONDARY/TERTIARY split matches
what actually proves buyer intent — sold data first, competition proxy
last and clearly labeled.

  1. Marketplace Insights API   — accurate sold data when access granted
                                   (currently denied for this account, kept
                                   in case access is granted later)
  2. PRIMARY:   Direct HTML sold scrape  (`dataSource=sold_listings`)
  3. SECONDARY: RSS feed of sold items   (`dataSource=sold_rss`)
  4. TERTIARY:  Browse API active count  (`dataSource=active_listings_competition`,
                                          NOT confirmed sales — UI labels
                                          this honestly as competition proxy)
  5. Playwright Chromium        — last-resort browser fetch when HTTP blocked

Score mapping (sold in last 30 days):
  High      ≥ 15
  Medium     5–14
  Low        1–4
  No Demand     0
  Pending     all sources unavailable (NEVER 'Blocked' — that's a UI dead-end)
"""
from __future__ import annotations

from ebay import compute_demand_from_marketplace_insights
from pricing.core import money2

from demand.scraper import (
    build_ebay_queries,
    compute_demand_from_browse_api,
    compute_demand_from_rss,
    compute_demand_from_sold_html,
    playwright_demand,
)


def _normalise_score(score: str) -> str:
    """Convert any 'Blocked' marker to 'Pending'.

    The UI never shows 'Blocked' — that label tells the seller a request
    failed without giving them anything actionable. 'Pending' communicates
    'we don't know yet, try again' which matches the actual state.
    """
    s = (score or "").strip()
    if not s or s.lower() in ("blocked", "error", "unknown"):
        return "Pending"
    return s


def _carry_query(result: dict, query: str) -> dict:
    """Stamp the originating query onto a tier result so the orchestrator
    can show it in the debug payload.
    """
    result.setdefault("query", query)
    return result


def compute_demand_single(query: str) -> dict:
    """Compute demand for a single query using the five-tier fallback strategy."""
    mi_err = ""

    # 0) Marketplace Insights API — most accurate when granted (currently denied).
    try:
        mi = compute_demand_from_marketplace_insights(query)
        if mi is not None:
            raw_score = str(mi.get("score") or "Pending")
            score = _normalise_score(raw_score)
            avg_price = mi.get("avgPrice")
            sold30 = int((mi.get("signals") or {}).get("recent30_qty") or 0)
            # Treat MI 'Blocked' / empty results as a miss so we fall through
            # to the sold-HTML scrape rather than returning a useless Pending.
            if score != "Pending" or sold30 > 0:
                return _carry_query({
                    "sold7d": int((mi.get("signals") or {}).get("recent7_qty") or 0),
                    "sold30d": sold30,
                    "avgPrice": (money2(float(avg_price)) if isinstance(avg_price, (int, float)) else ""),
                    "demandScore": score,
                    "blockedDetected": False,
                    "fetchMode": "api_marketplace_insights",
                    "methodUsed": str(mi.get("methodUsed") or "marketplace_insights"),
                    "pagesChecked": 1,
                    "titlesParsed": int((mi.get("signals") or {}).get("recent30_items") or 0),
                    "pricesParsed": 0,
                    "countMatch": "",
                    "engineVersion": "mi-v1",
                    "exampleTitles": [],
                    "dataSource": "marketplace_insights",
                }, query)
    except Exception as e:
        mi_err = str(e)

    # 1) PRIMARY — Direct HTML sold scrape (only source that proves buyer intent)
    try:
        html_result = compute_demand_from_sold_html(query)
        if html_result is not None:
            return _carry_query({
                "sold7d": int(html_result.get("sold7d") or 0),
                "sold30d": int(html_result.get("sold30d") or 0),
                "avgPrice": html_result.get("avgPrice", ""),
                "demandScore": _normalise_score(html_result.get("demandScore", "Low")),
                "blockedDetected": False,
                "fetchMode": html_result.get("fetchMode", "direct_session"),
                "methodUsed": html_result.get("methodUsed", "html_scrape"),
                "pagesChecked": 1,
                "titlesParsed": int(html_result.get("titlesParsed") or 0),
                "pricesParsed": int(html_result.get("pricesParsed") or 0),
                "countMatch": html_result.get("countMatch", ""),
                "engineVersion": "html-v1",
                "exampleTitles": list(html_result.get("exampleTitles") or []),
                "dataSource": html_result.get("dataSource", "sold_listings"),
                **({"apiError": mi_err[:200]} if mi_err else {}),
            }, query)
    except Exception:
        pass

    # 2) SECONDARY — RSS feed
    try:
        rss = compute_demand_from_rss(query)
        if rss is not None:
            return _carry_query({
                "sold7d": int(rss.get("sold7d") or 0),
                "sold30d": int(rss.get("sold30d") or 0),
                "avgPrice": rss.get("avgPrice", ""),
                "demandScore": _normalise_score(rss.get("demandScore", "Low")),
                "blockedDetected": False,
                "fetchMode": "rss",
                "methodUsed": "rss_feed_fallback",
                "pagesChecked": 1,
                "titlesParsed": int(rss.get("titlesParsed") or 0),
                "pricesParsed": int(rss.get("pricesParsed") or 0),
                "countMatch": "",
                "engineVersion": "rss-v1",
                "exampleTitles": list(rss.get("exampleTitles") or []),
                "dataSource": rss.get("dataSource", "sold_rss"),
                **({"apiError": mi_err[:200]} if mi_err else {}),
            }, query)
    except Exception:
        pass

    # 3) TERTIARY — Browse API active-listing competition proxy
    #    (NOT confirmed sales — the dataSource tag tells the UI to label honestly)
    try:
        browse_result = compute_demand_from_browse_api(query)
        if browse_result is not None:
            return _carry_query({
                "sold7d": int(browse_result.get("sold7d") or 0),
                "sold30d": int(browse_result.get("sold30d") or 0),
                "avgPrice": browse_result.get("avgPrice", ""),
                "demandScore": _normalise_score(browse_result.get("demandScore", "Low")),
                "blockedDetected": False,
                "fetchMode": "browse_api",
                "methodUsed": "browse_api_active_count",
                "pagesChecked": 1,
                "titlesParsed": 0,
                "pricesParsed": 0,
                "countMatch": browse_result.get("countMatch", ""),
                "engineVersion": "browse-v1",
                "exampleTitles": [],
                "dataSource": browse_result.get("dataSource", "active_listings_competition"),
                "activeListingCount": browse_result.get("activeListingCount", 0),
                **({"apiError": mi_err[:200]} if mi_err else {}),
            }, query)
    except Exception:
        pass

    # 4) Playwright last-resort
    res = playwright_demand(query)
    return _carry_query({
        "sold7d": res.get("sold7d", 0),
        "sold30d": res.get("sold30d", 0),
        "avgPrice": res.get("avgPrice", ""),
        "demandScore": _normalise_score(res.get("demandScore", "Pending")),
        "blockedDetected": res.get("blockedDetected", True),
        "fetchMode": res.get("fetchMode", "playwright_chromium"),
        "methodUsed": res.get("methodUsed", "playwright_unknown"),
        "pagesChecked": res.get("pagesChecked", 1),
        "titlesParsed": res.get("titlesParsed", 0),
        "pricesParsed": res.get("pricesParsed", 0),
        "countMatch": res.get("countMatch", ""),
        "engineVersion": res.get("engineVersion", "pw-worker-v2"),
        "exampleTitles": [],
        "dataSource": "sold_listings_playwright",
        **({"apiError": mi_err[:200]} if mi_err else {}),
        **({"error": res.get("error")} if res.get("error") else {}),
    }, query)


def compute_demand(query_title: str) -> dict:
    """Compute demand, trying multiple query variants and returning the best signal.

    After the first query, if non-browser (HTTP/RSS) methods are all blocked,
    subsequent query variants skip straight to Playwright to avoid wasting time
    on HTTP methods that won't work (e.g. from cloud/data-center IPs).
    """
    tried = build_ebay_queries(query_title)
    tried = tried[:3]
    attempts: list[dict] = []
    best = None
    http_methods_blocked = False

    for q in tried:
        if http_methods_blocked:
            res = playwright_demand(q)
            r = {
                "sold7d": res.get("sold7d", 0),
                "sold30d": res.get("sold30d", 0),
                "avgPrice": res.get("avgPrice", ""),
                "demandScore": _normalise_score(res.get("demandScore", "Pending")),
                "blockedDetected": res.get("blockedDetected", True),
                "fetchMode": res.get("fetchMode", "playwright_chromium"),
                "methodUsed": res.get("methodUsed", "playwright_unknown"),
                "pagesChecked": res.get("pagesChecked", 1),
                "titlesParsed": res.get("titlesParsed", 0),
                "pricesParsed": res.get("pricesParsed", 0),
                "countMatch": res.get("countMatch", ""),
                "engineVersion": res.get("engineVersion", "pw-worker-v2"),
                "exampleTitles": [],
                "dataSource": "sold_listings_playwright",
                "query": q,
            }
        else:
            r = compute_demand_single(q)
            fetch_mode = r.get("fetchMode", "")
            method_used = r.get("methodUsed", "")
            if (
                r.get("demandScore") == "Pending"
                and r.get("blockedDetected")
                and "playwright" not in (fetch_mode + method_used).lower()
                and "browse_api" not in fetch_mode
            ):
                http_methods_blocked = True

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
        if r.get("demandScore") == "Pending":
            continue
        if best is None or int(r.get("sold30d") or 0) > int(best.get("sold30d") or 0):
            best = r

    if best is None:
        return {
            "sold7d": 0, "sold30d": 0, "avgPrice": "", "demandScore": "Pending",
            "exampleTitles": [],
            "dataSource": "",
            "debug": {
                "queryUsed": tried[0] if tried else query_title,
                "triedQueries": tried,
                "queryAttempts": attempts,
                "methodUsed": "all_sources_unavailable",
                "fetchMode": attempts[0].get("fetchMode") if attempts else "failed",
                "blockedDetected": True,
                "pagesChecked": attempts[0].get("pagesChecked") if attempts else 1,
                "titlesParsed": 0, "pricesParsed": 0, "countMatch": "", "totalSoldResults": "",
            },
        }

    return {
        "sold7d": int(best.get("sold7d") or 0),
        "sold30d": int(best.get("sold30d") or 0),
        "avgPrice": best.get("avgPrice") or "",
        "demandScore": _normalise_score(best.get("demandScore") or "Low"),
        "exampleTitles": list(best.get("exampleTitles") or [])[:5],
        "dataSource": best.get("dataSource") or "",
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
            "note": "Demand is sourced from eBay completed/sold listings when available, with RSS and active-listing competition as fallbacks.",
        },
    }
