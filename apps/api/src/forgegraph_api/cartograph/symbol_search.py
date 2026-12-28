
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.cartograph import (
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
)

DEFAULT_RESULT_LIMIT = 20
MAX_RESULT_LIMIT = 100


async def search_symbols(
    db: AsyncSession,
    repository_id: UUID,
    query: str,
    kind: str | None = None,
    exact: bool = False,
    limit: int = DEFAULT_RESULT_LIMIT,
) -> list[dict]:
    """
    Search symbols in the latest completed repository index.

    Ranking priority:
    1. Exact symbol name.
    2. Exact qualified name.
    3. Symbol name prefix.
    4. Qualified name prefix.
    5. Partial name or qualified-name match.
    """

    query = query.strip()

    if not query:
        raise ValueError("Symbol search query cannot be empty.")

    if not 1 <= limit <= MAX_RESULT_LIMIT:
        raise ValueError(
            f"Limit must be between 1 and {MAX_RESULT_LIMIT}."
        )

    normalized_query = query.lower()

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

    name_lower = func.lower(IndexedSymbol.name)
    qualified_name_lower = func.lower(
        IndexedSymbol.qualified_name
    )

    if exact:
        search_condition = (
            name_lower == normalized_query
        ) | (
            qualified_name_lower == normalized_query
        )

        relevance_order = case(
            (name_lower == normalized_query, 0),
            (qualified_name_lower == normalized_query, 1),
            else_=2,
        )

    else:
        search_condition = (
            name_lower.contains(
                normalized_query,
                autoescape=True,
            )
        ) | (
            qualified_name_lower.contains(
                normalized_query,
                autoescape=True,
            )
        )

        relevance_order = case(
            (name_lower == normalized_query, 0),
            (qualified_name_lower == normalized_query, 1),
            (name_lower.startswith(normalized_query), 2),
            (qualified_name_lower.startswith(normalized_query), 3),
            else_=4,
        )

    statement = (
        select(
            IndexedSymbol.name,
            IndexedSymbol.kind,
            IndexedSymbol.language,
            IndexedSymbol.qualified_name,
            IndexedSymbol.parent,
            IndexedSymbol.start_line,
            IndexedSymbol.end_line,
            IndexedFile.file_path,
        )
        .join(
            IndexedFile,
            IndexedSymbol.indexed_file_id == IndexedFile.id,
        )
        .where(
            IndexedFile.index_id == latest_index_id,
            search_condition,
        )
    )

    if kind:
        statement = statement.where(
            func.lower(IndexedSymbol.kind) == kind.lower()
        )

    statement = (
        statement
        .order_by(
            relevance_order.asc(),
            name_lower.asc(),
            IndexedFile.file_path.asc(),
            IndexedSymbol.start_line.asc(),
        )
        .limit(limit)
    )

    result = await db.execute(statement)
    rows = result.mappings().all()

    return [
        {
            "name": row["name"],
            "kind": row["kind"],
            "language": row["language"],
            "qualified_name": row["qualified_name"],
            "parent": row["parent"],
            "file_path": row["file_path"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
        }
        for row in rows
    ]
