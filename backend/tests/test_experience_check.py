"""Scrape stops jobs whose full posting is outside the search's experience range."""
from unittest.mock import AsyncMock

import pytest

from agents.scrape_agent import experience_mismatch

AMAZON = "BASIC QUALIFICATIONS - 3+ years of non-internship professional software development experience"


def test_posting_over_the_range_is_a_mismatch():
    reason = experience_mismatch({"role_title": "SDE", "raw_text": AMAZON}, 0, 2)
    assert reason == "the posting asks for 3+ yrs exp; your search was 0–2 years"


def test_within_range_unstated_or_no_range_pass():
    assert experience_mismatch({"raw_text": "1-2 years of experience with Python"}, 0, 2) is None
    assert experience_mismatch({"raw_text": "Build great things."}, 0, 2) is None
    assert experience_mismatch({"raw_text": AMAZON}, None, None) is None


def test_title_and_extracted_field_count():
    assert experience_mismatch({"role_title": "Engineer | 5+ yrs", "raw_text": ""}, 0, 2)
    assert experience_mismatch({"raw_text": "", "experience_years": "4"}, 0, 2)
    assert experience_mismatch({"raw_text": "", "experience_years": "3+ years"}, None, 2)


@pytest.mark.asyncio
async def test_mismatched_job_is_not_sent_to_research(monkeypatch):
    from agents import scrape_agent
    from db import persistence

    async def page(self, url, job_id):
        return {"job_id": job_id, "source_url": url, "role_title": "SDE", "company_name": "Acme", "raw_text": AMAZON}

    monkeypatch.setattr(scrape_agent.JobScrapeAgent, "_scrape_page", page)
    monkeypatch.setattr(persistence, "upsert_job", AsyncMock())
    discard = AsyncMock()
    monkeypatch.setattr(scrape_agent, "_discard_job", discard)
    publish = AsyncMock()
    monkeypatch.setattr(scrape_agent.queue_manager, "publish", publish)

    agent = scrape_agent.JobScrapeAgent(llm=object(), scorer=object())
    payload = {"job_id": "j1", "url": "u", "min_experience": 0, "max_experience": 2}
    job = await agent.process(payload)
    assert "3+ yrs" in job["experience_mismatch"]
    await agent.emit_result(job, payload)
    discard.assert_awaited_once_with("j1")
    publish.assert_not_awaited()
