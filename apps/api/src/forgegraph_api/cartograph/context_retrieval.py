
import json
import logging
import re
import uuid
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.cartograph.hybrid_search import hybrid_search
from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    DependencyEdge,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
    UnresolvedImport,
)
from forgegraph_api.models.repository import Repository

logger = logging.getLogger(__name__)

CONTEXT_RETRIEVAL_LIMIT = 24
MAX_CONTEXT_RESULTS_PER_REPOSITORY = 18
MAX_CONTEXT_CHARACTERS = 30_000
MAX_CONTEXT_OVERVIEW_CHARACTERS = 8_000
MAX_IDENTIFIERS = 20
MAX_OVERVIEW_FILES = 250
MAX_OVERVIEW_SYMBOLS = 160
MAX_OVERVIEW_DEPENDENCIES = 120
MAX_OVERVIEW_UNRESOLVED_IMPORTS = 60

MAX_EXACT_FILE_PATHS = 50
MAX_EXACT_SOURCE_CHUNKS = 150
MAX_EXACT_SOURCE_CHARACTERS = 24_000

BACKTICK_PATTERN = re.compile(r"`([^`]+)`")

CODE_IDENTIFIER_PATTERN = re.compile(
    r"(?<![\w$])"
    r"(?:"
    r"[A-Za-z_$][A-Za-z0-9_$]*_[A-Za-z0-9_$]+"
    r"|"
    r"[A-Za-z_$][A-Za-z0-9_$]*[a-z0-9][A-Z][A-Za-z0-9_$]*"
    r"|"
    r"[A-Z][A-Z0-9_$]{2,}"
    r")"
    r"(?![\w$])"
)

SIMPLE_IDENTIFIER_PATTERN = re.compile(
    r"^[A-Za-z_$][A-Za-z0-9_$]*$"
)


def _serialized_size(value: dict) -> int:
    return len(
        json.dumps(
            value,
            ensure_ascii=False,
            default=str,
            separators=(",", ":"),
        )
    )


def _chunk_dedup_key(
    repository_id: uuid.UUID,
    item: dict,
) -> tuple:
    content = item.get("content") or ""
    normalized_content = (
        content.replace("\r\n", "\n")
        .replace("\r", "\n")
        .strip()
    )

    return (
        repository_id,
        item.get("file_path"),
        normalized_content,
    )


def _compact_overview(
    overview: dict,
    max_characters: int,
) -> dict:
    compact = dict(overview)

    def size() -> int:
        return _serialized_size({"overview": compact})

    for key in (
        "symbols",
        "dependencies",
        "unresolved_imports",
        "source_file_paths",
        "repository_file_paths",
        "matching_repository_paths",
        "manifest_files",
    ):
        if isinstance(compact.get(key), list):
            compact[key] = [
                dict(item) if isinstance(item, dict) else item
                for item in compact[key]
            ]

    collection_limits = {
        "symbols": 40,
        "dependencies": 30,
        "unresolved_imports": 20,
        "source_file_paths": 80,
        "repository_file_paths": 80,
        "matching_repository_paths": 40,
        "manifest_files": 2,
    }

    for key, limit in collection_limits.items():
        values = compact.get(key)
        if isinstance(values, list) and len(values) > limit:
            compact[key] = values[:limit]

    for manifest in compact.get("manifest_files", []):
        if not isinstance(manifest, dict):
            continue

        content = manifest.get("content") or ""
        if len(content) > 600:
            manifest["content"] = content[:600]
            manifest["content_truncated"] = True

    if size() <= max_characters:
        return compact

    smaller_limits = {
        "symbols": 20,
        "dependencies": 15,
        "unresolved_imports": 10,
        "matching_repository_paths": 20,
        "repository_file_paths": 40,
        "source_file_paths": 40,
        "manifest_files": 1,
    }

    for key, limit in smaller_limits.items():
        values = compact.get(key)
        if isinstance(values, list):
            compact[key] = values[:limit]

        if size() <= max_characters:
            return compact

    for key in (
        "dependencies",
        "unresolved_imports",
        "symbols",
        "matching_repository_paths",
        "manifest_files",
        "repository_file_paths",
        "source_file_paths",
    ):
        compact.pop(key, None)

        if size() <= max_characters:
            return compact

    essential_keys = (
        "repository",
        "index_available",
        "index_status",
        "commit_sha",
        "indexed_at",
        "coverage",
        "language_counts",
        "index_metadata",
    )

    compact = {
        key: compact[key]
        for key in essential_keys
        if key in compact
    }

    if size() <= max_characters:
        return compact

    compact.pop("index_metadata", None)

    if size() <= max_characters:
        return compact

    compact.pop("language_counts", None)

    if size() <= max_characters:
        return compact

    compact.pop("coverage", None)

    if size() <= max_characters:
        return compact

    return {
        "repository": overview.get("repository"),
        "index_available": overview.get("index_available", False),
    }


def _compact_package(
    package: dict,
    max_characters: int,
) -> tuple[dict, int]:
    if max_characters <= 0:
        return {}, 0

    repository_name = package["repository"]
    original_overview = package["overview"]
    original_code = package.get("relevant_code", [])

    overview_budget = min(
        MAX_CONTEXT_OVERVIEW_CHARACTERS,
        max(256, max_characters // 3),
        max_characters,
    )

    overview = _compact_overview(
        original_overview,
        overview_budget,
    )

    compact_package = {
        "repository": repository_name,
        "overview": overview,
        "relevant_code": [],
    }

    def current_size() -> int:
        return _serialized_size(compact_package)

    if current_size() > max_characters:
        overview = _compact_overview(
            original_overview,
            max(64, max_characters // 4),
        )
        compact_package["overview"] = overview

    if current_size() > max_characters:
        return {}, 0

    retained_chunks = compact_package["relevant_code"]
    skipped_chunks = 0
    skipped_source_characters = 0

    for item in original_code:
        retained_chunks.append(dict(item))

        if current_size() <= max_characters:
            continue

        retained_chunks.pop()
        skipped_chunks += 1
        skipped_source_characters += len(
            item.get("content") or ""
        )

    final_size = current_size()

    logger.info(
        "Cartograph package compaction | repository=%s | "
        "overview_chars=%s | source_chunks_retained=%s | "
        "source_chunks_skipped=%s | skipped_source_chars=%s | "
        "final_chars=%s | budget=%s",
        repository_name,
        _serialized_size({"overview": compact_package["overview"]}),
        len(retained_chunks),
        skipped_chunks,
        skipped_source_characters,
        final_size,
        max_characters,
    )

    return compact_package, final_size


def extract_identifier_candidates(query: str) -> list[str]:
    identifiers = []
    seen = set()

    def add_identifier(identifier: str) -> None:
        identifier = identifier.strip()

        if (
            not identifier
            or identifier in seen
            or len(identifier) < 2
        ):
            return

        seen.add(identifier)
        identifiers.append(identifier)

    for quoted_text in BACKTICK_PATTERN.findall(query):
        for token in re.split(r"[.:/\\\s]+", quoted_text):
            if SIMPLE_IDENTIFIER_PATTERN.fullmatch(token):
                add_identifier(token)

    for match in CODE_IDENTIFIER_PATTERN.finditer(query):
        add_identifier(match.group(0))

    return identifiers[:MAX_IDENTIFIERS]


async def retrieve_indexed_file_context(
    db: AsyncSession,
    *,
    index_id: uuid.UUID,
    file_paths: list[str],
    max_chunks: int = MAX_EXACT_SOURCE_CHUNKS,
    max_characters: int = MAX_EXACT_SOURCE_CHARACTERS,
) -> dict:
    """
    Retrieve source chunks for exact paths from one Cartograph index.

    This is deterministic file-scoped retrieval, not semantic search.
    It returns complete chunks only and never substitutes another file.
    """

    if not 1 <= max_chunks <= MAX_EXACT_SOURCE_CHUNKS:
        raise ValueError(
            f"max_chunks must be between 1 and {MAX_EXACT_SOURCE_CHUNKS}"
        )

    if not 1 <= max_characters <= MAX_CONTEXT_CHARACTERS:
        raise ValueError(
            f"max_characters must be between 1 and {MAX_CONTEXT_CHARACTERS}"
        )

    normalized_paths = list(
        dict.fromkeys(
            path.replace("\\", "/").strip("/")
            for path in file_paths
            if isinstance(path, str) and path.strip()
        )
    )[:MAX_EXACT_FILE_PATHS]

    if not normalized_paths:
        return {
            "available": False,
            "index_id": str(index_id),
            "requested_files": [],
            "matched_files": [],
            "files_without_chunks": [],
            "source_chunks": [],
            "warnings": ["No valid file paths were supplied."],
        }

    index_result = await db.execute(
        select(
            RepositoryIndex.id,
            RepositoryIndex.repository_id,
            RepositoryIndex.status,
            RepositoryIndex.commit_sha,
        ).where(RepositoryIndex.id == index_id)
    )
    index = index_result.mappings().one_or_none()

    if index is None:
        return {
            "available": False,
            "index_id": str(index_id),
            "requested_files": normalized_paths,
            "matched_files": [],
            "files_without_chunks": [],
            "source_chunks": [],
            "warnings": ["Repository index does not exist."],
        }

    file_result = await db.execute(
        select(
            IndexedFile.id,
            IndexedFile.file_path,
            IndexedFile.language,
        ).where(
            IndexedFile.index_id == index_id,
            IndexedFile.file_path.in_(normalized_paths),
        )
    )

    file_rows = file_result.mappings().all()
    file_by_id = {
        row["id"]: row
        for row in file_rows
    }

    matched_paths = {
        row["file_path"]
        for row in file_rows
    }

    missing_paths = [
        path
        for path in normalized_paths
        if path not in matched_paths
    ]

    if not file_by_id:
        return {
            "available": True,
            "index_id": str(index_id),
            "commit_sha": index["commit_sha"],
            "requested_files": normalized_paths,
            "matched_files": [],
            "unmatched_files": missing_paths,
            "files_without_chunks": [],
            "source_chunks": [],
            "warnings": ["None of the requested paths exist in this index."],
        }

    embedding_result = await db.execute(
        select(
            CodeEmbedding.indexed_file_id,
            CodeEmbedding.chunk_index,
            CodeEmbedding.content,
            CodeEmbedding.start_line,
            CodeEmbedding.end_line,
            CodeEmbedding.model_name,
        )
        .where(
            CodeEmbedding.indexed_file_id.in_(list(file_by_id)),
        )
        .order_by(
            CodeEmbedding.indexed_file_id,
            CodeEmbedding.chunk_index,
        )
    )

    chunks = []
    source_characters = 0
    skipped_chunks = 0
    files_with_chunks = set()

    for row in embedding_result.mappings():
        file_row = file_by_id[row["indexed_file_id"]]
        content = row["content"] or ""

        if not content:
            continue

        if len(chunks) >= max_chunks:
            skipped_chunks += 1
            continue

        chunk = {
            "file_path": file_row["file_path"],
            "language": file_row["language"],
            "chunk_index": row["chunk_index"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
            "model_name": row["model_name"],
            "content": content,
        }

        chunk_size = _serialized_size(chunk)

        if source_characters + chunk_size > max_characters:
            skipped_chunks += 1
            continue

        chunks.append(chunk)
        files_with_chunks.add(file_row["file_path"])
        source_characters += chunk_size

    files_without_chunks = sorted(
        matched_paths - files_with_chunks
    )

    warnings = []

    if missing_paths:
        warnings.append(
            f"{len(missing_paths)} requested paths were not present in the index."
        )

    if files_without_chunks:
        warnings.append(
            f"{len(files_without_chunks)} indexed files have no retrieved source chunks."
        )

    if skipped_chunks:
        warnings.append(
            f"{skipped_chunks} source chunks were omitted by the context budget."
        )

    if index["status"] != "completed":
        warnings.append(
            f"Source comes from a {index['status']} index; coverage may be incomplete."
        )

    return {
        "available": True,
        "index_id": str(index_id),
        "repository_id": str(index["repository_id"]),
        "commit_sha": index["commit_sha"],
        "index_status": index["status"],
        "requested_files": normalized_paths,
        "matched_files": sorted(matched_paths),
        "unmatched_files": missing_paths,
        "files_without_chunks": files_without_chunks,
        "source_chunk_count": len(chunks),
        "source_characters": source_characters,
        "source_chunks_truncated": bool(skipped_chunks),
        "source_chunks": chunks,
        "warnings": warnings,
    }


async def _build_repository_overview(
    db: AsyncSession,
    repository: Repository,
    query: str,
) -> dict | None:
    index_result = await db.execute(
        select(RepositoryIndex)
        .where(
            RepositoryIndex.repository_id == repository.id,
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
        return {
            "repository": repository.full_name,
            "index_available": False,
            "warning": "No completed or partial Cartograph index exists.",
        }

    file_result = await db.execute(
        select(
            IndexedFile.id,
            IndexedFile.file_path,
            IndexedFile.language,
            IndexedFile.symbol_count,
            IndexedFile.import_count,
            IndexedFile.has_syntax_errors,
            IndexedFile.imports_json,
        )
        .where(IndexedFile.index_id == index.id)
        .order_by(IndexedFile.file_path.asc())
    )

    file_rows = list(file_result.mappings().all())
    file_by_id = {
        row["id"]: row["file_path"]
        for row in file_rows
    }

    language_counts = Counter(row["language"] for row in file_rows)

    symbol_result = await db.execute(
        select(
            IndexedSymbol.name,
            IndexedSymbol.qualified_name,
            IndexedSymbol.kind,
            IndexedSymbol.language,
            IndexedSymbol.start_line,
            IndexedSymbol.end_line,
            IndexedFile.file_path,
        )
        .join(
            IndexedFile,
            IndexedFile.id == IndexedSymbol.indexed_file_id,
        )
        .where(IndexedFile.index_id == index.id)
        .order_by(
            IndexedFile.file_path.asc(),
            IndexedSymbol.start_line.asc(),
        )
        .limit(MAX_OVERVIEW_SYMBOLS)
    )

    symbols = [
        {
            "name": row.name,
            "qualified_name": row.qualified_name,
            "kind": row.kind,
            "language": row.language,
            "file_path": row.file_path,
            "start_line": row.start_line,
            "end_line": row.end_line,
        }
        for row in symbol_result
    ]

    edge_result = await db.execute(
        select(
            DependencyEdge.source_file_id,
            DependencyEdge.target_file_id,
            DependencyEdge.import_line,
            DependencyEdge.language,
        )
        .join(
            IndexedFile,
            IndexedFile.id == DependencyEdge.source_file_id,
        )
        .where(IndexedFile.index_id == index.id)
        .order_by(
            DependencyEdge.source_file_id,
            DependencyEdge.import_line,
        )
        .limit(MAX_OVERVIEW_DEPENDENCIES)
    )

    dependencies = [
        {
            "source": file_by_id.get(row.source_file_id),
            "target": file_by_id.get(row.target_file_id),
            "line": row.import_line,
            "language": row.language,
        }
        for row in edge_result
        if file_by_id.get(row.source_file_id)
        and file_by_id.get(row.target_file_id)
    ]

    unresolved_result = await db.execute(
        select(
            UnresolvedImport.statement,
            UnresolvedImport.language,
            UnresolvedImport.import_line,
            IndexedFile.file_path,
        )
        .join(
            IndexedFile,
            IndexedFile.id == UnresolvedImport.indexed_file_id,
        )
        .where(IndexedFile.index_id == index.id)
        .order_by(
            IndexedFile.file_path.asc(),
            UnresolvedImport.import_line.asc(),
        )
        .limit(MAX_OVERVIEW_UNRESOLVED_IMPORTS)
    )

    unresolved_imports = [
        {
            "file_path": row.file_path,
            "statement": row.statement,
            "language": row.language,
            "line": row.import_line,
        }
        for row in unresolved_result
    ]

    paths = [row["file_path"] for row in file_rows]

    metadata = index.metadata_json or {}
    repository_metadata = (
        metadata.get("repository_metadata")
        or metadata.get("repository_overview")
        or {}
    )

    failed_count = metadata.get("failed_file_count", 0)
    manifest_files = repository_metadata.get("manifest_files", [])

    query_terms = {
        token.lower()
        for token in re.findall(r"[A-Za-z0-9_.-]+", query)
        if len(token) >= 3
    }

    manifest_files = sorted(
        manifest_files,
        key=lambda item: (
            -sum(
                term in (
                    (item.get("file_path") or "")
                    + " "
                    + (item.get("content") or "")
                ).lower()
                for term in query_terms
            ),
            "/" in (item.get("file_path") or ""),
            item.get("file_path") or "",
        ),
    )

    all_repository_paths = repository_metadata.get("file_paths", paths)

    matching_repository_paths = [
        path
        for path in all_repository_paths
        if any(term in path.lower() for term in query_terms)
    ][:100]

    overview = {
        "repository": repository.full_name,
        "index_available": True,
        "index_id": str(index.id),
        "index_status": index.status,
        "commit_sha": index.commit_sha,
        "indexed_at": (
            index.indexed_at.isoformat()
            if index.indexed_at
            else None
        ),
        "coverage": {
            "indexed_source_files": len(file_rows),
            "declared_source_files": metadata.get(
                "discovered_file_count",
                index.file_count,
            ),
            "failed_source_files": failed_count,
            "symbols": index.symbol_count,
            "dependency_edges": index.dependency_count,
            "is_partial": (
                index.status == "partial" or bool(failed_count)
            ),
        },
        "language_counts": dict(sorted(language_counts.items())),
        "source_file_paths": paths[:MAX_OVERVIEW_FILES],
        "source_file_paths_truncated": (
            len(paths) > MAX_OVERVIEW_FILES
        ),
        "repository_file_count": repository_metadata.get(
            "file_count",
            len(paths),
        ),
        "repository_file_paths": repository_metadata.get(
            "file_paths",
            paths,
        )[:500],
        "repository_file_paths_truncated": (
            repository_metadata.get("file_paths_truncated", False)
            or len(all_repository_paths) > 500
        ),
        "matching_repository_paths": matching_repository_paths,
        "manifest_files": [
            {
                "file_path": item.get("file_path"),
                "content": (item.get("content") or "")[:2500],
                "content_truncated": (
                    item.get("content_truncated", False)
                    or len(item.get("content") or "") > 2500
                ),
            }
            for item in manifest_files[:5]
        ],
        "manifest_files_truncated": (
            repository_metadata.get(
                "manifest_count",
                len(manifest_files),
            )
            > min(len(manifest_files), 5)
        ),
        "symbols": symbols,
        "symbols_truncated": index.symbol_count > len(symbols),
        "dependencies": dependencies,
        "dependencies_truncated": (
            index.dependency_count > len(dependencies)
        ),
        "unresolved_imports": unresolved_imports,
        "unresolved_imports_truncated": (
            metadata.get("unresolved_import_count", 0)
            > len(unresolved_imports)
        ),
        "index_metadata": {
            key: metadata.get(key)
            for key in (
                "discovered_file_count",
                "failed_file_count",
                "unresolved_import_count",
                "persisted_file_count",
                "persisted_symbol_count",
                "persisted_dependency_count",
                "persisted_embedding_count",
                "persisted_symbol_reference_count",
                "resolved_symbol_reference_count",
                "reused_file_count",
            )
            if key in metadata
        },
    }

    return overview


async def retrieve_repository_context(
    db: AsyncSession,
    project_id: uuid.UUID,
    query: str,
) -> list[dict]:
    repo_result = await db.execute(
        select(Repository)
        .where(Repository.project_id == project_id)
        .order_by(Repository.full_name.asc())
    )

    repositories = repo_result.scalars().all()

    logger.info(
        "Cartograph repositories fetched | project=%s | count=%s",
        project_id,
        len(repositories),
    )

    identifiers = extract_identifier_candidates(query)

    repository_context = []
    seen_chunks = set()
    context_characters = 0

    for repository in repositories:
        overview = await _build_repository_overview(
            db,
            repository,
            query,
        )

        if overview is None:
            logger.warning(
                "Cartograph overview unavailable | repository=%s",
                repository.full_name,
            )
            continue

        search_results = []

        if overview.get("index_available"):
            try:
                search_results = await hybrid_search(
                    db=db,
                    repository_id=repository.id,
                    query=query,
                    limit=CONTEXT_RETRIEVAL_LIMIT,
                    identifiers=identifiers,
                )
            except Exception:
                logger.exception(
                    "Cartograph hybrid search failed | repository=%s",
                    repository.full_name,
                )
                overview["search_warning"] = (
                    "Hybrid code retrieval failed; structural index data "
                    "is still available."
                )

        selected_results = []
        local_seen_chunks = set()

        for item in search_results:
            content = item.get("content")

            if not content:
                continue

            chunk_key = _chunk_dedup_key(repository.id, item)

            if (
                chunk_key in seen_chunks
                or chunk_key in local_seen_chunks
            ):
                continue

            if len(selected_results) >= MAX_CONTEXT_RESULTS_PER_REPOSITORY:
                break

            selected_results.append(item)
            local_seen_chunks.add(chunk_key)

        package = {
            "repository": repository.full_name,
            "overview": overview,
            "relevant_code": selected_results,
        }

        initial_size = _serialized_size(package)
        remaining_budget = MAX_CONTEXT_CHARACTERS - context_characters

        logger.info(
            "Cartograph package assembled | repository=%s | "
            "code_chunks=%s | initial_chars=%s | remaining_budget=%s",
            repository.full_name,
            len(selected_results),
            initial_size,
            remaining_budget,
        )

        if remaining_budget <= 0:
            logger.warning(
                "Cartograph context budget exhausted | repository=%s",
                repository.full_name,
            )
            break

        package, package_size = _compact_package(
            package,
            remaining_budget,
        )

        if not package:
            logger.warning(
                "Cartograph package exceeds remaining context budget | "
                "repository=%s | remaining_budget=%s",
                repository.full_name,
                remaining_budget,
            )
            continue

        for item in package.get("relevant_code", []):
            seen_chunks.add(
                _chunk_dedup_key(repository.id, item)
            )

        repository_context.append(package)
        context_characters += package_size

        retained_code = package.get("relevant_code", [])
        retained_source_characters = sum(
            len(item.get("content") or "")
            for item in retained_code
        )

        logger.info(
            "Cartograph package appended | repository=%s | "
            "code_chunks=%s | source_chars=%s | chars=%s | total_chars=%s",
            repository.full_name,
            len(retained_code),
            retained_source_characters,
            package_size,
            context_characters,
        )

    logger.info(
        "Cartograph context completed | project=%s | repositories=%s | chars=%s",
        project_id,
        len(repository_context),
        context_characters,
    )

    return repository_context
