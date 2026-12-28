from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.cartograph import (
    DependencyEdge,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
    SymbolReference,
)


async def analyze_impact(
    db: AsyncSession,
    *,
    index_id: UUID,
    target_files: list[str] | None = None,
    target_symbols: list[str] | None = None,
    max_depth: int = 5,
    max_affected_files: int = 200,
) -> dict:
    """
    Analyze reverse dependencies and symbol references for a change.

    All queries are restricted to one RepositoryIndex snapshot.
    DependencyEdge direction: source_file imports target_file.
    """

    target_files = list(dict.fromkeys(target_files or []))
    target_symbols = list(dict.fromkeys(target_symbols or []))

    index_result = await db.execute(
        select(RepositoryIndex.id).where(
            RepositoryIndex.id == index_id,
            RepositoryIndex.status == "completed",
        )
    )
    if index_result.scalar_one_or_none() is None:
        return {
            "available": False,
            "reason": "completed_index_not_found",
            "index_id": str(index_id),
            "target_files": [],
            "affected_files": [],
            "affected_symbols": [],
            "dependency_depth": 0,
            "risk_level": "unknown",
            "recommended_tests": [],
            "warnings": ["No completed index exists for this snapshot."],
        }

    file_result = await db.execute(
        select(IndexedFile.id, IndexedFile.file_path).where(
            IndexedFile.index_id == index_id
        )
    )
    files = {row.file_path: row.id for row in file_result}

    missing_files = [path for path in target_files if path not in files]
    target_file_ids = {files[path] for path in target_files if path in files}

    symbol_query = (
        select(
            IndexedSymbol.id,
            IndexedSymbol.name,
            IndexedSymbol.qualified_name,
            IndexedSymbol.kind,
            IndexedFile.file_path,
        )
        .join(
            IndexedFile,
            IndexedSymbol.indexed_file_id == IndexedFile.id,
        )
        .where(IndexedFile.index_id == index_id)
    )

    if target_symbols:
        symbol_query = symbol_query.where(
            IndexedSymbol.name.in_(target_symbols)
            | IndexedSymbol.qualified_name.in_(target_symbols)
        )

    if target_file_ids:
        symbol_query = symbol_query.where(
            IndexedSymbol.indexed_file_id.in_(target_file_ids)
        )

    if target_symbols or target_file_ids:
        symbol_result = await db.execute(symbol_query)
        target_symbol_rows = list(symbol_result)
    else:
        target_symbol_rows = []

    target_symbol_ids = {row.id for row in target_symbol_rows}

    if not target_file_ids and target_symbol_rows:
        target_file_ids = {
            files[row.file_path] for row in target_symbol_rows if row.file_path in files
        }

    if not target_file_ids:
        return {
            "available": True,
            "index_id": str(index_id),
            "target_files": [],
            "affected_files": [],
            "affected_symbols": [],
            "dependency_depth": 0,
            "risk_level": "unknown",
            "recommended_tests": [],
            "warnings": [
                "No matching target files or symbols were found.",
                *(
                    [f"Files not found in index: {missing_files}"]
                    if missing_files
                    else []
                ),
            ],
        }

    # Reverse file dependency traversal:
    # If A imports B, changing B may affect A. Keep queries within this
    # repository snapshot so graph edges cannot cross index boundaries.
    visited = set(target_file_ids)
    depth_by_file = {file_id: 0 for file_id in target_file_ids}
    file_frontier = set(target_file_ids)

    for depth in range(1, max_depth + 1):
        if not file_frontier or len(visited) >= max_affected_files:
            break

        edge_result = await db.execute(
            select(DependencyEdge.source_file_id)
            .join(
                IndexedFile,
                IndexedFile.id == DependencyEdge.source_file_id,
            )
            .where(
                IndexedFile.index_id == index_id,
                DependencyEdge.target_file_id.in_(file_frontier),
            )
        )

        next_frontier = {
            source_id
            for source_id in edge_result.scalars().all()
            if source_id not in visited
        }

        remaining = max_affected_files - len(visited)
        next_frontier = set(list(next_frontier)[:remaining])

        for file_id in next_frontier:
            depth_by_file[file_id] = depth

        visited.update(next_frontier)
        file_frontier = next_frontier

    # Traverse resolved symbol references backwards from changed symbols.
    # This follows caller -> callee edges transitively, rather than stopping
    # after the direct callers of the changed symbols.
    reference_rows = []
    visited_symbol_ids = set(target_symbol_ids)
    symbol_frontier = set(target_symbol_ids)
    max_symbol_depth = 0
    max_symbol_nodes = max(100, max_affected_files * 20)
    symbol_traversal_truncated = False

    for depth in range(1, max_depth + 1):
        if not symbol_frontier:
            break
        if (
            len(visited) >= max_affected_files
            or len(visited_symbol_ids) >= max_symbol_nodes
        ):
            symbol_traversal_truncated = True
            break

        reference_result = await db.execute(
            select(
                SymbolReference.source_symbol_id,
                SymbolReference.source_file_id,
                SymbolReference.target_name,
                SymbolReference.reference_kind,
                SymbolReference.resolution_status,
                SymbolReference.start_line,
            )
            .join(
                IndexedFile,
                IndexedFile.id == SymbolReference.source_file_id,
            )
            .where(
                IndexedFile.index_id == index_id,
                SymbolReference.target_symbol_id.in_(symbol_frontier),
                SymbolReference.source_symbol_id.is_not(None),
            )
            .limit(max_symbol_nodes)
        )

        rows = list(reference_result)
        next_symbol_frontier = set()

        for row in rows:
            source_file_id = row.source_file_id
            source_symbol_id = row.source_symbol_id

            if source_file_id not in visited:
                if len(visited) >= max_affected_files:
                    symbol_traversal_truncated = True
                    continue
                visited.add(source_file_id)

            depth_by_file[source_file_id] = min(
                depth,
                depth_by_file.get(source_file_id, depth),
            )

            reference_rows.append(row)

            if source_symbol_id not in visited_symbol_ids:
                next_symbol_frontier.add(source_symbol_id)

        available_nodes = max_symbol_nodes - len(visited_symbol_ids)
        if len(next_symbol_frontier) > available_nodes:
            next_symbol_frontier = set(
                list(next_symbol_frontier)[:available_nodes]
            )
            symbol_traversal_truncated = True

        visited_symbol_ids.update(next_symbol_frontier)
        symbol_frontier = next_symbol_frontier

        if rows:
            max_symbol_depth = depth

    if symbol_frontier:
        symbol_traversal_truncated = True

    affected_file_result = await db.execute(
        select(IndexedFile.id, IndexedFile.file_path).where(
            IndexedFile.index_id == index_id,
            IndexedFile.id.in_(visited),
        )
    )
    path_by_id = {row.id: row.file_path for row in affected_file_result}

    affected_symbols_result = await db.execute(
        select(
            IndexedSymbol.name,
            IndexedSymbol.qualified_name,
            IndexedSymbol.kind,
            IndexedFile.file_path,
        )
        .join(
            IndexedFile,
            IndexedSymbol.indexed_file_id == IndexedFile.id,
        )
        .where(
            IndexedFile.index_id == index_id,
            IndexedFile.id.in_(visited),
        )
    )

    affected_symbols = [
        {
            "name": row.name,
            "qualified_name": row.qualified_name,
            "kind": row.kind,
            "file_path": row.file_path,
        }
        for row in affected_symbols_result
    ]

    affected_paths = [
        {
            "file_path": path_by_id[file_id],
            "dependency_depth": depth_by_file.get(file_id, 0),
            "is_target": file_id in target_file_ids,
        }
        for file_id in visited
        if file_id in path_by_id
    ]

    risk_indicators = (
        "auth",
        "security",
        "permission",
        "middleware",
        "model",
        "schema",
        "migration",
        "database",
        "config",
        "settings",
        "router",
        "api",
    )

    sensitive_paths = [
        item["file_path"]
        for item in affected_paths
        if any(part in item["file_path"].lower() for part in risk_indicators)
    ]

    if sensitive_paths or len(affected_paths) > 20:
        risk_level = "high"
    elif len(affected_paths) > 5:
        risk_level = "medium"
    else:
        risk_level = "low"

    recommended_tests = []
    for item in affected_paths:
        path = item["file_path"].lower()
        if "test" in path or "spec" in path:
            recommended_tests.append(item["file_path"])
        elif path.endswith(".py"):
            candidate = path.rsplit("/", 1)[-1]
            recommended_tests.append(f"tests/test_{candidate}")

    warnings = []
    if missing_files:
        warnings.append(f"Target files absent from this index: {missing_files}")
    if len(visited) >= max_affected_files:
        warnings.append("Affected-file limit reached; analysis may be incomplete.")
    if sensitive_paths:
        warnings.append(
            "Sensitive modules are in the impact area; require additional review."
        )
    if symbol_traversal_truncated:
        warnings.append(
            "Symbol traversal reached its depth or node budget; impact may be incomplete."
        )

    return {
        "available": True,
        "index_id": str(index_id),
        "target_files": [
            path_by_id[file_id] for file_id in target_file_ids if file_id in path_by_id
        ],
        "affected_files": affected_paths,
        "affected_symbols": affected_symbols,
        "symbol_references": [
            {
                "source_file": path_by_id.get(row.source_file_id),
                "target_name": row.target_name,
                "reference_kind": row.reference_kind,
                "resolution_status": row.resolution_status,
                "line": row.start_line,
            }
            for row in reference_rows
        ],
        "dependency_depth": max(depth_by_file.values(), default=0),
        "symbol_traversal_depth": max_symbol_depth,
        "traversed_symbol_reference_count": len(reference_rows),
        "risk_level": risk_level,
        "recommended_tests": list(dict.fromkeys(recommended_tests)),
        "warnings": warnings,
    }
