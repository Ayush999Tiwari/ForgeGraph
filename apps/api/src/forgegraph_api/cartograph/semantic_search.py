
import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.cartograph.embedding_service import (
    MODEL_NAME,
    generate_embeddings,
)
from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
)

DEFAULT_RESULT_LIMIT = 10
MAX_RESULT_LIMIT = 50


async def search_repository(
    db: AsyncSession,
    repository_id: UUID,
    query: str,
    limit: int = DEFAULT_RESULT_LIMIT,
) -> list[dict]:
    """
    Retrieve semantically relevant code chunks from the latest
    completed repository index, enriched with symbol metadata.
    """

    query = query.strip()

    if not query:
        raise ValueError("Search query cannot be empty.")

    if not 1 <= limit <= MAX_RESULT_LIMIT:
        raise ValueError(
            f"Limit must be between 1 and {MAX_RESULT_LIMIT}."
        )

    query_embeddings = await asyncio.to_thread(
        generate_embeddings,
        [query],
    )

    query_embedding = query_embeddings[0]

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

    distance = CodeEmbedding.embedding.cosine_distance(
        query_embedding
    )

    # Find the smallest symbol enclosing the retrieved chunk.
    symbol_name = (
        select(IndexedSymbol.name)
        .where(
            IndexedSymbol.indexed_file_id
            == CodeEmbedding.indexed_file_id,
            IndexedSymbol.start_line
            <= CodeEmbedding.start_line,
            IndexedSymbol.end_line
            >= CodeEmbedding.end_line,
        )
        .order_by(
            (
                IndexedSymbol.end_line
                - IndexedSymbol.start_line
            ).asc()
        )
        .limit(1)
        .scalar_subquery()
    )

    symbol_kind = (
        select(IndexedSymbol.kind)
        .where(
            IndexedSymbol.indexed_file_id
            == CodeEmbedding.indexed_file_id,
            IndexedSymbol.start_line
            <= CodeEmbedding.start_line,
            IndexedSymbol.end_line
            >= CodeEmbedding.end_line,
        )
        .order_by(
            (
                IndexedSymbol.end_line
                - IndexedSymbol.start_line
            ).asc()
        )
        .limit(1)
        .scalar_subquery()
    )

    qualified_name = (
        select(IndexedSymbol.qualified_name)
        .where(
            IndexedSymbol.indexed_file_id
            == CodeEmbedding.indexed_file_id,
            IndexedSymbol.start_line
            <= CodeEmbedding.start_line,
            IndexedSymbol.end_line
            >= CodeEmbedding.end_line,
        )
        .order_by(
            (
                IndexedSymbol.end_line
                - IndexedSymbol.start_line
            ).asc()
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
            symbol_name.label("symbol_name"),
            symbol_kind.label("symbol_kind"),
            qualified_name.label("qualified_name"),
            distance.label("distance"),
        )
        .join(
            IndexedFile,
            CodeEmbedding.indexed_file_id == IndexedFile.id,
        )
        .where(
            IndexedFile.index_id == latest_index_id,
            CodeEmbedding.model_name == MODEL_NAME,
        )
        .order_by(distance.asc())
        .limit(limit)
    )

    result = await db.execute(statement)

    rows = result.mappings().all()

    return [
        {
            "file_path": row["file_path"],
            "language": row["language"],
            "content": row["content"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
            "chunk_index": row["chunk_index"],
            "symbol_name": row["symbol_name"],
            "symbol_kind": row["symbol_kind"],
            "qualified_name": row["qualified_name"],
            "similarity": round(
                1.0 - float(row["distance"]),
                4,
            ),
        }
        for row in rows
    ]
