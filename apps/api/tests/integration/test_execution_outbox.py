
from uuid import uuid4

from sqlalchemy import select

from forgegraph_api.core.execution_outbox import (
    enqueue_execution_dispatch_event,
)
from forgegraph_api.models.execution_outbox import ExecutionOutbox


async def test_enqueue_creates_pending_dispatch_event(db_session):
    execution_id = uuid4()
    dedupe_key = f"test:initial:{execution_id}"

    outbox_id = await enqueue_execution_dispatch_event(
        db_session,
        execution_id,
        dedupe_key,
    )

    event = await db_session.get(ExecutionOutbox, outbox_id)

    assert event is not None
    assert event.event_type == "execution.dispatch_requested"
    assert event.aggregate_type == "execution"
    assert event.aggregate_id == execution_id
    assert event.dedupe_key == dedupe_key
    assert event.payload == {"execution_id": str(execution_id)}
    assert event.status == "pending"
    assert event.attempts == 0


async def test_enqueue_is_idempotent_for_same_dedupe_key(db_session):
    execution_id = uuid4()
    dedupe_key = f"test:duplicate:{execution_id}"

    first_id = await enqueue_execution_dispatch_event(
        db_session,
        execution_id,
        dedupe_key,
    )

    second_id = await enqueue_execution_dispatch_event(
        db_session,
        execution_id,
        dedupe_key,
    )

    assert first_id == second_id

    result = await db_session.execute(
        select(ExecutionOutbox).where(
            ExecutionOutbox.dedupe_key == dedupe_key,
        )
    )

    events = result.scalars().all()

    assert len(events) == 1


async def test_enqueue_respects_transaction_rollback(db_session):
    execution_id = uuid4()
    dedupe_key = f"test:rollback:{execution_id}"

    outbox_id = await enqueue_execution_dispatch_event(
        db_session,
        execution_id,
        dedupe_key,
    )

    # Roll back the transaction containing the outbox insert.
    await db_session.rollback()

    result = await db_session.execute(
        select(ExecutionOutbox.id).where(
            ExecutionOutbox.id == outbox_id,
        )
    )

    assert result.scalar_one_or_none() is None
