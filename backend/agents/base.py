from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any, Protocol, runtime_checkable

from core.keyword_coverage import is_covered
from core.llm import hallucination_scorer, llm_client
from core.resume_guidelines import guidelines_prompt
from core.tracking import StageTracker, track_stage
from core.websocket import ws_manager

logger = logging.getLogger(__name__)

# Payload keys every agent passes on to the next stage unchanged: the run and
# resume strategy, and the links Scrape found (Apply needs the apply link, and
# Research builds a fresh message that would otherwise drop them).
CARRY_FORWARD_KEYS = ("run_id", "strategy", "source_url", "external_apply_url", "location")


class BaseAgent(ABC):
    agent_name: str = "base"
    # Pipeline stage shown on the Runs page (see core.tracking).
    stage: str = ""
    # False for agents that work on a whole run rather than one job (scout).
    tracks_job: bool = True
    # False for agents whose output isn't LLM-generated (nothing to fact-check).
    uses_hallucination_check: bool = True

    def __init__(self, llm: Any | None = None, scorer: Any | None = None) -> None:
        self.llm = llm or llm_client
        self.scorer = scorer or hallucination_scorer

    def validate_input(self, payload: Any) -> bool:
        return True

    @abstractmethod
    async def process(self, payload: Any) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def emit_result(
        self,
        result: dict[str, Any],
        original_payload: Any,
    ) -> None:
        raise NotImplementedError

    async def run(self, payload: Any) -> dict[str, Any]:
        """
        Validate, process, score and emit — recorded as one tracked stage so the
        Runs page shows when it started, how it ended and, on failure, why.
        """
        payload_dict = payload if isinstance(payload, dict) else {}
        run_id = payload_dict.get("run_id")
        job_id = payload_dict.get("job_id") if self.tracks_job else None

        async with track_stage(
            self.stage or self.agent_name,
            run_id=run_id,
            job_id=job_id,
            message=self.describe_start(payload_dict),
            input=payload_dict,
        ) as tracker:
            return await self._run_tracked(payload, payload_dict, tracker)

    async def _run_tracked(
        self,
        payload: Any,
        payload_dict: dict[str, Any],
        tracker: StageTracker,
    ) -> dict[str, Any]:
        if not self.validate_input(payload):
            await ws_manager.publish_event(
                "agent_error",
                agent=self.agent_name,
                error="Invalid payload"
            )
            raise ValueError(
                f"Invalid payload for agent '{self.agent_name}' "
                f"(received keys: {sorted(payload_dict)})"
            )

        await ws_manager.publish_event(
            "agent_started",
            agent=self.agent_name,
            payload_summary={
                "job_id": payload_dict.get("job_id"),
                "company": payload_dict.get("company_name"),
                "role": payload_dict.get("role_title")
            }
        )

        result = await self.process(payload)
        # Carry per-job facts downstream: the run id (so the next stage joins the
        # same run), the resume strategy, and the posting/apply links.
        for key in CARRY_FORWARD_KEYS:
            if payload_dict.get(key):
                result.setdefault(key, payload_dict[key])

        try:
            if not self.uses_hallucination_check:
                hallucination_result = {"score": None, "max_score": None, "passed": True, "skipped": True}
            else:
                hallucination_result = await self.scorer.score(result, payload)
        except Exception as exc:
            logger.warning(
                "Agent %s hallucination scorer raised an exception: %s — continuing",
                self.agent_name, exc,
            )
            # A check that couldn't run says nothing about the output: report it as
            # unavailable, never as a 0 score that flags the job.
            hallucination_result = {
                "score": None, "max_score": None, "passed": True, "unavailable": True, "error": str(exc),
            }

        result["hallucination_check"] = hallucination_result

        passed = bool(hallucination_result.get("passed"))
        score = hallucination_result.get("score")
        max_score = hallucination_result.get("max_score")

        if passed:
            logger.info(
                "Agent %s hallucination score %s/%s passed=True",
                self.agent_name, score, max_score,
            )
        else:
            # Log a warning but DO NOT block the pipeline.
            # Set a flag so downstream agents can route to human review if needed.
            logger.warning(
                "Agent %s hallucination score %s/%s passed=False — continuing with flagged result",
                self.agent_name, score, max_score,
            )
            # Only flag for human review if the score is particularly low (< 2/6)
            if isinstance(score, (int, float)) and isinstance(max_score, (int, float)):
                if max_score > 0 and (score / max_score) < 0.20:
                    result.setdefault("needs_human_review", True)
                    result.setdefault(
                        "flag_reason",
                        f"Low hallucination score {score}/{max_score} — flagged for human review.",
                    )

        await self.emit_result(result, payload)

        tracker.data["hallucination"] = {
            "score": score,
            "max_score": max_score,
            "passed": passed,
            "error": hallucination_result.get("error"),
            "unavailable": hallucination_result.get("unavailable"),
            # Which criteria failed, so the UI shows the real ones (not the first N).
            "failed": [
                key for key, verdict in (hallucination_result.get("breakdown") or {}).items()
                if not verdict.get("passed")
            ],
        }
        self.summarize(result, tracker)

        await ws_manager.publish_event(
            "agent_completed",
            agent=self.agent_name,
            job_id=result.get("job_id"),
            passed=passed,
            score=f"{score}/{max_score}" if max_score else "N/A"
        )
        logger.info("Agent %s completed", self.agent_name)
        return result

    def describe_start(self, payload: dict[str, Any]) -> str:
        """Message for the stage's "started" event."""
        company, role = payload.get("company_name"), payload.get("role_title")
        if company or role:
            return f"{self.agent_name}: {role or '?'} at {company or '?'}"
        return f"{self.agent_name} started"

    def summarize(self, result: dict[str, Any], tracker: StageTracker) -> None:
        """Set the stage outcome from the agent's result. Override per agent."""
        if result.get("needs_human_review"):
            tracker.warn(
                str(result.get("flag_reason") or "Flagged for human review"),
                needs_human_review=True,
            )
        else:
            tracker.succeed(f"{self.agent_name} finished")


@runtime_checkable
class ResumeEditStrategy(Protocol):
    strategy_name: str

    async def edit(
        self,
        resume_text: str,
        jd_text: str,
        gap_skills: list[str],
        addable: list[str] | None = None,
    ) -> dict[str, Any]:
        ...


async def _complete_json_response(
    *,
    llm: Any,
    prompt: str,
    system: str,
) -> dict[str, Any]:
    # A model occasionally writes broken JSON (an unescaped quote); one more
    # try almost always fixes it.
    for attempt in range(2):
        response = await llm.complete(prompt=prompt, system=system, use_cache=False)
        try:
            parsed = json.loads(_extract_json_text(response))
            break
        except json.JSONDecodeError as exc:
            if attempt == 1:
                raise ValueError("LLM response did not contain valid JSON") from exc
            logger.warning("LLM returned invalid JSON (%s); asking again", exc)

    if not isinstance(parsed, dict):
        raise ValueError("LLM response must be a JSON object")
    return parsed


def _extract_json_text(response: str) -> str:
    stripped = response.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped

    fenced_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL)
    if fenced_match:
        return fenced_match.group(1).strip()

    json_match = re.search(r"(\{.*\})", stripped, re.DOTALL)
    if json_match:
        return json_match.group(1).strip()

    raise ValueError("No JSON object found in LLM response")


class KeywordInjectionStrategy:
    strategy_name = "keyword_injection"
    label = "Keyword alignment"
    description = (
        "Swaps keywords in your existing bullets and skills for the job's terms. Same bullets, "
        "same sentences; never adds skills you don't have."
    )

    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm or llm_client

    async def edit(
        self,
        resume_text: str,
        jd_text: str,
        gap_skills: list[str],
        addable: list[str] | None = None,
    ) -> dict[str, Any]:
        # ``addable``: the user's own extra skills (their wording) this job asks for.
        addable = list(addable or [])
        not_addable = [skill for skill in gap_skills if not any(same_skill(skill, a) for a in addable)]
        add_rule = (
            "- 'Confirmed skills' below are skills the candidate has but the resume doesn't "
            "list yet. You MAY add them, only to an existing line of the Technical Skills "
            "section that fits (e.g. a language to 'Languages:'), never as a new line, and "
            "keep each line about as long as it was: add only the ones this job asks for "
            "most, and drop a less relevant item from that line if needed. List each one "
            "you add in 'added_skills'.\n"
            if addable else ""
        )
        system = (
            "You are a strictly factual resume editor. You may only reword what the "
            "resume already shows. Never add a skill, tool, technology, credential or "
            "experience the resume does not already demonstrate"
            + (" (the only exception: the listed confirmed skills)" if addable else "")
            + ". Return JSON only."
        )
        prompt = (
            "Edit KEYWORDS ONLY so this resume uses the job's terms. Nothing else changes.\n"
            "- Only replace individual words or short phrases with the job description's "
            "term for the SAME thing the resume already shows (e.g. 'REST APIs' -> "
            "'RESTful services', 'JS' -> 'JavaScript').\n"
            "- Keep every line: same number of lines, same order, same sentence structure, "
            "same facts and numbers. Do not rewrite sentences, add or remove bullets, or "
            "add sections (no summary).\n"
            "- The 'missing skills' below are NOT on the resume. Do not add them, not even "
            "to the skills list. Put each one in 'not_added'.\n"
            f"{add_rule}"
            "- Return a section only if you changed a keyword in it, with ALL its lines.\n\n"
            f"{guidelines_prompt()}\n\n"
            f"Missing skills (do not add): {json.dumps(not_addable, ensure_ascii=False)}\n\n"
            + (f"Confirmed skills (may add): {json.dumps(addable, ensure_ascii=False)}\n\n" if addable else "")
            + "Resume text:\n"
            f"{resume_text}\n\n"
            "Job description:\n"
            f"{jd_text}\n\n"
            "Return a JSON object with this exact shape (omit sections you don't change):\n"
            '{"edited_sections": {"Technical Skills": "full updated section", "Experience": "full updated section"}, '
            '"changes": ["what was reworded"], "not_added": ["missing skills left out"], '
            '"added_skills": ["confirmed skills added"]}'
        )
        result = await _complete_json_response(llm=self.llm, prompt=prompt, system=system)
        if "edited_sections" not in result or "changes" not in result:
            raise ValueError("KeywordInjectionStrategy response is missing required keys")
        result.setdefault("not_added", list(not_addable))
        return result


class SkillsReorderStrategy:
    strategy_name = "skills_reorder"
    label = "Skills reorder"
    description = "Reorders your skills section so the most relevant come first. Lightest touch."

    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm or llm_client

    async def edit(
        self,
        resume_text: str,
        jd_text: str,
        gap_skills: list[str],
        addable: list[str] | None = None,  # reorder never adds skills
    ) -> dict[str, Any]:
        system = (
            "You are a factual resume editor. Reorder the skills section to prioritize "
            "job-relevant skills without inventing new skills. Return JSON only."
        )
        prompt = (
            "Reorder the skills section to prioritize job-relevant skills while "
            "keeping the resume truthful. Use the job description and gap skills as "
            "guidance for prioritization only.\n"
            "- Return the skills section's lines in 'reordered_skills', one entry per line, "
            "the same number of lines as the resume has (e.g. a 'Languages: ...' line stays "
            "one line; reorder the items within it). Keep each line's label.\n\n"
            f"{guidelines_prompt()}\n\n"
            f"Gap skills: {json.dumps(gap_skills, ensure_ascii=False)}\n\n"
            "Resume text:\n"
            f"{resume_text}\n\n"
            "Job description:\n"
            f"{jd_text}\n\n"
            "Return a JSON object with this exact shape:\n"
            '{"reordered_skills": [], "changes": []}'
        )
        result = await _complete_json_response(llm=self.llm, prompt=prompt, system=system)
        if "reordered_skills" not in result or "changes" not in result:
            raise ValueError("SkillsReorderStrategy response is missing required keys")
            
        # Add edited_sections for easier reconstruction
        result.setdefault("edited_sections", {})
        result["edited_sections"]["Technical Skills"] = "\n".join(result["reordered_skills"])
        return result


def _mentions(text: str, skill: str) -> bool:
    """Whole-word, case-insensitive match ("Go" doesn't match "Google"; "C++" works)."""
    pattern = r"(?<![\w+#.])" + re.escape(skill.strip()) + r"(?![\w+#])"
    return bool(skill.strip()) and re.search(pattern, text, re.IGNORECASE) is not None


def same_skill(wanted: str, have: str) -> bool:
    """
    Does a skill the user has match one a job asks for? Forgiving about wording
    only (keyword_coverage rules): "PostgreSQL" matches "PostgreSQL databases",
    "React" matches "React.js", but "SQL" never matches "PostgreSQL".
    """
    return bool(wanted.strip() and have.strip()) and (is_covered(wanted, have) or is_covered(have, wanted))


def addable_skills(missing_skills: list[str], extra_skills: list[str] | None) -> list[str]:
    """Missing skills (the job's wording) the user confirmed they have."""
    return [
        skill for skill in missing_skills
        if any(same_skill(skill, have) for have in (extra_skills or []))
    ]


def matching_extra_skills(wanted: list[str], extra_skills: list[str] | None) -> list[str]:
    """The user's extra skills (their wording) that any of these job skills asks for."""
    return [
        have for have in (extra_skills or [])
        if any(same_skill(skill, have) for skill in wanted)
    ]


def drop_unsupported_edits(
    edited_sections: dict[str, Any],
    resume_text: str,
    missing_skills: list[str],
    extra_skills: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """
    Safety net for every strategy: discard any edited section that names a skill
    the gap analysis says is missing and neither the original resume nor the
    user's extra skills list mentions.
    Returns (kept sections, {rejected section: skills it tried to add}).
    """
    allowed = set(addable_skills(missing_skills, extra_skills))
    kept: dict[str, Any] = {}
    rejected: dict[str, list[str]] = {}
    for section, content in (edited_sections or {}).items():
        added = [
            skill for skill in missing_skills
            if skill not in allowed
            and _mentions(str(content), skill) and not _mentions(resume_text, skill)
        ]
        if added:
            rejected[section] = added
        else:
            kept[section] = content
    return kept, rejected


RESUME_STRATEGIES: dict[str, ResumeEditStrategy] = {
    "keyword_injection": KeywordInjectionStrategy(),
    "skills_reorder": SkillsReorderStrategy(),
}
DEFAULT_STRATEGY = "keyword_injection"


def strategy_label(name: str | None) -> str:
    strategy = RESUME_STRATEGIES.get(name or "")
    return getattr(strategy, "label", None) or (name or DEFAULT_STRATEGY).replace("_", " ")


def strategy_options() -> list[dict[str, str]]:
    """Strategies the user can choose from, for the UI."""
    return [
        {"name": name, "label": strategy_label(name), "description": getattr(s, "description", "")}
        for name, s in RESUME_STRATEGIES.items()
    ]


class AgentFactory:
    _registry: dict[str, type[BaseAgent]] = {}

    @classmethod
    def register(cls, name: str) -> Any:
        def decorator(agent_cls: type[BaseAgent]) -> type[BaseAgent]:
            if not issubclass(agent_cls, BaseAgent):
                raise TypeError("Only BaseAgent subclasses can be registered")
            if name in cls._registry:
                raise ValueError(f"Agent type '{name}' is already registered")

            cls._registry[name] = agent_cls
            return agent_cls

        return decorator

    @classmethod
    def create(cls, agent_type: str, **kwargs: Any) -> BaseAgent:
        agent_cls = cls._registry.get(agent_type)
        if agent_cls is None:
            raise ValueError(f"Unknown agent type: {agent_type}")
        return agent_cls(**kwargs)

    @classmethod
    def available(cls) -> list[str]:
        return sorted(cls._registry.keys())


__all__ = [
    "AgentFactory",
    "BaseAgent",
    "KeywordInjectionStrategy",
    "CARRY_FORWARD_KEYS",
    "DEFAULT_STRATEGY",
    "RESUME_STRATEGIES",
    "drop_unsupported_edits",
    "strategy_label",
    "strategy_options",
    "ResumeEditStrategy",
    "SkillsReorderStrategy",
]
