
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.cartograph.embedding_service import MODEL_NAME
from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    IndexedFile,
    RepositoryIndex,
)

MAX_IDENTIFIERS = 20
MAX_CHUNKS_PER_IDENTIFIER = 500
MAX_OCCURRENCES_PER_IDENTIFIER = 100


async def search_identifiers(
    db: AsyncSession,
    repository_id: UUID,
    identifiers: list[str],
) -> list[dict]:
    """
    Find exact identifier occurrences in the latest completed
    repository index.

    Uses token boundaries to prevent partial identifier matches.
    Deduplicates occurrences across overlapping chunks.
    """

    normalized_identifiers = list(
        dict.fromkeys(
            identifier.strip()
            for identifier in identifiers
            if identifier and identifier.strip()
        )
    )

    if not normalized_identifiers:
        raise ValueError("At least one identifier is required.")

    if len(normalized_identifiers) > MAX_IDENTIFIERS:
        raise ValueError(
            f"Maximum {MAX_IDENTIFIERS} identifiers allowed."
        )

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

    matches = []

    for identifier in normalized_identifiers:
        pattern = re.compile(
            rf"(?<![\w$]){re.escape(identifier)}(?![\w$])"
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
                CodeEmbedding.model_name == MODEL_NAME,
                CodeEmbedding.content.contains(
                    identifier,
                    autoescape=True,
                ),
            )
            .order_by(
                IndexedFile.file_path.asc(),
                CodeEmbedding.start_line.asc(),
            )
            .limit(MAX_CHUNKS_PER_IDENTIFIER)
        )

        result = await db.execute(statement)
        rows = result.mappings().all()

        seen_occurrences = set()
        identifier_count = 0

        for row in rows:
            source_lines = row["content"].splitlines()

            for line_offset, source_line in enumerate(source_lines):
                for match in pattern.finditer(source_line):
                    line_number = row["start_line"] + line_offset

                    occurrence_key = (
                        identifier,
                        row["file_path"],
                        line_number,
                        match.start() + 1,
                    )

                    if occurrence_key in seen_occurrences:
                        continue

                    seen_occurrences.add(occurrence_key)

                    matches.append(
                        {
                            "identifier": identifier,
                            "file_path": row["file_path"],
                            "language": row["language"],
                            "line": line_number,
                            "column": match.start() + 1,
                            "line_text": source_line.strip(),
                            "chunk_start_line": row["start_line"],
                            "chunk_end_line": row["end_line"],
                            "chunk_index": row["chunk_index"],
                            "content": row["content"],
                        }
                    )

                    identifier_count += 1

                    if identifier_count >= MAX_OCCURRENCES_PER_IDENTIFIER:
                        break

                if identifier_count >= MAX_OCCURRENCES_PER_IDENTIFIER:
                    break

            if identifier_count >= MAX_OCCURRENCES_PER_IDENTIFIER:
                break

    return matches
