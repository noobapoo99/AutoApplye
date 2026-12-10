from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

import numpy as np
from docx import Document

from agents.base import (
    RESUME_STRATEGIES,
    AgentFactory,
    BaseAgent,
    drop_unsupported_edits,
    matching_extra_skills,
    same_skill,
    strategy_label,
)
from core.config import get_settings
from core.docx_edit import keep_right_aligned_part, set_text_keep_format
from core.keyword_coverage import coverage, is_covered, job_keywords
from core.queue import JD_READY, queue_manager
from core.resume_guidelines import check_guidelines, estimate_pages, fit_to_paragraph, fits_like_original
from core.resume_store import DATA_DIR, get_extra_skills
from core.resume_store import get_resume_text as _get_resume_text
from core.tracking import RESUME, StageTracker
from core.websocket import ws_manager

logger = logging.getLogger(__name__)
settings = get_settings()
LLM_STEP_TIMEOUT_SECONDS = 150.0

BACKEND_ROOT = DATA_DIR.parent
RESUME_DIR = Path(settings.RESUME_DIR)
if not RESUME_DIR.is_absolute():
    if settings.RESUME_DIR.startswith("data/"):
        RESUME_DIR = DATA_DIR / Path(settings.RESUME_DIR).relative_to("data")
    else:
        RESUME_DIR = BACKEND_ROOT / settings.RESUME_DIR

RESUME_DIR.mkdir(parents=True, exist_ok=True)
BASE_RESUME_PATH = DATA_DIR / "base_resume.docx"


# Headings that start a resume section.
SECTION_HEADINGS = {
    "summary", "professional summary", "education", "experience", "work experience",
    "projects", "skills", "technical skills", "competitions", "achievements",
}
# Edits arrive under either name; treat them as one section.
_SECTION_ALIASES = {"professional summary": "summary", "technical skills": "skills"}


def _docx_text(path: str | Path) -> str:
    """Plain text of a .docx (empty if it can't be read)."""
    try:
        from docx import Document as _Doc

        return "\n".join(p.text for p in _Doc(str(path)).paragraphs if p.text.strip())
    except Exception:
        return ""


# A keyword edit keeps each line mostly intact; below this similarity a line
# has been rewritten, not re-keyworded.
MIN_KEYWORD_EDIT_SIMILARITY = 0.6


def _section_lines(resume_text: str, section: str) -> list[str] | None:
    """Non-empty lines of a section in the resume text, or None if it has no such section."""
    target = _canonical_section(section)
    lines, inside, found = [], False, False
    for raw in resume_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.lower().strip(":") in SECTION_HEADINGS:
            inside = _canonical_section(line) == target
            found = found or inside
            continue
        if inside:
            lines.append(line)
    return lines if found else None


# A skills line like "Languages: C++, Python, JavaScript": a label and items.
_LIST_LINE = re.compile(r"^([^:]{1,40}):\s*(.+)$")
# How many items a keyword edit may add or remove on one skills line.
MAX_LIST_ITEMS_CHANGED = 4


def list_line_items(line: str) -> tuple[str, list[str]] | None:
    """(label, items) for a skills-list line, or None for any other line."""
    match = _LIST_LINE.match(line.strip())
    if not match:
        return None
    items = [" ".join(i.split()) for i in match.group(2).split(",") if i.strip()]
    return (match.group(1).strip().lower(), items) if len(items) >= 2 else None


def _list_edit_ok(original: str, edited: str, protected: list[str]) -> bool | None:
    """
    For skills-list lines, judge by items rather than characters (a short list
    changes a lot of characters when one item is swapped): same label, a few
    items added/removed, and nothing the job asks for removed. None: not a list line.
    """
    before, after = list_line_items(original), list_line_items(edited)
    if before is None or after is None:
        return None
    if before[0] != after[0]:
        return False
    old = {i.lower() for i in before[1]}
    new = {i.lower() for i in after[1]}
    if len(old ^ new) > MAX_LIST_ITEMS_CHANGED:
        return False
    removed = [i for i in before[1] if i.lower() not in new]
    return not any(is_covered(k, item) for item in removed for k in protected)


def dropped_list_items(resume_text: str, edited_text: str, section: str = "Technical Skills") -> list[str]:
    """Skills-list items in the original section that the tailored one no longer has."""
    before = _section_lines(resume_text, section) or []
    after = _section_lines(edited_text, section) or []
    kept = {i.lower() for line in after if (p := list_line_items(line)) for i in p[1]}
    return [
        item for line in before if (p := list_line_items(line))
        for item in p[1] if item.lower() not in kept
    ]


def keyword_only_edits(
    edited_sections: dict[str, Any], resume_text: str, protected: list[str] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """
    Keep only edits that change keywords: same number of lines as the original
    section, each line still mostly the same (skills-list lines: a few items
    added or swapped, never one of the ``protected`` job keywords removed).
    Returns (kept, rewritten sections).
    """
    from difflib import SequenceMatcher

    def line_ok(a: str, b: str) -> bool:
        as_list = _list_edit_ok(a, b, protected or [])
        if as_list is not None:
            return as_list
        return SequenceMatcher(None, a.lower(), b.lower()).ratio() >= MIN_KEYWORD_EDIT_SIMILARITY

    kept: dict[str, Any] = {}
    rewritten: list[str] = []
    for section, content in (edited_sections or {}).items():
        original = _section_lines(resume_text, section)
        edited = [line.strip() for line in str(content).splitlines() if line.strip()]
        if original is None:
            kept[section] = content  # no such section: the writer reports it as unapplied
            continue
        same_shape = len(edited) == len(original)
        similar = same_shape and all(line_ok(a, b) for a, b in zip(original, edited, strict=True))
        if similar:
            kept[section] = content
        else:
            rewritten.append(section)
    return kept, rewritten


def _canonical_section(name: str) -> str:
    name = name.lower().strip().strip(":")
    return _SECTION_ALIASES.get(name, name)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    a, b = np.array(a), np.array(b)
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / denom) if denom != 0 else 0.0


@AgentFactory.register("resume")
class ResumeEditorAgent(BaseAgent):
    agent_name = "resume_editor"
    stage = RESUME

    def summarize(self, result: dict[str, Any], tracker: StageTracker) -> None:
        before, after = result.get("match_score_before"), result.get("match_score_after")
        scores = (
            f"match {before:.2f} → {after:.2f}"
            if isinstance(before, (int, float)) and isinstance(after, (int, float))
            else "match score unavailable"
        )
        if result.get("score_method") == "rough":
            scores += ", rough: Ollama not running"
        cov_before, cov_after = result.get("keyword_coverage_before"), result.get("keyword_coverage_after")
        if isinstance(cov_after, dict) and cov_after.get("total"):
            before_n = len((cov_before or {}).get("covered") or [])
            keywords_note = f"keywords {before_n}/{cov_after['total']} → {len(cov_after['covered'])}/{cov_after['total']}"
            possible = result.get("keyword_coverage_possible") or {}
            if len(possible.get("covered") or []) > len(cov_after["covered"]):
                keywords_note += f" (up to {len(possible['covered'])} with your extra skills)"
            scores = f"{keywords_note}, " + scores
        used = result.get("strategy_used")
        details = {
            "match_score_before": before,
            "match_score_after": after,
            "score_method": result.get("score_method"),
            "keyword_coverage_before": result.get("keyword_coverage_before"),
            "keyword_coverage_after": result.get("keyword_coverage_after"),
            "keyword_coverage_possible": result.get("keyword_coverage_possible"),
            "extra_skills_not_added": result.get("extra_skills_not_added") or None,
            "strategy": used,
            "gap_skills": result.get("gap_skills"),
            "edited_filename": result.get("edited_filename"),
        }
        how = strategy_label(used)
        requested = result.get("strategy_requested")
        if requested and requested != used:
            how += f" (requested '{requested}' is unknown)"
            details["strategy_requested"] = requested

        notes = []
        if result.get("skills_added"):
            notes.append(f"added from your extra skills: {', '.join(result['skills_added'][:6])}")
            details["skills_added"] = result["skills_added"]
        if result.get("skills_dropped_for_room"):
            notes.append(f"removed to make room: {', '.join(result['skills_dropped_for_room'][:6])}")
            details["skills_dropped_for_room"] = result["skills_dropped_for_room"]
        not_added = result.get("skills_not_added") or []
        if not_added:
            notes.append(f"not added (not on your resume): {', '.join(not_added[:6])}")
        if result.get("sections_not_applied"):
            notes.append(f"couldn't place: {', '.join(result['sections_not_applied'])}")
        if result.get("edits_rejected"):
            notes.append(f"discarded edits to {', '.join(result['edits_rejected'])} that added unsupported skills")
        if result.get("edits_rewritten"):
            notes.append(f"kept original {', '.join(result['edits_rewritten'])}: the edit changed more than keywords")
        if result.get("edits_off_template"):
            notes.append(f"kept original {', '.join(result['edits_off_template'])}: the edit added or removed lines")
        if result.get("lines_kept_for_length"):
            notes.append(f"kept {len(result['lines_kept_for_length'])} line(s) as-is to stay on one page")
        if result.get("guideline_issues"):
            notes.append(f"guidelines: {'; '.join(result['guideline_issues'])}")
        details.update(
            sections_changed=result.get("sections_changed"),
            skills_not_added=not_added or None,
            sections_not_applied=result.get("sections_not_applied") or None,
            edits_rejected=result.get("edits_rejected") or None,
            edits_rewritten=result.get("edits_rewritten") or None,
            edits_off_template=result.get("edits_off_template") or None,
            lines_kept_for_length=result.get("lines_kept_for_length") or None,
            guideline_issues=result.get("guideline_issues") or None,
            estimated_pages=result.get("estimated_pages"),
        )
        suffix = f" · {'; '.join(notes)}" if notes else ""

        if result.get("needs_human_review"):
            tracker.warn(
                f"Needs review after {how} ({scores}): {result.get('flag_reason') or ''}{suffix}".strip(),
                **details,
            )
        elif "sections_changed" in result and not result.get("sections_changed"):
            tracker.warn(f"{how} made no changes to your resume ({scores}){suffix}", **details)
        else:
            tracker.succeed(f"Resume tailored with {how} ({scores}){suffix}", **details)

    def describe_start(self, payload: dict[str, Any]) -> str:
        name, _ = self._strategy_for(payload)
        company, role = payload.get("company_name"), payload.get("role_title")
        return f"Tailoring resume for {role or '?'} at {company or '?'} ({strategy_label(name)})"

    def _strategy_for(self, payload: dict[str, Any]) -> tuple[str, Any]:
        """
        The strategy for this job: the one chosen when it was started, else this
        worker's default. Never changes the agent itself, which handles many jobs.
        """
        requested = payload.get("strategy")
        if requested and requested in RESUME_STRATEGIES:
            return requested, RESUME_STRATEGIES[requested]
        if requested:
            logger.warning("Unknown resume strategy %r; using %s", requested, self.strategy_name)
        return self.strategy_name, self.strategy

    def __init__(
        self,
        strategy_name: str = "keyword_injection",
        llm: Any | None = None,
        scorer: Any | None = None,
    ) -> None:
        super().__init__(llm=llm, scorer=scorer)
        self.strategy = RESUME_STRATEGIES.get(
            strategy_name,
            RESUME_STRATEGIES["keyword_injection"],
        )
        self.strategy_name = str(
            getattr(self.strategy, "strategy_name", "keyword_injection")
        )

    def validate_input(self, payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False

        job_id = payload.get("job_id")
        company = payload.get("company_name") or payload.get("company")
        role = payload.get("role_title") or payload.get("role")
        jd_text = payload.get("jd_text") or payload.get("raw_text")
        return bool(job_id and company and role and jd_text)

    async def process(self, payload: Any) -> dict[str, Any]:
        payload_dict = dict(payload)
        job_id = str(payload_dict["job_id"])
        company = str(payload_dict.get("company_name") or payload_dict.get("company") or "")
        role = str(payload_dict.get("role_title") or payload_dict.get("role") or "")
        jd_text = str(payload_dict.get("jd_text") or payload_dict.get("raw_text") or "")
        # Prompts get the start of the job text: long pages would use up Groq's
        # tokens-per-minute allowance and stall on rate limits.
        jd_prompt = jd_text[: settings.jd_prompt_chars]
        synthesis = payload_dict.get("synthesis")
        required_skills = self._normalize_required_skills(
            payload_dict.get("required_skills_extended")
            or payload_dict.get("required_skills")
            or (synthesis or {}).get("key_skills_extended")
        )

        strategy_name, strategy = self._strategy_for(payload_dict)
        resume_text = self._load_resume_text()
        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message="Analyzing resume and job description gap...",
            step=1,
            total_steps=5
        )
        try:
            (resume_embedding, jd_embedding), score_method = await asyncio.wait_for(
                self._embed_same_way([resume_text, jd_text]), timeout=60.0
            )
        except TimeoutError:
            logger.error("Embedding generation timed out for job_id=%s", job_id)
            raise TimeoutError("AI embedding timeout") from None

        match_score_before = cosine_similarity(resume_embedding, jd_embedding)

        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message="Identifying missing skills and keyword gaps...",
            step=2,
            total_steps=5
        )
        gap_analysis = await self._identify_gaps(resume_text, required_skills, jd_prompt)
        present_skills = self._normalize_required_skills(gap_analysis.get("present_skills"))
        gap_skills = self._normalize_required_skills(gap_analysis.get("missing_skills"))
        # Skills the user confirmed having (Settings → Extra skills) may be added
        # to the skills section even though the base resume doesn't show them.
        # Offered: the user's own entries for any skill the job wants that the
        # resume lacks, from gap analysis or the job's keywords (research).
        extra_skills = get_extra_skills()
        keywords = job_keywords(required_skills)
        missing_keywords = coverage(keywords, resume_text)["missing"]
        addable = [
            have for have in matching_extra_skills(gap_skills + missing_keywords, extra_skills)
            if not is_covered(have, resume_text)
        ]

        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message=f"Applying {strategy_label(strategy_name)}...",
            step=3,
            total_steps=5
        )
        try:
            edit_result = await asyncio.wait_for(
                strategy.edit(resume_text, jd_prompt, gap_skills, addable=addable),
                # Long enough to wait out one Groq rate limit (it asks for ~30s).
                timeout=LLM_STEP_TIMEOUT_SECONDS
            )
        except TimeoutError:
            logger.error("Resume edit strategy timed out for job_id=%s", job_id)
            raise TimeoutError("AI resume edit strategy timeout") from None

        # Safety net for every strategy: never keep an edit that adds a skill the
        # resume doesn't show. Rejected sections stay as they were.
        candidate_sections = dict(edit_result.get("edited_sections") or {})
        if edit_result.get("new_summary"):
            candidate_sections.setdefault("Summary", edit_result["new_summary"])
        if edit_result.get("reordered_skills"):
            candidate_sections.setdefault("Technical Skills", "\n".join(edit_result["reordered_skills"]))
        _, rejected = drop_unsupported_edits(candidate_sections, resume_text, gap_skills, extra_skills)
        rewritten: list[str] = []
        if strategy_name == "keyword_injection":
            # Keyword edits only: discard sections the AI rewrote more heavily.
            # Job keywords the resume already covers must stay on it.
            _, rewritten = keyword_only_edits(
                {k: v for k, v in candidate_sections.items() if k not in rejected},
                resume_text,
                protected=coverage(keywords, resume_text)["covered"],
            )
            if rewritten:
                logger.warning("Discarded rewrites (more than keywords) for job_id=%s: %s", job_id, rewritten)
                rejected = {**rejected, **{section: [] for section in rewritten}}
        if rejected:
            logger.warning("Discarded edits adding unsupported skills for job_id=%s: %s", job_id, rejected)
            edit_result = dict(edit_result)
            edit_result["edited_sections"] = {
                k: v for k, v in (edit_result.get("edited_sections") or {}).items() if k not in rejected
            }
            if "Summary" in rejected:
                edit_result.pop("new_summary", None)
            if "Technical Skills" in rejected:
                edit_result.pop("reordered_skills", None)

        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message="Writing the tailored resume...",
            step=4,
            total_steps=5
        )
        edited_resume_file = RESUME_DIR / f"{job_id}_{strategy_name}.docx"
        saved = self._save_edited_resume(edit_result, edited_resume_file, resume_text)
        edited_resume_path = saved["path"]

        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message="Measuring the tailored resume's match...",
            step=5,
            total_steps=5
        )
        # Measured, not estimated: the same comparison as the "before" score,
        # on the text of the resume that was actually written.
        edited_text = _docx_text(edited_resume_path) or resume_text
        try:
            (edited_embedding,), _ = await asyncio.wait_for(
                self._embed_same_way([edited_text], score_method), timeout=60.0
            )
        except TimeoutError:
            raise TimeoutError("AI embedding timeout (measuring tailored resume)") from None
        match_score_after = cosine_similarity(edited_embedding, jd_embedding)

        not_added = self._normalize_string_list(edit_result.get("not_added"))
        for skills in rejected.values():
            not_added.extend(s for s in skills if s not in not_added)

        # Keyword coverage: what keyword tailoring actually changes, and the
        # most it could reach if every extra skill the job asks for were added.
        coverage_before = coverage(keywords, resume_text)
        coverage_after = coverage(keywords, edited_text)
        coverage_possible = coverage(keywords, resume_text + "\n" + "\n".join(addable))
        changes_made = self._normalize_string_list(edit_result.get("changes"))
        skills_added = [
            have for have in addable
            if is_covered(have, edited_text) and not is_covered(have, resume_text)
        ]
        # Items swapped out of the skills lines to make room for added skills.
        skills_dropped = dropped_list_items(resume_text, edited_text) if skills_added else []
        # Job keywords the user has (extra skills) that didn't make it onto the page.
        have_not_added = [
            k for k in coverage_after["missing"]
            if any(same_skill(k, have) for have in addable)
        ]
        needs_human_review, flag_reason = self._review_decision(
            coverage_after, match_score_after, have_not_added
        )
        not_added = [
            skill for skill in not_added
            if not any(same_skill(skill, have) for have in skills_added)
        ]

        result = dict(payload_dict)
        result.update(
            {
                "job_id": job_id,
                "company_name": company,
                "role_title": role,
                "jd_text": jd_text,
                "synthesis": synthesis,
                "required_skills_extended": required_skills,
                "resume_text": resume_text,
                "match_score_before": match_score_before,
                "match_score_after": match_score_after,
                "score_method": score_method,
                "keyword_coverage_before": coverage_before,
                "keyword_coverage_after": coverage_after,
                "present_skills": present_skills,
                "gap_skills": gap_skills,
                "strategy_used": strategy_name,
                "strategy_requested": payload_dict.get("strategy"),
                "edit_result": edit_result,
                "edited_resume_path": edited_resume_path,
                "needs_human_review": needs_human_review,
                "flag_reason": flag_reason,
                "changes_made": changes_made,
                "original_filename": BASE_RESUME_PATH.name,
                "edited_filename": edited_resume_file.name,
                "sections_changed": saved["applied"],
                "sections_not_applied": saved["unapplied"],
                "edits_rejected": {k: v for k, v in rejected.items() if v},
                "edits_rewritten": rewritten,
                "skills_not_added": not_added,
                "skills_added": skills_added,
                "confirmed_skills": addable,
                "extra_skills_not_added": have_not_added,
                "skills_dropped_for_room": skills_dropped,
                "keyword_coverage_possible": coverage_possible,
                "edits_off_template": saved.get("off_template") or [],
                "lines_kept_for_length": saved.get("kept_for_length") or [],
                "guideline_issues": saved.get("guideline_issues") or [],
                "estimated_pages": saved.get("pages"),
            }
        )
        return result

    async def emit_result(
        self,
        result: dict[str, Any],
        original_payload: Any,
    ) -> None:
        # Persist to DB before queuing
        persist_error: Exception | None = None
        try:
            from db.persistence import upsert_application, upsert_resume_version
            resume_version_id = await upsert_resume_version(result)
            await upsert_application(result, resume_version_id=resume_version_id or None)
        except Exception as exc:
            persist_error = exc
            logger.exception("Failed to persist resume results to DB: %s", exc)

        if result.get("needs_human_review"):
            # Flagged jobs wait for a person on the Flagged page, which reads the
            # database (status flagged_human). Nothing consumes a queue for them,
            # so the save is the hand-off: if it failed, fail the stage so the
            # message is dead-lettered and can be retried, instead of vanishing.
            if persist_error is not None:
                raise RuntimeError("Couldn't save the flagged job for review") from persist_error
            return

        await queue_manager.publish(JD_READY, result, "jd.ready.new")

    async def _embed_same_way(
        self, texts: list[str], method: str | None = None
    ) -> tuple[list[list[float]], str | None]:
        """Vectors made one way (so before/after scores compare), and which way."""
        embed_many = getattr(self.llm, "embed_many", None)
        if embed_many is None:  # a simple client: embed one at a time
            return [await self.llm.embed(text) for text in texts], method
        return await embed_many(texts, method)

    def _load_resume_text(self) -> str:
        """Load resume text via the central resume_store module."""
        return _get_resume_text()

    async def _identify_gaps(
        self,
        resume_text: str,
        required_skills: list[str],
        jd_text: str,
    ) -> dict[str, list[str]]:
        normalized_skills = self._normalize_required_skills(required_skills)
        if not normalized_skills:
            return {"missing_skills": [], "present_skills": []}

        prompt = (
            "Compare the resume against the job requirements and return JSON only.\n"
            'Return {"missing_skills": [], "present_skills": []}.\n\n'
            f"Required skills: {json.dumps(normalized_skills, ensure_ascii=False)}\n\n"
            f"Resume text:\n{resume_text}\n\n"
            f"Job description:\n{jd_text}"
        )

        try:
            response = await asyncio.wait_for(
                self.llm.complete(
                    prompt=prompt,
                    system=(
                        "You are a strict resume-to-job matcher. Only classify skills as "
                        "present if they are grounded in the resume text. Return JSON only."
                    ),
                    use_cache=False,
                ),
                timeout=LLM_STEP_TIMEOUT_SECONDS,
            )
            parsed = self._parse_json_object(response)
            return {
                "missing_skills": self._normalize_required_skills(
                    parsed.get("missing_skills")
                ),
                "present_skills": self._normalize_required_skills(
                    parsed.get("present_skills")
                ),
            }
        except Exception as exc:
            logger.warning("Gap identification fell back to heuristic matching: %s", exc)
            lowered_resume = resume_text.lower()
            present_skills = [
                skill for skill in normalized_skills if skill.lower() in lowered_resume
            ]
            missing_skills = [
                skill for skill in normalized_skills if skill not in present_skills
            ]
            return {
                "missing_skills": missing_skills,
                "present_skills": present_skills,
            }

    def _save_edited_resume(
        self,
        edit_result: dict[str, Any],
        path: Path,
        original_text: str,
    ) -> dict[str, Any]:
        """
        Write the tailored .docx. Returns {"path", "applied", "unapplied"}: the
        sections actually changed, and edits that had nowhere to go (reported,
        never silently dropped).
        """
        abs_path = path.absolute()
        logger.info("Saving edited resume to: %s", abs_path)

        # 1. Try to open the original resume to preserve formatting
        doc: Document | None = None
        if BASE_RESUME_PATH.exists():
            try:
                from docx import Document as DocGetter
                doc = DocGetter(str(BASE_RESUME_PATH))
                logger.info("Using original resume as template.")
            except Exception as exc:
                logger.warning("Failed to load base resume template: %s", exc)

        # 2. Extract edits
        edited_sections = edit_result.get("edited_sections") or {}
        new_summary = edit_result.get("new_summary")
        reordered_skills = edit_result.get("reordered_skills")
        
        # Normalize keys to lowercase for matching
        edits_map = {k.lower(): v for k, v in edited_sections.items()}
        if new_summary:
            edits_map["summary"] = new_summary
            edits_map["professional summary"] = new_summary
        if reordered_skills:
            edits_map["skills"] = "\n".join(reordered_skills)
            edits_map["technical skills"] = "\n".join(reordered_skills)

        requested = {_canonical_section(k) for k in edits_map}
        applied: set[str] = set()
        off_template: list[str] = []  # sections whose edit added or removed lines
        kept_for_length: list[str] = []  # lines kept as-is: the edit would wrap longer

        # 3. If template exists, perform smart in-place replacement
        if doc is not None:
            paragraphs = list(doc.paragraphs)
            i = 0
            while i < len(paragraphs):
                p = paragraphs[i]
                text = p.text.strip()
                item_text = text.lower().strip(":")
                
                if item_text in edits_map:
                    section_key = item_text
                    new_lines = [ln.strip() for ln in str(edits_map[section_key]).splitlines() if ln.strip()]

                    # 3a. Identify original content bounds for this section
                    start_index = i + 1
                    end_index = start_index
                    while end_index < len(paragraphs):
                        next_text = paragraphs[end_index].text.strip().lower().strip(":")
                        if next_text in edits_map or next_text in SECTION_HEADINGS:
                            break
                        end_index += 1
                    originals = [q for q in paragraphs[start_index:end_index] if q.text.strip()]

                    # 3b. Template rule: same lines, one-to-one. An edit that adds or
                    # removes lines would change the layout, so the section stays as is.
                    if len(new_lines) != len(originals):
                        off_template.append(section_key.title())
                    else:
                        changed = False
                        for target_p, line in zip(originals, new_lines, strict=True):
                            # Bullet rule: Word draws the bullet, so no typed glyph.
                            line = fit_to_paragraph(target_p, keep_right_aligned_part(target_p.text, line))
                            if line == target_p.text:
                                continue
                            # One-page rule: a line may not wrap onto more lines.
                            if not fits_like_original(doc, target_p, line):
                                kept_for_length.append(target_p.text.strip()[:60])
                                continue
                            # Change only what differs, keeping bold keywords, fonts and links.
                            set_text_keep_format(target_p, line)
                            changed = True
                        if changed:
                            applied.add(_canonical_section(section_key))

                    del edits_map[section_key]
                    i = end_index - 1
                i += 1

            # Edits for sections the resume doesn't have (e.g. a summary when there
            # is no Summary section) are not added: we only change what exists.
            # They're reported as "unapplied" instead.

            doc.save(str(abs_path))
            issues = check_guidelines(DocGetter(str(BASE_RESUME_PATH)), DocGetter(str(abs_path)))
            if issues:
                logger.warning("Tailored resume breaks the guidelines (%s): %s", abs_path.name, issues)
            return {
                "path": str(abs_path),
                "applied": sorted(applied),
                "unapplied": sorted(requested - applied - {_canonical_section(k) for k in off_template}),
                "off_template": off_template,
                "kept_for_length": kept_for_length,
                "guideline_issues": issues,
                "pages": estimate_pages(DocGetter(str(abs_path))),
            }

        # 4. Fallback: Reconstruct clean document if template is missing
        clean_doc = Document()
        
        # Start with name/contact info if we can find it
        lines = original_text.splitlines()
        if lines:
            clean_doc.add_heading(lines[0], level=0)
            if len(lines) > 1:
                clean_doc.add_paragraph(lines[1])

        # Add the rest of the original resume, but replace sections where we have edits
        current_section = None
        for line in lines[2:]:
            stripped = line.strip()
            if not stripped:
                continue
            
            lower_stripped = stripped.lower().strip(":")
            if lower_stripped in edits_map:
                applied.add(_canonical_section(lower_stripped))
                clean_doc.add_heading(stripped, level=1)
                clean_doc.add_paragraph(str(edits_map[lower_stripped]))
                # Skip the original section content (naive)
                current_section = lower_stripped
            elif current_section:
                # We are skipping original content because we replaced the section
                # We stop skipping at the next heading
                if len(stripped) < 30 and (stripped.isupper() or stripped.endswith(":")):
                    current_section = None
                    clean_doc.add_heading(stripped, level=1)
            else:
                clean_doc.add_paragraph(stripped)

        clean_doc.save(str(abs_path))
        return {"path": str(abs_path), "applied": sorted(applied), "unapplied": sorted(requested - applied),
                "off_template": [], "kept_for_length": [], "guideline_issues": [], "pages": None}

    # Below this many keywords a ratio says little; fall back to the match score.
    MIN_KEYWORDS_FOR_COVERAGE = 3

    def _review_decision(
        self,
        coverage_after: dict[str, Any],
        match_score_after: float,
        have_not_added: list[str] | None = None,
    ) -> tuple[bool, str | None]:
        """Flag on keyword coverage when the job lists enough keywords, else on the match score."""
        total = coverage_after.get("total") or 0
        if total >= self.MIN_KEYWORDS_FOR_COVERAGE:
            threshold = settings.keyword_coverage_threshold
            if coverage_after["ratio"] >= threshold:
                return False, None
            have = [k for k in coverage_after["missing"] if k in (have_not_added or [])]
            lacking = [k for k in coverage_after["missing"] if k not in have]
            reason = (
                f"Covers {len(coverage_after['covered'])} of {total} job keywords "
                f"({coverage_after['ratio']:.0%}), below {threshold:.0%}."
            )
            if lacking:
                reason += f" Missing: {', '.join(lacking[:8])}."
            if have:
                reason += f" On your extra skills but not on the page (no room): {', '.join(have[:8])}."
            return True, reason
        if match_score_after >= settings.resume_match_threshold:
            return False, None
        return True, self._build_flag_reason(match_score_after)

    def _build_flag_reason(self, match_score_after: float) -> str:
        return (
            f"Match score {match_score_after:.3f} (measured on the tailored resume) is below the required "
            f"threshold of {settings.resume_match_threshold:.3f}."
        )

    @staticmethod
    def _parse_json_object(value: str) -> dict[str, Any]:
        stripped = value.strip()
        fenced_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL)
        if fenced_match:
            stripped = fenced_match.group(1).strip()
        elif not (stripped.startswith("{") and stripped.endswith("}")):
            json_match = re.search(r"(\{.*\})", stripped, re.DOTALL)
            if json_match:
                stripped = json_match.group(1).strip()

        parsed = json.loads(stripped)
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object response")
        return parsed

    @staticmethod
    def _extract_first_float(value: str) -> float:
        match = re.search(r"[-+]?(?:\d+\.\d+|\d+|\.\d+)", value)
        if not match:
            raise ValueError("No numeric score found in response")
        return float(match.group(0))

    @staticmethod
    def _normalize_required_skills(value: Any) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()

        def _add(item: Any) -> None:
            if item is None:
                return
            if isinstance(item, (list, tuple, set)):
                for nested in item:
                    _add(nested)
                return

            text = str(item).strip()
            if not text:
                return

            for part in re.split(r"[\n,]+", text):
                skill = part.strip()
                if not skill:
                    continue
                key = skill.lower()
                if key in seen:
                    continue
                seen.add(key)
                normalized.append(skill)

        _add(value)
        return normalized

    @staticmethod
    def _normalize_string_list(value: Any) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()

        def _add(item: Any) -> None:
            if item is None:
                return
            if isinstance(item, (list, tuple, set)):
                for nested in item:
                    _add(nested)
                return

            text = str(item).strip()
            if not text:
                return

            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if not lines:
                lines = [text]

            for line in lines:
                key = line.lower()
                if key in seen:
                    continue
                seen.add(key)
                normalized.append(line)

        _add(value)
        return normalized


__all__ = [
    "BASE_RESUME_PATH",
    "RESUME_DIR",
    "ResumeEditorAgent",
    "cosine_similarity",
]
