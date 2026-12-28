
import asyncio
from pathlib import Path

from forgegraph_api.models.cartograph import (
    IndexedFile,
    RepositoryIndex,
    SymbolReference,
)
from sqlalchemy import select

from forgegraph_worker.cartograph.indexer import index_repository
from forgegraph_worker.cartograph.persistence import (
    persist_repository_index,
)
from forgegraph_worker.database import SessionLocal, close_database

SOURCE_ROOT = Path("./tmp_cartograph_test")
BASELINE_COMMIT = "f" * 40
NEXT_COMMIT = "e" * 40


async def main():
    service_path = SOURCE_ROOT / "service.py"
    original_content = None

    try:
        # 1. Load the previously persisted baseline index.
        async with SessionLocal() as db:
            result = await db.execute(
                select(RepositoryIndex).where(
                    RepositoryIndex.commit_sha == BASELINE_COMMIT,
                    RepositoryIndex.status == "completed",
                )
            )
            previous_index = result.scalar_one_or_none()

            if previous_index is None:
                raise RuntimeError(
                    "Previous test index not found. "
                    "Run the baseline persistence test first."
                )

            repository_id = previous_index.repository_id

        # 2. Capture the previous parsed repository state.
        if not service_path.exists():
            raise FileNotFoundError(service_path)

        original_content = service_path.read_text(encoding="utf-8")
        baseline = await index_repository(str(SOURCE_ROOT))

        # 3. Modify only service.py.
        service_path.write_text(
            original_content + "\n# incremental persistence test\n",
            encoding="utf-8",
        )

        # 4. Incrementally parse the changed file.
        incremental = await index_repository(
            source_root=str(SOURCE_ROOT),
            changed_paths=["service.py"],
            previous_parsed_files=baseline["parsed_files"],
        )

        summary = incremental["summary"]
        print("Incremental summary:", summary)

        assert summary["parsed_files"] == 1, (
            f"Expected 1 parsed file, got {summary['parsed_files']}"
        )
        assert summary["reused_files"] == 2, (
            f"Expected 2 reused files, got {summary['reused_files']}"
        )
        assert summary["resolved_symbol_references"] == 2, (
            "Expected 2 resolved symbol references, got "
            f"{summary['resolved_symbol_references']}"
        )

        # 5. Persist the incremental index.
        async with SessionLocal() as db:
            index_id = await persist_repository_index(
                db=db,
                repository_id=repository_id,
                commit_sha=NEXT_COMMIT,
                index_result=incremental,
            )

        print("New index ID:", index_id)

        # 6. Verify persisted index, files, and references.
        async with SessionLocal() as db:
            index_result = await db.execute(
                select(RepositoryIndex).where(
                    RepositoryIndex.id == index_id
                )
            )
            new_index = index_result.scalar_one()

            file_result = await db.execute(
                select(IndexedFile).where(
                    IndexedFile.index_id == index_id
                )
            )
            files = file_result.scalars().all()

            reference_result = await db.execute(
                select(SymbolReference)
                .join(
                    IndexedFile,
                    SymbolReference.source_file_id == IndexedFile.id,
                )
                .where(IndexedFile.index_id == index_id)
            )
            references = reference_result.scalars().all()

            metadata = new_index.metadata_json or {}
            reused_file_count = metadata.get("reused_file_count")

            print("Persisted files:", len(files))
            print("Persisted references:", len(references))
            print("Reused files:", reused_file_count)

            assert len(files) == 3, (
                f"Expected 3 persisted files, got {len(files)}"
            )
            assert len(references) == 2, (
                f"Expected 2 persisted references, got {len(references)}"
            )
            assert reused_file_count == 2, (
                f"Expected 2 reused files in metadata, got "
                f"{reused_file_count}"
            )

            for reference in references:
                assert reference.source_symbol_id is not None
                assert reference.target_symbol_id is not None
                assert reference.source_file_id is not None
                assert reference.target_file_id is not None
                assert reference.resolution_status == "resolved"

            print(
                "\nSUCCESS: Incremental symbol persistence verified."
            )

    finally:
        # Restore the original test file.
        if original_content is not None:
            service_path.write_text(
                original_content,
                encoding="utf-8",
            )

        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
