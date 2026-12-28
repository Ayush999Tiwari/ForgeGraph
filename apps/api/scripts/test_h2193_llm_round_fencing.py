
import asyncio

from sqlalchemy import func, select, update

from forgegraph_api.core.database import SessionLocal
from forgegraph_api.core.execution_llm_rounds import (
    ExecutionOwnershipLost,
    get_or_create_llm_round,
    mark_llm_round_completed,
    save_llm_response,
)
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_llm_round import ExecutionLLMRound


async def main() -> None:
    execution_id = None

    async with SessionLocal() as db:
        conversation_id = await db.scalar(
            select(Conversation.id).limit(1)
        )
        assert conversation_id is not None, "No conversation found."

        execution = Execution(
            conversation_id=conversation_id,
            status="running",
            input="H2.19.3 LLM round fencing test",
            claim_generation=1,
        )

        db.add(execution)
        await db.commit()
        await db.refresh(execution)

        execution_id = execution.id

    print(f"TEST EXECUTION CREATED: {execution_id}")

    try:
        print("\nTEST 1: CONCURRENT LLM ROUND CREATION")

        async def create_round():
            async with SessionLocal() as db:
                return await get_or_create_llm_round(
                    db=db,
                    execution_id=execution_id,
                    claim_generation=1,
                    round_number=0,
                    request_messages=[
                        {
                            "role": "user",
                            "content": "Calculate 123 * 456",
                        }
                    ],
                    tool_definitions=[],
                    tool_choice="auto",
                )

        round_a, round_b = await asyncio.gather(
            create_round(),
            create_round(),
        )

        assert round_a["id"] == round_b["id"]

        print("WORKER A:", round_a["id"])
        print("WORKER B:", round_b["id"])
        print("PASS: Both workers resolved to the same persisted round.")

        async with SessionLocal() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(ExecutionLLMRound)
                .where(
                    ExecutionLLMRound.execution_id == execution_id,
                    ExecutionLLMRound.round_number == 0,
                )
            )

            assert count == 1

        print("PASS: Exactly one LLM round exists.")

        print("\nTEST 2: PERSIST LLM RESPONSE")

        response = {
            "role": "assistant",
            "content": "The answer is 56088.",
            "tool_calls": [],
        }

        async with SessionLocal() as db:
            saved = await save_llm_response(
                db=db,
                record_id=round_a["id"],
                claim_generation=1,
                assistant_message=response,
            )

            assert saved == response

        print("PASS: LLM response persisted.")

        print("\nTEST 3: STALE WORKER RESPONSE REJECTION")

        async with SessionLocal() as db:
            await db.execute(
                update(Execution)
                .where(Execution.id == execution_id)
                .values(claim_generation=2)
            )
            await db.commit()

        print("Execution ownership moved from generation 1 to 2.")

        stale_rejected = False

        async with SessionLocal() as db:
            try:
                await save_llm_response(
                    db=db,
                    record_id=round_a["id"],
                    claim_generation=1,
                    assistant_message={
                        "role": "assistant",
                        "content": "STALE RESPONSE",
                        "tool_calls": [],
                    },
                )
            except ExecutionOwnershipLost:
                stale_rejected = True

        assert stale_rejected
        print("PASS: Old worker cannot persist its response.")

        print("\nTEST 4: NEW OWNER REUSES PERSISTED RESPONSE")

        async with SessionLocal() as db:
            recovered_round = await get_or_create_llm_round(
                db=db,
                execution_id=execution_id,
                claim_generation=2,
                round_number=0,
                request_messages=[
                    {
                        "role": "user",
                        "content": "Calculate 123 * 456",
                    }
                ],
                tool_definitions=[],
                tool_choice="auto",
            )

            assert recovered_round["id"] == round_a["id"]
            assert recovered_round["assistant_message"] == response

            print(
                "REUSED RESPONSE:",
                recovered_round["assistant_message"],
            )

            completed = await mark_llm_round_completed(
                db=db,
                record_id=recovered_round["id"],
                claim_generation=2,
            )

            assert completed

        print("PASS: New owner reused the persisted response.")
        print("PASS: Round completed under generation 2.")

        print("\nTEST 5: VERIFY FINAL DATABASE STATE")

        async with SessionLocal() as db:
            final_round = await db.get(
                ExecutionLLMRound,
                round_a["id"],
            )

            assert final_round is not None
            assert final_round.assistant_message == response
            assert final_round.status == "completed"

        print("PASS: Final round state is correct.")

        print("\n" + "=" * 48)
        print("ALL H2.19.3 TESTS PASSED")
        print("=" * 48)

    finally:
        print("\nCLEANING UP TEST DATA")

        async with SessionLocal() as db:
            execution = await db.get(Execution, execution_id)

            if execution is not None:
                await db.delete(execution)
                await db.commit()

        print("TEST EXECUTION AND ITS LLM ROUNDS DELETED.")


if __name__ == "__main__":
    asyncio.run(main())
