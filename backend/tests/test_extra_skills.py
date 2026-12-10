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
