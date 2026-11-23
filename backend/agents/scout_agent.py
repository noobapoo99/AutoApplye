from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import httpx
import pytesseract
from PIL import Image
from playwright.async_api import Page, async_playwright

from agents.base import AgentFactory, BaseAgent
from core.config import get_settings
from core.listings import parse_listings
from core.llm import with_exponential_backoff
from core.queue import JD_RAW, queue_manager
from core.redis_client import cache_get, cache_set, make_cache_key
from core.tracking import FAILED, RESEARCH, SCRAPE, SEARCH, StageTracker, record_event, track_stage

logger = logging.getLogger(__name__)
settings = get_settings()
SCREENSHOT_DIR = Path("/tmp/screenshots")
SERPAPI_CACHE_TTL_SECONDS = 3600
STRUCTURED_SCHEMA_DEFAULTS = {
    "company_name": "",
    "role_title": "",
    "location": "",
    "required_skills": [],
    "nice_to_have_skills": [],
    "experience_years": None,
    "salary_range": "",
    "job_type": "",
    "summary": "",
}


@AgentFactory.register("scout")
class JDScoutAgent(BaseAgent):
    agent_name = "jd_scout"
    stage = SEARCH
    tracks_job = False  # the search belongs to the run; each started job is tracked separately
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
        self._run_id: str | None = None  # set by start_jobs for scrape tracking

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

    async def start_jobs(self, run_id: str, results: list[dict[str, Any]]) -> dict[str, int]:
        """
        Scrape the listings the user picked and hand each one to research.
        Each listing is its own tracked job (``results[i]["job_id"]``).
        """
        self._run_id = run_id
        scraped = queued = 0
        for item in results:
            job = await self._scrape_job(item["url"], job_id=item["job_id"], preview=item)
            if job is None:
                continue
            scraped += 1
            if item.get("strategy"):
                # Chosen at start; carried through research to the resume stage.
                job["strategy"] = item["strategy"]
            if await self._queue_job(run_id, job):
                queued += 1
        return {"requested": len(results), "scraped": scraped, "queued": queued}

    async def _queue_job(self, run_id: str, job_payload: dict[str, Any]) -> bool:
        """Save the job and publish it to the research queue. Records failures on the job."""
        from db.persistence import upsert_job

        job_payload["run_id"] = run_id
        # Persist job to DB first so it appears on frontend
        try:
            await upsert_job(job_payload)
        except Exception as exc:
            logger.exception("Failed to persist job %s to DB: %s", job_payload.get("job_id"), exc)
        try:
            await queue_manager.publish(JD_RAW, job_payload, "jd.raw.new")
            return True
        except Exception as exc:
            logger.exception("Failed to queue job %s for research", job_payload.get("job_id"))
            await record_event(
                RESEARCH,
                FAILED,
                run_id=run_id,
                job_id=job_payload.get("job_id"),
                message=f"Couldn't queue for Research: {type(exc).__name__}: {exc}",
                error=exc,
            )
            return False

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

    async def _scrape_job(
        self,
        url: str,
        job_id: str,
        preview: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Scrape one listing as a tracked stage. Returns None if it failed."""
        try:
            async with track_stage(
                SCRAPE,
                run_id=self._run_id,
                job_id=job_id,
                message=f"Scraping {url}",
                input={"url": url},
            ) as tracker:
                job = await self._scrape_job_untracked(url, job_id)
                # If extraction came up empty, keep what the search preview said.
                for key in ("company_name", "role_title", "location"):
                    if not job.get(key) and preview and preview.get(key):
                        job[key] = preview[key]
                details = {
                    "url": url,
                    "company_name": job.get("company_name") or None,
                    "role_title": job.get("role_title") or None,
                }
                label = f"{job.get('role_title') or 'Unknown role'} at {job.get('company_name') or 'unknown company'}"
                if job.get("structured_extraction_error"):
                    tracker.warn(
                        f"Scraped {label}, but details extraction failed: {job['structured_extraction_error']}",
                        **details,
                    )
                else:
                    tracker.succeed(f"Scraped {label}", **details)
                return job
        except Exception:
            # Already recorded (with traceback) by track_stage.
            return None

    async def _scrape_job_untracked(self, url: str, job_id: str) -> dict[str, Any]:
        browser = None
        page = None
        screenshot_path = SCREENSHOT_DIR / f"{uuid4()}.png"

        try:
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.goto(url, wait_until="domcontentloaded")
                await page.wait_for_timeout(2000)
                await page.screenshot(path=str(screenshot_path), full_page=True)
                dom_text = await page.evaluate("document.body.innerText")
                external_apply_url = await self._find_apply_url(page)
        except Exception:
            logger.exception("Failed to scrape job from %s", url)
            raise
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    logger.debug("Failed to close page for %s", url, exc_info=True)
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    logger.debug("Failed to close browser for %s", url, exc_info=True)

        try:
            ocr_text = await asyncio.to_thread(self._ocr_screenshot, screenshot_path)
            combined_text = self._combine_text(dom_text, ocr_text)
            structured = await self._extract_structured(combined_text, url)

            structured_error = structured.pop("structured_extraction_error", None)
            result = {
                "job_id": job_id,
                "source_url": url,
                "raw_text": combined_text[:5000],
                "screenshot_path": str(screenshot_path),
                "screenshot_b64": self._img_to_b64(screenshot_path),
                "external_apply_url": external_apply_url,
                **structured,
            }
            if structured_error:
                result["structured_extraction_error"] = structured_error
            return result
        except Exception:
            logger.exception("Failed post-processing scraped job from %s", url)
            raise

    async def _find_apply_url(self, page: Page) -> str | None:
        anchors = await page.eval_on_selector_all(
            "a[href]",
            """
            (elements) => elements.map((element) => ({
                href: element.getAttribute('href') || '',
                text: (element.innerText || '').trim(),
                ariaLabel: (element.getAttribute('aria-label') || '').trim(),
            }))
            """,
        )

        candidates: list[tuple[int, str]] = []
        for anchor in anchors:
            href = str(anchor.get("href") or "").strip()
            if not href:
                continue

            haystack = " ".join(
                [
                    str(anchor.get("text") or ""),
                    str(anchor.get("ariaLabel") or ""),
                    href,
                ]
            ).lower()

            score = 0
            if "easy apply" in haystack:
                score += 3
            if "apply" in haystack:
                score += 2
            if "application" in haystack:
                score += 1

            if score > 0:
                candidates.append((score, urljoin(page.url, href)))

        if not candidates:
            return None

        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    async def _extract_structured(self, text: str, url: str) -> dict[str, Any]:
        system = (
            "You extract factual job posting metadata. Use only the supplied job text, "
            "do not invent missing details, and return JSON only."
        )
        prompt = (
            "Extract structured information from the following job posting text.\n\n"
            f"Source URL: {url}\n\n"
            "Return a JSON object with exactly these keys. Crucially, each value must be "
            "a single string (not a list), representing the primary job on the page:\n"
            "{"
            '"company_name": "Full legal company name (single string)", '
            '"role_title": "Full job title (single string)", '
            '"location": "City, State/Country", '
            '"required_skills": [], '
            '"nice_to_have_skills": [], '
            '"experience_years": null, '
            '"salary_range": "", '
            '"job_type": "", '
            '"summary": "Brief 1-2 sentence job overview"'
            "}\n\n"
            "Job text:\n"
            f"{text[:5000]}"
        )

        try:
            response = await self.llm.complete(
                prompt=prompt,
                system=system,
                use_cache=False,
            )
            normalized_text = self._strip_markdown_fences(response)
            parsed = json.loads(normalized_text)
            if not isinstance(parsed, dict):
                raise ValueError("Structured extraction response was not a JSON object")
            return self._normalize_structured(parsed)
        except Exception as exc:
            fallback = self._empty_structured_payload()
            fallback["summary"] = self._clean_summary_fallback(text)
            fallback["structured_extraction_error"] = str(exc)
            return fallback

    @staticmethod
    def _img_to_b64(path: str | Path) -> str:
        image_bytes = Path(path).read_bytes()
        return base64.b64encode(image_bytes).decode("utf-8")

    @staticmethod
    def _strip_markdown_fences(value: str) -> str:
        stripped = value.strip()
        fenced_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL)
        if fenced_match:
            return fenced_match.group(1).strip()
        return stripped

    @staticmethod
    def _normalize_structured(data: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(STRUCTURED_SCHEMA_DEFAULTS)
        normalized.update({key: data.get(key) for key in STRUCTURED_SCHEMA_DEFAULTS})

        normalized["company_name"] = str(
            normalized.get("company_name")[0] 
            if isinstance(normalized.get("company_name"), list) and normalized.get("company_name") 
            else (normalized.get("company_name") or "Unknown Company")
        )
        normalized["role_title"] = str(
            normalized.get("role_title")[0]
            if isinstance(normalized.get("role_title"), list) and normalized.get("role_title")
            else (normalized.get("role_title") or "Unknown Role")
        )
        normalized["location"] = str(normalized.get("location") or "")
        normalized["salary_range"] = str(normalized.get("salary_range") or "")
        normalized["job_type"] = str(normalized.get("job_type") or "")
        normalized["summary"] = str(normalized.get("summary") or "")
        normalized["required_skills"] = JDScoutAgent._normalize_string_list(
            normalized.get("required_skills")
        )
        normalized["nice_to_have_skills"] = JDScoutAgent._normalize_string_list(
            normalized.get("nice_to_have_skills")
        )
        normalized["experience_years"] = JDScoutAgent._normalize_experience_years(
            normalized.get("experience_years")
        )
        return normalized

    @staticmethod
    def _normalize_string_list(value: Any) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if value is None:
            return []
        string_value = str(value).strip()
        return [string_value] if string_value else []

    @staticmethod
    def _normalize_experience_years(value: Any) -> int | float | str | None:
        if value in (None, ""):
            return None
        if isinstance(value, (int, float)):
            return value
        stripped = str(value).strip()
        if not stripped:
            return None
        try:
            numeric = float(stripped)
            return int(numeric) if numeric.is_integer() else numeric
        except ValueError:
            return stripped

    @staticmethod
    def _empty_structured_payload() -> dict[str, Any]:
        return {
            "company_name": "",
            "role_title": "",
            "location": "",
            "required_skills": [],
            "nice_to_have_skills": [],
            "experience_years": None,
            "salary_range": "",
            "job_type": "",
            "summary": "",
        }

    @staticmethod
    def _clean_summary_fallback(text: str) -> str:
        cleaned = " ".join(text.split())
        return cleaned[:500]

    @staticmethod
    def _combine_text(dom_text: str, ocr_text: str) -> str:
        return f"{dom_text.strip()}\n\n--- OCR ---\n\n{ocr_text.strip()}".strip()

    @staticmethod
    def _ocr_screenshot(path: Path) -> str:
        with Image.open(path) as image:
            processed = image
            if image.width > 1920:
                ratio = 1920 / image.width
                new_height = max(1, int(image.height * ratio))
                processed = image.resize((1920, new_height))
            return pytesseract.image_to_string(processed)

    def _resolve_query(self, payload: Any) -> str:
        if isinstance(payload, dict) and payload.get("search_query"):
            return str(payload["search_query"])
        if self.search_query:
            return self.search_query
        raise ValueError("search_query is required")


__all__ = ["JDScoutAgent"]
