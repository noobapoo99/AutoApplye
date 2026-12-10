"""
Search results: listings a search found, waiting for the user to start or dismiss them.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from db.models import AsyncSessionLocal, Job, SearchResult

NEW = "new"
STARTED = "started"
DISMISSED = "dismissed"


def serialize(result: SearchResult) -> dict[str, Any]:
    return {
        "id": result.id,
        "run_id": result.run_id,
        "url": result.source_url,
        "title": result.title,
        "role_title": result.role_title,
        "company_name": result.company_name,
        "location": result.location,
        "snippet": result.snippet,
        "rank": result.rank,
        "status": result.status,
        "job_id": result.job_id,
        "created_at": result.created_at.isoformat() if result.created_at else None,
    }


async def save_search_results(run_id: str, listings: list[dict[str, Any]]) -> dict[str, int]:
    """
    Store a search's listings. Listings dismissed in an earlier search are
    left out; ones already started (here or as an older job) are stored as
    "started" and linked to that job.
    """
    if not listings:
        return {"saved": 0, "new": 0, "hidden_dismissed": 0, "already_started": 0}

    keys = [listing["url_key"] for listing in listings]
    urls = [listing["url"] for listing in listings]
    now = datetime.now(UTC)

    async with AsyncSessionLocal() as session:
        previous = (
            await session.scalars(
                select(SearchResult)
                .where(SearchResult.url_key.in_(keys))
                .order_by(SearchResult.updated_at.desc())
            )
        ).all()
        # Most recent decision per listing wins.
        latest: dict[str, SearchResult] = {}
        for row in previous:
            latest.setdefault(row.url_key, row)

        existing_jobs = {
            job.source_url: job.id
            for job in await session.scalars(select(Job).where(Job.source_url.in_(urls)))
        }

        counts = {"saved": 0, "new": 0, "hidden_dismissed": 0, "already_started": 0}
        for listing in listings:
            prior = latest.get(listing["url_key"])
            if prior is not None and prior.status == DISMISSED:
                counts["hidden_dismissed"] += 1
                continue

            job_id = prior.job_id if prior is not None and prior.status == STARTED else None
            job_id = job_id or existing_jobs.get(listing["url"])
            status = STARTED if job_id else NEW
            counts["already_started" if job_id else "new"] += 1
            counts["saved"] += 1

            session.add(
                SearchResult(
                    id=str(uuid4()),
                    run_id=run_id,
                    url_key=listing["url_key"],
                    source_url=listing["url"],
                    title=listing.get("title") or "",
                    role_title=listing.get("role_title"),
                    company_name=listing.get("company_name"),
                    location=listing.get("location"),
                    snippet=listing.get("snippet"),
                    rank=int(listing.get("rank") or 0),
                    status=status,
                    job_id=job_id,
                    created_at=now,
                    updated_at=now,
                )
            )
        await session.commit()
    return counts


async def list_results(run_id: str) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as session:
        rows = await session.scalars(
            select(SearchResult).where(SearchResult.run_id == run_id).order_by(SearchResult.rank)
        )
        return [serialize(row) for row in rows]


async def result_counts(run_ids: list[str]) -> dict[str, dict[str, int]]:
    """{run_id: {"new": n, "started": n, "dismissed": n}} for the given runs."""
    if not run_ids:
        return {}
    async with AsyncSessionLocal() as session:
        rows = await session.execute(
            select(SearchResult.run_id, SearchResult.status, func.count())
            .where(SearchResult.run_id.in_(run_ids))
            .group_by(SearchResult.run_id, SearchResult.status)
        )
        counts: dict[str, dict[str, int]] = {}
        for run_id, status, count in rows:
            counts.setdefault(run_id, {})[status] = count
        return counts


async def mark_started(run_id: str, result_ids: list[str]) -> list[dict[str, Any]]:
    """
    Mark results as started and give each a job id (kept on retry, so a job
    that failed to scrape is re-run under the same id). Dismissed results
    are skipped. Returns the started results.
    """
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as session:
        rows = (
            await session.scalars(
                select(SearchResult).where(
                    SearchResult.run_id == run_id,
                    SearchResult.id.in_(result_ids),
                    SearchResult.status != DISMISSED,
                )
            )
        ).all()
        for row in rows:
            row.status = STARTED
            row.job_id = row.job_id or str(uuid4())
            row.updated_at = now
        await session.commit()
        return [serialize(row) for row in sorted(rows, key=lambda r: r.rank)]


async def set_status(run_id: str, result_ids: list[str], *, from_status: str, to_status: str) -> int:
    """Move results between "new" and "dismissed". Returns how many changed."""
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as session:
        rows = (
            await session.scalars(
                select(SearchResult).where(
                    SearchResult.run_id == run_id,
                    SearchResult.id.in_(result_ids),
                    SearchResult.status == from_status,
                )
            )
        ).all()
        for row in rows:
            row.status = to_status
            row.updated_at = now
        await session.commit()
        return len(rows)


async def dismiss_job(job_id: str) -> int:
    """Dismiss the listing(s) a job came from, so later searches leave it out."""
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as session:
        rows = (await session.scalars(select(SearchResult).where(SearchResult.job_id == job_id))).all()
        for row in rows:
            row.status = DISMISSED
            row.updated_at = now
        await session.commit()
        return len(rows)


__all__ = [
    "dismiss_job",
    "DISMISSED",
    "NEW",
    "STARTED",
    "list_results",
    "mark_started",
    "result_counts",
    "save_search_results",
    "serialize",
    "set_status",
]
