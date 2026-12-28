
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from arq import Retry
from forgegraph_api.core.sandbox import SandboxInfrastructureError
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_attempt import ExecutionAttempt
from forgegraph_api.models.user import User
from sqlalchemy import select

from forgegraph_worker import worker


class SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


async def create_execution(
    db,
    *,
    generation=1,
    status="failed",
    attempt_generations=(1,),
):
    user = User(
        email=f"{uuid4()}@example.com",
        password_hash="test-hash",
    )
    db.add(user)
    await db.flush()

    conversation = Conversation(user_id=user.id)
    db.add(conversation)
    await db.flush()

    execution = Execution(
        conversation_id=conversation.id,
        input="Test execution",
        status=status,
        claim_generation=generation,
    )
    db.add(execution)
    await db.flush()

    for attempt_generation in attempt_generations:
        db.add(
            ExecutionAttempt(
                execution_id=execution.id,
                claim_generation=attempt_generation,
                status="running",
                started_at=datetime.now(UTC),
            )
        )

    await db.commit()
    return execution.id


def configure_worker(monkeypatch, db, generation):
    monkeypatch.setattr(
        worker,
        "SessionLocal",
        lambda: SessionContext(db),
    )

    async def fake_process_execution(
        db_session,
        execution_id,
        session_factory,
        **kwargs,
    ):
        callback = kwargs.get("claim_generation_callback")

        if generation is not None:
            callback(generation)

        raise SandboxInfrastructureError("Temporary Docker failure")

    async def fake_write_log(*args, **kwargs):
        return None

    monkeypatch.setattr(
        worker,
        "process_execution",
        fake_process_execution,
    )
    monkeypatch.setattr(
        worker,
        "write_execution_log",
        fake_write_log,
    )


async def get_execution(db, execution_id):
    return await db.get(Execution, execution_id)


async def get_attempt(db, execution_id, generation):
    result = await db.execute(
        select(ExecutionAttempt).where(
            ExecutionAttempt.execution_id == execution_id,
            ExecutionAttempt.claim_generation == generation,
        )
    )
    return result.scalar_one()


@pytest.mark.asyncio
async def test_stale_generation_cannot_modify_newer_attempt(
    db_session,
    monkeypatch,
):
    execution_id = await create_execution(
        db_session,
        generation=2,
        status="running",
        attempt_generations=(1, 2),
    )

    configure_worker(monkeypatch, db_session, generation=1)

    with pytest.raises(SandboxInfrastructureError):
        await worker.run_execution(
            {"job_try": 1},
            str(execution_id),
        )

    old_attempt = await get_attempt(db_session, execution_id, 1)
    new_attempt = await get_attempt(db_session, execution_id, 2)
    execution = await get_execution(db_session, execution_id)

    assert old_attempt.status == "running"
    assert new_attempt.status == "running"
    assert execution.status == "running"
    assert execution.claim_generation == 2


@pytest.mark.asyncio
async def test_current_generation_is_requeued(
    db_session,
    monkeypatch,
):
    execution_id = await create_execution(
        db_session,
        generation=1,
        status="failed",
        attempt_generations=(1,),
    )

    configure_worker(monkeypatch, db_session, generation=1)

    with pytest.raises(Retry) as retry:
        await worker.run_execution(
            {"job_try": 1},
            str(execution_id),
        )

    attempt = await get_attempt(db_session, execution_id, 1)
    execution = await get_execution(db_session, execution_id)

    assert retry.value.defer_score == 5000
    assert attempt.status == "failed"
    assert attempt.finished_at is not None
    assert execution.status == "queued"
    assert execution.claim_generation == 1


@pytest.mark.asyncio
async def test_exhausted_attempts_are_not_requeued(
    db_session,
    monkeypatch,
):
    execution_id = await create_execution(
        db_session,
        generation=1,
        status="failed",
        attempt_generations=(1,),
    )

    configure_worker(monkeypatch, db_session, generation=1)

    with pytest.raises(SandboxInfrastructureError):
        await worker.run_execution(
            {"job_try": worker.MAX_EXECUTION_ATTEMPTS},
            str(execution_id),
        )

    attempt = await get_attempt(db_session, execution_id, 1)
    execution = await get_execution(db_session, execution_id)

    assert attempt.status == "failed"
    assert attempt.finished_at is not None
    assert execution.status == "failed"
    assert execution.claim_generation == 1


@pytest.mark.asyncio
async def test_missing_generation_does_not_modify_attempt(
    db_session,
    monkeypatch,
):
    execution_id = await create_execution(
        db_session,
        generation=1,
        status="failed",
        attempt_generations=(1,),
    )

    configure_worker(monkeypatch, db_session, generation=None)

    with pytest.raises(SandboxInfrastructureError):
        await worker.run_execution(
            {"job_try": 1},
            str(execution_id),
        )

    attempt = await get_attempt(db_session, execution_id, 1)
    execution = await get_execution(db_session, execution_id)

    assert attempt.status == "running"
    assert execution.status == "failed"
