from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from forgegraph_api.core.execution_outbox_dispatcher import (
    OUTBOX_LEASE_SECONDS,
    dispatch_outbox_batch,
)
from forgegraph_api.models.execution_outbox import ExecutionOutbox


class FakeRedis:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.jobs = []

    async def enqueue_job(self, function_name, execution_id, *, _job_id):
        if self.fail:
            raise ConnectionError("Redis unavailable")

        self.jobs.append(
            {
                "function": function_name,
                "execution_id": execution_id,
                "job_id": _job_id,
            }
        )


async def create_event(
    engine,
    *,
    status="pending",
    locked_at=None,
    locked_by=None,
    attempts=0,
    created_at=None,
):
    event_id = uuid4()
    execution_id = uuid4()

    async with async_sessionmaker(
        engine,
        expire_on_commit=False,
    )() as session:
        event = ExecutionOutbox(
            id=event_id,
            event_type="execution.dispatch_requested",
            aggregate_type="execution",
            aggregate_id=execution_id,
            dedupe_key=f"integration:{event_id}",
            payload={"execution_id": str(execution_id)},
            status=status,
            attempts=attempts,
            available_at=datetime.now(UTC) - timedelta(seconds=1),
            locked_at=locked_at,
            locked_by=locked_by,
            created_at=created_at or datetime.now(UTC),
        )

        session.add(event)
        await session.commit()

    return event_id


async def delete_events(engine, event_ids):
    async with engine.begin() as connection:
        await connection.execute(
            delete(ExecutionOutbox).where(ExecutionOutbox.id.in_(event_ids))
        )


async def get_event(engine, event_id):
    async with async_sessionmaker(
        engine,
        expire_on_commit=False,
    )() as session:
        return await session.get(ExecutionOutbox, event_id)


async def test_concurrent_dispatch_skips_locked_event(test_engine):
    first_id = await create_event(
        test_engine,
        created_at=datetime.now(UTC) - timedelta(seconds=2),
    )

    second_id = await create_event(
        test_engine,
        created_at=datetime.now(UTC),
    )

    event_ids = [first_id, second_id]
    redis = FakeRedis()

    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )

    try:
        async with test_engine.connect() as blocker, blocker.begin():
            await blocker.execute(
                select(ExecutionOutbox.id)
                .where(ExecutionOutbox.id == first_id)
                .with_for_update()
            )

            dispatched = await dispatch_outbox_batch(
                redis,
                session_factory,
                worker_id="worker-2",
                batch_size=1,
            )

            assert dispatched == 1

        assert len(redis.jobs) == 1

        dispatched_id = redis.jobs[0]["job_id"].removeprefix("outbox:")
        dispatched_id = uuid4() if not dispatched_id else dispatched_id

        # The dispatcher must never publish the row locked by another worker.
        assert redis.jobs[0]["job_id"] != f"outbox:{first_id}"

        first_event = await get_event(test_engine, first_id)
        assert first_event.status == "pending"
        assert first_event.attempts == 0

        # Identify the actual event published by the dispatcher.
        async with async_sessionmaker(
            test_engine,
            expire_on_commit=False,
        )() as session:
            published_result = await session.execute(
                select(ExecutionOutbox).where(
                    ExecutionOutbox.status == "published",
                    ExecutionOutbox.id != first_id,
                )
            )
            published_events = list(published_result.scalars().all())

        assert any(
            f"outbox:{event.id}" == redis.jobs[0]["job_id"]
            for event in published_events
        )

    finally:
        await delete_events(test_engine, event_ids)


async def test_expired_lease_is_recovered_and_dispatched(test_engine):
    event_id = await create_event(
        test_engine,
        status="processing",
        locked_at=datetime.now(UTC) - timedelta(seconds=OUTBOX_LEASE_SECONDS + 10),
        locked_by="dead-worker",
    )

    redis = FakeRedis()
    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )

    try:
        dispatched = await dispatch_outbox_batch(
            redis,
            session_factory,
            worker_id="recovery-worker",
        )

        assert dispatched == 1
        assert len(redis.jobs) == 1
        assert redis.jobs[0]["job_id"] == f"outbox:{event_id}"

        event = await get_event(test_engine, event_id)

        assert event.status == "published"
        assert event.attempts == 1
        assert event.locked_at is None
        assert event.locked_by is None
        assert event.published_at is not None
        assert event.last_error is None

    finally:
        await delete_events(test_engine, [event_id])


async def test_redis_failure_persists_retry_in_database(test_engine):
    event_id = await create_event(test_engine)

    redis = FakeRedis(fail=True)
    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )

    try:
        dispatched = await dispatch_outbox_batch(
            redis,
            session_factory,
            worker_id="retry-worker",
        )

        assert dispatched == 0

        event = await get_event(test_engine, event_id)

        assert event.status == "pending"
        assert event.attempts == 1
        assert event.locked_at is None
        assert event.locked_by is None
        assert event.available_at > datetime.now(UTC)
        assert "ConnectionError" in event.last_error

    finally:
        await delete_events(test_engine, [event_id])


async def test_max_attempts_persists_dead_letter(test_engine):
    event_id = await create_event(
        test_engine,
        attempts=9,
    )

    redis = FakeRedis(fail=True)
    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )

    try:
        dispatched = await dispatch_outbox_batch(
            redis,
            session_factory,
            worker_id="dead-letter-worker",
        )

        assert dispatched == 0

        event = await get_event(test_engine, event_id)

        assert event.status == "dead"
        assert event.attempts == 10
        assert event.locked_at is None
        assert event.locked_by is None
        assert "ConnectionError" in event.last_error

    finally:
        await delete_events(test_engine, [event_id])
