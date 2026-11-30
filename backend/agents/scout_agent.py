from __future__ import annotations

import logging
from typing import Any

import httpx

from agents.base import AgentFactory, BaseAgent
from core.config import get_settings
from core.listings import parse_google_jobs, within_experience
from core.llm import with_exponential_backoff
from core.redis_client import cache_get, cache_set, make_cache_key
from core.tracking import SEARCH, StageTracker

logger = logging.getLogger(__name__)
settings = get_settings()
SERPAPI_CACHE_TTL_SECONDS = 3600
GOOGLE_JOBS_PAGE_SIZE = 10
GOOGLE_JOBS_MAX_PAGES = 5  # caps SerpAPI credits per search


def experience_range_label(min_years: int | None, max_years: int | None) -> str:
    if min_years is not None and max_years is not None:
        return f"{min_years}–{max_years} yrs"
    if min_years is not None:
        return f"{min_years}+ yrs"
    if max_years is not None:
        return f"up to {max_years} yrs"
    return "any experience"


REMOTE_WORDS = {"remote", "anywhere", "work from home", "wfh"}


def google_jobs_query(query: str, location: str | None) -> tuple[str, str | None]:
    """
    (q, location) for SerpAPI's Google Jobs. Its `location` must be a real
    place, so "Remote"-style locations go into the search terms instead.
    """
    if not location:
        return query, None
    if location.strip().lower() in REMOTE_WORDS:
        return f"{query} remote", None
    return query, location.strip()


@AgentFactory.register("scout")
class JDScoutAgent(BaseAgent):
    agent_name = "jd_scout"
    stage = SEARCH
    tracks_job = False  # the search belongs to the run; started jobs are scraped by the scrape worker
    uses_hallucination_check = False  # search previews aren't LLM output

    def __init__(
        self,
        search_query: str | None = None,
        max_jobs: int = 5,
        llm: Any | None = None,
        scorer: Any | None = None,
    ) -> None:
        super().__init__(llm=llm, scorer=scorer)
        self.search_query = search_query
        self.max_jobs = max_jobs

    def validate_input(self, payload: Any) -> bool:
        if isinstance(payload, dict) and payload.get("search_query"):
            return True
        return bool(self.search_query)

    def describe_start(self, payload: dict[str, Any]) -> str:
        query = payload.get("search_query") or self.search_query or "?"
        where = f" in {payload['location']}" if payload.get("location") else ""
        return f"Searching Google Jobs for \"{query}\"{where} (up to {self.max_jobs} listings)"

    def summarize(self, result: dict[str, Any], tracker: StageTracker) -> None:
        found = len(result.get("listings") or []) + int(result.get("hidden_experience") or 0)
        new = int(result.get("new") or 0)
        hidden = int(result.get("hidden_dismissed") or 0)
        already = int(result.get("already_started") or 0)
        details = {"listings_found": found, "new": new, "hidden_dismissed": hidden, "already_started": already}
        if found == 0:
            tracker.warn(f"No job listings found for \"{result.get('query')}\"", **details)
            return

        extras = []
        hidden_exp = int(result.get("hidden_experience") or 0)
        if hidden_exp:
            extras.append(f"{hidden_exp} hidden: experience outside {result.get('experience_range')}")
        if already:
            extras.append(f"{already} already started")
        if hidden:
            extras.append(f"{hidden} you dismissed before {'is' if hidden == 1 else 'are'} hidden")
        message = f"Found {found} listing{'' if found == 1 else 's'}"
        if extras:
            message += f" ({'; '.join(extras)})"
        if new:
            tracker.succeed(f"{message} — pick which to start", **details)
        else:
            tracker.warn(f"{message} — nothing new to review", **details)

    async def process(self, payload: Any) -> dict[str, Any]:
        """Quick search: listing previews only. Nothing is scraped or queued here."""
        query = self._resolve_query(payload)
        payload = payload if isinstance(payload, dict) else {}
        listings = await self._search_listings(query, self.max_jobs, payload.get("location"))
        min_exp, max_exp = payload.get("min_experience"), payload.get("max_experience")
        kept = [
            listing for listing in listings
            if within_experience(listing.get("experience"), min_exp, max_exp)
        ]
        for rank, listing in enumerate(kept, start=1):
            listing["rank"] = rank
        hidden = len(listings) - len(kept)
        listings = kept
        return {
            "listings": listings,
            "query": query,
            "hidden_experience": hidden,
            "experience_range": experience_range_label(min_exp, max_exp),
        }

    async def emit_result(
        self,
        result: dict[str, Any],
        original_payload: Any,
    ) -> None:
        from db.search_results import save_search_results

        run_id = original_payload.get("run_id") if isinstance(original_payload, dict) else None
        if not run_id:
            raise ValueError("A search needs a run_id to store its results")
        result.update(await save_search_results(run_id, result["listings"]))

    @with_exponential_backoff()
    async def _search_listings(
        self, query: str, limit: int, location: str | None = None
    ) -> list[dict[str, Any]]:
        """
        Job postings from SerpAPI's Google Jobs engine (10 per page, one
        SerpAPI credit per page). Cached for an hour per query and size.
        """
        pages = min(max(1, -(-limit // GOOGLE_JOBS_PAGE_SIZE)), GOOGLE_JOBS_MAX_PAGES)
        q, google_location = google_jobs_query(query, location)
        cache_key = make_cache_key("serpapi:google_jobs", q, google_location or "", pages)
        jobs = await cache_get(cache_key)
        if not isinstance(jobs, list):
            jobs = []
            next_page_token: str | None = None
            async with httpx.AsyncClient(timeout=30.0) as client:
                for _ in range(pages):
                    params: dict[str, Any] = {
                        "engine": "google_jobs",
                        "q": q,
                        "hl": "en",
                        "api_key": settings.serpapi_key,
                    }
                    if google_location:
                        params["location"] = google_location
                    if next_page_token:
                        params["next_page_token"] = next_page_token
                    response = await client.get("https://serpapi.com/search.json", params=params)
                    if response.status_code >= 400:
                        # SerpAPI explains rejections (bad key, unsupported location…)
                        # in the JSON body; surface that instead of a bare status.
                        try:
                            reason = response.json().get("error")
                        except ValueError:
                            reason = None
                        if reason:
                            raise RuntimeError(f"SerpAPI error ({response.status_code}): {reason}")
                    response.raise_for_status()
                    payload = response.json()
                    page_jobs = payload.get("jobs_results") or []
                    if not page_jobs:
                        # SerpAPI answers "Google hasn't returned any results" with an
                        # error field: that's an empty search, not a failure.
                        if payload.get("error") and "hasn't returned any results" not in payload["error"]:
                            raise RuntimeError(f"SerpAPI error: {payload['error']}")
                        break
                    jobs.extend(page_jobs)
                    next_page_token = (payload.get("serpapi_pagination") or {}).get("next_page_token")
                    if not next_page_token or len(jobs) >= limit:
                        break
            await cache_set(cache_key, jobs, SERPAPI_CACHE_TTL_SECONDS)
        return parse_google_jobs(jobs, limit)

    def _resolve_query(self, payload: Any) -> str:
        if isinstance(payload, dict) and payload.get("search_query"):
            return str(payload["search_query"])
        if self.search_query:
            return self.search_query
        raise ValueError("search_query is required")


__all__ = ["JDScoutAgent"]
