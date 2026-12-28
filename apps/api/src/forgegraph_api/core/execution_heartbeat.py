
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import update

from forgegraph_api.models.execution import Execution

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 30


async def _heartbeat_loop(
    session_factory: Any,
    execution_id: UUID,
    claim_generation: int,
    owner_task: asyncio.Task[Any],
    interval_seconds: int,
) -> None:
    while not owner_task.done():
        await asyncio.sleep(interval_seconds)

        if owner_task.done():
            return

        try:
            async with session_factory() as db:
                result = await db.execute(
                    update(Execution)
                    .where(
                        Execution.id == execution_id,
                        Execution.status == "running",
                        Execution.claim_generation == claim_generation,
                    )
                    .values(
                        heartbeat_at=datetime.now(UTC),
                    )
                    .returning(Execution.id)
                )

                heartbeat_id = result.scalar_one_or_none()
                await db.commit()

            if heartbeat_id is None:
                logger.warning(
                    "EXECUTION HEARTBEAT LOST OWNERSHIP | "
                    "execution_id=%s claim_generation=%s",
                    execution_id,
                    claim_generation,
                )

                if not owner_task.done():
                    owner_task.cancel()

                return

        except asyncio.CancelledError:
            raise

        except Exception:
            logger.exception(
                "EXECUTION HEARTBEAT ERROR | "
                "execution_id=%s claim_generation=%s",
                execution_id,
                claim_generation,
            )

            # Do not let a worker continue indefinitely if it cannot
            # establish that it still owns the execution.
            if not owner_task.done():
                owner_task.cancel()

            return


@asynccontextmanager
async def execution_heartbeat(
    session_factory: Any,
    execution_id: UUID,
    claim_generation: int,
    interval_seconds: int = HEARTBEAT_INTERVAL_SECONDS,
):
    owner_task = asyncio.current_task()

    if owner_task is None:
        raise RuntimeError("Execution heartbeat requires an active task")

    heartbeat_task = asyncio.create_task(
        _heartbeat_loop(
            session_factory=session_factory,
            execution_id=execution_id,
            claim_generation=claim_generation,
            owner_task=owner_task,
            interval_seconds=interval_seconds,
        ),
        name=f"execution-heartbeat-{execution_id}-{claim_generation}",
    )

    try:
        yield
    finally:
        heartbeat_task.cancel()

        with suppress(asyncio.CancelledError):
            await heartbeat_task
