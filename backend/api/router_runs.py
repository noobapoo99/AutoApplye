"""Run tracking API: pipeline runs, their jobs, event timelines and system health."""
from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import load_only

from core.health import system_health
from core.run_summary import hint_for, run_summary
from db import search_results
from db.models import AsyncSessionLocal, Job, PipelineEvent, PipelineRun

router = APIRouter(prefix="/api", tags=["runs"])

# Columns needed to work out state; skips the heavy traceback/data columns.
_SUMMARY_COLUMNS = (
    PipelineEvent.id,
    PipelineEvent.run_id,
    PipelineEvent.job_id,
    PipelineEvent.stage,
    PipelineEvent.status,
    PipelineEvent.message,
    PipelineEvent.error_type,
    PipelineEvent.error,
    PipelineEvent.duration_ms,
    PipelineEvent.created_at,
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _run_dict(run: PipelineRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "kind": run.kind,
        "query": run.query,
        "params": run.params,
        "created_at": run.created_at,
    }


def _event_dict(event: PipelineEvent, *, full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": event.id,
        "run_id": event.run_id,
        "job_id": event.job_id,
        "stage": event.stage,
        "status": event.status,
        "message": event.message,
        "error": event.error,
        "duration_ms": event.duration_ms,
        "created_at": _iso(event.created_at),
    }
    if full:
        out.update(
            {"error_type": event.error_type, "traceback": event.traceback, "data": event.data}
        )
    if event.status in ("failed", "warning"):
        out["hint"] = hint_for(out.get("error_type"), event.error, event.message)
    return out


async def _job_labels(session: Any, job_ids: set[str]) -> dict[str, dict[str, Any]]:
    if not job_ids:
        return {}
    jobs = await session.scalars(
        select(Job)
        .options(load_only(Job.id, Job.company_name, Job.role_title, Job.source_url))
        .where(Job.id.in_(job_ids))
    )
    return {
        job.id: {
            "company_name": job.company_name,
            "role_title": job.role_title,
            "source_url": job.source_url,
        }
        for job in jobs
    }


@router.get("/runs")
async def list_runs(limit: int = Query(30, ge=1, le=100)) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as session:
        runs = (
            await session.scalars(
                select(PipelineRun).order_by(PipelineRun.created_at.desc()).limit(limit)
            )
        ).all()
        if not runs:
            return []

        events = (
            await session.scalars(
                select(PipelineEvent)
                .options(load_only(*_SUMMARY_COLUMNS))
                .where(PipelineEvent.run_id.in_([r.id for r in runs]))
            )
        ).all()

    # Plain dicts of the loaded columns: touching an unloaded column (e.g. data)
    # on a detached row would try to lazy-load and fail.
    by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        by_run[event.run_id].append({col.key: getattr(event, col.key) for col in _SUMMARY_COLUMNS})

    counts = await search_results.result_counts([r.id for r in runs])
    now = datetime.now(UTC)
    return [
        run_summary(
            _run_dict(run), by_run.get(run.id, []), now,
            include_jobs=False, result_counts=counts.get(run.id),
        )
        for run in runs
    ]


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    async with AsyncSessionLocal() as session:
        run = await session.get(PipelineRun, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")

        events = (
            await session.scalars(
                select(PipelineEvent)
                .options(load_only(*_SUMMARY_COLUMNS, PipelineEvent.data))
                .where(PipelineEvent.run_id == run_id)
                .order_by(PipelineEvent.created_at)
            )
        ).all()
        labels = await _job_labels(session, {e.job_id for e in events if e.job_id})

    results = await search_results.list_results(run_id)
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
        # Jobs that never got a Job row (e.g. scrape failed) are labelled from the search preview.
        if result["job_id"] and result["job_id"] not in labels:
            labels[result["job_id"]] = {
                "company_name": result["company_name"],
                "role_title": result["role_title"],
                "source_url": result["url"],
            }
    summary = run_summary(_run_dict(run), list(events), datetime.now(UTC), labels, result_counts=counts)

    # Results started in an earlier search point at that search's run.
    here = {job["job_id"] for job in summary["jobs"]}
    elsewhere = {r["job_id"] for r in results if r["job_id"] and r["job_id"] not in here}
    other_runs: dict[str, str] = {}
    if elsewhere:
        async with AsyncSessionLocal() as session:
            rows = await session.execute(
                select(PipelineEvent.job_id, PipelineEvent.run_id)
                .where(PipelineEvent.job_id.in_(elsewhere), PipelineEvent.run_id.is_not(None))
                .order_by(PipelineEvent.created_at.desc())
            )
            for job_id, other_run in rows:
                other_runs.setdefault(job_id, other_run)
    for result in results:
        job_id = result["job_id"]
        result["job_run_id"] = run_id if job_id in here else other_runs.get(job_id)
    summary["results"] = results
    for job in summary["jobs"]:
        job["source_url"] = labels.get(job["job_id"], {}).get("source_url") or job["source_url"]
    summary["run_events"] = [_event_dict(e, full=False) for e in events if not e.job_id]
    return summary


@router.get("/events")
async def list_events(
    run_id: str | None = None,
    job_id: str | None = None,
    status: str | None = Query(None, description="Comma-separated, e.g. failed,warning"),
    stage: str | None = None,
    before: datetime | None = Query(None, description="Only events older than this (for paging)"),
    limit: int = Query(100, ge=1, le=500),
    order: str = Query("desc", pattern="^(asc|desc)$"),
) -> list[dict[str, Any]]:
    """Full events (with stack traces) for timelines and the errors feed."""
    query = select(PipelineEvent)
    if run_id:
        query = query.where(PipelineEvent.run_id == run_id)
    if job_id:
        query = query.where(PipelineEvent.job_id == job_id)
    if status:
        query = query.where(PipelineEvent.status.in_([s.strip() for s in status.split(",") if s.strip()]))
    if stage:
        query = query.where(PipelineEvent.stage == stage)
    if before:
        query = query.where(PipelineEvent.created_at < before)
    column = PipelineEvent.created_at
    query = query.order_by(column.asc() if order == "asc" else column.desc()).limit(limit)

    async with AsyncSessionLocal() as session:
        events = (await session.scalars(query)).all()
        labels = await _job_labels(session, {e.job_id for e in events if e.job_id})

    out = []
    for event in events:
        item = _event_dict(event, full=True)
        item["job"] = labels.get(event.job_id) if event.job_id else None
        out.append(item)
    return out


@router.get("/system/health")
async def get_system_health() -> dict[str, Any]:
    return await system_health()
