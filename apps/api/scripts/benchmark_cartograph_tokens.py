import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select

from forgegraph_api.cartograph.context_retrieval import (
    retrieve_repository_context,
)
from forgegraph_api.cartograph.token_benchmark import compare_context_tokens
from forgegraph_api.core.config import settings
from forgegraph_api.core.database import SessionLocal, engine
from forgegraph_api.core.execution_orchestrator import (
    _planning_context_for_prompt,
)
from forgegraph_api.models.repository import Repository


async def run_benchmark(
    query: str,
    model: str,
    project_id: UUID | None = None,
    repository: str | None = None,
) -> dict:
    async with SessionLocal() as db:
        if project_id is None:
            result = await db.execute(
                select(Repository.project_id)
                .where(Repository.full_name == repository)
                .limit(1)
            )
            project_id = result.scalar_one_or_none()
            if project_id is None:
                raise ValueError(
                    f"Repository is not connected to a project: {repository}"
                )

        baseline_context = await retrieve_repository_context(
            db=db,
            project_id=project_id,
            query=query,
        )

    optimized_context = _planning_context_for_prompt(baseline_context)
    result = compare_context_tokens(
        baseline=baseline_context,
        optimized=optimized_context,
        model=model,
    )
    result.update(
        {
            "project_id": str(project_id),
            "query": query,
            "repository_count": len(baseline_context),
            "measurement_scope": (
                "Initial planner repository-context payload only. "
                "System instructions, step source evidence, model output, "
                "tool calls, and provider-reported usage are not included."
            ),
        }
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Compare broad Cartograph repository context with the compact "
            "planner context using the selected model tokenizer."
        )
    )
    parser.add_argument("--project-id", type=UUID)
    parser.add_argument(
        "--repository",
        default="Ayush999Tiwari/ForgeGraph",
        help="Connected repository used to resolve the project when no ID is supplied.",
    )
    parser.add_argument("--query", required=True)
    parser.add_argument("--model", default=settings.llm_model)
    arguments = parser.parse_args()

    try:
        result = asyncio.run(
            run_benchmark(
                project_id=arguments.project_id,
                repository=arguments.repository,
                query=arguments.query,
                model=arguments.model,
            )
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        asyncio.run(engine.dispose())


if __name__ == "__main__":
    main()
