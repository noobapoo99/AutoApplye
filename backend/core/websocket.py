import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self) -> None:
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket) -> None:
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        """Broadcasts a JSON message to all currently connected WebSockets in this process."""
        dead_connections: list[WebSocket] = []
        for ws in list(self.active):
            try:
                await ws.send_json(message)
            except Exception:
                dead_connections.append(ws)

        for ws in dead_connections:
            self.disconnect(ws)

    async def publish_event(self, event_type: str, **kwargs: Any) -> None:
        """
        Publishes an event to Redis Pub/Sub.
        This is used by workers to send events to the API process.
        """
        from core.redis_client import get_redis_client

        payload = {
            "event": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            **kwargs,
        }
        try:
            client = get_redis_client()
            await client.publish("agent_events", json.dumps(payload, default=str))
        except Exception as exc:
            logger.error("Failed to publish event to Redis: %s", exc)

        if event_type == "agent_progress" and kwargs.get("message"):
            # Also keep progress steps on the run timeline (Runs page).
            from core.tracking import record_progress

            await record_progress(
                str(kwargs["message"]),
                step=kwargs.get("step"),
                total_steps=kwargs.get("total_steps"),
            )


ws_manager = ConnectionManager()


def event_payload(event_type: str, **kwargs: Any) -> dict[str, Any]:
    return {
        "event": event_type,
        "timestamp": datetime.now(UTC).isoformat(),
        **kwargs,
    }


REDIS_RETRY_INITIAL_S = 1.0
REDIS_RETRY_MAX_S = 30.0


async def redis_event_listener() -> None:
    """
    Subscribes to the 'agent_events' Redis channel and broadcasts
    every message received to all connected WebSockets.
    Should be run as a background task in the API lifespan.

    Reconnects with exponential backoff if the Redis connection drops,
    so live logs recover without restarting the API.
    """
    from core.redis_client import get_redis_client

    delay = REDIS_RETRY_INITIAL_S
    while True:
        pubsub = None
        try:
            client = get_redis_client()
            pubsub = client.pubsub()
            await pubsub.subscribe("agent_events")
            logger.info("Subscribed to Redis 'agent_events' channel")
            delay = REDIS_RETRY_INITIAL_S

            async for message in pubsub.listen():
                if message["type"] != "message":
                    continue
                try:
                    data = json.loads(message["data"])
                    await ws_manager.broadcast(data)
                except Exception as exc:
                    logger.warning("Failed to decode or broadcast Redis event: %s", exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "Redis event listener error: %s — reconnecting in %.0fs", exc, delay
            )
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe("agent_events")
                    await pubsub.aclose()
                except Exception:
                    pass

        await asyncio.sleep(delay)
        delay = min(delay * 2, REDIS_RETRY_MAX_S)
