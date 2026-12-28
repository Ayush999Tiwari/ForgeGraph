from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.cartograph.embedding_service import MODEL_NAME
from forgegraph_api.cartograph.identifier_search import search_identifiers
from forgegraph_api.cartograph.semantic_search import search_repository
from forgegraph_api.cartograph.symbol_search import search_symbols
from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    IndexedFile,
    RepositoryIndex,
)

DEFAULT_RESULT_LIMIT = 10
MAX_RESULT_LIMIT = 50
MAX_SYMBOL_SOURCE_CHUNKS = 5
RRF_K = 60


def _ranges_overlap(
    first_start: int,
    first_end: int,
    second_start: int,
    second_end: int,
) -> bool:
    """Return whether two inclusive source ranges overlap."""
    return first_start <= second_end and second_start <= first_end


def _chunk_key(item: dict) -> tuple:
    """Return a stable identity for a source chunk."""
    start_line = item.get("start_line", item.get("chunk_start_line"))
    end_line = item.get("end_line", item.get("chunk_end_line"))
    return (
        item.get("file_path"),
        start_line,
        end_line,
        item.get("content", ""),
    )


def _find_matching_semantic_result(
    symbol: dict,
    semantic_results: list[dict],
) -> int | None:
    """Find the best semantic chunk overlapping a symbol declaration."""
    candidates = []

    for index, semantic in enumerate(semantic_results):
        if semantic.get("file_path") != symbol.get("file_path"):
            continue

        if not _ranges_overlap(
            semantic["start_line"],
            semantic["end_line"],
            symbol["start_line"],
            symbol["end_line"],
        ):
            continue

        semantic_name = semantic.get("qualified_name")
        symbol_name = symbol.get("qualified_name")
        if semantic_name and symbol_name and semantic_name != symbol_name:
            continue

        overlap_start = max(semantic["start_line"], symbol["start_line"])
        overlap_end = min(semantic["end_line"], symbol["end_line"])
        exact_name = int(bool(semantic_name and semantic_name == symbol_name))
        overlap_size = overlap_end - overlap_start + 1
        candidates.append(
            (
                exact_name,
                overlap_size,
                float(semantic.get("similarity", 0.0)),
                index,
            )
        )

    if not candidates:
        return None

    return max(candidates)[3]


def _find_matching_identifier_result(
    occurrence: dict,
    semantic_results: list[dict],
) -> int | None:
    """Find a semantic chunk containing an exact identifier occurrence."""
    for index, semantic in enumerate(semantic_results):
        if semantic.get("file_path") != occurrence.get("file_path"):
            continue
        if (
            semantic["start_line"]
            <= occurrence["line"]
            <= semantic["end_line"]
        ):
            return index
    return None


async def _load_symbol_source_chunks(
    db: AsyncSession,
    repository_id: UUID,
    symbol: dict,
    *,
    limit: int = MAX_SYMBOL_SOURCE_CHUNKS,
) -> list[dict]:
    """Hydrate a symbol-only search hit with its indexed source chunks.

    Symbol search returns declarations and line ranges, not source text.
    This query retrieves the overlapping chunks from the exact latest
    completed Cartograph index, rather than reading the live workspace.
    """
    latest_index_id = (
        select(RepositoryIndex.id)
        .where(
            RepositoryIndex.repository_id == repository_id,
            RepositoryIndex.status == "completed",
        )
        .order_by(
            RepositoryIndex.indexed_at.desc().nullslast(),
            RepositoryIndex.created_at.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )

    statement = (
        select(
            CodeEmbedding.content,
            CodeEmbedding.start_line,
            CodeEmbedding.end_line,
            CodeEmbedding.chunk_index,
            IndexedFile.file_path,
            IndexedFile.language,
        )
        .join(
            IndexedFile,
            CodeEmbedding.indexed_file_id == IndexedFile.id,
        )
        .where(
            IndexedFile.index_id == latest_index_id,
            IndexedFile.file_path == symbol["file_path"],
            CodeEmbedding.model_name == MODEL_NAME,
            CodeEmbedding.start_line <= symbol["end_line"],
            CodeEmbedding.end_line >= symbol["start_line"],
        )
        .order_by(CodeEmbedding.start_line.asc())
        .limit(limit)
    )
    result = await db.execute(statement)

    return [
        {
            "file_path": row["file_path"],
            "language": row["language"],
            "content": row["content"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
            "chunk_index": row["chunk_index"],
            "name": symbol["name"],
            "kind": symbol["kind"],
            "qualified_name": symbol["qualified_name"],
            "parent": symbol.get("parent"),
            "sources": ["symbol"],
            "semantic_similarity": None,
            "identifier_matches": [],
        }
        for row in result.mappings().all()
        if row["content"]
    ]


async def hybrid_search(
    db: AsyncSession,
    repository_id: UUID,
    query: str,
    limit: int = DEFAULT_RESULT_LIMIT,
    identifiers: list[str] | None = None,
) -> list[dict]:
    """Fuse semantic, symbol, and exact-identifier retrieval with RRF.

    Every returned result containing a source location is hydrated with
    indexed source content. Identifier search already returns its complete
    embedding chunk; symbol-only results are hydrated here.
    """
    query = query.strip()
    if not query:
        raise ValueError("Search query cannot be empty.")
    if not 1 <= limit <= MAX_RESULT_LIMIT:
        raise ValueError(f"Limit must be between 1 and {MAX_RESULT_LIMIT}.")

    candidate_limit = min(limit * 3, MAX_RESULT_LIMIT)
    semantic_results = await search_repository(
        db=db,
        repository_id=repository_id,
        query=query,
        limit=candidate_limit,
    )
    symbol_results = await search_symbols(
        db=db,
        repository_id=repository_id,
        query=query,
        limit=candidate_limit,
    )
    identifier_results = []
    if identifiers:
        identifier_results = await search_identifiers(
            db=db,
            repository_id=repository_id,
            identifiers=identifiers,
        )

    fused_by_key: dict[tuple, dict] = {}

    def merge_chunk(
        chunk: dict,
        *,
        rank_score: float,
        source: str,
    ) -> dict:
        key = _chunk_key(chunk)
        fused = fused_by_key.get(key)
        if fused is None:
            fused = {
                **chunk,
                "rrf_score": 0.0,
                "sources": [],
                "semantic_similarity": chunk.get("similarity"),
                "identifier_matches": [],
            }
            fused_by_key[key] = fused
        fused["rrf_score"] += rank_score
        if source not in fused["sources"]:
            fused["sources"].append(source)
        return fused

    # Semantic retrieval always contributes source-bearing chunks.
    for rank, item in enumerate(semantic_results, start=1):
        merge_chunk(
            item,
            rank_score=1.0 / (RRF_K + rank),
            source="semantic",
        )

    # Symbol search may find declarations outside semantic top-k. Hydrate
    # those declarations from indexed embedding chunks before returning them.
    for rank, symbol in enumerate(symbol_results, start=1):
        score = 1.0 / (RRF_K + rank)
        matching_index = _find_matching_semantic_result(
            symbol,
            semantic_results,
        )
        if matching_index is not None:
            semantic = semantic_results[matching_index]
            fused = fused_by_key[_chunk_key(semantic)]
            fused["rrf_score"] += score
            if "symbol" not in fused["sources"]:
                fused["sources"].append("symbol")
            fused.update(
                {
                    "name": symbol["name"],
                    "kind": symbol["kind"],
                    "qualified_name": symbol["qualified_name"],
                    "parent": symbol.get("parent"),
                }
            )
            continue

        hydrated_chunks = await _load_symbol_source_chunks(
            db,
            repository_id,
            symbol,
        )
        for chunk in hydrated_chunks:
            fused = merge_chunk(
                chunk,
                rank_score=score,
                source="symbol",
            )
            fused.update(
                {
                    "name": symbol["name"],
                    "kind": symbol["kind"],
                    "qualified_name": symbol["qualified_name"],
                    "parent": symbol.get("parent"),
                }
            )

    # Identifier search already returns `content` plus its original chunk
    # boundaries. Merge by chunk identity so repeated occurrences do not
    # create duplicate full-source results.
    for rank, occurrence in enumerate(identifier_results, start=1):
        score = 1.0 / (RRF_K + rank)
        chunk = {
            "file_path": occurrence["file_path"],
            "language": occurrence["language"],
            "content": occurrence["content"],
            "start_line": occurrence["chunk_start_line"],
            "end_line": occurrence["chunk_end_line"],
            "chunk_index": occurrence["chunk_index"],
        }
        fused = merge_chunk(
            chunk,
            rank_score=score,
            source="identifier",
        )
        match = {
            "identifier": occurrence["identifier"],
            "line": occurrence["line"],
            "column": occurrence["column"],
            "line_text": occurrence["line_text"],
        }
        if match not in fused["identifier_matches"]:
            fused["identifier_matches"].append(match)

    results = sorted(
        fused_by_key.values(),
        key=lambda item: item["rrf_score"],
        reverse=True,
    )
    return [
        {
            **item,
            "rrf_score": round(item["rrf_score"], 6),
        }
        for item in results[:limit]
        if item.get("content")
    ]
