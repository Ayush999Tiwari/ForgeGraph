import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.core.execution_logs import write_execution_log
from forgegraph_api.core.execution_outbox import (
    enqueue_execution_dispatch_event,
)
from forgegraph_api.models.execution import Execution

logger = logging.getLogger(__name__)

RECOVERY_GRACE_SECONDS = 120


async def recover_stale_executions(
    redis: Any,
    session_factory: Callable[[], AsyncSession],
    *,
    timeout_seconds: int,
    worker_id: str | None = None,
) -> int:
    """
    Recover executions abandoned by crashed workers.

    Atomically transitions running -> queued and creates a durable
    outbox dispatch event in the same database transaction.

    Redis delivery is handled separately by the outbox dispatcher.
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be greater than zero")

    now = datetime.now(UTC)
    stale_before = now - timedelta(
        seconds=timeout_seconds + RECOVERY_GRACE_SECONDS
    )

    last_activity = func.coalesce(
        Execution.heartbeat_at,
        Execution.started_at,
    )

    logger.warning(
        "EXECUTION RECOVERY STARTED | worker_id=%s | timeout=%s | grace=%s",
        worker_id,
        timeout_seconds,
        RECOVERY_GRACE_SECONDS,
    )

    recovered_count = 0

    async with session_factory() as session:
        candidates = (
            await session.execute(
                select(
                    Execution.id,
                    Execution.claim_generation,
                    Execution.started_at,
                    Execution.heartbeat_at,
                ).where(
                    Execution.status == "running",
                    Execution.started_at.is_not(None),
                    last_activity < stale_before,
                )
            )
        ).all()

        logger.warning(
            "EXECUTION RECOVERY SCAN | worker_id=%s | stale_candidates=%s",
            worker_id,
            len(candidates),
        )

        for candidate in candidates:
            execution_id = candidate.id
            previous_generation = candidate.claim_generation
            previous_activity = (
                candidate.heartbeat_at or candidate.started_at
            )

            result = await session.execute(
                update(Execution)
                .where(
                    Execution.id == execution_id,
                    Execution.status == "running",
                    Execution.claim_generation == previous_generation,
                    Execution.started_at.is_not(None),
                    last_activity < stale_before,
                )
                .values(
                    status="queued",
                    started_at=None,
                    heartbeat_at=None,
                    completed_at=None,
                    error_message=None,
                    updated_at=now,
                )
                .returning(Execution.id)
            )

            recovered_id = result.scalar_one_or_none()

            if recovered_id is None:
                continue

            stale_age_seconds = max(
                0,
                int((now - previous_activity).total_seconds()),
            )

            recovery_reason = (
                "stale_heartbeat"
                if candidate.heartbeat_at is not None
                else "stale_started_at"
            )

            details = {
                "recovered_at": now.isoformat(),
                "stale_before": stale_before.isoformat(),
                "stale_age_seconds": stale_age_seconds,
                "timeout_seconds": timeout_seconds,
                "grace_seconds": RECOVERY_GRACE_SECONDS,
                "recovery_reason": recovery_reason,
                "previous_claim_generation": previous_generation,
                "recovery_worker_id": worker_id,
            }

            # Generation-specific dedupe key:
            # one recovery dispatch event per abandoned generation.
            await enqueue_execution_dispatch_event(
                session,
                recovered_id,
                dedupe_key=(
                    f"execution:{recovered_id}:"
                    f"recovery:{previous_generation}"
                ),
            )

            await write_execution_log(
                session,
                recovered_id,
                "execution.recovered",
                "Execution recovered after its worker stopped responding.",
                level="WARNING",
                details=details,
            )

            recovered_count += 1

        # Execution state, outbox events and recovery logs commit together.
        await session.commit()

    logger.warning(
        "EXECUTION RECOVERY FINISHED "
        "| worker_id=%s | recovered=%s | outbox_events_created=%s",
        worker_id,
        recovered_count,
        recovered_count,
    )

    return recovered_count