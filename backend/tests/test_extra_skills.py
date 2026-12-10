"""Extra skills: skills the user has that the base resume doesn't show."""
import pytest


def test_store_trims_and_dedupes():
    from core.resume_store import get_extra_skills, save_extra_skills

    assert get_extra_skills() == []
    assert save_extra_skills([" TypeScript ", "typescript", "", "Neo4j,"]) == ["TypeScript", "Neo4j"]
    assert get_extra_skills() == ["TypeScript", "Neo4j"]


def test_confirmed_skills_pass_the_safety_net():
    from agents.base import addable_skills, drop_unsupported_edits

    sections = {"Technical Skills": "Python, Kubernetes", "Experience": "Built it with Terraform"}
    missing = ["Kubernetes", "Terraform"]
    assert addable_skills(missing, ["kubernetes", "Go"]) == ["Kubernetes"]
    kept, rejected = drop_unsupported_edits(sections, "Python", missing, ["Kubernetes"])
    assert kept == {"Technical Skills": "Python, Kubernetes"}
    assert rejected == {"Experience": ["Terraform"]}


@pytest.mark.asyncio
async def test_api_round_trip():
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from api.router_user import router

    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (await client.get("/api/resume/extra-skills")).json() == {"skills": []}
        saved = await client.put("/api/resume/extra-skills", json={"skills": ["RAG", "rag", "Neo4j"]})
        assert saved.json()["skills"] == ["RAG", "Neo4j"]
        assert (await client.get("/api/resume/extra-skills")).json() == {"skills": ["RAG", "Neo4j"]}


def test_same_skill_is_forgiving_about_wording_only():
    from agents.base import same_skill

    assert same_skill("PostgreSQL databases", "PostgreSQL")
    assert same_skill("React.js", "React")
    assert same_skill("APIs", "REST APIs")
    assert not same_skill("PostgreSQL", "SQL")
    assert not same_skill("Google Cloud", "Go")
    assert not same_skill("Java", "JavaScript")


def test_extra_skills_offered_for_job_keywords_too():
    from agents.base import matching_extra_skills

    extra = ["PostgreSQL", "Go", "Neo4j"]
    # Gap analysis named nothing; the job's keywords still ask for Postgres.
    assert matching_extra_skills([] + ["PostgreSQL databases", "Kafka"], extra) == ["PostgreSQL"]


@pytest.mark.asyncio
async def test_keyword_injection_offers_user_wording_and_keeps_rest_missing():
    from agents.base import KeywordInjectionStrategy

    seen = {}

    class FakeLLM:
        async def complete(self, **kwargs):
            seen.update(kwargs)
            return '{"edited_sections": {}, "changes": []}'

    strategy = KeywordInjectionStrategy()
    strategy.llm = FakeLLM()
    result = await strategy.edit("resume", "jd", ["PostgreSQL databases", "Kafka"], addable=["PostgreSQL"])
    assert 'Confirmed skills (may add): ["PostgreSQL"]' in seen["prompt"]
    assert 'Missing skills (do not add): ["Kafka"]' in seen["prompt"]
    assert result["not_added"] == ["Kafka"]


def test_flag_reason_names_extra_skills_that_did_not_fit():
    from agents.resume_agent import ResumeEditorAgent

    agent = ResumeEditorAgent.__new__(ResumeEditorAgent)
    flagged, reason = agent._review_decision(
        {"covered": ["Python"], "missing": ["Kafka", "PostgreSQL", "Go"], "total": 4, "ratio": 0.25},
        0.6,
        ["PostgreSQL", "Go"],
    )
    assert flagged
    assert "Missing: Kafka." in reason
    assert "On your extra skills but not on the page (no room): PostgreSQL, Go." in reason
