
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from forgegraph_api.core.execution_logs import write_execution_log
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_attempt import ExecutionAttempt

logger = logging.getLogger(__name__)

# Shared by execution claims and startup sandbox reconciliation.
EXECUTION_COORDINATION_LOCK_ID = 7438219026115301001


@asynccontextmanager
async def execution_reconciliation_lock(
    engine: AsyncEngine,
) -> AsyncIterator[None]:
    """
    Hold a PostgreSQL session-level advisory lock during startup recovery
    and sandbox reconciliation.

    The dedicated connection must remain open for the entire critical section.
    """
    async with engine.connect() as connection:
        acquired = False

        try:
            await connection.execute(
                text("SELECT pg_advisory_lock(:lock_id)"),
                {"lock_id": EXECUTION_COORDINATION_LOCK_ID},
            )
            acquired = True

            logger.warning(
                "EXECUTION RECONCILIATION LOCK ACQUIRED | lock_id=%s",
                EXECUTION_COORDINATION_LOCK_ID,
            )

            yield

        finally:
            if acquired:
                try:
                    await connection.execute(
                        text("SELECT pg_advisory_unlock(:lock_id)"),
                        {"lock_id": EXECUTION_COORDINATION_LOCK_ID},
                    )

                    logger.warning(
                        "EXECUTION RECONCILIATION LOCK RELEASED | lock_id=%s",
                        EXECUTION_COORDINATION_LOCK_ID,
                    )

                except Exception:
                    # Never return a connection with an uncertain
                    # session-level advisory lock to the connection pool.
                    logger.exception(
                        "EXECUTION RECONCILIATION LOCK RELEASE FAILED"
                    )
                    await connection.invalidate()
                    raise


async def claim_execution(
    db: Any,
    execution_id: UUID,
) -> dict[str, Any]:
    """
    Atomically claim a queued execution.

    The transaction-level advisory lock coordinates worker claims with
    startup recovery and sandbox reconciliation.
    """
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"),
        {"lock_id": EXECUTION_COORDINATION_LOCK_ID},
    )

    now = datetime.now(UTC)

    result = await db.execute(
        update(Execution)
        .where(
            Execution.id == execution_id,
            Execution.status == "queued",
        )
        .values(
            status="running",
            started_at=now,
            heartbeat_at=now,
            completed_at=None,
            error_message=None,
            claim_generation=Execution.claim_generation + 1,
        )
        .returning(
            Execution.id,
            Execution.claim_generation,
        )
    )

    claimed = result.one_or_none()

    if claimed is not None:
        generation = claimed.claim_generation
        attempt_id = uuid4()

        attempt = ExecutionAttempt(
            id=attempt_id,
            execution_id=execution_id,
            claim_generation=generation,
            status="running",
            started_at=now,
        )
        db.add(attempt)

        await db.flush()

        await write_execution_log(
            db,
            execution_id=execution_id,
            level="info",
            event="execution.claimed",
            message="Execution claimed by worker",
            details={
                "status": "running",
                "claimed_at": now.isoformat(),
                "claim_generation": generation,
                "attempt_id": str(attempt_id),
            },
            commit=True,
        )

        logger.info(
            "EXECUTION CLAIMED | execution_id=%s "
            "claim_generation=%s attempt_id=%s",
            execution_id,
            generation,
            attempt_id,
        )

        return {
            "status": "claimed",
            "execution_id": str(execution_id),
            "claim_generation": generation,
            "attempt_id": str(attempt_id),
        }

    existing = await db.execute(
        select(
            Execution.status,
            Execution.claim_generation,
        ).where(
            Execution.id == execution_id,
        )
    )

    row = existing.one_or_none()

    if row is None:
        await db.rollback()

        logger.warning(
            "EXECUTION CLAIM NOT FOUND | execution_id=%s",
            execution_id,
        )

        return {
            "status": "not_found",
            "execution_id": str(execution_id),
        }

    current_status = row.status
    generation = row.claim_generation

    await write_execution_log(
        db,
        execution_id=execution_id,
        level="warning",
        event="execution.claim_skipped",
        message="Execution claim skipped",
        details={
            "current_status": current_status,
            "reason": "Execution is not queued",
            "claim_generation": generation,
        },
        commit=True,
    )

    logger.info(
        "EXECUTION CLAIM SKIPPED | execution_id=%s "
        "status=%s claim_generation=%s",
        execution_id,
        current_status,
        generation,
    )

    return {
        "status": "skipped",
        "execution_id": str(execution_id),
        "execution_status": current_status,
        "claim_generation": generation,
    }
