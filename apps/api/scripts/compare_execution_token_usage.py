import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select

from forgegraph_api.core.database import SessionLocal, engine
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_llm_round import ExecutionLLMRound


async def load_execution_usage(db, execution_id: UUID) -> dict:
    execution_result = await db.execute(
        select(
            Execution.id,
            Execution.input,
            Execution.status,
            Execution.repository_snapshot_manifest,
        ).where(Execution.id == execution_id)
    )
    execution = execution_result.one_or_none()
    if execution is None:
        raise ValueError(f"Execution not found: {execution_id}")

    round_result = await db.execute(
        select(
            ExecutionLLMRound.provider,
            ExecutionLLMRound.model,
            ExecutionLLMRound.prompt_tokens,
            ExecutionLLMRound.completion_tokens,
            ExecutionLLMRound.total_tokens,
            ExecutionLLMRound.cached_tokens,
            ExecutionLLMRound.cost,
        )
        .where(ExecutionLLMRound.execution_id == execution_id)
        .order_by(ExecutionLLMRound.round_number)
    )
    rounds = round_result.all()

    usage_rounds = [
        row
        for row in rounds
        if (
            row.prompt_tokens is not None
            and row.completion_tokens is not None
            and row.total_tokens is not None
        )
    ]
    return {
        "execution_id": str(execution.id),
        "input": execution.input,
        "status": execution.status,
        "repository_snapshot_manifest": execution.repository_snapshot_manifest or [],
        "round_count": len(rounds),
        "usage_round_count": len(usage_rounds),
        "missing_usage_round_count": len(rounds) - len(usage_rounds),
        "providers": sorted({row.provider for row in rounds if row.provider}),
        "models": sorted({row.model for row in rounds if row.model}),
        "prompt_tokens": sum(row.prompt_tokens or 0 for row in rounds),
        "completion_tokens": sum(row.completion_tokens or 0 for row in rounds),
        "total_tokens": sum(row.total_tokens or 0 for row in rounds),
        "cached_tokens": sum(row.cached_tokens or 0 for row in rounds),
        "cost": sum(
            (row.cost or 0)
            for row in rounds
        ),
    }


def compare_usage(baseline: dict, optimized: dict) -> dict:
    same_input = baseline["input"] == optimized["input"]
    same_models = (
        bool(baseline["providers"])
        and bool(baseline["models"])
        and baseline["providers"] == optimized["providers"]
        and baseline["models"] == optimized["models"]
    )
    same_repository_snapshot = (
        baseline["repository_snapshot_manifest"]
        == optimized["repository_snapshot_manifest"]
    )
    complete_usage = (
        baseline["usage_round_count"] > 0
        and optimized["usage_round_count"] > 0
        and baseline["missing_usage_round_count"] == 0
        and optimized["missing_usage_round_count"] == 0
    )
    completed = (
        baseline["status"] == "completed"
        and optimized["status"] == "completed"
    )
    comparable = (
        same_input
        and same_models
        and same_repository_snapshot
        and complete_usage
        and completed
    )

    result = {
        "baseline": {key: value for key, value in baseline.items() if key != "input"},
        "optimized": {key: value for key, value in optimized.items() if key != "input"},
        "comparison_valid": comparable,
        "checks": {
            "same_input": same_input,
            "same_provider_and_model": same_models,
            "same_repository_snapshot": same_repository_snapshot,
            "complete_provider_usage": complete_usage,
            "both_completed": completed,
        },
    }

    if comparable:
        prompt_saved = baseline["prompt_tokens"] - optimized["prompt_tokens"]
        total_saved = baseline["total_tokens"] - optimized["total_tokens"]
        result.update(
            {
                "prompt_tokens_saved": prompt_saved,
                "prompt_token_reduction_percent": (
                    round(prompt_saved / baseline["prompt_tokens"] * 100, 2)
                    if baseline["prompt_tokens"]
                    else 0.0
                ),
                "total_tokens_saved": total_saved,
                "total_token_reduction_percent": (
                    round(total_saved / baseline["total_tokens"] * 100, 2)
                    if baseline["total_tokens"]
                    else 0.0
                ),
                "cost_saved": str(baseline["cost"] - optimized["cost"]),
            }
        )
    else:
        result["comparison_note"] = (
            "A reduction percentage is withheld unless both executions "
            "completed with identical input, provider/model sets, and "
            "provider-reported token usage for every LLM round."
        )

    result["baseline"]["cost"] = str(baseline["cost"])
    result["optimized"]["cost"] = str(optimized["cost"])
    return result


async def run_comparison(
    baseline_execution_id: UUID,
    optimized_execution_id: UUID,
) -> dict:
    async with SessionLocal() as db:
        baseline = await load_execution_usage(db, baseline_execution_id)
        optimized = await load_execution_usage(db, optimized_execution_id)
    return compare_usage(baseline, optimized)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Compare provider-reported token usage for a baseline execution "
            "and an optimized execution."
        )
    )
    parser.add_argument("--baseline-execution-id", required=True, type=UUID)
    parser.add_argument("--optimized-execution-id", required=True, type=UUID)
    arguments = parser.parse_args()

    try:
        result = asyncio.run(
            run_comparison(
                arguments.baseline_execution_id,
                arguments.optimized_execution_id,
            )
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        asyncio.run(engine.dispose())


if __name__ == "__main__":
    main()
