from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from core import tracking
from core.run_summary import RUNNING_STALL_AFTER, STALL_AFTER, hint_for, job_summary, run_summary

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def ev(stage, status, minutes_ago=0.0, **kw):
    return {
        "id": kw.pop("id", f"{stage}-{status}-{minutes_ago}"),
        "stage": stage,
        "status": status,
        "created_at": NOW - timedelta(minutes=minutes_ago),
        "message": kw.pop("message", ""),
        "error": kw.pop("error", None),
        "error_type": kw.pop("error_type", None),
        "duration_ms": kw.pop("duration_ms", None),
        "data": kw.pop("data", None),
        "job_id": kw.pop("job_id", "job-1"),
        **kw,
    }


# --- sanitize / hints -------------------------------------------------------


def test_sanitize_drops_heavy_keys_and_truncates():
    out = tracking.sanitize(
        {"screenshot_b64": "x" * 10, "raw_text": "a" * 5000, "items": list(range(60)), "obj": object()}
    )
    assert "screenshot_b64" not in out
    assert out["raw_text"].endswith("(5000 chars)") and len(out["raw_text"]) < 2100
    assert len(out["items"]) == 51 and out["items"][-1] == "… 10 more"
    assert isinstance(out["obj"], str)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AMQPConnectionError: Connect call failed ('127.0.0.1', 5672)", "RabbitMQ"),
        ("HTTPStatusError: Client error '401 Unauthorized' for url 'https://serpapi.com/search'", "SERPAPI_KEY"),
        ("TimeoutError: Page.goto: Timeout 30000ms exceeded", "took too long to load"),
        ("Application not submitted: rate_limited", "rate limit"),
    ],
)
def test_hint_for_known_errors(text, expected):
    assert expected in (hint_for(text) or "")


def test_hint_for_unknown_error_is_none():
    assert hint_for("KeyError: 'edited_sections'") is None


# --- job / run state ---------------------------------------------------------


def test_job_applied():
    events = [ev(s, "succeeded", 10 - i) for i, s in enumerate(("scrape", "research", "resume", "apply"))]
    job = job_summary("job-1", events, NOW)
    assert job["state"] == "applied"
    assert all(job["stages"][s]["state"] == "done" for s in ("scrape", "research", "resume", "apply"))


def test_job_failed_carries_error_and_hint():
    events = [
        ev("scrape", "succeeded", 5),
        ev("research", "started", 4),
        ev("research", "failed", 3, error="Connect call failed ('::1', 5672)", error_type="AMQPConnectionError"),
    ]
    job = job_summary("job-1", events, NOW)
    assert job["state"] == "failed"
    assert job["detail"].startswith("Failed at Research")
    assert "RabbitMQ" in job["hint"]


def test_job_waiting_then_stalled():
    fresh = job_summary("job-1", [ev("research", "succeeded", 2)], NOW)
    assert fresh["state"] == "waiting" and fresh["waiting_for_worker"] == "resume"

    old_minutes = STALL_AFTER.total_seconds() / 60 + 5
    stale = job_summary("job-1", [ev("research", "succeeded", old_minutes)], NOW)
    assert stale["state"] == "stalled"
    assert "resume worker" in stale["detail"] and stale["hint"]


def test_job_running_shows_latest_progress():
    events = [
        ev("resume", "started", 3),
        ev("resume", "info", 2, message="Identifying gaps", data={"step": 2, "total_steps": 5}),
        ev("resume", "info", 1, message="Applying strategy", data={"step": 3, "total_steps": 5}),
    ]
    job = job_summary("job-1", events, NOW)
    assert job["state"] == "running"
    assert job["stages"]["resume"]["progress"] == "Applying strategy"
    assert "Applying strategy" in job["detail"]


def test_job_running_too_long_without_activity_is_stalled():
    silent = RUNNING_STALL_AFTER.total_seconds() / 60 + 5
    events = [
        ev("resume", "started", silent + 2),
        ev("resume", "info", silent, message="Applying strategy", data={"step": 3}),
    ]
    job = job_summary("job-1", events, NOW)
    assert job["state"] == "stalled"
    assert "no progress" in job["detail"] and "Applying strategy" in job["detail"]
    assert "resume worker" in job["hint"]


def test_search_running_too_long_needs_attention():
    silent = RUNNING_STALL_AFTER.total_seconds() / 60 + 1
    summary = run([ev("search", "started", silent, job_id=None)])
    assert summary["search"]["state"] == "warning" and summary["search"]["hint"]
    assert summary["status"] == "attention"


def test_job_resume_warning_needs_review():
    job = job_summary("job-1", [ev("resume", "warning", 1, message="Needs review (match 0.4 → 0.5)")], NOW)
    assert job["state"] == "needs_review"


def test_rerun_uses_most_recent_stage_event():
    # Resume failed, then a manual re-run started it again: the job is running, not failed.
    events = [ev("resume", "failed", 10, error="boom"), ev("resume", "started", 1)]
    assert job_summary("job-1", events, NOW)["state"] == "running"


def test_label_falls_back_to_event_data():
    events = [ev("scrape", "succeeded", 1, data={"company_name": "Stripe", "role_title": "Engineer"})]
    job = job_summary("job-1", events, NOW)
    assert (job["company_name"], job["role_title"]) == ("Stripe", "Engineer")


def run(events):
    return run_summary({"id": "r", "kind": "search", "query": "q", "created_at": NOW}, events, NOW)


def test_run_status_failed_when_search_fails():
    summary = run([ev("search", "started", 2, job_id=None), ev("search", "failed", 1, job_id=None, error="401")])
    assert summary["status"] == "failed" and summary["search"]["state"] == "failed"
    assert summary["error_count"] == 1


def test_run_status_attention_and_counts():
    events = [
        ev("search", "succeeded", 9, job_id=None),
        ev("apply", "succeeded", 1, job_id="a"),
        ev("resume", "failed", 1, job_id="b", error="boom"),
    ]
    summary = run(events)
    assert summary["status"] == "attention"
    assert summary["job_states"] == {"applied": 1, "failed": 1}


def test_run_status_running_while_jobs_queued():
    events = [ev("search", "succeeded", 2, job_id=None), ev("scrape", "succeeded", 1, job_id="a")]
    assert run(events)["status"] == "running"


# --- track_stage / BaseAgent -------------------------------------------------


@pytest.fixture
def recorded(monkeypatch):
    calls = []

    async def fake_record(stage, status, **kw):
        calls.append({"stage": stage, "status": status, **kw})
        return "evt"

    monkeypatch.setattr(tracking, "record_event", fake_record)
    return calls


@pytest.mark.asyncio
async def test_track_stage_records_failure_with_exception_and_reraises(recorded):
    with pytest.raises(ValueError):
        async with tracking.track_stage("resume", run_id="r", job_id="j"):
            raise ValueError("bad input")

    assert [c["status"] for c in recorded] == ["started", "failed"]
    failed = recorded[-1]
    assert isinstance(failed["error"], ValueError)
    assert "ValueError: bad input" in failed["message"]
    assert failed["duration_ms"] is not None


@pytest.mark.asyncio
async def test_track_stage_soft_failure_and_progress(recorded):
    async with tracking.track_stage("apply", run_id="r", job_id="j") as t:
        await tracking.record_progress("Filling form", step=2, total_steps=3)
        t.fail("Application not submitted: rate_limited", error="rate_limited")

    assert [(c["stage"], c["status"]) for c in recorded] == [
        ("apply", "started"),
        ("apply", "info"),
        ("apply", "failed"),
    ]
    assert recorded[1]["job_id"] == "j" and recorded[1]["data"] == {"step": 2, "total_steps": 3}
    assert recorded[2]["error"] == "rate_limited"
    # Outside the stage, progress is ignored.
    await tracking.record_progress("orphan")
    assert len(recorded) == 3


@pytest.mark.asyncio
async def test_base_agent_tracks_stage_and_propagates_run_id(recorded, monkeypatch):
    from agents.base import BaseAgent
    from core.websocket import ws_manager

    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    emitted = {}

    class Scorer:
        async def score(self, result, payload):
            return {"score": 6, "max_score": 6, "passed": True}

    class Agent(BaseAgent):
        agent_name = "test_agent"
        stage = "research"

        async def process(self, payload):
            return {"job_id": payload["job_id"], "company_name": "Acme"}

        async def emit_result(self, result, original_payload):
            emitted.update(result)

    await Agent(llm=object(), scorer=Scorer()).run({"job_id": "j1", "run_id": "run-9"})

    assert emitted["run_id"] == "run-9"  # next stage joins the same run
    assert [(c["stage"], c["status"], c["run_id"], c["job_id"]) for c in recorded] == [
        ("research", "started", "run-9", "j1"),
        ("research", "succeeded", "run-9", "j1"),
    ]
    assert recorded[-1]["data"]["hallucination"]["passed"] is True


@pytest.mark.asyncio
async def test_base_agent_invalid_payload_is_recorded_as_failure(recorded, monkeypatch):
    from agents.base import BaseAgent
    from core.websocket import ws_manager

    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())

    class Agent(BaseAgent):
        agent_name = "picky"
        stage = "resume"

        def validate_input(self, payload):
            return False

        async def process(self, payload):
            raise AssertionError("not reached")

        async def emit_result(self, result, original_payload):
            raise AssertionError("not reached")

    with pytest.raises(ValueError, match="received keys"):
        await Agent(llm=object(), scorer=object()).run({"job_id": "j1", "run_id": "r"})
    assert recorded[-1]["status"] == "failed"
