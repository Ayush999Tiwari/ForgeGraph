import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.execution_outbox import ExecutionOutbox

logger = logging.getLogger(__name__)

OUTBOX_BATCH_SIZE = 20
OUTBOX_POLL_INTERVAL_SECONDS = 2
OUTBOX_LEASE_SECONDS = 60
OUTBOX_MAX_ATTEMPTS = 10
OUTBOX_RETRY_BASE_SECONDS = 2
OUTBOX_RETRY_MAX_SECONDS = 300


class PermanentOutboxError(ValueError):
    """An outbox event that cannot succeed through retrying."""


def _retry_delay(attempts: int) -> int:
    return min(
        OUTBOX_RETRY_BASE_SECONDS * (2 ** max(0, attempts - 1)),
        OUTBOX_RETRY_MAX_SECONDS,
    )


def _get_execution_id(payload: dict[str, Any]) -> UUID:
    raw_execution_id = payload.get("execution_id")

    if not raw_execution_id:
        raise PermanentOutboxError("Missing execution_id in outbox payload.")

    try:
        return UUID(str(raw_execution_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise PermanentOutboxError("Invalid execution_id in outbox payload.") from exc


async def dispatch_outbox_batch(
    redis: Any,
    session_factory: Callable[[], AsyncSession],
    *,
    worker_id: str,
    batch_size: int = OUTBOX_BATCH_SIZE,
) -> int:
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero.")

    now = datetime.now(UTC)
    lease_expired_before = now - timedelta(seconds=OUTBOX_LEASE_SECONDS)

    async with session_factory() as session:
        await session.execute(
            update(ExecutionOutbox)
            .where(
                ExecutionOutbox.status == "processing",
                ExecutionOutbox.locked_at.is_not(None),
                ExecutionOutbox.locked_at < lease_expired_before,
            )
            .values(
                status="pending",
                locked_at=None,
                locked_by=None,
                available_at=now,
                last_error="Dispatcher lease expired.",
            )
        )

        result = await session.execute(
            select(ExecutionOutbox)
            .where(
                ExecutionOutbox.status == "pending",
                ExecutionOutbox.available_at <= now,
            )
            .order_by(
                ExecutionOutbox.created_at.asc(),
                ExecutionOutbox.id.asc(),
            )
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )

        rows = list(result.scalars().all())
        claimed_events = []

        for event in rows:
            event.status = "processing"
            event.attempts += 1
            event.locked_at = now
            event.locked_by = worker_id

            claimed_events.append(
                {
                    "id": event.id,
                    "event_type": event.event_type,
                    "payload": dict(event.payload or {}),
                    "attempts": event.attempts,
                }
            )

        await session.commit()

    dispatched_count = 0

    for event in claimed_events:
        event_id = event["id"]
        attempts = event["attempts"]

        try:
            if event["event_type"] != "execution.dispatch_requested":
                raise PermanentOutboxError(
                    f"Unsupported outbox event type: {event['event_type']}"
                )

            execution_id = _get_execution_id(event["payload"])
            job_id = f"outbox:{event_id}"

            # Deterministic job ID makes retries use the same ARQ identity.
            await redis.enqueue_job(
                "run_execution",
                str(execution_id),
                _job_id=job_id,
            )

            async with session_factory() as session:
                result = await session.execute(
                    update(ExecutionOutbox)
                    .where(
                        ExecutionOutbox.id == event_id,
                        ExecutionOutbox.status == "processing",
                        ExecutionOutbox.locked_by == worker_id,
                        ExecutionOutbox.attempts == attempts,
                    )
                    .values(
                        status="published",
                        published_at=datetime.now(UTC),
                        locked_at=None,
                        locked_by=None,
                        last_error=None,
                    )
                )
                await session.commit()

            if result.rowcount == 1:
                dispatched_count += 1

                logger.info(
                    "OUTBOX EVENT PUBLISHED | event_id=%s "
                    "| execution_id=%s | job_id=%s | worker_id=%s",
                    event_id,
                    execution_id,
                    job_id,
                    worker_id,
                )
            else:
                logger.warning(
                    "OUTBOX ACKNOWLEDGEMENT SKIPPED: CLAIM LOST "
                    "| event_id=%s | attempts=%s | worker_id=%s",
                    event_id,
                    attempts,
                    worker_id,
                )

        except Exception as exc:
            is_permanent = isinstance(exc, PermanentOutboxError)
            is_dead = is_permanent or attempts >= OUTBOX_MAX_ATTEMPTS

            logger.exception(
                "OUTBOX DISPATCH FAILED | event_id=%s | permanent=%s | worker_id=%s",
                event_id,
                is_permanent,
                worker_id,
            )

            failure_time = datetime.now(UTC)

            values: dict[str, Any] = {
                "status": "dead" if is_dead else "pending",
                "locked_at": None,
                "locked_by": None,
                "last_error": (f"{type(exc).__name__}: {str(exc)[:1900]}"),
            }

            if not is_dead:
                values["available_at"] = failure_time + timedelta(
                    seconds=_retry_delay(attempts)
                )

            async with session_factory() as session:
                result = await session.execute(
                    update(ExecutionOutbox)
                    .where(
                        ExecutionOutbox.id == event_id,
                        ExecutionOutbox.status == "processing",
                        ExecutionOutbox.locked_by == worker_id,
                        ExecutionOutbox.attempts == attempts,
                    )
                    .values(**values)
                )
                await session.commit()

            if result.rowcount == 0:
                logger.warning(
                    "OUTBOX FAILURE UPDATE SKIPPED: CLAIM LOST "
                    "| event_id=%s | attempts=%s",
                    event_id,
                    attempts,
                )

            elif is_dead:
                logger.error(
                    "OUTBOX EVENT DEAD-LETTERED | event_id=%s "
                    "| attempts=%s | permanent=%s",
                    event_id,
                    attempts,
                    is_permanent,
                )

    return dispatched_count


async def outbox_dispatcher_loop(
    redis: Any,
    session_factory: Callable[[], AsyncSession],
    *,
    worker_id: str,
) -> None:
    logger.warning(
        "OUTBOX DISPATCHER STARTED | worker_id=%s",
        worker_id,
    )

    while True:
        try:
            dispatched = await dispatch_outbox_batch(
                redis,
                session_factory,
                worker_id=worker_id,
            )

            if dispatched == 0:
                await asyncio.sleep(OUTBOX_POLL_INTERVAL_SECONDS)

        except asyncio.CancelledError:
            logger.warning(
                "OUTBOX DISPATCHER STOPPING | worker_id=%s",
                worker_id,
            )
            raise

        except Exception:
            logger.exception(
                "OUTBOX DISPATCHER LOOP FAILED | worker_id=%s",
                worker_id,
            )
            await asyncio.sleep(OUTBOX_POLL_INTERVAL_SECONDS)
