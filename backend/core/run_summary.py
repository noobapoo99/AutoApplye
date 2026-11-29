"""
Turns raw PipelineEvents into human-readable state: where each job is in the
pipeline, what it's waiting on, and how a whole run went.

Pure functions (no DB access) so they are easy to test.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from core.tracking import (
    APPLY,
    FAILED,
    INFO,
    JOB_STAGES,
    QUEUED,
    RESEARCH,
    RESUME,
    SCRAPE,
    SEARCH,
    STARTED,
    SUCCEEDED,
    WARNING,
)

# A job that finished a stage but hasn't been picked up by the next one for
# this long is probably stuck: usually that stage's worker isn't running.
STALL_AFTER = timedelta(minutes=10)
# A stage that has been "running" with no new event (not even a progress
# step) for this long most likely died with its worker.
RUNNING_STALL_AFTER = timedelta(minutes=15)

NEXT_STAGE = {SCRAPE: RESEARCH, RESEARCH: RESUME, RESUME: APPLY}
WORKER_FOR_STAGE = {SCRAPE: "scrape", RESEARCH: "research", RESUME: "resume", APPLY: "application"}
# What executes each stage, for "is X running?" messages.
RUNNER_FOR_STAGE = {
    SEARCH: "API server",
    SCRAPE: "scrape worker",
    RESEARCH: "research worker",
    RESUME: "resume worker",
    APPLY: "application worker",
}
STAGE_LABEL = {
    SEARCH: "Search",
    SCRAPE: "Scrape",
    RESEARCH: "Research",
    RESUME: "Resume",
    APPLY: "Apply",
}
_STATE_FOR_STATUS = {
    QUEUED: "queued",
    STARTED: "running",
    SUCCEEDED: "done",
    WARNING: "warning",
    FAILED: "failed",
}

# Plain-English explanations for common failures, checked in order against
# "<error_type> <error> <message>". First match wins.
_HINTS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), hint)
    for pattern, hint in (
        (r"AMQPConnectionError|:5672|, 5672",
         "RabbitMQ isn't reachable, so jobs can't move between stages. Start it (docker-compose up rabbitmq)."),
        (r"6379|redis.*connection|connection.*redis",
         "Redis isn't reachable. Live updates, caching and worker heartbeats need it running."),
        (r"asyncpg|could not connect to server|:5432|, 5432",
         "The database isn't reachable."),
        (r"Unsupported.*location|location.*(not supported|unsupported|invalid)",
         "Google doesn't recognise that location. Try a city and country, e.g. \"Bengaluru, India\", or \"Remote\"."),
        (r"serpapi.*\b401\b|\b401\b.*serpapi",
         "SerpAPI rejected the API key. Check SERPAPI_KEY in backend/.env."),
        (r"serpapi.*\b429\b|\b429\b.*serpapi",
         "SerpAPI rate limit or monthly quota reached."),
        (r"RateLimitError|429 Too Many Requests",
         "The AI provider is rate-limiting requests. Wait a minute and re-run, or use a smaller batch."),
        (r"Executable doesn't exist|playwright install",
         "Playwright's browser isn't installed. Run: playwright install chromium"),
        (r"Timeout \d+ms exceeded",
         "The page took too long to load (slow site, login wall or bot check). Re-running often works."),
        (r"TimeoutError|timed out|timeout",
         "A step took too long, usually a slow AI call or website. Re-running often works."),
        (r"\brate_limited\b",
         "Applications hit the rate limit (too many in a short time), even after waiting 20 minutes. "
         "Re-run this job later, or start fewer jobs at once."),
        (r"duplicate_in_progress",
         "This job is already being applied to by another worker."),
        (r"Invalid payload",
         "This stage got incomplete data from the previous one. Open the event input to see which fields are missing."),
        (r"Couldn't queue",
         "The job couldn't be handed to the next stage's queue."),
    )
)


def hint_for(*parts: str | None) -> str | None:
    """Best-effort plain-English explanation for an error, or None."""
    text = " ".join(p for p in parts if p)
    if not text:
        return None
    for pattern, hint in _HINTS:
        if pattern.search(text):
            return hint
    return None


def _get(event: Any, name: str) -> Any:
    if isinstance(event, Mapping):
        return event.get(name)
    return getattr(event, name, None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _latest(events: Iterable[Any]) -> Any | None:
    latest = None
    for event in events:
        if latest is None or _get(event, "created_at") >= _get(latest, "created_at"):
            latest = event
    return latest


def _format_wait(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "<1m"
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h {minutes % 60}m"


def stage_states(events: Iterable[Any], stages: Iterable[str] = JOB_STAGES) -> dict[str, dict[str, Any]]:
    """State of each stage from its most recent outcome event."""
    by_stage: dict[str, list[Any]] = defaultdict(list)
    for event in events:
        by_stage[_get(event, "stage")].append(event)

    result: dict[str, dict[str, Any]] = {}
    for stage in stages:
        stage_events = by_stage.get(stage, [])
        outcome = _latest(e for e in stage_events if _get(e, "status") != INFO)
        if outcome is None:
            result[stage] = {"state": "pending"}
            continue

        state = _STATE_FOR_STATUS.get(_get(outcome, "status"), "pending")
        started = _latest(e for e in stage_events if _get(e, "status") == STARTED)
        entry: dict[str, Any] = {
            "state": state,
            "message": _get(outcome, "message") or "",
            "error": _get(outcome, "error"),
            "started_at": _iso(_get(started, "created_at")) if started else None,
            "finished_at": _iso(_get(outcome, "created_at")) if state not in ("running", "queued") else None,
            "duration_ms": _get(outcome, "duration_ms"),
            "event_id": _get(outcome, "id"),
        }
        if state == "running" and started is not None:
            progress = _latest(
                e for e in stage_events
                if _get(e, "status") == INFO and _get(e, "created_at") >= _get(started, "created_at")
            )
            if progress is not None:
                entry["progress"] = _get(progress, "message")
                entry["progress_data"] = _get(progress, "data")
        result[stage] = entry
    return result


def job_summary(
    job_id: str,
    events: list[Any],
    now: datetime,
    label: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Where one job is: running / waiting / stalled / failed / needs_review / applied."""
    label = label or {}
    stages = stage_states(events)
    current = _latest(
        e for e in events if _get(e, "stage") in JOB_STAGES and _get(e, "status") != INFO
    )

    state, detail, current_stage, waiting_for, hint = "pending", "Not started", None, None, None
    if current is not None:
        current_stage = _get(current, "stage")
        status = _get(current, "status")
        name = STAGE_LABEL.get(current_stage, current_stage)
        if status == QUEUED:
            waited = now - _get(current, "created_at")
            waiting_for = WORKER_FOR_STAGE.get(current_stage)
            if waited > STALL_AFTER:
                state = "stalled"
                detail = f"Queued for {name} for {_format_wait(waited)} — is the {waiting_for} worker running?"
                hint = (
                    f"Check the {waiting_for} worker in the health bar above. If it's down, start it; "
                    "the job is still in the queue and will continue when it comes back."
                )
            else:
                state = "waiting"
                detail = f"Queued for {name} ({_format_wait(waited)})"
        elif status == STARTED:
            stage_activity = _latest(e for e in events if _get(e, "stage") == current_stage)
            silent_for = now - _get(stage_activity, "created_at")
            progress = stages[current_stage].get("progress")
            if silent_for > RUNNING_STALL_AFTER:
                runner = RUNNER_FOR_STAGE.get(current_stage, "worker")
                state = "stalled"
                detail = (
                    f"{name} started but has shown no progress for {_format_wait(silent_for)}"
                    + (f" (last step: {progress})" if progress else "")
                )
                hint = (
                    f"The {runner} probably crashed or restarted mid-job. Check it's running, "
                    "then re-run this job."
                )
            else:
                state = "running"
                detail = f"{name} running" + (f" · {progress}" if progress else "")
        elif status == FAILED:
            state = "failed"
            detail = f"Failed at {name}: {_get(current, 'error') or _get(current, 'message')}"
            hint = hint_for(_get(current, "error_type"), _get(current, "error"), _get(current, "message"))
        elif status == WARNING:
            state = "needs_review" if current_stage == RESUME else "warning"
            detail = _get(current, "message") or f"{name} finished with a warning"
        elif current_stage == APPLY:
            state, detail = "applied", "Applied"
        else:
            next_stage = NEXT_STAGE[current_stage]
            waited = now - _get(current, "created_at")
            waiting_for = WORKER_FOR_STAGE.get(next_stage)
            next_name = STAGE_LABEL[next_stage]
            if waited > STALL_AFTER:
                state = "stalled"
                hint = (
                    f"Check the {waiting_for} worker in the health bar above. If it's down, start it; "
                    "the job is still in the queue and will continue when it comes back."
                )
                detail = (
                    f"Stuck before {next_name} for {_format_wait(waited)} — "
                    f"is the {waiting_for} worker running?"
                )
            else:
                state = "waiting"
                detail = f"Queued for {next_name} ({_format_wait(waited)})"

    url = None
    for event in events:
        data = _get(event, "data") or {}
        if isinstance(data, Mapping):
            url = url or data.get("url") or (data.get("input") or {}).get("url")
            label = {
                "company_name": label.get("company_name") or data.get("company_name"),
                "role_title": label.get("role_title") or data.get("role_title"),
            }

    last = _latest(events)
    return {
        "job_id": job_id,
        "company_name": label.get("company_name"),
        "role_title": label.get("role_title"),
        "source_url": url,
        "state": state,
        "detail": detail,
        "hint": hint,
        "current_stage": current_stage,
        "waiting_for_worker": waiting_for,
        "updated_at": _iso(_get(last, "created_at")) if last else None,
        "stages": stages,
    }


def run_summary(
    run: Mapping[str, Any],
    events: list[Any],
    now: datetime,
    labels: Mapping[str, Mapping[str, Any]] | None = None,
    include_jobs: bool = True,
    result_counts: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Overall state of a run plus a summary of each of its jobs."""
    labels = labels or {}
    result_counts = dict(result_counts or {})
    by_job: dict[str, list[Any]] = defaultdict(list)
    run_level: list[Any] = []
    for event in events:
        job_id = _get(event, "job_id")
        (by_job[job_id] if job_id else run_level).append(event)

    jobs = [
        job_summary(job_id, job_events, now, labels.get(job_id))
        for job_id, job_events in by_job.items()
    ]
    jobs.sort(key=lambda j: j["updated_at"] or "", reverse=True)

    search = stage_states(run_level, (SEARCH,))[SEARCH]
    if search["state"] == "failed":
        search["hint"] = hint_for(search.get("error"), search.get("message"))
    elif search["state"] == "running":
        last_search = _latest(e for e in run_level if _get(e, "stage") == SEARCH)
        silent_for = now - _get(last_search, "created_at")
        if silent_for > RUNNING_STALL_AFTER:
            search["state"] = "warning"
            search["message"] = f"Search started but has shown no progress for {_format_wait(silent_for)}"
            search["hint"] = (
                "The API server probably restarted mid-search, which stops searches in progress. "
                "Start the search again."
            )
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job["state"]] = counts.get(job["state"], 0) + 1

    def has(*states: str) -> bool:
        return any(counts.get(state) for state in states)

    if search["state"] == "failed":
        status = "failed"
    elif search["state"] == "running" or has("running", "waiting"):
        status = "running"
    elif has("failed", "stalled", "needs_review", "warning") or search["state"] == "warning":
        status = "attention"
    elif not jobs and result_counts.get("new"):
        # Search finished; listings are waiting for the user to pick.
        status = "awaiting"
    else:
        status = "done"

    last = _latest(events)
    summary: dict[str, Any] = {
        "id": run.get("id"),
        "kind": run.get("kind"),
        "query": run.get("query"),
        "params": run.get("params"),
        "created_at": _iso(run.get("created_at")),
        "updated_at": _iso(_get(last, "created_at")) if last else _iso(run.get("created_at")),
        "status": status,
        "search": search,
        "job_count": len(jobs),
        "job_states": counts,
        "error_count": sum(1 for e in events if _get(e, "status") == FAILED),
        "result_counts": result_counts,
    }
    if include_jobs:
        summary["jobs"] = jobs
    return summary


__all__ = ["RUNNING_STALL_AFTER", "STALL_AFTER", "hint_for", "job_summary", "run_summary", "stage_states"]
