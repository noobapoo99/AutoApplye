"""Re-running a job sends it through the whole pipeline again, from Scrape."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import router_applications as router
from db.models import ApplicationStatus


class FakeSession:
    def __init__(self, application):
        self.application = application
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def scalar(self, _query):
        return self.application

    async def commit(self):
        self.committed = True


def _application(source_url="https://example.com/jobs/1"):
    job = SimpleNamespace(
        source_url=source_url, status=ApplicationStatus.flagged_human,
        raw_payload={"strategy": "skills_reorder", "location": "Pune, India"},
    )
    return SimpleNamespace(
        job=job, job_id="job-1", company_name="Acme", role_title="Engineer",
        status=ApplicationStatus.flagged_human,
    )


@pytest.fixture
def wired(monkeypatch):
    published, events = [], []

    async def publish(queue, payload, routing_key):
        published.append((queue, payload))

    async def record(stage, kind, **kwargs):
        events.append((stage, kind, kwargs.get("message")))

    monkeypatch.setattr(router.queue_manager, "publish", publish)
    monkeypatch.setattr(router, "record_event", record)
    monkeypatch.setattr(router, "run_id_for_job", AsyncMock(return_value="run-1"))
    return published, events


@pytest.mark.asyncio
async def test_rerun_starts_from_scrape(wired, monkeypatch):
    published, events = wired
    app = _application()
    session = FakeSession(app)
    monkeypatch.setattr(router, "AsyncSessionLocal", lambda: session)

    assert await router.rerun_pipeline("app-1") == {"status": "queued"}

    (queue, payload), = published
    assert queue == "jd.scrape"
    assert payload["url"] == "https://example.com/jobs/1" and payload["strategy"] == "skills_reorder"
    assert payload["location"] == "Pune, India" and payload["run_id"] == "run-1"
    assert app.status == app.job.status == ApplicationStatus.discovered and session.committed
    assert ("scrape", "queued", "Queued for scraping") in events


@pytest.mark.asyncio
async def test_rerun_without_a_url_is_refused(wired, monkeypatch):
    from fastapi import HTTPException

    published, _ = wired
    monkeypatch.setattr(router, "AsyncSessionLocal", lambda: FakeSession(_application(source_url="")))
    with pytest.raises(HTTPException) as err:
        await router.rerun_pipeline("app-1")
    assert err.value.status_code == 409 and published == []
