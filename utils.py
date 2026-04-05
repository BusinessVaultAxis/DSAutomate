# Shared pure-utility functions used across multiple modules.
# Keep this file small: only functions with no business logic that are
# genuinely needed by 2+ modules belong here.
from __future__ import annotations
import re


def normalize_whitespace(s: str) -> str:
    """Collapse consecutive whitespace and strip leading/trailing space."""
    return re.sub(r"\s+", " ", (s or "").strip())


def is_valid_http_url(u: str) -> bool:
    """Return True if *u* starts with http:// or https://."""
    u = (u or "").strip()
    return bool(re.match(r"^https?://", u, re.IGNORECASE))
