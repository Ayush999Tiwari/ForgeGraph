import asyncio
from uuid import uuid4

from sqlalchemy import delete, select, text, update

from forgegraph_api.core.database import SessionLocal
from forgegraph_api.core.execution_tool_calls import (
    claim_tool_call,
    complete_tool_call,
    mark_running_tool_calls_uncertain,
)
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_tool_call import ExecutionToolCall


async def create_test_execution():
    async with SessionLocal() as db:
        conversation_result = await db.execute(
            text("SELECT id FROM conversations LIMIT 1")
        )
        conversation_id = conversation_result.scalar_one_or_none()

        if conversation_id is None:
            raise RuntimeError(
                "No conversation exists. Create a test conversation first."
            )

        execution = Execution(
            id=uuid4(),
            conversation_id=conversation_id,
            input="H2.19.2 tool-call fencing integration test",
            status="running",
            claim_generation=1,
        )

        db.add(execution)
        await db.commit()

        print(f"TEST EXECUTION CREATED: {execution.id}")

        return execution.id


async def test_concurrent_tool_claim(execution_id):
    print("\nTEST 1: CONCURRENT TOOL CLAIM")

    async def worker(worker_name):
        async with SessionLocal() as db:
            result = await claim_tool_call(
                db,
                execution_id=execution_id,
                claim_generation=1,
                tool_call_id="concurrent-test-call",
                tool_name="calculate",
                arguments={"expression": "100 + 200"},
            )

            print(f"{worker_name}: {result['status']}")

            return result

    results = await asyncio.gather(
        worker("WORKER A"),
        worker("WORKER B"),
    )

    statuses = [result["status"] for result in results]

    assert statuses.count("claimed") == 1, (
        f"Expected exactly one claimed result, got {statuses}"
    )

    assert (
        statuses.count("in_progress")
        + statuses.count("completed")
    ) == 1, f"Unexpected competing worker result: {statuses}"

    print("PASS: Exactly one worker claimed the tool call.")


async def test_stale_generation_rejection(execution_id):
    print("\nTEST 2: STALE GENERATION REJECTION")

    async with SessionLocal() as db:
        claim = await claim_tool_call(
            db,
            execution_id=execution_id,
            claim_generation=1,
            tool_call_id="stale-generation-call",
            tool_name="calculate",
            arguments={"expression": "50 * 2"},
        )

        assert claim["status"] == "claimed", claim

        record_id = claim["record_id"]

        # Simulate a new worker taking ownership.
        await db.execute(
            update(Execution)
            .where(Execution.id == execution_id)
            .values(claim_generation=2)
        )
        await db.commit()

        print("Execution ownership moved from generation 1 to 2.")

        # Old generation must not be able to persist its result.
        persisted = await complete_tool_call(
            db,
            record_id=record_id,
            claim_generation=1,
            result={"value": 100},
        )

        assert persisted is False, (
            "Old generation unexpectedly persisted a tool result."
        )

        print("PASS: Old worker could not persist its result.")


async def test_uncertain_recovery(execution_id):
    print("\nTEST 3: UNCERTAIN TOOL-CALL RECOVERY")

    async with SessionLocal() as db:
        updated_count = await mark_running_tool_calls_uncertain(
            db,
            execution_id=execution_id,
            claim_generation=2,
        )

        assert updated_count == 2, (
            f"Expected 2 interrupted calls to become uncertain, "
            f"got {updated_count}"
        )

        result = await db.execute(
            select(ExecutionToolCall).where(
                ExecutionToolCall.execution_id == execution_id,
                ExecutionToolCall.tool_call_id.in_(
                    [
                        "concurrent-test-call",
                        "stale-generation-call",
                    ]
                ),
            )
        )

        records = result.scalars().all()

        statuses = {
            record.tool_call_id: record.status
            for record in records
        }

        print(f"RECOVERED CALL STATUSES: {statuses}")

        assert all(
            status == "uncertain"
            for status in statuses.values()
        ), f"Unexpected recovery statuses: {statuses}"

        print("PASS: Interrupted calls were marked uncertain.")

        # Verify uncertain calls cannot be automatically replayed.
        replay = await claim_tool_call(
            db,
            execution_id=execution_id,
            claim_generation=2,
            tool_call_id="stale-generation-call",
            tool_name="calculate",
            arguments={"expression": "50 * 2"},
        )

        assert replay["status"] == "uncertain", replay

        print("PASS: Uncertain tool call replay was blocked.")


async def test_completed_result_reuse(execution_id):
    print("\nTEST 4: COMPLETED RESULT REUSE")

    async with SessionLocal() as db:
        claim = await claim_tool_call(
            db,
            execution_id=execution_id,
            claim_generation=2,
            tool_call_id="completed-result-call",
            tool_name="calculate",
            arguments={"expression": "123 * 456"},
        )

        assert claim["status"] == "claimed", claim

        record_id = claim["record_id"]

        persisted = await complete_tool_call(
            db,
            record_id=record_id,
            claim_generation=2,
            result={"value": 56088},
        )

        assert persisted is True, (
            "Current generation failed to persist completed result."
        )

        # A repeated claim must reuse the stored result.
        replay = await claim_tool_call(
            db,
            execution_id=execution_id,
            claim_generation=2,
            tool_call_id="completed-result-call",
            tool_name="calculate",
            arguments={"expression": "123 * 456"},
        )

        assert replay["status"] == "completed", replay

        assert replay["result"] == {"value": 56088}, (
            f"Incorrect replay result: {replay}"
        )

        print(f"REUSED RESULT: {replay['result']}")
        print("PASS: Completed result was reused without re-execution.")


async def cleanup_test_execution(execution_id):
    print("\nCLEANING UP TEST DATA")

    async with SessionLocal() as db:
        await db.execute(
            delete(Execution).where(
                Execution.id == execution_id
            )
        )
        await db.commit()

    print("TEST EXECUTION AND ITS TOOL CALLS DELETED.")


async def main():
    execution_id = await create_test_execution()

    try:
        await test_concurrent_tool_claim(execution_id)
        await test_stale_generation_rejection(execution_id)
        await test_uncertain_recovery(execution_id)
        await test_completed_result_reuse(execution_id)

        print("\n" + "=" * 55)
        print("ALL H2.19.2 TESTS PASSED")
        print("=" * 55)

    finally:
        await cleanup_test_execution(execution_id)


if __name__ == "__main__":
    asyncio.run(main())