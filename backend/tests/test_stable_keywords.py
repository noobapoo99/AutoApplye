"""The job's keywords must come out the same on every run."""
import json

import pytest

from core.keyword_coverage import ground_keywords, pinned_keywords

JD = (
    "We are hiring a backend engineer. You will build services in Python and Go, "
    "deploy them on Kubernetes, and store data in PostgreSQL. Experience with "
    "React.js is a plus. Strong communication skills."
)


def test_ground_keywords_keeps_only_what_the_posting_names():
    assert ground_keywords(["Python", "Java", "Rust", "Kubernetes"], JD) == ["Python", "Kubernetes"]


def test_ground_keywords_order_follows_the_posting_not_the_model():
    a = ground_keywords(["React", "PostgreSQL", "Python", "Kubernetes"], JD)
    b = ground_keywords(["Kubernetes", "Python", "React", "PostgreSQL"], JD)
    assert a == b == ["Python", "Kubernetes", "PostgreSQL", "React"]


def test_ground_keywords_dedupes():
    assert ground_keywords(["Python", "python", "PYTHON"], JD) == ["Python"]


def test_pinned_keywords_reused_when_still_named():
    assert pinned_keywords(["Python", "Kubernetes", "PostgreSQL"], JD) == [
        "Python", "Kubernetes", "PostgreSQL",
    ]


def test_pinned_keywords_replaced_when_mostly_not_in_posting():
    # An old research-made list with skills the posting never names.
    assert pinned_keywords(["Python", "Java", "Spring", "System design", "Kafka"], JD) is None


def test_pinned_keywords_needs_enough_keywords():
    assert pinned_keywords(["Python"], JD) is None
    assert pinned_keywords(None, JD) is None


def _agent(monkeypatch, stored, llm_reply):
    from agents.research_agent import CompanyResearchAgent
    from db import persistence

    async def fake_stored(job_id):
        return stored

    monkeypatch.setattr(persistence, "get_stored_keywords", fake_stored)
    agent = CompanyResearchAgent.__new__(CompanyResearchAgent)
    calls = []

    class FakeLLM:
        async def complete(self, **kwargs):
            calls.append(kwargs)
            if isinstance(llm_reply, Exception):
                raise llm_reply
            return llm_reply

    agent.llm = FakeLLM()
    return agent, calls


@pytest.mark.asyncio
async def test_rerun_keeps_the_stored_keywords(monkeypatch):
    agent, calls = _agent(monkeypatch, ["Python", "Go", "Kubernetes"], "{}")
    keywords, source = await agent._job_keywords("j1", JD, {})
    assert (keywords, source) == (["Python", "Go", "Kubernetes"], "kept")
    assert calls == []  # no new extraction


@pytest.mark.asyncio
async def test_first_run_extracts_from_job_text_at_temperature_zero(monkeypatch):
    reply = json.dumps({"keywords": ["PostgreSQL", "Python", "Java", "Kubernetes"]})
    agent, calls = _agent(monkeypatch, None, reply)
    keywords, source = await agent._job_keywords("j1", JD, {"key_skills_extended": ["Kafka"]})
    assert source == "job text"
    assert keywords == ["Python", "Kubernetes", "PostgreSQL"]  # Java dropped, posting order
    assert calls[0]["temperature"] == 0
    assert "Glassdoor" not in calls[0]["prompt"]


@pytest.mark.asyncio
async def test_extraction_failure_falls_back_to_grounded_research_list(monkeypatch):
    agent, _ = _agent(monkeypatch, None, RuntimeError("Groq down"))
    keywords, source = await agent._job_keywords(
        "j1", JD, {"key_skills_extended": ["Kafka", "Python", "Go"]}
    )
    assert (keywords, source) == (["Python", "Go"], "research")


@pytest.mark.asyncio
async def test_llm_client_passes_temperature_to_groq(monkeypatch):
    from core.llm import LLMClient

    client = LLMClient()
    seen = {}

    async def fake_groq(**kwargs):
        seen.update(kwargs)
        return "ok"

    monkeypatch.setattr(client._groq, "complete", fake_groq)
    assert await client.complete(prompt="p", temperature=0) == "ok"
    assert seen["temperature"] == 0


def test_taken_down_postings_are_recognised():
    from agents.scrape_agent import closed_posting_phrase

    assert closed_posting_phrase("Careers\nWe are sorry this job post no longer exists.") == "no longer exists"
    assert closed_posting_phrase("The page you are looking for doesn’t exist")
    assert closed_posting_phrase(JD) is None


def test_vague_words_are_not_keywords():
    text = "Use frameworks and tools to build scalable, maintainable full-stack apps in Python."
    assert ground_keywords(["frameworks", "tools", "scalable", "full-stack", "Python"], text) == [
        "full-stack", "Python",
    ]
