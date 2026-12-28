import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.cartograph.context_retrieval import (
    extract_identifier_candidates,
    retrieve_indexed_file_context,
)
from forgegraph_api.cartograph.hybrid_search import hybrid_search
from forgegraph_api.cartograph.impact_analysis import analyze_impact
from forgegraph_api.cartograph.test_selection import select_regression_tests
from forgegraph_api.models.cartograph import RepositoryIndex
from forgegraph_api.models.repository import Repository

MAX_EXPLORE_REPOSITORIES = 5
MAX_EXPLORE_FILES = 20
MAX_EXPLORE_SYMBOLS = 20
MAX_EXPLORE_RESULTS = 12
MAX_EXPLORE_TOKEN_BUDGET = 1_200


def _compact_impact(report: dict[str, Any] | None) -> dict[str, Any] | None:
    if not report:
        return None

    return {
        "available": report.get("available", False),
        "risk_level": report.get("risk_level", "unknown"),
        "dependency_depth": report.get("dependency_depth", 0),
        "symbol_traversal_depth": report.get("symbol_traversal_depth", 0),
        "affected_files": report.get("affected_files", [])[:12],
        "affected_symbols": report.get("affected_symbols", [])[:16],
        "symbol_references": report.get("symbol_references", [])[:16],
        "warnings": report.get("warnings", [])[:8],
    }


def _chunk_identity(chunk: dict[str, Any]) -> tuple[Any, ...]:
    return (
        chunk.get("file_path"),
        chunk.get("start_line"),
        chunk.get("end_line"),
        chunk.get("content"),
    )


def _append_chunks(
    items: list[dict[str, Any]],
    *,
    source_chunks: list[dict[str, Any]],
    seen_chunks: set[tuple[Any, ...]],
    remaining_characters: int,
) -> int:
    for item in items:
        if not isinstance(item, dict) or not item.get("content"):
            continue
        identity = _chunk_identity(item)
        if identity in seen_chunks:
            continue
        size = len(
            json.dumps(
                item,
                ensure_ascii=False,
                default=str,
                separators=(",", ":"),
            )
        )
        if size > remaining_characters:
            continue
        source_chunks.append(item)
        seen_chunks.add(identity)
        remaining_characters -= size

    return remaining_characters


async def cartograph_explore(
    *,
    query: str = "",
    focus_files: list[str] | None = None,
    focus_symbols: list[str] | None = None,
    max_results: int = 8,
    token_budget: int = 1_000,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return one bounded hybrid-search, graph-impact and source-evidence bundle."""

    query = query.strip() if isinstance(query, str) else ""
    normalized_files = list(
        dict.fromkeys(
            path.replace("\\", "/").strip("/")
            for path in (focus_files or [])
            if isinstance(path, str) and path.strip()
        )
    )[:MAX_EXPLORE_FILES]
    normalized_symbols = list(
        dict.fromkeys(
            symbol.strip()
            for symbol in (focus_symbols or [])
            if isinstance(symbol, str) and symbol.strip()
        )
    )[:MAX_EXPLORE_SYMBOLS]

    if not query and not normalized_files and not normalized_symbols:
        return {
            "status": "invalid_request",
            "error": "Provide a query, focus_files, or focus_symbols.",
        }

    if not 1 <= max_results <= MAX_EXPLORE_RESULTS:
        return {
            "status": "invalid_request",
            "error": f"max_results must be between 1 and {MAX_EXPLORE_RESULTS}.",
        }

    if not 200 <= token_budget <= MAX_EXPLORE_TOKEN_BUDGET:
        return {
            "status": "invalid_request",
            "error": (
                "token_budget must be between 200 and "
                f"{MAX_EXPLORE_TOKEN_BUDGET}."
            ),
        }

    execution_context = context or {}
    db = execution_context.get("db")
    project_id = execution_context.get("project_id")

    if not isinstance(db, AsyncSession) or project_id is None:
        return {
            "status": "unavailable",
            "error": "Cartograph exploration requires an execution project context.",
        }

    repository_result = await db.execute(
        select(Repository.id, Repository.full_name)
        .where(Repository.project_id == project_id)
        .order_by(Repository.full_name.asc())
        .limit(MAX_EXPLORE_REPOSITORIES)
    )
    repositories = repository_result.mappings().all()

    if not repositories:
        return {
            "status": "unavailable",
            "error": "No repositories are linked to this execution project.",
        }

    remaining_characters = token_budget * 4
    repository_results = []
    global_warnings = []

    for repository in repositories:
        repository_id = repository["id"]
        repository_name = repository["full_name"]

        index_result = await db.execute(
            select(RepositoryIndex)
            .where(
                RepositoryIndex.repository_id == repository_id,
                RepositoryIndex.status.in_(("completed", "partial")),
            )
            .order_by(
                RepositoryIndex.indexed_at.desc().nullslast(),
                RepositoryIndex.created_at.desc(),
            )
            .limit(1)
        )
        index = index_result.scalar_one_or_none()

        if index is None:
            repository_results.append(
                {
                    "repository": repository_name,
                    "status": "index_missing",
                    "warnings": ["No completed or partial Cartograph index exists."],
                }
            )
            continue

        warnings = []
        search_hits = []

        if query and index.status == "completed":
            search_hits = await hybrid_search(
                db=db,
                repository_id=repository_id,
                query=query,
                limit=max_results,
                identifiers=extract_identifier_candidates(query),
            )
        elif query:
            warnings.append(
                "Semantic and hybrid search were skipped because the latest "
                "repository index is partial."
            )

        graph_targets = normalized_files or list(
            dict.fromkeys(
                item.get("file_path")
                for item in search_hits[:3]
                if isinstance(item.get("file_path"), str)
            )
        )

        impact_report = None
        regression_report = None

        if index.status == "completed" and (graph_targets or normalized_symbols):
            impact_report = await analyze_impact(
                db,
                index_id=index.id,
                target_files=graph_targets,
                target_symbols=normalized_symbols,
                max_depth=3,
                max_affected_files=60,
            )

            if impact_report.get("available"):
                regression_report = await select_regression_tests(
                    db,
                    index_id=index.id,
                    impact_report=impact_report,
                    max_tests=8,
                )
        elif graph_targets or normalized_symbols:
            warnings.append(
                "Impact and regression-test analysis require a completed index."
            )

        source_chunks = []
        seen_chunks = set()

        if normalized_files and remaining_characters > 0:
            exact_evidence = await retrieve_indexed_file_context(
                db=db,
                index_id=index.id,
                file_paths=normalized_files,
                max_chunks=min(max_results, 8),
                max_characters=remaining_characters,
            )
            remaining_characters = _append_chunks(
                exact_evidence.get("source_chunks", []),
                source_chunks=source_chunks,
                seen_chunks=seen_chunks,
                remaining_characters=remaining_characters,
            )
            warnings.extend(exact_evidence.get("warnings", []))

        remaining_characters = _append_chunks(
            search_hits,
            source_chunks=source_chunks,
            seen_chunks=seen_chunks,
            remaining_characters=remaining_characters,
        )

        related_paths = []
        if impact_report and impact_report.get("available"):
            related_paths.extend(
                item.get("file_path")
                for item in impact_report.get("affected_files", [])
                if isinstance(item, dict)
                and isinstance(item.get("file_path"), str)
                and item.get("file_path") not in normalized_files
            )

        if regression_report and regression_report.get("available"):
            related_paths.extend(
                item.get("file_path")
                for item in regression_report.get("selected_tests", [])
                if isinstance(item, dict)
                and isinstance(item.get("file_path"), str)
            )

        related_paths = list(dict.fromkeys(related_paths))[:12]

        if related_paths and remaining_characters > 0:
            related_evidence = await retrieve_indexed_file_context(
                db=db,
                index_id=index.id,
                file_paths=related_paths,
                max_chunks=min(max_results, 8),
                max_characters=remaining_characters,
            )
            remaining_characters = _append_chunks(
                related_evidence.get("source_chunks", []),
                source_chunks=source_chunks,
                seen_chunks=seen_chunks,
                remaining_characters=remaining_characters,
            )
            warnings.extend(related_evidence.get("warnings", []))

        repository_results.append(
            {
                "repository": repository_name,
                "index_id": str(index.id),
                "index_status": index.status,
                "commit_sha": index.commit_sha,
                "search_hits": [
                    {
                        key: item[key]
                        for key in (
                            "file_path",
                            "language",
                            "start_line",
                            "end_line",
                            "symbol_name",
                            "symbol_kind",
                            "name",
                            "kind",
                            "qualified_name",
                            "sources",
                            "rrf_score",
                            "similarity",
                        )
                        if key in item
                    }
                    for item in search_hits[:max_results]
                ],
                "source_chunks": source_chunks,
                "impact": _compact_impact(impact_report),
                "regression_tests": (
                    regression_report.get("selected_tests", [])[:8]
                    if regression_report
                    else []
                ),
                "warnings": warnings[:12],
            }
        )

    return {
        "status": "ok",
        "query": query,
        "repositories": repository_results,
        "source_character_budget": token_budget * 4,
        "source_characters_returned": token_budget * 4 - remaining_characters,
        "warnings": global_warnings,
    }
