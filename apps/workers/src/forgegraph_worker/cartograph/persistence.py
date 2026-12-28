
from uuid import UUID, uuid4

from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    DependencyEdge,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
    SymbolReference,
    UnresolvedImport,
)
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

BATCH_SIZE = 500


async def _bulk_insert(
    db: AsyncSession,
    model: type,
    rows: list[dict],
) -> None:
    for start in range(0, len(rows), BATCH_SIZE):
        batch = rows[start : start + BATCH_SIZE]
        if batch:
            await db.execute(insert(model), batch)


def _flatten_symbols(
    symbols: list[dict],
    parent_name: str | None = None,
) -> list[dict]:
    flattened = []

    for symbol in symbols:
        qualified_name = symbol["qualified_name"]

        flattened.append(
            {
                "id": uuid4(),
                "name": symbol["name"],
                "kind": symbol["kind"],
                "language": symbol["language"],
                "qualified_name": qualified_name,
                "parent": symbol.get("parent") or parent_name,
                "start_line": symbol["source_range"]["start_line"],
                "end_line": symbol["source_range"]["end_line"],
                "start_byte": symbol["source_range"]["start_byte"],
                "end_byte": symbol["source_range"]["end_byte"],
            }
        )

        flattened.extend(
            _flatten_symbols(
                symbol.get("children", []),
                qualified_name,
            )
        )

    return flattened


async def persist_repository_index(
    db: AsyncSession,
    repository_id: UUID,
    commit_sha: str,
    index_result: dict,
    embeddings_by_file: dict[str, list[dict]] | None = None,
) -> UUID:
    async with db.begin():
        existing_result = await db.execute(
            select(RepositoryIndex)
            .where(
                RepositoryIndex.repository_id == repository_id,
                RepositoryIndex.commit_sha == commit_sha,
            )
            .with_for_update()
        )

        existing_index = existing_result.scalar_one_or_none()

        if existing_index:
            await db.delete(existing_index)
            await db.flush()

        previous_result = await db.execute(
            select(RepositoryIndex)
            .where(
                RepositoryIndex.repository_id == repository_id,
                RepositoryIndex.status == "completed",
                RepositoryIndex.commit_sha != commit_sha,
            )
            .order_by(RepositoryIndex.created_at.desc())
            .limit(1)
            .with_for_update()
        )

        previous_index = previous_result.scalar_one_or_none()

        parsed_files = index_result["parsed_files"]
        changed_files = index_result.get("changed_parsed_files")
        failed_files = index_result["failed_files"]
        summary = index_result["summary"]
        embeddings_by_file = embeddings_by_file or {}

        changed_paths = (
            {file["file_path"] for file in changed_files}
            if changed_files is not None
            else None
        )

        index_id = uuid4()

        repository_index = RepositoryIndex(
            id=index_id,
            repository_id=repository_id,
            commit_sha=commit_sha,
            status="indexing",
            file_count=len(parsed_files),
            symbol_count=0,
            dependency_count=0,
            metadata_json={
                "discovered_file_count": summary["discovered_files"],
                "failed_file_count": len(failed_files),
                "failed_files": failed_files,
                "unresolved_import_count": summary["unresolved_imports"],
                "incremental": previous_index is not None,
                "repository_metadata": index_result.get(
                    "repository_metadata",
                    {},
                ),
                "scip": index_result.get(
                    "scip_metadata",
                    {"status": "not_provided"},
                ),
            },
        )

        db.add(repository_index)
        await db.flush()

        previous_files = {}

        if previous_index:
            previous_files_result = await db.execute(
                select(IndexedFile).where(
                    IndexedFile.index_id == previous_index.id
                )
            )

            previous_files = {
                indexed_file.file_path: indexed_file
                for indexed_file in previous_files_result.scalars()
            }

        file_ids: dict[str, UUID] = {}
        file_rows = []
        copied_file_ids = {}

        for parsed_file in parsed_files:
            file_path = parsed_file["file_path"]
            previous_file = previous_files.get(file_path)

            is_unchanged = (
                previous_file is not None
                and changed_paths is not None
                and file_path not in changed_paths
            )

            file_id = uuid4()

            if is_unchanged:
                copied_file_ids[file_path] = (
                    previous_file.id,
                    file_id,
                )

                file_rows.append(
                    {
                        "id": file_id,
                        "index_id": index_id,
                        "file_path": previous_file.file_path,
                        "language": previous_file.language,
                        "has_syntax_errors": previous_file.has_syntax_errors,
                        "symbol_count": previous_file.symbol_count,
                        "import_count": previous_file.import_count,
                        "imports_json": previous_file.imports_json or [],
                    }
                )
            else:
                file_rows.append(
                    {
                        "id": file_id,
                        "index_id": index_id,
                        "file_path": file_path,
                        "language": parsed_file["language"],
                        "has_syntax_errors": parsed_file["has_syntax_errors"],
                        "symbol_count": parsed_file["symbol_count"],
                        "import_count": parsed_file["import_count"],
                        "imports_json": parsed_file.get("imports", []),
                    }
                )

            file_ids[file_path] = file_id

        await _bulk_insert(db, IndexedFile, file_rows)

        symbol_rows = []

        # Maps (file path, qualified name) to the NEW symbol UUID.
        symbol_ids: dict[tuple[str, str], UUID] = {}

        # Copy unchanged symbols and generate fresh IDs.
        for file_path, (old_file_id, new_file_id) in copied_file_ids.items():
            result = await db.execute(
                select(IndexedSymbol).where(
                    IndexedSymbol.indexed_file_id == old_file_id
                )
            )

            for symbol in result.scalars():
                new_symbol_id = uuid4()

                symbol_rows.append(
                    {
                        "id": new_symbol_id,
                        "indexed_file_id": new_file_id,
                        "name": symbol.name,
                        "kind": symbol.kind,
                        "language": symbol.language,
                        "qualified_name": symbol.qualified_name,
                        "parent": symbol.parent,
                        "start_line": symbol.start_line,
                        "end_line": symbol.end_line,
                        "start_byte": symbol.start_byte,
                        "end_byte": symbol.end_byte,
                    }
                )

                symbol_ids[
                    (file_path, symbol.qualified_name)
                ] = new_symbol_id

        # Insert symbols from newly parsed or changed files.
        for parsed_file in parsed_files:
            file_path = parsed_file["file_path"]

            if file_path in copied_file_ids:
                continue

            flattened = _flatten_symbols(
                parsed_file.get("symbols", [])
            )

            for symbol in flattened:
                symbol["indexed_file_id"] = file_ids[file_path]

                symbol_ids[
                    (file_path, symbol["qualified_name"])
                ] = symbol["id"]

                symbol_rows.append(symbol)

        await _bulk_insert(db, IndexedSymbol, symbol_rows)

        # Persist symbol references using the new symbol and file IDs.
        reference_rows = []

        for parsed_file in parsed_files:
            source_file_path = parsed_file["file_path"]
            source_file_id = file_ids.get(source_file_path)

            if source_file_id is None:
                continue

            for reference in parsed_file.get("references", []):
                source_qualified_name = reference.get("source_symbol")

                source_symbol_id = (
                    symbol_ids.get(
                        (source_file_path, source_qualified_name)
                    )
                    if source_qualified_name
                    else None
                )

                target_file_path = reference.get("target_file_path")
                target_qualified_name = reference.get("target_symbol")

                target_symbol_id = (
                    symbol_ids.get(
                        (target_file_path, target_qualified_name)
                    )
                    if target_file_path and target_qualified_name
                    else None
                )

                target_file_id = (
                    file_ids.get(target_file_path)
                    if target_file_path
                    else None
                )

                reference_rows.append(
                    {
                        "id": uuid4(),
                        "source_symbol_id": source_symbol_id,
                        "target_symbol_id": target_symbol_id,
                        "source_file_id": source_file_id,
                        "target_file_id": target_file_id,
                        "reference_kind": reference["reference_kind"],
                        "target_name": reference["target_name"],
                        "resolution_status": reference["resolution_status"],
                        "start_line": reference["start_line"],
                        "end_line": reference["end_line"],
                        "start_byte": reference["start_byte"],
                        "end_byte": reference["end_byte"],
                    }
                )

        await _bulk_insert(
            db,
            SymbolReference,
            reference_rows,
        )

        # Copy unchanged embeddings with fresh IDs.
        embedding_rows = []

        for file_path, (old_file_id, new_file_id) in copied_file_ids.items():
            result = await db.execute(
                select(CodeEmbedding).where(
                    CodeEmbedding.indexed_file_id == old_file_id
                )
            )

            for embedding in result.scalars():
                embedding_rows.append(
                    {
                        "id": uuid4(),
                        "indexed_file_id": new_file_id,
                        "chunk_index": embedding.chunk_index,
                        "content": embedding.content,
                        "embedding": embedding.embedding,
                        "model_name": embedding.model_name,
                        "start_line": embedding.start_line,
                        "end_line": embedding.end_line,
                    }
                )

        # Insert embeddings for newly processed files.
        for file_path, file_embeddings in embeddings_by_file.items():
            indexed_file_id = file_ids.get(file_path)

            if indexed_file_id is None:
                continue

            for embedding in file_embeddings:
                embedding_rows.append(
                    {
                        "id": uuid4(),
                        "indexed_file_id": indexed_file_id,
                        "chunk_index": embedding["chunk_index"],
                        "content": embedding["content"],
                        "embedding": embedding["embedding"],
                        "model_name": embedding["model_name"],
                        "start_line": embedding["start_line"],
                        "end_line": embedding["end_line"],
                    }
                )

        await _bulk_insert(db, CodeEmbedding, embedding_rows)

        # Persist file-level dependency edges.
        dependency_graph = index_result["dependency_graph"]

        dependency_rows = []

        for edge in dependency_graph["edges"]:
            source_id = file_ids.get(edge["source"])
            target_id = file_ids.get(edge["target"])

            if source_id is None or target_id is None:
                continue

            dependency_rows.append(
                {
                    "id": uuid4(),
                    "source_file_id": source_id,
                    "target_file_id": target_id,
                    "import_line": edge["line"],
                    "language": edge["language"],
                }
            )

        await _bulk_insert(db, DependencyEdge, dependency_rows)

        # Persist unresolved file imports.
        unresolved_rows = []

        for unresolved in dependency_graph["unresolved_imports"]:
            indexed_file_id = file_ids.get(unresolved["source"])

            if indexed_file_id is None:
                continue

            unresolved_rows.append(
                {
                    "id": uuid4(),
                    "indexed_file_id": indexed_file_id,
                    "statement": unresolved["statement"],
                    "language": unresolved["language"],
                    "import_line": unresolved["line"],
                }
            )

        await _bulk_insert(db, UnresolvedImport, unresolved_rows)

        repository_index.symbol_count = len(symbol_rows)
        repository_index.dependency_count = len(dependency_rows)

        repository_index.status = (
            "completed" if not failed_files else "partial"
        )


        repository_index.metadata_json = {
            **(repository_index.metadata_json or {}),
            "persisted_file_count": len(file_rows),
            "persisted_symbol_count": len(symbol_rows),
            "persisted_dependency_count": len(dependency_rows),
            "persisted_unresolved_import_count": len(unresolved_rows),
            "persisted_embedding_count": len(embedding_rows),
            "persisted_symbol_reference_count": len(reference_rows),
            "resolved_symbol_reference_count": sum(
                row["resolution_status"] == "resolved"
                for row in reference_rows
            ),
            "reused_file_count": len(copied_file_ids),
        }


        return index_id
