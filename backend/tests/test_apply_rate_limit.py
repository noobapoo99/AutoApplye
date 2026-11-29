"""Rate-limited applications wait for a slot instead of failing; duplicates are skipped."""
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from core.run_summary import RUNNING_STALL_AFTER, hint_for, job_summary
from core.tracking import INFO, StageTracker


class FakeLimiter:
    """Returns the given (allowed, wait_secs) answers in order, then repeats the last."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    async def is_allowed(self):
        self.calls += 1
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@pytest.fixture
def apply_env(monkeypatch):
    from agents import application_agent as mod

    slept = []
    progress = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    async def fake_publish(event_type, **kw):
        if event_type == "agent_progress":
            progress.append(kw["message"])

    env = {"slept": slept, "progress": progress, "extend": AsyncMock(), "release": AsyncMock()}
    monkeypatch.setattr(mod, "_sleep", fake_sleep)
    monkeypatch.setattr(mod.ws_manager, "publish_event", fake_publish)
    monkeypatch.setattr(mod, "acquire_lock", AsyncMock(return_value=True))
    monkeypatch.setattr(mod, "extend_lock", env["extend"])
    monkeypatch.setattr(mod, "release_lock", env["release"])
    monkeypatch.setattr(mod.ApplicationAgent, "_apply_with_backoff", AsyncMock(return_value={"submitted": True}))

    def use_limiter(limiter):
        monkeypatch.setattr(mod, "application_limiter", limiter)
        return limiter

    env["use_limiter"] = use_limiter
    env["agent"] = mod.ApplicationAgent.__new__(mod.ApplicationAgent)
    env["agent"].agent_name = "application"
    env["mod"] = mod
    return env


PAYLOAD = {"job_id": "j1", "company_name": "Acme", "role_title": "Dev",
           "external_apply_url": "https://boards.example.com/1", "resume_path": "/tmp/r.docx"}


@pytest.mark.asyncio
async def test_waits_for_a_slot_then_applies(apply_env):
    limiter = apply_env["use_limiter"](FakeLimiter((False, 30.0), (False, 30.0), (True, 0.0)))
    result = await apply_env["agent"].process(PAYLOAD)

    assert result["success"] is True
    assert limiter.calls == 3 and apply_env["slept"] == [30.0, 30.0]
    assert len(apply_env["progress"]) == 1 and "waiting for an application slot" in apply_env["progress"][0]
    apply_env["extend"].assert_awaited_once()  # lock renewed after the wait
    apply_env["release"].assert_awaited_once()


@pytest.mark.asyncio
async def test_gives_up_after_the_max_wait_with_periodic_progress(apply_env):
    mod = apply_env["mod"]
    apply_env["use_limiter"](FakeLimiter((False, 60.0)))
    result = await apply_env["agent"].process(PAYLOAD)

    assert result["success"] is False and result["error"] == "rate_limited"
    assert sum(apply_env["slept"]) == mod.MAX_RATE_LIMIT_WAIT_SECONDS
    assert all(s <= 60 for s in apply_env["slept"])  # checks at least once a minute
    expected_reports = mod.MAX_RATE_LIMIT_WAIT_SECONDS // mod.RATE_LIMIT_REPORT_EVERY_SECONDS
    assert len(apply_env["progress"]) == expected_reports
    apply_env["release"].assert_awaited_once()


def test_wait_stays_under_rabbitmq_ack_timeout_and_reports_beat_stall_check():
    from agents import application_agent as mod

    assert mod.MAX_RATE_LIMIT_WAIT_SECONDS < 30 * 60
    assert mod.RATE_LIMIT_REPORT_EVERY_SECONDS < RUNNING_STALL_AFTER.total_seconds()


def test_outcomes_for_duplicate_and_rate_limited():
    from agents.application_agent import ApplicationAgent

    agent = ApplicationAgent.__new__(ApplicationAgent)

    duplicate = StageTracker()
    agent.summarize({"success": False, "error": "duplicate_in_progress"}, duplicate)
    assert duplicate.status == INFO and "duplicate" in duplicate.message

    limited = StageTracker()
    agent.summarize({"success": False, "error": "rate_limited"}, limited)
    assert limited.status == "failed" and "after waiting 20m" in limited.message
    # As the API computes it: from the stage's error and message.
    assert "even after waiting 20 minutes" in hint_for(limited.error, limited.message)


def test_duplicate_skip_leaves_job_showing_the_real_attempt():
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)

    def ev(status, minutes_ago, i):
        return {"id": str(i), "stage": "apply", "status": status, "job_id": "j1",
                "created_at": now - timedelta(minutes=minutes_ago), "message": "", "error": None}

    events = [ev("started", 3, 1), ev("started", 2, 2), ev("info", 2, 3)]  # real start, duplicate start + skip
    assert job_summary("j1", events, now)["state"] == "running"


@pytest.mark.asyncio
async def test_waiting_shows_on_the_runs_timeline(apply_env, monkeypatch):
    """Full path: agent run -> progress message -> tracked 'apply' event for this job."""
    from core import tracking
    from core.websocket import ws_manager

    mod = apply_env["mod"]
    recorded = []

    async def fake_record(stage, status, **kw):
        recorded.append((stage, status, kw.get("job_id"), kw.get("message", "")))
        return "e"

    class Scorer:
        async def score(self, result, payload):
            return {"score": 6, "max_score": 6, "passed": True}

    # Undo the fixture's fake: use the real publish_event, so progress is
    # attributed to the running stage. Only Redis is faked out.
    monkeypatch.setattr(ws_manager, "publish_event", type(ws_manager).publish_event.__get__(ws_manager))
    monkeypatch.setattr("core.redis_client.get_redis_client", lambda: type("R", (), {"publish": AsyncMock()})())
    monkeypatch.setattr(tracking, "record_event", fake_record)
    monkeypatch.setattr("db.persistence.update_application_status", AsyncMock())
    apply_env["use_limiter"](FakeLimiter((False, 30.0), (True, 0.0)))

    agent = mod.ApplicationAgent(user_data={"name": "x"}, llm=object(), scorer=Scorer())
    await agent.run({**PAYLOAD, "run_id": "r1"})

    assert [(s, st, j) for s, st, j, _ in recorded] == [
        ("apply", "started", "j1"),
        ("apply", "info", "j1"),
        ("apply", "succeeded", "j1"),
    ]
    assert "waiting for an application slot" in recorded[1][3]
