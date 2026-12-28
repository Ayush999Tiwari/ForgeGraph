
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from forgegraph_api.core.dependencies import CurrentUser, DbSession
from forgegraph_api.models import Project, Repository
from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
)

router = APIRouter(prefix="/cartograph", tags=["Cartograph"])


async def _get_latest_owned_index(
    repository_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(RepositoryIndex)
        .join(
            Repository,
            Repository.id == RepositoryIndex.repository_id,
        )
        .join(Project, Project.id == Repository.project_id)
        .where(
            Repository.id == repository_id,
            Project.user_id == current_user.id,
        )
        .order_by(RepositoryIndex.created_at.desc())
        .limit(1)
    )

    index = result.scalar_one_or_none()

    if index is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository or indexed repository not found.",
        )

    return index


@router.get("/repositories/{repository_id}/symbols")
async def search_symbols(
    repository_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
    q: str | None = Query(default=None, min_length=1, max_length=255),
    kind: str | None = Query(default=None, max_length=30),
    language: str | None = Query(default=None, max_length=50),
    file_path: str | None = Query(default=None, max_length=1000),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
):
    index = await _get_latest_owned_index(
        repository_id,
        current_user,
        db,
    )

    statement = (
        select(IndexedSymbol, IndexedFile)
        .join(
            IndexedFile,
            IndexedFile.id == IndexedSymbol.indexed_file_id,
        )
        .where(IndexedFile.index_id == index.id)
    )

    if q:
        statement = statement.where(
            IndexedSymbol.name.ilike(f"%{q}%")
            | IndexedSymbol.qualified_name.ilike(f"%{q}%")
        )

    if kind:
        statement = statement.where(IndexedSymbol.kind == kind)

    if language:
        statement = statement.where(IndexedSymbol.language == language)

    if file_path:
        statement = statement.where(
            IndexedFile.file_path.ilike(f"%{file_path}%")
        )

    statement = (
        statement
        .order_by(
            IndexedFile.file_path,
            IndexedSymbol.start_line,
            IndexedSymbol.name,
        )
        .offset(skip)
        .limit(limit)
    )

    result = await db.execute(statement)

    return [
        {
            "id": str(symbol.id),
            "name": symbol.name,
            "qualified_name": symbol.qualified_name,
            "kind": symbol.kind,
            "language": symbol.language,
            "file_path": indexed_file.file_path,
            "start_line": symbol.start_line,
            "end_line": symbol.end_line,
        }
        for symbol, indexed_file in result.all()
    ]


@router.get(
    "/repositories/{repository_id}/symbols/{symbol_id}/code"
)
async def retrieve_symbol_code(
    repository_id: UUID,
    symbol_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    index = await _get_latest_owned_index(
        repository_id,
        current_user,
        db,
    )

    symbol_result = await db.execute(
        select(IndexedSymbol, IndexedFile)
        .join(
            IndexedFile,
            IndexedFile.id == IndexedSymbol.indexed_file_id,
        )
        .where(
            IndexedSymbol.id == symbol_id,
            IndexedFile.index_id == index.id,
        )
    )

    row = symbol_result.one_or_none()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Symbol not found in this repository index.",
        )

    symbol, indexed_file = row

    chunks_result = await db.execute(
        select(CodeEmbedding)
        .where(
            CodeEmbedding.indexed_file_id == indexed_file.id,
            CodeEmbedding.end_line >= symbol.start_line,
            CodeEmbedding.start_line <= symbol.end_line,
        )
        .order_by(
            CodeEmbedding.start_line,
            CodeEmbedding.chunk_index,
        )
    )

    chunks = chunks_result.scalars().all()

    return {
        "symbol": {
            "id": str(symbol.id),
            "name": symbol.name,
            "qualified_name": symbol.qualified_name,
            "kind": symbol.kind,
            "language": symbol.language,
        },
        "file_path": indexed_file.file_path,
        "start_line": symbol.start_line,
        "end_line": symbol.end_line,
        "chunks": [
            {
                "chunk_index": chunk.chunk_index,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "content": chunk.content,
            }
            for chunk in chunks
        ],
    }
