"""
Turn search results into job listing previews (no scraping).

Search uses SerpAPI's Google Jobs engine, which returns structured postings
(title, company, location, description, apply links). The older helpers for
plain Google results of LinkedIn pages are kept for URL normalisation.
Pure functions, easy to test.
"""
from __future__ import annotations

import hashlib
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


_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15,
}
_NUM = r"(\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")"
_YEARS = r"(?:years?|yrs?)"
# Experience must be named right after the years ("3+ years of Python
# experience"), so "founded 20 years ago" or "2 years warranty" don't count.
_EXP_AFTER = r"(?:\s*(?:of|in|with)?\s*(?:[\w./#+-]+\s+){0,4}?(?:experience|exp\b|work\b|industry|professional|relevant|hands-on))"
_RANGE = re.compile(_NUM + r"\s*(?:-|–|—|to)\s*" + _NUM + r"\s*\+?\s*" + _YEARS + _EXP_AFTER, re.IGNORECASE)
_PLUS_OR_SINGLE = re.compile(_NUM + r"\s*(\+|plus)?\s*" + _YEARS + _EXP_AFTER, re.IGNORECASE)
_MINIMUM = re.compile(r"(?:minimum|at\s+least|min\.?)\s*(?:of\s*)?" + _NUM + r"\s*\+?\s*" + _YEARS, re.IGNORECASE)
# In a job title, years are always the requirement ("Engineer | 2 to 4 years"),
# so "experience" needn't follow.
_TITLE_RANGE = re.compile(_NUM + r"\s*(?:-|–|—|to)\s*" + _NUM + r"\s*\+?\s*" + _YEARS, re.IGNORECASE)
_TITLE_PLUS = re.compile(_NUM + r"\s*(?:\+|plus)\s*" + _YEARS, re.IGNORECASE)
_ENTRY = re.compile(r"\b(?:fresher|freshers|entry[\s-]level|new\s+grad(?:uate)?s?|graduate\s+program|no\s+experience\s+required)\b", re.IGNORECASE)
_MAX_SENSIBLE_YEARS = 30


def _num(token: str) -> int | None:
    token = token.lower()
    value = _NUMBER_WORDS.get(token) if not token.isdigit() else int(token)
    return value if value is not None and 0 <= value <= _MAX_SENSIBLE_YEARS else None


def parse_title_experience(title: str | None) -> tuple[int, int | None] | None:
    """Years stated in a job title ("SDE | 2 to 4 years", "Lead (7+ yrs)"), or None."""
    if not title:
        return None
    match = _TITLE_RANGE.search(title)
    if match:
        low, high = _num(match.group(1)), _num(match.group(2))
        if low is not None and high is not None and low <= high:
            return (low, high)
    match = _TITLE_PLUS.search(title)
    if match and _num(match.group(1)) is not None:
        return (_num(match.group(1)), None)
    return None


def parse_experience(text: str | None) -> tuple[int, int | None] | None:
    """
    Minimum years of experience a posting asks for, as (min, max) where max
    is set only for ranges like "2-5 years". When several requirements are
    mentioned the strictest (highest) minimum wins. None if not stated.
    """
    if not text:
        return None
    found: list[tuple[int, int | None]] = []
    for match in _RANGE.finditer(text):
        low, high = _num(match.group(1)), _num(match.group(2))
        if low is not None and high is not None and low <= high:
            found.append((low, high))
    range_spans = [m.span() for m in _RANGE.finditer(text)]
    for match in _PLUS_OR_SINGLE.finditer(text):
        if any(start <= match.start() < end for start, end in range_spans):
            continue  # the upper bound of a range, already counted
        value = _num(match.group(1))
        if value is not None:
            found.append((value, None))
    for match in _MINIMUM.finditer(text):
        value = _num(match.group(1))
        if value is not None:
            found.append((value, None))
    if found:
        return max(found, key=lambda item: item[0])
    if _ENTRY.search(text):
        return (0, None)
    return None


def experience_label(experience: tuple[int, int | None] | None) -> str:
    if experience is None:
        return "Experience not stated"
    low, high = experience
    if high is not None and high != low:
        return f"{low}–{high} yrs exp"
    if low == 0:
        return "Entry level"
    return f"{low}+ yrs exp"


def within_experience(
    experience: tuple[int, int | None] | None, min_years: int | None, max_years: int | None
) -> bool:
    """Keep a posting if its minimum requirement falls in [min_years, max_years]. Unstated: keep."""
    if experience is None:
        return True
    required = experience[0]
    if min_years is not None and required < min_years:
        return False
    if max_years is not None and required > max_years:
        return False
    return True


def job_key(title: str | None, company: str | None, location: str | None) -> str:
    """
    Identity for a posting across searches. Google Jobs gives each posting
    several apply links (LinkedIn, Indeed, the company site…), so the link
    can't identify it; role + company + location can.
    """
    norm = "|".join(_WS.sub(" ", (part or "").lower()).strip() for part in (title, company, location))
    return "job:" + hashlib.sha1(norm.encode("utf-8")).hexdigest()[:24]


def _best_link(job: dict[str, Any]) -> str | None:
    """The page to scrape and apply on: the first apply option Google lists."""
    for option in job.get("apply_options") or []:
        link = option.get("link") if isinstance(option, dict) else None
        if isinstance(link, str) and link.startswith("http"):
            return link
    for key in ("share_link", "link"):
        if isinstance(job.get(key), str) and job[key].startswith("http"):
            return job[key]
    return None


def parse_google_job(job: dict[str, Any], rank: int) -> dict[str, Any] | None:
    """One Google Jobs result -> listing preview, or None if it has no usable link."""
    link = _best_link(job)
    title = _clean(str(job.get("title") or ""))
    if not link or not title:
        return None
    company = _clean(str(job.get("company_name") or ""))
    location = _clean(str(job.get("location") or ""))
    ext = job.get("detected_extensions") or {}
    meta = [
        ext.get("schedule_type"),
        f"Posted {ext['posted_at']}" if ext.get("posted_at") else None,
        ext.get("salary"),
        "Remote" if ext.get("work_from_home") else None,
        job.get("via") if (job.get("via") or "").lower().startswith("via ") else (
            f"via {job['via']}" if job.get("via") else None
        ),
    ]
    description = _clean(str(job.get("description") or ""))
    highlights = " ".join(
        str(item)
        for block in job.get("job_highlights") or []
        if isinstance(block, dict)
        for item in block.get("items") or []
    )
    # A title that states years is the clearest signal; otherwise read the text.
    experience = parse_title_experience(title) or parse_experience(
        " ".join([title, highlights, description or ""])
    )
    meta.insert(0, experience_label(experience))
    snippet_parts = [" · ".join(str(m) for m in meta if m)]
    if description:
        snippet_parts.append(description[:400] + ("…" if len(description) > 400 else ""))
    snippet = " — ".join(part for part in snippet_parts if part) or None
    return {
        "url": link,
        "url_key": job_key(title, company, location),
        "title": title[:512],
        "role_title": title[:255],
        "company_name": (company or "")[:255] or None,
        "location": (location or "")[:255] or None,
        "snippet": snippet,
        "rank": rank,
        "experience": experience,
    }


def parse_google_jobs(jobs: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Google Jobs results -> de-duplicated listings, best-ranked first."""
    listings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for job in jobs:
        if not isinstance(job, dict):
            continue
        listing = parse_google_job(job, rank=len(listings) + 1)
        if listing is None or listing["url_key"] in seen:
            continue
        seen.add(listing["url_key"])
        listings.append(listing)
        if len(listings) >= limit:
            break
    return listings


__all__ = [
    "experience_label",
    "job_key",
    "parse_experience",
    "parse_title_experience",
    "within_experience",
    "parse_google_job",
    "parse_google_jobs",
    "parse_listing",
    "parse_listings",
    "parse_title",
    "url_key",
]
