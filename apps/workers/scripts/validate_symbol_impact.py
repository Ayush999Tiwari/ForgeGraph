
import asyncio

from forgegraph_api.models.cartograph import (
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
    SymbolReference,
)
from sqlalchemy import select
from sqlalchemy.orm import aliased

from forgegraph_worker.cartograph.impact_analyzer import (
    analyze_symbol_impact,
)
from forgegraph_worker.database import SessionLocal


async def main() -> None:
    async with SessionLocal() as session:
        # Find the latest index containing resolved symbol references.
        index_result = await session.execute(
            select(RepositoryIndex.id)
            .join(
                IndexedFile,
                IndexedFile.index_id == RepositoryIndex.id,
            )
            .join(
                SymbolReference,
                SymbolReference.source_file_id == IndexedFile.id,
            )
            .where(
                SymbolReference.resolution_status == "resolved",
                SymbolReference.target_symbol_id.is_not(None),
            )
            .order_by(RepositoryIndex.created_at.desc())
            .limit(1)
        )
        index_id = index_result.scalar_one_or_none()

        if index_id is None:
            raise RuntimeError("No indexed repository with resolved references.")

        source_symbol = aliased(IndexedSymbol)
        target_symbol = aliased(IndexedSymbol)
        source_file = aliased(IndexedFile)
        target_file = aliased(IndexedFile)

        result = await session.execute(
            select(
                SymbolReference.source_symbol_id,
                source_symbol.qualified_name.label("source_symbol"),
                source_file.file_path.label("source_file_path"),
                SymbolReference.target_symbol_id,
                target_symbol.qualified_name.label("target_symbol"),
                target_file.file_path.label("target_file_path"),
                SymbolReference.reference_kind,
                SymbolReference.resolution_status,
                SymbolReference.start_line,
                SymbolReference.end_line,
            )
            .select_from(SymbolReference)
            .join(
                source_symbol,
                source_symbol.id == SymbolReference.source_symbol_id,
            )
            .join(
                target_symbol,
                target_symbol.id == SymbolReference.target_symbol_id,
            )
            .join(
                source_file,
                source_file.id == SymbolReference.source_file_id,
            )
            .join(
                target_file,
                target_file.id == SymbolReference.target_file_id,
            )
            .where(
                source_file.index_id == index_id,
                target_file.index_id == index_id,
                SymbolReference.resolution_status == "resolved",
            )
        )

        references = [
            dict(row._mapping)
            for row in result
        ]

        # Find the User symbol in this index.
        changed_result = await session.execute(
            select(IndexedSymbol.id, IndexedSymbol.qualified_name)
            .join(
                IndexedFile,
                IndexedFile.id == IndexedSymbol.indexed_file_id,
            )
            .where(
                IndexedFile.index_id == index_id,
                IndexedSymbol.name == "User",
            )
        )
        changed_symbols = changed_result.all()

        if len(changed_symbols) != 1:
            raise RuntimeError(
                "Expected exactly one User symbol, "
                f"but found {len(changed_symbols)}: {changed_symbols}"
            )

        changed_symbol_id, changed_symbol_name = changed_symbols[0]

        impact = analyze_symbol_impact(
            references=references,
            changed_symbol_ids=[str(changed_symbol_id)],
        )

        print(f"Index ID: {index_id}")
        print(f"Changed symbol: {changed_symbol_name}")
        print(f"Resolved references loaded: {len(references)}")
        print("\nSymbol impact:")
        print(impact)

        affected_names = {
            item["symbol"]
            for item in impact["affected_symbols"]
        }

        expected = {
            "fetch_user",
            "UserService.get_user",
        }

        if not expected.issubset(affected_names):
            raise AssertionError(
                f"Expected {expected}, got {affected_names}"
            )

        print("\nSUCCESS: Direct and transitive symbol impact verified.")


if __name__ == "__main__":
    asyncio.run(main())
