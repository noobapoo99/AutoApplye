"""
Assisted apply: for jobs the bot can't submit alone (sign-in walls).

The Flagged page queues a job here; the helper running on the user's Mac
(`make assist`, backend/tools/assisted_apply.py) picks it up, opens a visible
browser where the user signs in, fills the form, and stops before Submit. The
user submits; the helper reports back and the job is marked applied.

The helper talks to the API only (it doesn't need Redis or the database).
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import selectinload

from core.redis_client import get_redis_client
from core.tracking import APPLY, FAILED, INFO, SUCCEEDED, WARNING, record_event, run_id_for_job
from db.models import Application, ApplicationStatus, AsyncSessionLocal

router = APIRouter(prefix="/api", tags=["assist"])
logger = logging.getLogger(__name__)

QUEUE_KEY = "assist:queue"
# Set by the helper each time it asks for work; gone a few seconds after it stops.
HELPER_KEY = "assist:helper"
HELPER_ALIVE_SECONDS = 15


async def _application(application_id: str) -> Application:
    async with AsyncSessionLocal() as session:
        application = await session.get(
            Application, application_id, options=[selectinload(Application.job)]
        )
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return application


@router.post("/applications/{application_id}/assist")
async def request_assist(application_id: str) -> dict[str, Any]:
    """Queue a job for assisted apply on the user's Mac."""
    application = await _application(application_id)
    job = application.job
    apply_url = (job.external_apply_url or job.source_url) if job else None
    if not apply_url:
        raise HTTPException(status_code=409, detail="This job has no apply page to open.")
    item = {
        "application_id": application.id,
        "job_id": application.job_id,
        "company_name": application.company_name,
        "role_title": application.role_title,
        "apply_url": apply_url,
        "resume_version_id": application.resume_version_id,
    }
    redis = get_redis_client()
    await redis.rpush(QUEUE_KEY, json.dumps(item))
    helper_running = bool(await redis.exists(HELPER_KEY))
    run_id = await run_id_for_job(application.job_id, manual_action="assisted apply")
    await record_event(
        APPLY, INFO, run_id=run_id, job_id=application.job_id,
        message="Assisted apply requested"
        + ("" if helper_running else " (start the helper on your Mac: make assist)"),
    )
    return {"queued": True, "helper_running": helper_running}


@router.get("/assist/next")
async def next_assist() -> dict[str, Any]:
    """For the helper: the next queued job, or {"item": null}. Also marks the helper alive."""
    redis = get_redis_client()
    await redis.set(HELPER_KEY, "1", ex=HELPER_ALIVE_SECONDS)
    raw = await redis.lpop(QUEUE_KEY)
    return {"item": json.loads(raw) if raw else None}


@router.get("/assist/status")
async def assist_status() -> dict[str, Any]:
    redis = get_redis_client()
    return {
        "helper_running": bool(await redis.exists(HELPER_KEY)),
        "queued": int(await redis.llen(QUEUE_KEY)),
    }


class AssistProgress(BaseModel):
    message: str
    # info: a step; applied: the user submitted; failed/warning: it stopped.
    status: str = "info"


_EVENT_STATUS = {"info": INFO, "applied": SUCCEEDED, "failed": FAILED, "warning": WARNING}


@router.post("/assist/{application_id}/progress")
async def assist_progress(application_id: str, progress: AssistProgress) -> dict[str, str]:
    """For the helper: what it's doing, shown on the job's Runs timeline."""
    if progress.status not in _EVENT_STATUS:
        raise HTTPException(status_code=422, detail=f"Unknown status '{progress.status}'")
    application = await _application(application_id)
    if progress.status == "applied":
        async with AsyncSessionLocal() as session:
            app_row = await session.get(Application, application_id, options=[selectinload(Application.job)])
            app_row.status = ApplicationStatus.applied
            if app_row.job is not None:
                app_row.job.status = ApplicationStatus.applied
            await session.commit()
    run_id = await run_id_for_job(application.job_id, manual_action="assisted apply")
    await record_event(
        APPLY, _EVENT_STATUS[progress.status], run_id=run_id, job_id=application.job_id,
        message=f"Assisted apply: {progress.message}",
    )
    return {"status": "ok"}
