import asyncio
import logging
from uuid import UUID

from forgegraph_api.cartograph.context_retrieval import (
    retrieve_repository_context,
)
from forgegraph_api.cartograph.hybrid_search import hybrid_search
from forgegraph_api.cartograph.identifier_search import search_identifiers
from forgegraph_api.cartograph.semantic_search import search_repository
from forgegraph_api.cartograph.symbol_search import search_symbols
from forgegraph_api.core.database import SessionLocal

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

REPOSITORY_ID = UUID("5fe87dac-2ba8-4946-b671-e9b10e3fbb2b")
PROJECT_ID = UUID("40d58e44-bb43-4c7f-bbd3-86ef467d2cb5")

QUERY = (
    "Analyze the existing project and identify its backend framework, "
    "entry point, database, ORM, authentication and authorization, "
    "API route modules, and test framework."
)

IDENTIFIERS = ["FastAPI", "SQLAlchemy", "APIRouter", "Base"]


def report(name: str, results: list[dict]) -> None:
    print(f"\n{'=' * 70}")
    print(f"{name}: {len(results)} results")
    print("=" * 70)

    for item in results[:5]:
        print({
            "file_path": item.get("file_path"),
            "start_line": item.get("start_line"),
            "end_line": item.get("end_line"),
            "content_length": len(item.get("content") or ""),
            "name": item.get("name") or item.get("symbol_name"),
            "similarity": item.get("similarity"),
            "sources": item.get("sources"),
        })


async def diagnose_searches() -> None:
    checks = [
        (
            "SEMANTIC",
            lambda db: search_repository(
                db, REPOSITORY_ID, QUERY, limit=10
            ),
        ),
        (
            "SYMBOL",
            lambda db: search_symbols(
                db, REPOSITORY_ID, "auth", limit=10
            ),
        ),
        (
            "IDENTIFIER",
            lambda db: search_identifiers(
                db, REPOSITORY_ID, IDENTIFIERS
            ),
        ),
        (
            "HYBRID",
            lambda db: hybrid_search(
                db,
                REPOSITORY_ID,
                QUERY,
                limit=24,
                identifiers=IDENTIFIERS,
            ),
        ),
    ]

    for name, operation in checks:
        try:
            async with SessionLocal() as db:
                results = await operation(db)
                report(name, results)
        except Exception as exc:  # noqa: BLE001
            print(f"\n{name} ERROR: {type(exc).__name__}: {exc}")


async def diagnose_full_context() -> None:
    print("\n" + "=" * 70)
    print("FULL REPOSITORY CONTEXT")
    print("=" * 70)

    try:
        async with SessionLocal() as db:
            contexts = await retrieve_repository_context(
                db=db,
                project_id=PROJECT_ID,
                query=QUERY,
            )

        print(f"Repository contexts returned: {len(contexts)}")

        for context in contexts:
            overview = context.get("overview", {})
            relevant_code = context.get("relevant_code", [])

            print({
                "repository": context.get("repository"),
                "index_available": overview.get("index_available"),
                "source_files": len(
                    overview.get("source_file_paths", [])
                ),
                "symbols": len(overview.get("symbols", [])),
                "dependencies": len(
                    overview.get("dependencies", [])
                ),
                "unresolved_imports": len(
                    overview.get("unresolved_imports", [])
                ),
                "relevant_code_chunks": len(relevant_code),
                "total_code_chars": sum(
                    len(item.get("content") or "")
                    for item in relevant_code
                ),
                "sample_files": [
                    item.get("file_path")
                    for item in relevant_code[:10]
                ],
            })

            for item in relevant_code[:5]:
                print({
                    "file_path": item.get("file_path"),
                    "start_line": item.get("start_line"),
                    "end_line": item.get("end_line"),
                    "content_length": len(
                        item.get("content") or ""
                    ),
                    "sources": item.get("sources"),
                })

    except Exception as exc:  # noqa: BLE001
        logger.exception("Full context retrieval failed")
        print(
            f"FULL CONTEXT ERROR: {type(exc).__name__}: {exc}"
        )


async def main() -> None:
    await diagnose_searches()
    await diagnose_full_context()


if __name__ == "__main__":
    asyncio.run(main())
