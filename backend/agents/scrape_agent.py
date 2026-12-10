"""
Scrape one job listing: open the page, read it (DOM text + OCR of a
screenshot), extract structured details with the LLM, then hand the job to
research. Runs in the scrape worker (WORKER_TYPE=scrape), one queue message
per listing the user started on the Search page.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from uuid import uuid4

import pytesseract
from PIL import Image
from playwright.async_api import Page, async_playwright

from agents.base import AgentFactory, BaseAgent
from core.listings import experience_label, parse_experience, parse_title_experience, within_experience
from core.queue import JD_RAW, queue_manager
from core.tracking import SCRAPE, StageTracker

logger = logging.getLogger(__name__)
SCREENSHOT_DIR = Path("/tmp/screenshots")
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
# Fields the search preview already knows; used if extraction comes up empty.
PREVIEW_FIELDS = ("company_name", "role_title", "location")
# What extraction writes when it finds nothing; the search preview is better.
PLACEHOLDERS = {"unknown company", "unknown role"}

# Many career sites (Workday, Greenhouse, ...) render the posting with
# JavaScript seconds after the page loads. Wait until the text has arrived and
# stopped growing, up to this long.
RENDER_TIMEOUT_MS = 20_000
RENDER_POLL_MS = 500
# Less text than this isn't a job posting: fail instead of tailoring to nothing.
MIN_JOB_TEXT_CHARS = 200
# How much page text is kept and read. Career sites put long menus (every
# country, every office) before the posting, so this is generous.
MAX_JOB_TEXT_CHARS = 15000
# With this much page text, the OCR copy of the screenshot adds nothing.
DOM_TEXT_ENOUGH_CHARS = 1500
# What career sites say when a posting has been taken down.
CLOSED_POSTING_PHRASES = (
    "no longer exists",
    "no longer available",
    "no longer accepting applications",
    "position has been filled",
    "this job has expired",
    "job has been closed",
    "posting has closed",
    "page you are looking for doesn't exist",
    "page you are looking for does not exist",
    "page you are looking for doesn\u2019t exist",
)


# Links that mention applications but aren't the way to apply: site menus
# ("My applications") and account pages.
_NOT_APPLY_LINK = re.compile(
    r"\bmy applications?\b|application status|track (your |my )?application|"
    r"\bsign in\b|\blog ?in\b|\bsaved jobs\b|how to apply|application tips"
)


def score_apply_link(text: str, aria: str, href: str) -> int:
    """
    How likely a link is this posting's Apply link (0 = not one). The link's
    words must say "apply" (or its URL path must have /apply); a page's
    "My applications" menu link is not an apply link.
    """
    href = href.strip()
    if not href or href.startswith(("#", "javascript:", "mailto:")):
        return 0
    label = f"{text} {aria}".lower()
    if _NOT_APPLY_LINK.search(label):
        return 0
    path = urlparse(urljoin("https://x/", href)).path.lower()
    score = 0
    if "easy apply" in label:
        score += 3
    if re.search(r"\bapply\b", label):
        score += 2
    if re.search(r"/apply\b|/application(/|$)", path):
        score += 1
    return score


def experience_mismatch(
    job: dict[str, Any], min_years: int | None, max_years: int | None
) -> str | None:
    """
    Why the full posting is outside the search's experience range, or None.
    The title wins ("SDE | 2-4 yrs"), then the page text, then the extracted
    field. Postings that don't state a requirement pass.
    """
    if min_years is None and max_years is None:
        return None
    extracted = str(job.get("experience_years") or "").strip()  # e.g. "3+ years" or "3"
    if extracted and "year" not in extracted.lower():
        extracted += " years"
    experience = (
        parse_title_experience(str(job.get("role_title") or ""))
        or parse_experience(str(job.get("raw_text") or ""))
        or parse_experience(f"{extracted} experience" if extracted else "")
    )
    if experience is None or within_experience(experience, min_years, max_years):
        return None
    wanted = (
        f"{min_years}–{max_years}" if min_years is not None and max_years is not None
        else f"{min_years}+" if min_years is not None else f"up to {max_years}"
    )
    return f"the posting asks for {experience_label(experience)}; your search was {wanted} years"


async def _discard_job(job_id: str) -> None:
    from db import search_results
    from db.models import ApplicationStatus, AsyncSessionLocal, Job

    try:
        async with AsyncSessionLocal() as session:
            job = await session.get(Job, job_id)
            if job is not None:
                job.status = ApplicationStatus.withdrawn
                await session.commit()
        await search_results.dismiss_job(job_id)
    except Exception:
        logger.exception("Failed to discard job %s", job_id)


def closed_posting_phrase(text: str) -> str | None:
    """The phrase that says this posting was taken down, if the page has one."""
    lowered = text.lower()
    return next((p for p in CLOSED_POSTING_PHRASES if p in lowered), None)


@AgentFactory.register("scrape")
class JobScrapeAgent(BaseAgent):
    """
    Message: {"job_id", "url", "run_id", "strategy"?, "company_name"?,
    "role_title"?, "location"?} (the last three from the search preview).
    Stateless per message, so one worker can scrape several listings at once.
    """

    agent_name = "job_scraper"
    stage = SCRAPE
    uses_hallucination_check = False  # matches previous behaviour; extraction is checked downstream

    def validate_input(self, payload: Any) -> bool:
        return isinstance(payload, dict) and bool(payload.get("job_id")) and bool(payload.get("url"))

    def describe_start(self, payload: dict[str, Any]) -> str:
        return f"Scraping {payload.get('url')}"

    async def process(self, payload: Any) -> dict[str, Any]:
        url, job_id = str(payload["url"]), str(payload["job_id"])
        job = await self._scrape_page(url, job_id)
        for key in PREVIEW_FIELDS:
            current = str(job.get(key) or "").strip()
            if (not current or current.lower() in PLACEHOLDERS) and payload.get(key):
                job[key] = payload[key]
        mismatch = experience_mismatch(
            job, payload.get("min_experience"), payload.get("max_experience")
        )
        if mismatch:
            job["experience_mismatch"] = mismatch
        return job

    async def emit_result(self, result: dict[str, Any], original_payload: Any) -> None:
        from db.persistence import upsert_job

        # Persist first so the job shows on the dashboard, then hand to research.
        try:
            await upsert_job(result)
        except Exception:
            logger.exception("Failed to persist job %s to DB", result.get("job_id"))
        if result.get("experience_mismatch"):
            # Outside the search's experience range: stop here (no research or
            # tailoring) and leave it out of later searches.
            await _discard_job(str(result["job_id"]))
            return
        await queue_manager.publish(JD_RAW, result, "jd.raw.new")

    def summarize(self, result: dict[str, Any], tracker: StageTracker) -> None:
        details = {
            "url": result.get("source_url"),
            "company_name": result.get("company_name") or None,
            "role_title": result.get("role_title") or None,
        }
        label = f"{result.get('role_title') or 'Unknown role'} at {result.get('company_name') or 'unknown company'}"
        if result.get("experience_mismatch"):
            tracker.warn(f"Skipped {label}: {result['experience_mismatch']}", **details)
            return
        if result.get("structured_extraction_error"):
            tracker.warn(
                f"Scraped {label}, but details extraction failed: {result['structured_extraction_error']}",
                **details,
            )
        else:
            tracker.succeed(f"Scraped {label}", **details)

    async def _scrape_page(self, url: str, job_id: str) -> dict[str, Any]:
        browser = None
        page = None
        screenshot_path = SCREENSHOT_DIR / f"{uuid4()}.png"

        try:
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.goto(url, wait_until="domcontentloaded")
                dom_text = await self._wait_for_text(page)
                await page.screenshot(path=str(screenshot_path), full_page=True)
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
            if len(dom_text.strip()) + len(ocr_text.strip()) < MIN_JOB_TEXT_CHARS:
                raise ValueError(
                    f"The page had no job posting text ({len(dom_text.strip())} characters after "
                    f"{RENDER_TIMEOUT_MS // 1000}s). It may need a login, block automated browsers, "
                    "or the posting may be closed."
                )
            gone = closed_posting_phrase(dom_text)
            if gone:
                raise ValueError(
                    f'The posting has been taken down (the page says "{gone}"). '
                    "Nothing to apply to."
                )
            combined_text = self._combine_text(dom_text, ocr_text)
            structured = await self._extract_structured(combined_text, url)

            structured_error = structured.pop("structured_extraction_error", None)
            result = {
                "job_id": job_id,
                "source_url": url,
                "raw_text": combined_text[:MAX_JOB_TEXT_CHARS],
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

    @staticmethod
    async def _wait_for_text(page: Page) -> str:
        """The page's text once it has rendered: long enough and no longer growing."""
        text, previous = "", -1
        for _ in range(RENDER_TIMEOUT_MS // RENDER_POLL_MS):
            text = await page.evaluate("document.body ? document.body.innerText : ''") or ""
            if len(text.strip()) >= MIN_JOB_TEXT_CHARS and len(text) == previous:
                break
            previous = len(text)
            await page.wait_for_timeout(RENDER_POLL_MS)
        return text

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
            score = score_apply_link(
                str(anchor.get("text") or ""), str(anchor.get("ariaLabel") or ""), href
            )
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
            f"{text[:MAX_JOB_TEXT_CHARS]}"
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
        normalized["required_skills"] = JobScrapeAgent._normalize_string_list(
            normalized.get("required_skills")
        )
        normalized["nice_to_have_skills"] = JobScrapeAgent._normalize_string_list(
            normalized.get("nice_to_have_skills")
        )
        normalized["experience_years"] = JobScrapeAgent._normalize_experience_years(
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
        # OCR of the screenshot repeats what the page text already says; it is
        # only worth keeping when the page text is thin (canvas/image pages).
        if len(dom_text.strip()) >= DOM_TEXT_ENOUGH_CHARS:
            return dom_text.strip()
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


__all__ = ["JobScrapeAgent"]
