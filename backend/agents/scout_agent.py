from __future__ import annotations

import logging
from typing import Any

import httpx

from agents.base import AgentFactory, BaseAgent
from core.config import get_settings
from core.listings import parse_listings
from core.llm import with_exponential_backoff
from core.redis_client import cache_get, cache_set, make_cache_key
from core.tracking import SEARCH, StageTracker

logger = logging.getLogger(__name__)
settings = get_settings()
SERPAPI_CACHE_TTL_SECONDS = 3600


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
        return f"Searching LinkedIn for \"{query}\" (up to {self.max_jobs} listings)"

    def summarize(self, result: dict[str, Any], tracker: StageTracker) -> None:
        found = len(result.get("listings") or [])
        new = int(result.get("new") or 0)
        hidden = int(result.get("hidden_dismissed") or 0)
        already = int(result.get("already_started") or 0)
        details = {"listings_found": found, "new": new, "hidden_dismissed": hidden, "already_started": already}
        if found == 0:
            tracker.warn(f"No job listings found for \"{result.get('query')}\"", **details)
            return

        extras = []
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
        listings = await self._search_listings(query, self.max_jobs)
        return {"listings": listings, "query": query}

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
    async def _search_listings(self, query: str, limit: int) -> list[dict[str, Any]]:
        # Ask for extra results: some are LinkedIn search pages, not single jobs.
        num = min(max(limit * 2, 10), 100)
        cache_key = make_cache_key("serpapi:listings", query, num)
        payload = await cache_get(cache_key)
        if not isinstance(payload, dict):
            params = {
                "engine": "google",
                "q": f'site:linkedin.com/jobs "{query}"',
                "num": num,
                "api_key": settings.serpapi_key,
            }
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get("https://serpapi.com/search.json", params=params)
                response.raise_for_status()
                payload = {"organic_results": response.json().get("organic_results") or []}
            await cache_set(cache_key, payload, SERPAPI_CACHE_TTL_SECONDS)
        return parse_listings(payload, limit)

    def _resolve_query(self, payload: Any) -> str:
        if isinstance(payload, dict) and payload.get("search_query"):
            return str(payload["search_query"])
        if self.search_query:
            return self.search_query
        raise ValueError("search_query is required")


__all__ = ["JDScoutAgent"]
