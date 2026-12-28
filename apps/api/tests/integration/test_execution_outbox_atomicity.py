
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from forgegraph_api.core.execution_recovery import (
    RECOVERY_GRACE_SECONDS,
    recover_stale_executions,
)
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_log import ExecutionLog
from forgegraph_api.models.execution_outbox import ExecutionOutbox
from forgegraph_api.models.user import User
from forgegraph_api.schemas.execution import ExecutionCreate
from forgegraph_api.v1.endpoints import executions as executions_endpoint


async def create_owner_and_conversation(session):
    user = User(
        id=uuid4(),
        email=f"{uuid4()}@forgegraph-test.local",
        password_hash="integration-test-hash",
    )
    session.add(user)
    await session.flush()

    conversation = Conversation(
        id=uuid4(),
        user_id=user.id,
        title="Outbox atomicity integration test",
    )
    session.add(conversation)
    await session.flush()

    return user, conversation


async def create_stale_execution(engine):
    old_time = datetime.now(UTC) - timedelta(
        seconds=RECOVERY_GRACE_SECONDS + 600
    )

    async with async_sessionmaker(
        engine,
        expire_on_commit=False,
    )() as session:
        user, conversation = await create_owner_and_conversation(session)

        execution = Execution(
            id=uuid4(),
            conversation_id=conversation.id,
            status="running",
            input="Recover this stale execution",
            claim_generation=3,
            started_at=old_time,
            heartbeat_at=old_time,
        )
        session.add(execution)
        await session.commit()

        return user.id, conversation.id, execution.id


async def cleanup_conversation(engine, conversation_id):
    async with engine.begin() as connection:
        await connection.execute(
            delete(Conversation).where(
                Conversation.id == conversation_id
            )
        )


@pytest.mark.asyncio
async def test_execution_and_outbox_commit_together(db_session):
    user, conversation = await create_owner_and_conversation(db_session)

    execution = await executions_endpoint.create_execution(
        conversation.id,
        ExecutionCreate(input="Test transactional outbox"),
        user,
        db_session,
        "atomic-create-success",
    )

    stored_execution = await db_session.get(Execution, execution.id)

    event_result = await db_session.execute(
        select(ExecutionOutbox).where(
            ExecutionOutbox.aggregate_id == execution.id
        )
    )
    event = event_result.scalar_one()

    assert stored_execution is not None
    assert stored_execution.status == "queued"
    assert event.status == "pending"
    assert event.dedupe_key == (
        f"execution:{execution.id}:initial-dispatch"
    )
    assert event.payload["execution_id"] == str(execution.id)


@pytest.mark.asyncio
async def test_execution_rolls_back_when_outbox_insert_fails(
    db_session,
    monkeypatch,
):
    user, conversation = await create_owner_and_conversation(db_session)

    async def fail_outbox_insert(*args, **kwargs):
        raise RuntimeError("Simulated outbox insert failure")

    monkeypatch.setattr(
        executions_endpoint,
        "enqueue_execution_dispatch_event",
        fail_outbox_insert,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated outbox insert failure",
    ):
        await executions_endpoint.create_execution(
            conversation.id,
            ExecutionCreate(input="This must roll back"),
            user,
            db_session,
            "atomic-create-failure",
        )

    await db_session.rollback()

    result = await db_session.execute(
        select(Execution).where(
            Execution.conversation_id == conversation.id,
            Execution.idempotency_key == "atomic-create-failure",
        )
    )

    assert result.scalar_one_or_none() is None


@pytest.mark.asyncio
async def test_stale_recovery_commits_state_event_and_log_together(
    test_engine,
):
    _, conversation_id, execution_id = await create_stale_execution(
        test_engine
    )

    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )

    try:
        recovered = await recover_stale_executions(
            None,
            session_factory,
            timeout_seconds=60,
            worker_id="integration-recovery-worker",
        )

        assert recovered == 1

        async with session_factory() as session:
            execution = await session.get(Execution, execution_id)

            event_result = await session.execute(
                select(ExecutionOutbox).where(
                    ExecutionOutbox.aggregate_id == execution_id
                )
            )
            event = event_result.scalar_one()

            log_result = await session.execute(
                select(ExecutionLog).where(
                    ExecutionLog.execution_id == execution_id,
                    ExecutionLog.event == "execution.recovered",
                )
            )
            log = log_result.scalar_one()

            assert execution.status == "queued"
            assert execution.started_at is None
            assert execution.heartbeat_at is None

            assert event.status == "pending"
            assert event.dedupe_key == (
                f"execution:{execution_id}:recovery:3"
            )
            assert event.payload["execution_id"] == str(execution_id)

            assert log.level == "WARNING"

    finally:
        await cleanup_conversation(test_engine, conversation_id)


@pytest.mark.asyncio
async def test_stale_recovery_rolls_back_when_outbox_insert_fails(
    test_engine,
    monkeypatch,
):
    _, conversation_id, execution_id = await create_stale_execution(
        test_engine
    )

    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )

    async def fail_outbox_insert(*args, **kwargs):
        raise RuntimeError("Simulated recovery outbox failure")

    monkeypatch.setattr(
        "forgegraph_api.core.execution_recovery.enqueue_execution_dispatch_event",
        fail_outbox_insert,
    )

    try:
        with pytest.raises(
            RuntimeError,
            match="Simulated recovery outbox failure",
        ):
            await recover_stale_executions(
                None,
                session_factory,
                timeout_seconds=60,
                worker_id="integration-recovery-worker",
            )

        async with session_factory() as session:
            execution = await session.get(Execution, execution_id)

            event_result = await session.execute(
                select(ExecutionOutbox).where(
                    ExecutionOutbox.aggregate_id == execution_id
                )
            )
            log_result = await session.execute(
                select(ExecutionLog).where(
                    ExecutionLog.execution_id == execution_id,
                    ExecutionLog.event == "execution.recovered",
                )
            )

            assert execution.status == "running"
            assert execution.started_at is not None
            assert execution.heartbeat_at is not None
            assert event_result.scalar_one_or_none() is None
            assert log_result.scalar_one_or_none() is None

    finally:
        await cleanup_conversation(test_engine, conversation_id)
