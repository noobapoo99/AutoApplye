from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

import numpy as np
from docx import Document

from agents.base import RESUME_STRATEGIES, AgentFactory, BaseAgent, strategy_label
from core.config import get_settings
from core.queue import JD_READY, queue_manager
from core.resume_store import DATA_DIR
from core.resume_store import get_resume_text as _get_resume_text
from core.tracking import RESUME, StageTracker
from core.websocket import ws_manager

logger = logging.getLogger(__name__)
settings = get_settings()

BACKEND_ROOT = DATA_DIR.parent
RESUME_DIR = Path(settings.RESUME_DIR)
if not RESUME_DIR.is_absolute():
    if settings.RESUME_DIR.startswith("data/"):
        RESUME_DIR = DATA_DIR / Path(settings.RESUME_DIR).relative_to("data")
    else:
        RESUME_DIR = BACKEND_ROOT / settings.RESUME_DIR

RESUME_DIR.mkdir(parents=True, exist_ok=True)
BASE_RESUME_PATH = DATA_DIR / "base_resume.docx"


def delete_paragraph(paragraph):
    """Effectively removes a paragraph from a python-docx Document."""
    p = paragraph._element
    if p.getparent() is not None:
        p.getparent().remove(p)
    paragraph._p = paragraph._element = None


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
        used = result.get("strategy_used")
        details = {
            "match_score_before": before,
            "match_score_after": after,
            "strategy": used,
            "gap_skills": result.get("gap_skills"),
            "edited_filename": result.get("edited_filename"),
        }
        how = strategy_label(used)
        requested = result.get("strategy_requested")
        if requested and requested != used:
            how += f" (requested '{requested}' is unknown)"
            details["strategy_requested"] = requested
        if result.get("needs_human_review"):
            tracker.warn(f"Needs review after {how} ({scores}): {result.get('flag_reason') or ''}".strip(), **details)
        else:
            tracker.succeed(f"Resume tailored with {how} ({scores})", **details)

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
            resume_embedding, jd_embedding = await asyncio.wait_for(
                asyncio.gather(
                    self.llm.embed(resume_text),
                    self.llm.embed(jd_text),
                ),
                timeout=30.0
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
        gap_analysis = await self._identify_gaps(resume_text, required_skills, jd_text)
        present_skills = self._normalize_required_skills(gap_analysis.get("present_skills"))
        gap_skills = self._normalize_required_skills(gap_analysis.get("missing_skills"))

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
                strategy.edit(resume_text, jd_text, gap_skills),
                timeout=60.0
            )
        except TimeoutError:
            logger.error("Resume edit strategy timed out for job_id=%s", job_id)
            raise TimeoutError("AI resume edit strategy timeout") from None

        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message="Estimating match score improvement...",
            step=4,
            total_steps=5
        )
        match_score_after = await self._estimate_improved_score(
            match_score_before,
            edit_result,
            gap_skills,
            strategy_name,
        )

        await ws_manager.publish_event(
            "agent_progress",
            agent=self.agent_name,
            job_id=job_id,
            message="Finalizing edited resume document...",
            step=5,
            total_steps=5
        )

        edited_resume_file = RESUME_DIR / f"{job_id}_{strategy_name}.docx"
        edited_resume_path = self._save_edited_resume(
            edit_result,
            edited_resume_file,
            resume_text,
        )

        needs_human_review = match_score_after < settings.resume_match_threshold
        flag_reason = (
            self._build_flag_reason(match_score_after)
            if needs_human_review
            else None
        )
        changes_made = self._normalize_string_list(edit_result.get("changes"))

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
                timeout=45.0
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

    async def _estimate_improved_score(
        self,
        score_before: float,
        edit_result: dict[str, Any],
        gap_skills: list[str],
        strategy_name: str,
    ) -> float:
        prompt = (
            "Estimate the improved resume-to-job match score after the listed edits.\n"
            "Return only a decimal number between 0 and 1.\n\n"
            f"Score before: {score_before:.6f}\n"
            f"Strategy: {strategy_name}\n"
            f"Gap skills: {json.dumps(gap_skills, ensure_ascii=False)}\n"
            f"Changes made: {json.dumps(edit_result.get('changes', []), ensure_ascii=False)}"
        )

        try:
            response = await asyncio.wait_for(
                self.llm.complete(
                    prompt=prompt,
                    system=(
                        "You estimate resume match improvement fairly and reply "
                        "with a decimal only."
                    ),
                    use_cache=False,
                ),
                timeout=30.0
            )
            estimated = self._extract_first_float(response)
        except Exception as exc:
            logger.warning("Improved score estimation fell back to score_before: %s", exc)
            estimated = score_before

        return max(score_before, min(1.0, estimated))

    def _save_edited_resume(
        self,
        edit_result: dict[str, Any],
        path: Path,
        original_text: str,
    ) -> str:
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
                    common_headings = {"education", "experience", "projects", "skills", "summary", "technical skills", "competitions", "achievements", "work experience"}
                    while end_index < len(paragraphs):
                        next_p = paragraphs[end_index]
                        next_text = next_p.text.strip().lower().strip(":")
                        if next_text in edits_map or next_text in common_headings:
                            break
                        end_index += 1
                    
                    original_content_count = end_index - start_index
                    
                    # 3b. Replace existing paragraphs one-to-one to preserve styles
                    shared_style = None
                    if original_content_count > 0:
                        shared_style = paragraphs[start_index].style
                    
                    for j in range(min(original_content_count, len(new_lines))):
                        target_p = paragraphs[start_index + j]
                        target_p.text = new_lines[j]
                    
                    # 3c. If new content is SHORTER, delete excess paragraphs
                    if len(new_lines) < original_content_count:
                        for j in range(start_index + len(new_lines), end_index):
                            delete_paragraph(paragraphs[j])
                    
                    # 3d. If new content is LONGER, insert new paragraphs cloning the style
                    elif len(new_lines) > original_content_count:
                        # Insert each extra line before the next heading so it lands
                        # at the end of this section (or append if this is the last one).
                        for j in range(original_content_count, len(new_lines)):
                            if end_index < len(paragraphs):
                                paragraphs[end_index].insert_paragraph_before(new_lines[j], shared_style or p.style)
                            else:
                                doc.add_paragraph(new_lines[j], shared_style or p.style)

                    del edits_map[section_key]
                    i = end_index - 1
                i += 1
            
            doc.save(str(abs_path))
            return str(abs_path)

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
        return str(abs_path)

    def _build_flag_reason(self, match_score_after: float) -> str:
        return (
            f"Estimated match score {match_score_after:.3f} is below the required "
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
