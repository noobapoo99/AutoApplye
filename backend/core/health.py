"""
System health: is each dependency reachable, and is each worker alive?

Workers write a heartbeat key to Redis every HEARTBEAT_INTERVAL_S. The API
reads them so the Runs page can say "resume worker is down" instead of jobs
silently piling up in a queue.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_S = 30
HEARTBEAT_TTL_S = 90
WORKER_TYPES = ("scrape", "research", "resume", "application", "gmail")
_CHECK_TIMEOUT_S = 3.0


def _heartbeat_key(worker_type: str) -> str:
    return f"worker:heartbeat:{worker_type}"


async def send_heartbeat(worker_type: str) -> None:
    from core.redis_client import get_redis_client

    await get_redis_client().set(
        _heartbeat_key(worker_type),
        datetime.now(UTC).isoformat(),
        ex=HEARTBEAT_TTL_S,
    )


async def heartbeat_loop(worker_type: str) -> None:
    """Run forever in a worker, refreshing its heartbeat. Never raises."""
    while True:
        try:
            await asyncio.wait_for(send_heartbeat(worker_type), timeout=_CHECK_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Heartbeat for %s worker failed: %s", worker_type, exc)
        await asyncio.sleep(HEARTBEAT_INTERVAL_S)


async def _check(name: str, coro: Any) -> dict[str, Any]:
    try:
        detail = await asyncio.wait_for(coro, timeout=_CHECK_TIMEOUT_S)
        return {"name": name, "ok": True, "detail": detail or "Reachable"}
    except TimeoutError:
        return {"name": name, "ok": False, "detail": f"No response within {_CHECK_TIMEOUT_S:.0f}s"}
    except Exception as exc:
        return {"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"[:500]}


async def _check_database() -> str:
    from sqlalchemy import text

    from db.models import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        await session.execute(text("SELECT 1"))
    return "Connected"


async def _check_redis() -> str:
    from core.redis_client import get_redis_client

    await get_redis_client().ping()
    return "Connected"


async def _check_rabbitmq() -> str:
    from core.queue import queue_manager

    await queue_manager.connect()
    return "Connected"


async def _worker_statuses(redis_ok: bool) -> list[dict[str, Any]]:
    if not redis_ok:
        return [
            {"name": w, "ok": False, "last_seen": None, "detail": "Unknown — Redis is unreachable"}
            for w in WORKER_TYPES
        ]

    from core.redis_client import get_redis_client

    client = get_redis_client()
    values = await asyncio.wait_for(
        client.mget([_heartbeat_key(w) for w in WORKER_TYPES]), timeout=_CHECK_TIMEOUT_S
    )
    statuses = []
    for worker, last_seen in zip(WORKER_TYPES, values, strict=True):
        statuses.append(
            {
                "name": worker,
                "ok": bool(last_seen),
                "last_seen": last_seen,
                "detail": "Alive" if last_seen else f"No heartbeat in the last {HEARTBEAT_TTL_S}s",
            }
        )
    return statuses


async def system_health() -> dict[str, Any]:
    database, redis, rabbitmq = await asyncio.gather(
        _check("database", _check_database()),
        _check("redis", _check_redis()),
        _check("rabbitmq", _check_rabbitmq()),
    )
    try:
        workers = await _worker_statuses(redis["ok"])
    except Exception as exc:
        workers = [
            {"name": w, "ok": False, "last_seen": None, "detail": f"Check failed: {exc}"}
            for w in WORKER_TYPES
        ]

    services = [{"name": "api", "ok": True, "detail": "Responding"}, database, redis, rabbitmq]
    return {
        "ok": all(s["ok"] for s in services) and all(w["ok"] for w in workers),
        "checked_at": datetime.now(UTC).isoformat(),
        "services": services,
        "workers": workers,
    }


__all__ = ["WORKER_TYPES", "heartbeat_loop", "send_heartbeat", "system_health"]
