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
    build_caller_callee_map,
    get_symbol_call_graph,
)
from forgegraph_worker.database import SessionLocal


async def main() -> None:
    async with SessionLocal() as session:
        index_id = await session.scalar(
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

        if index_id is None:
            raise RuntimeError("No resolved symbol references found.")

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

        call_graph = build_caller_callee_map(references)

        print(f"Index ID: {index_id}")
        print(f"Resolved references: {len(references)}")
        print(
            f"Function call relationships: "
            f"{call_graph['call_count']}"
        )

        print("\nResolved reference destinations:")

        for reference in references:
            print({
                "source_file": reference["source_file_path"],
                "source_symbol": reference["source_symbol"],
                "target_file": reference["target_file_path"],
                "resolved_target": reference["target_symbol"],
                "kind": reference["reference_kind"],
                "status": reference["resolution_status"],
                "line": reference["start_line"],
            })

        # Validate the existing caller/callee relationship.
        symbol_result = await session.execute(
            select(
                IndexedSymbol.id,
                IndexedSymbol.qualified_name,
            )
            .join(
                IndexedFile,
                IndexedFile.id == IndexedSymbol.indexed_file_id,
            )
            .where(
                IndexedFile.index_id == index_id,
                IndexedSymbol.qualified_name == "UserService.get_user",
            )
        )

        symbol = symbol_result.one_or_none()

        if symbol is None:
            raise RuntimeError(
                "UserService.get_user was not found."
            )

        details = get_symbol_call_graph(
            call_graph,
            str(symbol.id),
        )

        print("\nCaller/Callee mapping:")
        print(details)

        callee_names = {
            item["callee"]
            for item in details["callees"]
        }

        if "fetch_user" not in callee_names:
            raise AssertionError(
                f"Expected fetch_user as a callee, got {callee_names}"
            )

        # Display inherited method resolutions when present.
        inherited_references = [
            reference
            for reference in references
            if (
                reference["reference_kind"] == "call"
                and reference["target_symbol"].endswith(
                    ".get_profile"
                )
            )
        ]

        print("\nInherited method resolutions:")

        for reference in inherited_references:
            print(
                f"{reference['source_symbol']} -> "
                f"{reference['target_symbol']} "
                f"({reference['target_file_path']})"
            )

        print("\nSUCCESS: Caller/Callee mapping verified.")


if __name__ == "__main__":
    asyncio.run(main())
