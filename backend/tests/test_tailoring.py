"""Tailoring never invents skills, always has somewhere to put a summary, and measures its result."""
from unittest.mock import AsyncMock

import pytest
from docx import Document

from agents.base import RESUME_STRATEGIES, drop_unsupported_edits

RESUME = (
    "Jane Doe\njane@example.com\nEducation\nState University\nExperience\n"
    "• Built REST APIs in Python and Google Cloud\nTechnical Skills\nPython, React, C++"
)


def test_safety_net_keeps_rewording_and_drops_invented_skills():
    kept, rejected = drop_unsupported_edits(
        {
            "Experience": "• Built RESTful services in Python on Google Cloud",  # reworded, fine
            "Technical Skills": "Python, React, C++, Kubernetes",  # Kubernetes isn't on the resume
        },
        RESUME,
        missing_skills=["Kubernetes", "Go"],
    )
    assert list(kept) == ["Experience"]  # "Go" doesn't match inside "Google"
    assert rejected == {"Technical Skills": ["Kubernetes"]}


def test_safety_net_allows_skills_already_on_the_resume():
    # The gap analysis can be wrong; if the resume already says it, it isn't invented.
    kept, rejected = drop_unsupported_edits({"Technical Skills": "C++, Python"}, RESUME, ["C++"])
    assert kept and not rejected


def test_keyword_strategy_prompt_forbids_adding_missing_skills():
    import inspect

    source = inspect.getsource(RESUME_STRATEGIES["keyword_injection"].edit)
    assert "Do not add them" in source and "Inject ALL" not in source
    assert "indistinguishable" not in source


@pytest.fixture
def base_resume(tmp_path, monkeypatch):
    from agents import resume_agent

    doc = Document()
    for line in RESUME.splitlines():
        doc.add_paragraph(line)
    path = tmp_path / "base_resume.docx"
    doc.save(path)
    monkeypatch.setattr(resume_agent, "BASE_RESUME_PATH", path)
    return resume_agent.ResumeEditorAgent(llm=object(), scorer=object()), tmp_path


def lines(path):
    return [p.text for p in Document(path).paragraphs if p.text.strip()]


def test_no_summary_section_is_ever_added(base_resume):
    agent, tmp = base_resume
    saved = agent._save_edited_resume(
        {"edited_sections": {"Summary": "Backend engineer focused on APIs."}, "new_summary": "Backend engineer focused on APIs."},
        tmp / "out.docx",
        RESUME,
    )
    assert lines(saved["path"]) == RESUME.splitlines()  # resume unchanged
    assert saved["applied"] == [] and saved["unapplied"] == ["summary"]


def test_keyword_only_edits():
    from agents.resume_agent import keyword_only_edits

    kept, rewritten = keyword_only_edits(
        {
            "Experience": "• Built RESTful APIs in Python and Google Cloud",  # keyword swap: kept
            "Technical Skills": "Python, React.js, C++",  # keyword swap: kept
        },
        RESUME,
    )
    assert set(kept) == {"Experience", "Technical Skills"} and rewritten == []

    kept, rewritten = keyword_only_edits(
        {
            "Experience": "• Architected a cloud-native microservices platform end to end",  # rewritten
            "Technical Skills": "Python, React, C++\nGo, Rust",  # extra line added
        },
        RESUME,
    )
    assert kept == {} and set(rewritten) == {"Experience", "Technical Skills"}


def test_edits_with_no_matching_section_are_reported(base_resume):
    agent, tmp = base_resume
    saved = agent._save_edited_resume(
        {"edited_sections": {"Technical Skills": "Python, C++, React", "Certifications": "AWS SAA"}},
        tmp / "out.docx",
        RESUME,
    )
    assert "Python, C++, React" in lines(saved["path"])
    assert saved["applied"] == ["skills"] and saved["unapplied"] == ["certifications"]


class RecordingLLM:
    def __init__(self):
        self.embedded = []

    async def embed(self, text):
        self.embedded.append(text)
        if text.startswith("RESTful services, Kubernetes"):  # the job description
            return [0.0, 1.0]
        # Tailored resume vs original resume.
        return [0.6, 0.8] if "RESTful services in Python" in text else [1.0, 0.0]


@pytest.mark.asyncio
async def test_process_rejects_invented_skills_and_measures_the_written_file(base_resume, monkeypatch):
    from agents import base, resume_agent
    from core.websocket import ws_manager

    agent, tmp = base_resume
    llm = RecordingLLM()
    agent.llm = llm

    class SneakyStrategy:
        strategy_name = "keyword_injection"

        async def edit(self, resume_text, jd_text, gap_skills, addable=None):
            return {
                "edited_sections": {
                    "Experience": "• Built RESTful services in Python on Google Cloud",
                    "Technical Skills": "Python, React, C++, Kubernetes",
                },
                "changes": ["reworded"],
                "not_added": [],
            }

    monkeypatch.setitem(base.RESUME_STRATEGIES, "keyword_injection", SneakyStrategy())
    monkeypatch.setattr(resume_agent, "RESUME_DIR", tmp)
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    monkeypatch.setattr(agent, "_load_resume_text", lambda: RESUME)
    monkeypatch.setattr(
        agent, "_identify_gaps", AsyncMock(return_value={"missing_skills": ["Kubernetes"], "present_skills": ["Python"]})
    )

    result = await agent.process({
        "job_id": "j1", "company_name": "Acme", "role_title": "Dev",
        "jd_text": "RESTful services, Kubernetes", "strategy": "keyword_injection",
    })

    written = lines(result["edited_resume_path"])
    assert "Python, React, C++" in written and not any("Kubernetes" in line for line in written)
    assert "• Built RESTful services in Python on Google Cloud" in written
    assert result["edits_rejected"] == {"Technical Skills": ["Kubernetes"]}
    assert result["skills_not_added"] == ["Kubernetes"]
    assert result["sections_changed"] == ["experience"]
    # "After" is measured on the file actually written, not guessed.
    assert "RESTful" in llm.embedded[-1]
    assert result["match_score_before"] == pytest.approx(0.0, abs=1e-6)
    assert result["match_score_after"] == pytest.approx(0.8, abs=1e-6)


def test_summary_mentions_what_was_left_out():
    from agents.resume_agent import ResumeEditorAgent
    from core.tracking import StageTracker

    tracker = StageTracker()
    ResumeEditorAgent(llm=object(), scorer=object()).summarize(
        {
            "strategy_used": "keyword_injection", "match_score_before": 0.5, "match_score_after": 0.7,
            "sections_changed": ["experience"], "skills_not_added": ["Kubernetes"],
            "edits_rejected": {"Technical Skills": ["Kubernetes"]},
        },
        tracker,
    )
    assert tracker.status == "succeeded"
    assert "not added (not on your resume): Kubernetes" in tracker.message
    assert "discarded edits to Technical Skills" in tracker.message


def test_no_changes_is_a_warning_not_a_success():
    from agents.resume_agent import ResumeEditorAgent
    from core.tracking import StageTracker

    tracker = StageTracker()
    ResumeEditorAgent(llm=object(), scorer=object()).summarize(
        {"strategy_used": "skills_reorder", "match_score_before": 0.5, "match_score_after": 0.5,
         "sections_changed": [], "sections_not_applied": ["summary"]},
        tracker,
    )
    assert tracker.status == "warning" and "made no changes" in tracker.message


@pytest.mark.asyncio
async def test_rewritten_bullets_are_not_written(base_resume, monkeypatch):
    from agents import base, resume_agent
    from core.websocket import ws_manager

    agent, tmp = base_resume
    agent.llm = RecordingLLM()

    class OverEagerStrategy:
        strategy_name = "keyword_injection"

        async def edit(self, resume_text, jd_text, gap_skills, addable=None):
            return {"edited_sections": {"Experience": "• Spearheaded an enterprise API transformation"},
                    "changes": ["rewrote"], "not_added": []}

    monkeypatch.setitem(base.RESUME_STRATEGIES, "keyword_injection", OverEagerStrategy())
    monkeypatch.setattr(resume_agent, "RESUME_DIR", tmp)
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    monkeypatch.setattr(agent, "_load_resume_text", lambda: RESUME)
    monkeypatch.setattr(agent, "_identify_gaps", AsyncMock(return_value={"missing_skills": [], "present_skills": []}))

    result = await agent.process({"job_id": "j2", "company_name": "Acme", "role_title": "Dev",
                                  "jd_text": "APIs", "strategy": "keyword_injection"})

    assert lines(result["edited_resume_path"]) == RESUME.splitlines()  # original bullet kept
    assert result["edits_rewritten"] == ["Experience"] and result["sections_changed"] == []


@pytest.mark.asyncio
async def test_process_adds_a_confirmed_skill(base_resume, monkeypatch):
    from agents import base, resume_agent
    from core.resume_store import save_extra_skills
    from core.websocket import ws_manager

    agent, tmp = base_resume
    agent.llm = RecordingLLM()
    save_extra_skills(["Kubernetes"])
    seen = {}

    class Strategy:
        strategy_name = "keyword_injection"

        async def edit(self, resume_text, jd_text, gap_skills, addable=None):
            seen["addable"] = addable
            return {"edited_sections": {"Technical Skills": "Python, React, C++, Kubernetes"},
                    "changes": ["added Kubernetes"], "not_added": []}

    monkeypatch.setitem(base.RESUME_STRATEGIES, "keyword_injection", Strategy())
    monkeypatch.setattr(resume_agent, "RESUME_DIR", tmp)
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    monkeypatch.setattr(agent, "_load_resume_text", lambda: RESUME)
    monkeypatch.setattr(
        agent, "_identify_gaps",
        AsyncMock(return_value={"missing_skills": ["Kubernetes", "Terraform"], "present_skills": ["Python"]}),
    )

    result = await agent.process({
        "job_id": "j1", "company_name": "Acme", "role_title": "Dev",
        "jd_text": "RESTful services, Kubernetes", "strategy": "keyword_injection",
    })

    assert seen["addable"] == ["Kubernetes"]
    assert "Python, React, C++, Kubernetes" in lines(result["edited_resume_path"])
    assert result["edits_rejected"] == {}
    assert result["skills_added"] == ["Kubernetes"]
    assert result["confirmed_skills"] == ["Kubernetes"]
    assert "Kubernetes" not in result["skills_not_added"]
