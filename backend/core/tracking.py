"""
Pipeline run tracking.

Every pipeline step writes a PipelineEvent row tagged with a ``run_id`` (one
search, or one manual action) and a ``job_id`` (one job). The Runs page reads
these rows to show where each job is and, when something breaks, the error
and stack trace, without digging through worker logs.

Recording never raises: a tracking failure is logged and the pipeline carries on.
"""
from __future__ import annotations

import asyncio
import logging
import time
import traceback as tb
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from core.redaction import redact

logger = logging.getLogger(__name__)

# Stages, in pipeline order. "search" and "scrape" belong to the run; the
# rest belong to a single job. The others are infrastructure.
SEARCH = "search"
SCRAPE = "scrape"
RESEARCH = "research"
RESUME = "resume"
APPLY = "apply"
GMAIL = "gmail"
QUEUE = "queue"
API = "api"
WORKER = "worker"
MANUAL = "manual"

JOB_STAGES: tuple[str, ...] = (SCRAPE, RESEARCH, RESUME, APPLY)

STARTED = "started"
SUCCEEDED = "succeeded"
FAILED = "failed"
WARNING = "warning"
INFO = "info"
# Handed to a queue, waiting for a worker to pick it up.
QUEUED = "queued"

# Payload keys that are huge or useless to a human reading the timeline.
_DROP_KEYS = {
    "screenshot_b64",
    "embedding",
    "resume_embedding",
    "jd_embedding",
    "resume_text",
}
_MAX_STRING = 2000
_MAX_ITEMS = 50
_MAX_DEPTH = 6
_MAX_ERROR = 4000
_MAX_TRACEBACK = 20000

_session_factory: Callable[[], Any] | None = None

# The stage the current task is inside, so progress messages can be
# attributed to it without threading run/job ids through every call.
_current_stage: ContextVar[tuple[str, str | None, str | None] | None] = ContextVar(
    "pipeline_stage", default=None
)


def set_session_factory(factory: Callable[[], Any] | None) -> None:
    """Override the DB session factory (used by tests)."""
    global _session_factory
    _session_factory = factory


def _sessions() -> Callable[[], Any]:
    if _session_factory is not None:
        return _session_factory
    from db.models import AsyncSessionLocal

    return AsyncSessionLocal


def sanitize(value: Any, depth: int = 0) -> Any:
    """Make a payload small and JSON-safe for storage in an event."""
    if depth > _MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        return {
            str(k): sanitize(v, depth + 1)
            for k, v in list(value.items())[:_MAX_ITEMS]
            if str(k) not in _DROP_KEYS
        }
    if isinstance(value, (list, tuple, set)):
        items = [sanitize(v, depth + 1) for v in list(value)[:_MAX_ITEMS]]
        if len(value) > _MAX_ITEMS:
            items.append(f"… {len(value) - _MAX_ITEMS} more")
        return items
    if isinstance(value, str):
        value = redact(value)
        if len(value) > _MAX_STRING:
            return value[:_MAX_STRING] + f"… ({len(value)} chars)"
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:_MAX_STRING]


def _format_error(error: BaseException | str | None) -> tuple[str | None, str | None, str | None]:
    if error is None:
        return None, None, None
    if isinstance(error, str):
        return None, redact(error)[:_MAX_ERROR], None
    trace = redact("".join(tb.format_exception(type(error), error, error.__traceback__)))
    return type(error).__name__, redact(str(error) or repr(error))[:_MAX_ERROR], trace[-_MAX_TRACEBACK:]


async def record_event(
    stage: str,
    status: str,
    *,
    run_id: str | None = None,
    job_id: str | None = None,
    message: str = "",
    error: BaseException | str | None = None,
    duration_ms: int | None = None,
    data: dict[str, Any] | None = None,
) -> str:
    """Persist one pipeline event and push it to live listeners. Never raises."""
    from db.models import PipelineEvent

    event_id = str(uuid4())
    error_type, error_text, trace = _format_error(error)
    created_at = datetime.now(UTC)
    row = PipelineEvent(
        id=event_id,
        run_id=str(run_id) if run_id else None,
        job_id=str(job_id) if job_id else None,
        stage=stage,
        status=status,
        message=redact(message)[:_MAX_ERROR],
        error_type=error_type,
        error=error_text,
        traceback=trace,
        duration_ms=duration_ms,
        data=sanitize(data) if data else None,
        created_at=created_at,
    )

    try:
        async with _sessions()() as session:
            session.add(row)
            await session.commit()
    except Exception:
        logger.warning("Failed to record pipeline event %s/%s", stage, status, exc_info=True)

    # Live update for the Runs page. Small on purpose: the page fetches details.
    try:
        from core.websocket import ws_manager

        await asyncio.wait_for(
            ws_manager.publish_event(
                "pipeline_event",
                id=event_id,
                run_id=row.run_id,
                job_id=row.job_id,
                stage=stage,
                status=status,
                message=row.message,
                error=error_text,
            ),
            timeout=2.0,
        )
    except Exception:
        logger.debug("Live publish of pipeline event failed", exc_info=True)

    return event_id


@dataclass
class StageTracker:
    """Lets the code inside ``track_stage`` set the final outcome."""

    status: str = SUCCEEDED
    message: str = ""
    error: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def succeed(self, message: str = "", **data: Any) -> None:
        self.status, self.message = SUCCEEDED, message
        self.data.update(data)

    def warn(self, message: str, **data: Any) -> None:
        self.status, self.message = WARNING, message
        self.data.update(data)

    def skip(self, message: str, **data: Any) -> None:
        """End without an outcome of its own (e.g. a duplicate delivery another worker is handling)."""
        self.status, self.message = INFO, message
        self.data.update(data)

    def fail(self, message: str, error: str | None = None, **data: Any) -> None:
        """Mark a failure that didn't raise (e.g. the agent returned success=False)."""
        self.status, self.message, self.error = FAILED, message, error or message
        self.data.update(data)


@asynccontextmanager
async def track_stage(
    stage: str,
    *,
    run_id: str | None = None,
    job_id: str | None = None,
    message: str = "",
    input: Any = None,
) -> AsyncIterator[StageTracker]:
    """
    Record ``started`` on entry, then ``succeeded``/``warning``/``failed`` on exit.

    An exception inside the block is recorded with its stack trace and re-raised.
    """
    tracker = StageTracker()
    await record_event(
        stage,
        STARTED,
        run_id=run_id,
        job_id=job_id,
        message=message or f"{stage.capitalize()} started",
        data={"input": input} if input is not None else None,
    )
    started = time.monotonic()
    token = _current_stage.set((stage, run_id, job_id))

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        yield tracker
    except asyncio.CancelledError:
        await record_event(
            stage, FAILED, run_id=run_id, job_id=job_id,
            message=f"{stage.capitalize()} was cancelled", duration_ms=elapsed(),
        )
        raise
    except Exception as exc:
        await record_event(
            stage, FAILED, run_id=run_id, job_id=job_id,
            message=f"{stage.capitalize()} failed: {type(exc).__name__}: {exc}"[:_MAX_ERROR],
            error=exc, duration_ms=elapsed(), data=tracker.data or None,
        )
        raise
    else:
        await record_event(
            stage, tracker.status, run_id=run_id, job_id=job_id,
            message=tracker.message or f"{stage.capitalize()} finished",
            error=tracker.error if tracker.status == FAILED else None,
            duration_ms=elapsed(), data=tracker.data or None,
        )
    finally:
        _current_stage.reset(token)


async def record_progress(message: str, step: int | None = None, total_steps: int | None = None) -> None:
    """Record an in-stage progress step for whatever stage this task is inside."""
    current = _current_stage.get()
    if current is None:
        return
    stage, run_id, job_id = current
    data = {"step": step, "total_steps": total_steps} if step is not None else None
    await record_event(stage, INFO, run_id=run_id, job_id=job_id, message=message, data=data)


async def start_run(
    run_id: str,
    *,
    kind: str = "search",
    query: str | None = None,
    params: dict[str, Any] | None = None,
) -> None:
    """Create the PipelineRun row. Never raises."""
    from db.models import PipelineRun

    try:
        async with _sessions()() as session:
            session.add(
                PipelineRun(
                    id=run_id,
                    kind=kind,
                    query=(query or "")[:512] or None,
                    params=sanitize(params) if params else None,
                    created_at=datetime.now(UTC),
                )
            )
            await session.commit()
    except Exception:
        logger.warning("Failed to record pipeline run %s", run_id, exc_info=True)


async def run_id_for_job(job_id: str, *, manual_action: str) -> str:
    """
    Run to attach a manual action on ``job_id`` to: the job's most recent run,
    so its timeline stays in one place. Creates a "manual" run if none exists.
    """
    from sqlalchemy import select

    from db.models import PipelineEvent

    try:
        async with _sessions()() as session:
            run_id = await session.scalar(
                select(PipelineEvent.run_id)
                .where(PipelineEvent.job_id == job_id, PipelineEvent.run_id.is_not(None))
                .order_by(PipelineEvent.created_at.desc())
                .limit(1)
            )
        if run_id:
            return str(run_id)
    except Exception:
        logger.warning("Failed to look up run for job %s", job_id, exc_info=True)

    run_id = str(uuid4())
    await start_run(run_id, kind="manual", query=manual_action, params={"job_id": job_id})
    return run_id


__all__ = [
    "API",
    "APPLY",
    "FAILED",
    "GMAIL",
    "INFO",
    "JOB_STAGES",
    "MANUAL",
    "QUEUED",
    "QUEUE",
    "RESEARCH",
    "RESUME",
    "SCRAPE",
    "SEARCH",
    "STARTED",
    "SUCCEEDED",
    "WARNING",
    "WORKER",
    "StageTracker",
    "record_event",
    "record_progress",
    "run_id_for_job",
    "sanitize",
    "set_session_factory",
    "start_run",
    "track_stage",
]
