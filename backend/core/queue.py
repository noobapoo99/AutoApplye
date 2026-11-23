from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

JD_SCRAPE = "jd.scrape"
JD_RAW = "jd.raw"
JD_ENRICHED = "jd.enriched"
JD_READY = "jd.ready"
# Not published to any more: flagged jobs are read from the database
# (Flagged page). Kept so existing deployments' queue declarations match.
JD_FLAGGED = "jd.flagged"
DLQ_EMAIL = "dlq.email"
DLQ_APPLICATION = "dlq.application"
DLQ_RESEARCH = "dlq.research"
DLQ_SCRAPE = "dlq.scrape"
EXCHANGE_NAME = "jd.exchange"

PRIMARY_QUEUES = {
    JD_SCRAPE,
    JD_RAW,
    JD_ENRICHED,
    JD_READY,
    JD_FLAGGED,
}
DLQ_QUEUES = {
    DLQ_EMAIL,
    DLQ_APPLICATION,
    DLQ_RESEARCH,
    DLQ_SCRAPE,
}
ALL_QUEUES = PRIMARY_QUEUES | DLQ_QUEUES
PRIMARY_TO_DLQ = {
    JD_SCRAPE: DLQ_SCRAPE,
    JD_RAW: DLQ_RESEARCH,
    JD_ENRICHED: DLQ_RESEARCH,
    JD_READY: DLQ_APPLICATION,
    JD_FLAGGED: DLQ_APPLICATION,
}

QUEUES = {
    "JD_SCRAPE": JD_SCRAPE,
    "JD_RAW": JD_RAW,
    "JD_ENRICHED": JD_ENRICHED,
    "JD_READY": JD_READY,
    "JD_FLAGGED": JD_FLAGGED,
    "DLQ_EMAIL": DLQ_EMAIL,
    "DLQ_APPLICATION": DLQ_APPLICATION,
    "DLQ_RESEARCH": DLQ_RESEARCH,
    "DLQ_SCRAPE": DLQ_SCRAPE,
}


class QueueManager:
    def __init__(self) -> None:
        self._connection: Any | None = None
        self._channel: Any | None = None
        self._exchange: Any | None = None
        self._queues: dict[str, Any] = {}

    async def connect(self) -> None:
        if (
            self._connection is not None
            and not self._connection.is_closed
            and self._channel is not None
            and not self._channel.is_closed
            and self._exchange is not None
            and len(self._queues) == len(ALL_QUEUES)
        ):
            return

        if self._channel is not None and not self._channel.is_closed:
            await self._channel.close()
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()

        import aio_pika

        self._connection = await aio_pika.connect_robust(settings.rabbitmq_url)
        self._channel = await self._connection.channel()
        self._exchange = await self._channel.declare_exchange(
            EXCHANGE_NAME,
            type="topic",
            durable=True,
        )
        self._queues = {}

        for queue_name in sorted(ALL_QUEUES):
            arguments: dict[str, Any] | None = None
            if queue_name in PRIMARY_TO_DLQ:
                arguments = {
                    "x-dead-letter-exchange": EXCHANGE_NAME,
                    "x-dead-letter-routing-key": PRIMARY_TO_DLQ[queue_name],
                }

            queue = await self._channel.declare_queue(
                queue_name,
                durable=True,
                arguments=arguments,
            )
            # Bind to both exact key and wildcard so messages with routing keys
            # like "jd.raw.new" actually reach the "jd.raw" queue.
            await queue.bind(self._exchange, routing_key=queue_name)
            await queue.bind(self._exchange, routing_key=f"{queue_name}.*")
            await queue.bind(self._exchange, routing_key=f"{queue_name}.#")
            self._queues[queue_name] = queue

    async def publish(
        self,
        queue_key: str,
        payload: Any,
        routing_key: str,
    ) -> None:
        self._validate_queue_key(queue_key)
        await self.connect()

        import aio_pika

        message = aio_pika.Message(
            body=json.dumps(payload, default=str).encode("utf-8"),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        await self._exchange.publish(message, routing_key=routing_key)

    async def publish_to_dlq(self, queue_key: str, payload: Any, reason: str) -> None:
        dlq_key = self._resolve_dlq_key(queue_key)
        envelope = {
            "failed_queue": queue_key,
            "reason": reason,
            "payload": payload,
            "failed_at": datetime.now(UTC).isoformat(),
        }
        await self.publish(dlq_key, envelope, routing_key=dlq_key)

    async def consume(
        self,
        queue_key: str,
        handler: Callable[[Any], Awaitable[None]],
        prefetch: int | None = None,
    ) -> str:
        """
        Consume ``queue_key``. ``prefetch`` caps how many messages this
        consumer handles at once (e.g. browser sessions for scraping);
        None keeps RabbitMQ's default (no limit).
        """
        self._validate_queue_key(queue_key)
        await self.connect()
        if prefetch:
            await self._channel.set_qos(prefetch_count=prefetch)
        queue = self._queues[queue_key]

        async def _callback(message: Any) -> None:
            try:
                payload = json.loads(message.body.decode("utf-8"))
            except Exception as exc:
                logger.exception("Failed to decode message from %s", queue_key)
                await message.ack()
                await self.publish_to_dlq(
                    queue_key,
                    {"raw_body": message.body.decode("utf-8", errors="replace")},
                    f"json_decode_error: {exc}",
                )
                return

            logger.info("Message received from queue: %s", queue_key)
            try:
                await handler(payload)
                await message.ack()
            except Exception as exc:
                logger.exception("Handler failed for queue %s", queue_key)
                await message.ack()
                dlq_key = self._resolve_dlq_key(queue_key)
                try:
                    await self.publish_to_dlq(queue_key, payload, f"handler_error: {exc}")
                    outcome = f"Moved message from {queue_key} to dead-letter queue {dlq_key}"
                except Exception as dlq_exc:
                    logger.exception("Failed to dead-letter message from %s", queue_key)
                    outcome = f"Message from {queue_key} was dropped: dead-lettering failed ({dlq_exc})"

                from core.tracking import QUEUE, WARNING, record_event

                payload_dict = payload if isinstance(payload, dict) else {}
                await record_event(
                    QUEUE,
                    WARNING,
                    run_id=payload_dict.get("run_id"),
                    job_id=payload_dict.get("job_id"),
                    message=outcome,
                    data={"queue": queue_key, "dead_letter_queue": dlq_key, "reason": str(exc)[:500]},
                )

        return await queue.consume(_callback)

    async def close(self) -> None:
        if self._channel is not None and not self._channel.is_closed:
            await self._channel.close()
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()

        self._connection = None
        self._channel = None
        self._exchange = None
        self._queues = {}

    def _validate_queue_key(self, queue_key: str) -> None:
        if queue_key not in ALL_QUEUES:
            raise ValueError(f"Unknown queue key: {queue_key}")

    def _resolve_dlq_key(self, queue_key: str) -> str:
        self._validate_queue_key(queue_key)
        if queue_key in DLQ_QUEUES:
            return queue_key
        return PRIMARY_TO_DLQ[queue_key]


queue_manager = QueueManager()


__all__ = [
    "DLQ_SCRAPE",
    "JD_SCRAPE",
    "DLQ_APPLICATION",
    "DLQ_EMAIL",
    "DLQ_RESEARCH",
    "EXCHANGE_NAME",
    "JD_ENRICHED",
    "JD_FLAGGED",
    "JD_RAW",
    "JD_READY",
    "QueueManager",
    "queue_manager",
    "QUEUES",
]
