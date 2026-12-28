
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.execution_outbox import ExecutionOutbox


async def enqueue_execution_dispatch_event(
    db: AsyncSession,
    execution_id: UUID,
    dedupe_key: str,
) -> UUID:
    """
    Insert an execution dispatch event inside the caller's transaction.

    Does not commit. The execution row and outbox event must be committed
    together by the caller.
    """
    statement = (
        insert(ExecutionOutbox)
        .values(
            event_type="execution.dispatch_requested",
            aggregate_type="execution",
            aggregate_id=execution_id,
            dedupe_key=dedupe_key,
            payload={
                "execution_id": str(execution_id),
            },
            status="pending",
            attempts=0,
        )
        .on_conflict_do_nothing(
            index_elements=[ExecutionOutbox.dedupe_key],
        )
        .returning(ExecutionOutbox.id)
    )

    result = await db.execute(statement)
    outbox_id = result.scalar_one_or_none()

    if outbox_id is not None:
        return outbox_id

    existing = await db.execute(
        select(ExecutionOutbox.id).where(
            ExecutionOutbox.dedupe_key == dedupe_key,
        )
    )

    existing_id = existing.scalar_one_or_none()

    if existing_id is None:
        raise RuntimeError(
            f"Outbox event could not be created or retrieved: {dedupe_key}"
        )

    return existing_id
