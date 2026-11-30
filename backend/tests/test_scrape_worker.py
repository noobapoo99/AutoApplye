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
        "strategy": "skills_reorder", "company_name": "Stripe", "role_title": "Backend Engineer",
    })

    queue, routing_key, message = published[0]
    assert (queue, routing_key) == ("jd.raw", "jd.raw.new")
    # Preview fills the gaps, and per-job choices carry on to research.
    assert (message["company_name"], message["role_title"]) == ("Stripe", "Backend Engineer")
    assert (message["run_id"], message["strategy"]) == ("r1", "skills_reorder")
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


class SlowPage:
    """A page whose text appears a few polls after load, like Workday."""

    def __init__(self, texts):
        self.texts = list(texts)

    async def evaluate(self, _script):
        return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]

    async def wait_for_timeout(self, _ms):
        pass


@pytest.mark.asyncio
async def test_scraper_waits_until_the_posting_has_rendered():
    from agents.scrape_agent import JobScrapeAgent

    posting = "Software Engineer - AI. " * 40
    text = await JobScrapeAgent._wait_for_text(SlowPage(["", "", "Loading", posting, posting]))
    assert text == posting


@pytest.mark.asyncio
async def test_page_without_job_text_fails_the_scrape(monkeypatch, tmp_path):
    from agents import scrape_agent

    class FakeBrowser:
        async def new_page(self):
            return FakePage()

        async def close(self):
            pass

    class FakePage(SlowPage):
        def __init__(self):
            super().__init__([""])

        async def goto(self, *a, **k):
            pass

        async def screenshot(self, path, **k):
            open(path, "wb").close()

        async def eval_on_selector_all(self, *a):
            return []

        async def close(self):
            pass

    class FakePlaywright:
        async def __aenter__(self):
            return type("P", (), {"chromium": type("C", (), {"launch": staticmethod(_launch)})()})()

        async def __aexit__(self, *exc):
            return False

    async def _launch(**_):
        return FakeBrowser()

    monkeypatch.setattr(scrape_agent, "async_playwright", lambda: FakePlaywright())
    monkeypatch.setattr(scrape_agent, "SCREENSHOT_DIR", tmp_path)
    monkeypatch.setattr(scrape_agent.JobScrapeAgent, "_ocr_screenshot", staticmethod(lambda _p: ""))
    agent = scrape_agent.JobScrapeAgent(llm=object(), scorer=object())
    with pytest.raises(ValueError, match="no job posting text"):
        await agent._scrape_page("https://example.com/job", "j1")


@pytest.mark.asyncio
async def test_preview_replaces_unknown_placeholders(monkeypatch):
    from agents import scrape_agent

    async def placeholder_page(self, url, job_id):
        return {"job_id": job_id, "company_name": "Unknown Company", "role_title": "Unknown Role"}

    monkeypatch.setattr(scrape_agent.JobScrapeAgent, "_scrape_page", placeholder_page)
    agent = scrape_agent.JobScrapeAgent(llm=object(), scorer=object())
    job = await agent.process({"job_id": "j1", "url": "u", "company_name": "Barclays", "role_title": "AI Engineer"})
    assert job["company_name"] == "Barclays" and job["role_title"] == "AI Engineer"


@pytest.mark.asyncio
async def test_apply_link_survives_research(monkeypatch):
    """Research builds a new message; the links Scrape found must still reach Apply."""
    from agents.research_agent import CompanyResearchAgent as ResearchAgent
    from core import tracking
    from core.websocket import ws_manager

    async def fake_process(self, payload):
        return {"job_id": payload["job_id"], "company_name": "Acme", "role_title": "Dev"}

    published = []
    monkeypatch.setattr(ResearchAgent, "process", fake_process)
    monkeypatch.setattr(ResearchAgent, "emit_result", lambda self, r, p: _record(published, r))
    monkeypatch.setattr(tracking, "record_event", AsyncMock(return_value="e"))
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    agent = ResearchAgent(llm=object(), scorer=object())
    agent.uses_hallucination_check = False
    await agent.run({
        "job_id": "j1", "run_id": "r1", "source_url": "https://jobs.example.com/1",
        "external_apply_url": "https://jobs.example.com/1/apply", "location": "Pune",
    })
    assert published[0]["external_apply_url"] == "https://jobs.example.com/1/apply"
    assert published[0]["source_url"] == "https://jobs.example.com/1" and published[0]["location"] == "Pune"


async def _record(published, result):
    published.append(result)
