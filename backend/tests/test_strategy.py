"""The resume strategy chosen at Start must reach the resume stage and be used."""
from unittest.mock import AsyncMock

import httpx
import pytest

from core.tracking import StageTracker


class FakeStrategy:
    def __init__(self, name):
        self.strategy_name = name
        self.label = name.replace("_", " ").title()
        self.calls = 0

    async def edit(self, resume_text, jd_text, gap_skills):
        self.calls += 1
        return {"edited_sections": {}, "changes": [f"edited by {self.strategy_name}"]}


class FakeLLM:
    async def embed(self, text):
        return [1.0, 0.0]


@pytest.fixture
def resume_agent(monkeypatch):
    from agents import base, resume_agent
    from core.websocket import ws_manager

    fakes = {name: FakeStrategy(name) for name in base.RESUME_STRATEGIES}
    for name, fake in fakes.items():
        monkeypatch.setitem(base.RESUME_STRATEGIES, name, fake)
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())

    agent = resume_agent.ResumeEditorAgent(llm=FakeLLM(), scorer=object())  # default: keyword_injection
    monkeypatch.setattr(agent, "_load_resume_text", lambda: "resume")
    monkeypatch.setattr(agent, "_identify_gaps", AsyncMock(return_value={"missing_skills": [], "present_skills": []}))
    monkeypatch.setattr(agent, "_estimate_improved_score", AsyncMock(return_value=0.9))
    monkeypatch.setattr(agent, "_save_edited_resume", lambda edit, path, text: str(path))
    return agent, fakes


def job(job_id, **extra):
    return {"job_id": job_id, "company_name": "Acme", "role_title": "Engineer", "jd_text": "Python", **extra}


@pytest.mark.asyncio
async def test_resume_agent_uses_each_jobs_strategy(resume_agent):
    agent, fakes = resume_agent

    first = await agent.process(job("j1", strategy="summary_rewrite"))
    second = await agent.process(job("j2", strategy="skills_reorder"))
    third = await agent.process(job("j3"))  # none chosen -> worker default

    assert (fakes["summary_rewrite"].calls, fakes["skills_reorder"].calls, fakes["keyword_injection"].calls) == (1, 1, 1)
    assert [r["strategy_used"] for r in (first, second, third)] == [
        "summary_rewrite", "skills_reorder", "keyword_injection",
    ]
    assert first["edited_filename"] == "j1_summary_rewrite.docx"
    # The shared agent (one per worker) is not changed by a job's choice.
    assert agent.strategy_name == "keyword_injection"


@pytest.mark.asyncio
async def test_unknown_strategy_falls_back_and_says_so(resume_agent):
    agent, fakes = resume_agent
    result = await agent.process(job("j1", strategy="bogus"))
    assert result["strategy_used"] == "keyword_injection" and fakes["keyword_injection"].calls == 1

    tracker = StageTracker()
    agent.summarize({**result, "match_score_before": 0.5, "match_score_after": 0.9}, tracker)
    assert "requested 'bogus' is unknown" in tracker.message


def test_resume_summary_names_the_strategy():
    from agents.resume_agent import ResumeEditorAgent

    tracker = StageTracker()
    ResumeEditorAgent(llm=object(), scorer=object()).summarize(
        {"strategy_used": "summary_rewrite", "match_score_before": 0.5, "match_score_after": 0.8}, tracker
    )
    assert tracker.message == "Resume tailored with Summary rewrite (match 0.50 → 0.80)"


@pytest.mark.asyncio
async def test_strategy_is_carried_through_intermediate_stages(monkeypatch):
    """Research builds a fresh result dict; BaseAgent must still pass the strategy on."""
    from agents.base import BaseAgent
    from core import tracking
    from core.websocket import ws_manager

    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    monkeypatch.setattr(tracking, "record_event", AsyncMock(return_value="e"))
    emitted = {}

    class Scorer:
        async def score(self, result, payload):
            return {"score": 6, "max_score": 6, "passed": True}

    class Research(BaseAgent):
        agent_name = "research_like"
        stage = "research"

        async def process(self, payload):
            return {"job_id": payload["job_id"]}  # drops everything else, like the real one

        async def emit_result(self, result, original_payload):
            emitted.update(result)

    await Research(llm=object(), scorer=Scorer()).run({"job_id": "j1", "run_id": "r", "strategy": "skills_reorder"})
    assert emitted["strategy"] == "skills_reorder" and emitted["run_id"] == "r"


@pytest.mark.asyncio
async def test_start_jobs_stamps_strategy_on_each_job(monkeypatch):
    from agents import scout_agent

    queued = []

    async def fake_scrape(self, url, job_id, preview=None):
        return {"job_id": job_id, "source_url": url, "company_name": "Acme", "role_title": "Dev"}

    async def fake_queue(self, run_id, job_payload):
        queued.append(job_payload)
        return True

    monkeypatch.setattr(scout_agent.JDScoutAgent, "_scrape_job", fake_scrape)
    monkeypatch.setattr(scout_agent.JDScoutAgent, "_queue_job", fake_queue)
    await scout_agent.JDScoutAgent(llm=object(), scorer=object()).start_jobs(
        "r", [{"url": "u", "job_id": "j1", "strategy": "summary_rewrite"}]
    )
    assert queued[0]["strategy"] == "summary_rewrite"


def test_job_strategy_reads_raw_payload():
    from types import SimpleNamespace

    from api.router_applications import _job_strategy

    assert _job_strategy(SimpleNamespace(raw_payload={"strategy": "skills_reorder"})) == "skills_reorder"
    assert _job_strategy(SimpleNamespace(raw_payload=None)) is None
    assert _job_strategy(None) is None


@pytest.mark.asyncio
async def test_strategies_endpoint_and_unknown_strategy_rejected():
    import main

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as client:
        data = (await client.get("/api/jobs/strategies")).json()
        assert data["default"] == "keyword_injection"
        assert {s["name"] for s in data["strategies"]} == {"keyword_injection", "summary_rewrite", "skills_reorder"}
        assert all(s["label"] and s["description"] for s in data["strategies"])

        # Rejected before touching the database.
        response = await client.post(
            "/api/jobs/results/start", json={"run_id": "r", "result_ids": ["x"], "strategy": "bogus"}
        )
        assert response.status_code == 422 and "Unknown strategy" in response.json()["detail"]
