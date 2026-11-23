"""
Turn search-engine results into job listing previews (no scraping).

Google results for LinkedIn job pages carry enough to decide whether a job
is worth pursuing: the title usually encodes role, company and location, and
the snippet gives a short description. Pure functions, easy to test.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

_SITE_SUFFIX = re.compile(r"\s*[|\-–—]\s*LinkedIn\s*$", re.IGNORECASE)
# "Acme hiring Senior Engineer in Berlin, Germany"
_HIRING = re.compile(r"^(?P<company>.+?)\s+hiring\s+(?P<role>.+?)(?:\s+in\s+(?P<location>.+))?$", re.IGNORECASE)
_LINKEDIN_JOB_ID = re.compile(r"linkedin\.com/jobs/view/(?:[^/?#]*?-)?(?P<id>\d{6,})", re.IGNORECASE)
_WS = re.compile(r"\s+")


def _clean(value: str | None) -> str | None:
    if not value:
        return None
    value = _WS.sub(" ", value).strip(" -–—|·")
    return value or None


def url_key(url: str) -> str:
    """
    Stable identity for a listing URL, so the same job found by two searches
    (with different tracking params or slugs) is recognised as one.
    """
    match = _LINKEDIN_JOB_ID.search(url)
    if match:
        return f"linkedin:{match.group('id')}"
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/").lower()
    return f"{host}{path}"[:512]


def parse_title(title: str) -> dict[str, str | None]:
    """Best-effort split of a result title into role, company and location."""
    text = _SITE_SUFFIX.sub("", title or "").strip()
    match = _HIRING.match(text)
    if match:
        return {
            "role_title": _clean(match.group("role")),
            "company_name": _clean(match.group("company")),
            "location": _clean(match.group("location")),
        }
    parts = [p for p in (_clean(x) for x in re.split(r"\s+[-–—|]\s+", text)) if p]
    if len(parts) >= 2:
        return {
            "role_title": parts[0],
            "company_name": parts[1],
            "location": parts[2] if len(parts) > 2 else None,
        }
    return {"role_title": _clean(text), "company_name": None, "location": None}


def parse_listing(result: dict[str, Any], rank: int) -> dict[str, Any] | None:
    """One organic search result -> listing preview, or None if it isn't a job page."""
    link = result.get("link")
    # Only individual job pages: Google also returns LinkedIn *search* pages
    # ("1,234 Python jobs in …"), which aren't a single job.
    if not isinstance(link, str) or not _LINKEDIN_JOB_ID.search(link):
        return None
    title = str(result.get("title") or "")
    parsed = parse_title(title)
    snippet = _clean(str(result.get("snippet") or "")) or None
    location = parsed["location"]
    if not location:
        # SerpAPI sometimes puts location/date in rich snippet extensions.
        extensions = (result.get("rich_snippet") or {}).get("top", {}).get("extensions") or []
        location = _clean(str(extensions[0])) if extensions else None
    return {
        "url": link,
        "url_key": url_key(link),
        "title": title[:512],
        "role_title": (parsed["role_title"] or "")[:255] or None,
        "company_name": (parsed["company_name"] or "")[:255] or None,
        "location": (location or "")[:255] or None,
        "snippet": snippet,
        "rank": rank,
    }


def parse_listings(payload: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """All job listings in a SerpAPI response, de-duplicated, best-ranked first."""
    listings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in payload.get("organic_results") or []:
        if not isinstance(item, dict):
            continue
        listing = parse_listing(item, rank=len(listings) + 1)
        if listing is None or listing["url_key"] in seen:
            continue
        seen.add(listing["url_key"])
        listings.append(listing)
        if len(listings) >= limit:
            break
    return listings


__all__ = ["parse_listing", "parse_listings", "parse_title", "url_key"]
