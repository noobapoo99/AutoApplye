"""Scraping runs in its own worker: queued on Start, scraped, handed to research."""
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from core.run_summary import STALL_AFTER, job_summary

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def ev(stage, status, minutes_ago, **kw):
    return {"id": f"{stage}{status}{minutes_ago}", "stage": stage, "status": status, "job_id": "j1",
            "created_at": NOW - timedelta(minutes=minutes_ago), "message": "", "error": None, **kw}


def test_queued_scrape_is_waiting_then_stalled_naming_the_scrape_worker():
    fresh = job_summary("j1", [ev("scrape", "queued", 1)], NOW)
    assert fresh["state"] == "waiting" and fresh["detail"].startswith("Queued for Scrape")
    assert fresh["stages"]["scrape"]["state"] == "queued" and fresh["waiting_for_worker"] == "scrape"

    stale = job_summary("j1", [ev("scrape", "queued", STALL_AFTER.total_seconds() / 60 + 1)], NOW)
    assert stale["state"] == "stalled" and "scrape worker" in stale["detail"] and stale["hint"]


def test_queued_then_picked_up_is_running():
    job = job_summary("j1", [ev("scrape", "queued", 3), ev("scrape", "started", 1)], NOW)
    assert job["state"] == "running"


@pytest.fixture
def scrape_agent(monkeypatch):
    from agents import scrape_agent

    published = []
    saved = []

    async def fake_page(self, url, job_id):
        # Extraction found nothing for company/role.
        return {"job_id": job_id, "source_url": url, "raw_text": "...", "company_name": "", "role_title": ""}

    async def fake_publish(queue, payload, routing_key):
        published.append((queue, routing_key, payload))

    async def fake_upsert(payload):
        saved.append(payload)
        return payload["job_id"]

    monkeypatch.setattr(scrape_agent.JobScrapeAgent, "_scrape_page", fake_page)
    monkeypatch.setattr(scrape_agent.queue_manager, "publish", fake_publish)
    monkeypatch.setattr("db.persistence.upsert_job", fake_upsert)
    return scrape_agent.JobScrapeAgent(llm=object(), scorer=object()), published, saved


@pytest.mark.asyncio
async def test_scrape_agent_scrapes_saves_and_hands_to_research(scrape_agent, monkeypatch):
    from core import tracking
    from core.websocket import ws_manager

    agent, published, saved = scrape_agent
    recorded = []

    async def fake_record(stage, status, **kw):
        recorded.append((stage, status, kw.get("job_id"), kw.get("message")))
        return "e"

    monkeypatch.setattr(tracking, "record_event", fake_record)
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())

    await agent.run({
        "job_id": "j1", "run_id": "r1", "url": "https://www.linkedin.com/jobs/view/1",
        "strategy": "summary_rewrite", "company_name": "Stripe", "role_title": "Backend Engineer",
    })

    queue, routing_key, message = published[0]
    assert (queue, routing_key) == ("jd.raw", "jd.raw.new")
    # Preview fills the gaps, and per-job choices carry on to research.
    assert (message["company_name"], message["role_title"]) == ("Stripe", "Backend Engineer")
    assert (message["run_id"], message["strategy"]) == ("r1", "summary_rewrite")
    assert saved[0]["job_id"] == "j1"
    assert [(s, st, j) for s, st, j, _ in recorded] == [("scrape", "started", "j1"), ("scrape", "succeeded", "j1")]
    assert recorded[-1][3] == "Scraped Backend Engineer at Stripe"


def test_scrape_agent_requires_job_and_url():
    from agents.scrape_agent import JobScrapeAgent

    agent = JobScrapeAgent(llm=object(), scorer=object())
    assert agent.validate_input({"job_id": "j", "url": "u"})
    assert not agent.validate_input({"job_id": "j"})
    assert not agent.validate_input({"url": "u"})


@pytest.mark.asyncio
async def test_consume_applies_prefetch_cap(monkeypatch):
    from core.queue import JD_RAW, JD_SCRAPE, QueueManager

    class FakeChannel:
        def __init__(self):
            self.qos = []

        async def set_qos(self, prefetch_count):
            self.qos.append(prefetch_count)

    class FakeQueue:
        async def consume(self, callback):
            return "tag"

    manager = QueueManager()
    manager._channel = FakeChannel()
    manager._queues = {JD_SCRAPE: FakeQueue(), JD_RAW: FakeQueue()}
    monkeypatch.setattr(manager, "connect", AsyncMock())

    await manager.consume(JD_SCRAPE, AsyncMock(), prefetch=2)
    await manager.consume(JD_RAW, AsyncMock())  # other workers: unchanged default
    assert manager._channel.qos == [2]


def test_scrape_worker_is_wired_up():
    import workers.worker as worker
    from agents.base import AgentFactory
    from core.health import WORKER_TYPES

    assert worker.QUEUE_MAP["scrape"] == "jd.scrape"
    assert "scrape" in AgentFactory.available() and "scrape" in WORKER_TYPES
