
import asyncio
from uuid import UUID

from forgegraph_api.models.cartograph import (
    IndexedFile,
    IndexedSymbol,
    SymbolReference,
)
from sqlalchemy import select
from sqlalchemy.orm import aliased

from forgegraph_worker.cartograph.indexer import index_repository
from forgegraph_worker.cartograph.persistence import (
    persist_repository_index,
)
from forgegraph_worker.database import SessionLocal, close_database

TEST_COMMIT_SHA = "f" * 40


async def main():
    index_result = await index_repository(
        source_root="./tmp_cartograph_test",
    )

    print("Index summary:", index_result["summary"])

    if index_result["summary"]["resolved_symbol_references"] != 2:
        raise AssertionError("Expected exactly 2 resolved references.")

    try:
        async with SessionLocal() as db:
            # Find an existing repository for the test index.


            await db.rollback()

            from forgegraph_api.models.cartograph import RepositoryIndex

            existing_index_result = await db.execute(
                select(RepositoryIndex.repository_id).limit(1)
            )

            repository_id = existing_index_result.scalar_one_or_none()
            await db.rollback()

            if repository_id is None:
                raise RuntimeError(
                    "No existing repository index found. "
                    "Import a repository before running this test."
                )

            repository_id = UUID(str(repository_id))

            print("Repository ID:", repository_id)

            index_id = await persist_repository_index(
                db=db,
                repository_id=repository_id,
                commit_sha=TEST_COMMIT_SHA,
                index_result=index_result,
            )

            print("Persisted index ID:", index_id)

            source_file = aliased(IndexedFile)
            target_file = aliased(IndexedFile)
            source_symbol = aliased(IndexedSymbol)
            target_symbol = aliased(IndexedSymbol)

            result = await db.execute(
                select(
                    SymbolReference,
                    source_file.file_path,
                    target_file.file_path,
                    source_symbol.qualified_name,
                    target_symbol.qualified_name,
                )
                .join(
                    source_file,
                    SymbolReference.source_file_id == source_file.id,
                )
                .outerjoin(
                    target_file,
                    SymbolReference.target_file_id == target_file.id,
                )
                .outerjoin(
                    source_symbol,
                    SymbolReference.source_symbol_id == source_symbol.id,
                )
                .outerjoin(
                    target_symbol,
                    SymbolReference.target_symbol_id == target_symbol.id,
                )
                .where(source_file.index_id == index_id)
            )

            rows = result.all()

            print("\nPersisted symbol references:")

            for (
                reference,
                source_path,
                target_path,
                source_name,
                target_name,
            ) in rows:
                print({
                    "source_file": source_path,
                    "source_symbol": source_name,
                    "target_file": target_path,
                    "target_symbol": target_name,
                    "target_name": reference.target_name,
                    "kind": reference.reference_kind,
                    "status": reference.resolution_status,
                    "source_symbol_id": reference.source_symbol_id,
                    "target_symbol_id": reference.target_symbol_id,
                    "source_file_id": reference.source_file_id,
                    "target_file_id": reference.target_file_id,
                    "start_line": reference.start_line,
                    "end_line": reference.end_line,
                })

                assert reference.source_symbol_id is not None
                assert reference.target_symbol_id is not None
                assert reference.target_file_id is not None
                assert reference.resolution_status == "resolved"

            assert len(rows) == 2, (
                f"Expected 2 persisted references, got {len(rows)}"
            )

            print("\nSUCCESS: Both symbol references persisted correctly.")

    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
