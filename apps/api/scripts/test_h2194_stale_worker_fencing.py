
import asyncio
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

import forgegraph_api.core.execution_orchestrator as orchestrator
from forgegraph_api.core.database import SessionLocal
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution


async def main() -> None:
    execution_id: UUID | None = None
    original_processor = orchestrator._process_execution

    worker_a_started = asyncio.Event()
    release_worker_a = asyncio.Event()

    async with SessionLocal() as db:
        conversation_id = await db.scalar(
            select(Conversation.id).limit(1)
        )

        assert conversation_id is not None, "No conversation found."

        execution = Execution(
            conversation_id=conversation_id,
            status="queued",
            input="H2.19.4 stale worker fencing test",
            claim_generation=0,
        )

        db.add(execution)
        await db.commit()
        await db.refresh(execution)

        execution_id = execution.id

    print(f"TEST EXECUTION CREATED: {execution_id}")

    async def controlled_processor(
        db: AsyncSession,
        current_execution_id: UUID,
        claim_generation: int,
    ) -> dict:
        if claim_generation == 1:
            print("\nWORKER A: CLAIMED GENERATION 1")
            worker_a_started.set()

            await release_worker_a.wait()

            print("WORKER A: Attempting to resume after ownership changed.")

            try:
                await orchestrator.ensure_execution_running(
                    db,
                    current_execution_id,
                    claim_generation,
                )
            except orchestrator.ExecutionCancelled:
                print("PASS: Worker A detected lost ownership.")

                stale_write = await db.execute(
                    update(Execution)
                    .where(
                        Execution.id == current_execution_id,
                        Execution.status == "running",
                        Execution.claim_generation == claim_generation,
                    )
                    .values(
                        status="failed",
                        output="STALE WORKER OVERWRITE",
                    )
                    .returning(Execution.id)
                )

                stale_write_id = stale_write.scalar_one_or_none()
                await db.commit()

                assert stale_write_id is None

                print("PASS: Worker A could not overwrite Worker B.")

                return {
                    "status": "ownership_lost",
                    "claim_generation": claim_generation,
                }

            raise AssertionError(
                "Worker A unexpectedly retained execution ownership."
            )

        if claim_generation == 2:
            print("\nWORKER B: CLAIMED GENERATION 2")

            await orchestrator.ensure_execution_running(
                db,
                current_execution_id,
                claim_generation,
            )

            completion = await db.execute(
                update(Execution)
                .where(
                    Execution.id == current_execution_id,
                    Execution.status == "running",
                    Execution.claim_generation == claim_generation,
                )
                .values(
                    status="completed",
                    output="COMPLETED BY WORKER B",
                )
                .returning(Execution.id)
            )

            completed_id = completion.scalar_one_or_none()
            await db.commit()

            assert completed_id is not None

            print("PASS: Worker B completed under generation 2.")

            return {
                "status": "completed",
                "claim_generation": claim_generation,
            }

        raise AssertionError(
            f"Unexpected claim generation: {claim_generation}"
        )

    async def run_process() -> dict:
        async with SessionLocal() as db:
            return await orchestrator.process_execution(
                db,
                execution_id,
                SessionLocal,
            )

    worker_a_task = None

    try:
        # Replace only the execution body. The actual process_execution
        # claim and heartbeat orchestration remain active.
        orchestrator._process_execution = controlled_processor

        print("\nTEST 1: WORKER A CLAIM")

        worker_a_task = asyncio.create_task(run_process())

        await asyncio.wait_for(
            worker_a_started.wait(),
            timeout=10,
        )

        async with SessionLocal() as db:
            result = await db.execute(
                select(
                    Execution.status,
                    Execution.claim_generation,
                ).where(Execution.id == execution_id)
            )

            state = result.one()

            assert state.status == "running"
            assert state.claim_generation == 1

        print("PASS: Worker A owns generation 1.")

        print("\nTEST 2: SIMULATE STALE EXECUTION RECOVERY")

        async with SessionLocal() as db:
            await db.execute(
                update(Execution)
                .where(
                    Execution.id == execution_id,
                    Execution.status == "running",
                    Execution.claim_generation == 1,
                )
                .values(
                    status="queued",
                    started_at=None,
                    heartbeat_at=None,
                )
            )

            await db.commit()

        print("PASS: Execution returned to queued for recovery.")

        print("\nTEST 3: WORKER B RECLAIMS EXECUTION")

        worker_b_result = await asyncio.wait_for(
            run_process(),
            timeout=15,
        )

        assert worker_b_result["status"] == "completed"
        assert worker_b_result["claim_generation"] == 2

        print("WORKER B RESULT:", worker_b_result)

        print("\nTEST 4: STALE WORKER A RESUMES")

        release_worker_a.set()

        worker_a_result = await asyncio.wait_for(
            worker_a_task,
            timeout=15,
        )

        assert worker_a_result["status"] == "ownership_lost"

        print("WORKER A RESULT:", worker_a_result)

        print("\nTEST 5: VERIFY FINAL DATABASE STATE")

        async with SessionLocal() as db:
            result = await db.execute(
                select(
                    Execution.status,
                    Execution.claim_generation,
                    Execution.output,
                ).where(Execution.id == execution_id)
            )

            final_state = result.one()

            assert final_state.status == "completed"
            assert final_state.claim_generation == 2
            assert final_state.output == "COMPLETED BY WORKER B"

        print("FINAL STATUS:", final_state.status)
        print("FINAL GENERATION:", final_state.claim_generation)
        print("FINAL OUTPUT:", final_state.output)

        print("\n" + "=" * 52)
        print("ALL H2.19.4 TESTS PASSED")
        print("=" * 52)

    finally:
        release_worker_a.set()

        if worker_a_task is not None and not worker_a_task.done():
            await asyncio.gather(
                worker_a_task,
                return_exceptions=True,
            )

        orchestrator._process_execution = original_processor

        print("\nCLEANING UP TEST DATA")

        if execution_id is not None:
            async with SessionLocal() as db:
                execution = await db.get(
                    Execution,
                    execution_id,
                )

                if execution is not None:
                    await db.delete(execution)
                    await db.commit()

        print("TEST EXECUTION AND RELATED RECORDS DELETED.")


if __name__ == "__main__":
    asyncio.run(main())
