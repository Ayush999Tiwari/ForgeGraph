
from dataclasses import dataclass


@dataclass(slots=True)
class CodeChunk:
    chunk_index: int
    content: str
    start_line: int
    end_line: int
    symbol_name: str | None = None
    symbol_kind: str | None = None


def chunk_source_code(
    source_code: str,
    symbols: list[dict] | None = None,
    max_lines: int = 80,
    overlap_lines: int = 10,
) -> list[CodeChunk]:
    """
    Create line-aware chunks, preferring extracted symbol boundaries.

    Line numbers are 1-based and inclusive.
    """

    if max_lines <= 0:
        raise ValueError("max_lines must be greater than zero")

    if overlap_lines < 0 or overlap_lines >= max_lines:
        raise ValueError(
            "overlap_lines must be >= 0 and smaller than max_lines"
        )

    lines = source_code.splitlines()

    if not lines:
        return []

    symbols = symbols or []

    chunks: list[CodeChunk] = []

    def add_chunk(
        start: int,
        end: int,
        symbol_name: str | None = None,
        symbol_kind: str | None = None,
    ) -> None:
        content = "\n".join(lines[start - 1 : end])

        if not content.strip():
            return

        chunks.append(
            CodeChunk(
                chunk_index=len(chunks),
                content=content,
                start_line=start,
                end_line=end,
                symbol_name=symbol_name,
                symbol_kind=symbol_kind,
            )
        )

    # Keep large files within the configured chunk size.
    # Prefer symbol boundaries when symbols fit inside a chunk.
    if not symbols:
        start = 1

        while start <= len(lines):
            end = min(start + max_lines - 1, len(lines))
            add_chunk(start, end)

            if end == len(lines):
                break

            start = end - overlap_lines + 1

        return chunks

    valid_symbols = sorted(
        (
            symbol
            for symbol in symbols
            if 1 <= symbol["source_range"]["start_line"]
            <= symbol["source_range"]["end_line"]
            <= len(lines)
        ),
        key=lambda symbol: (
            symbol["source_range"]["start_line"],
            symbol["source_range"]["end_line"],
        ),
    )

    position = 1

    for symbol in valid_symbols:
        symbol_start = symbol["source_range"]["start_line"]
        symbol_end = symbol["source_range"]["end_line"]

        if symbol_end < position:
            continue

        # Add non-symbol code preceding this symbol.
        while position < symbol_start:
            end = min(position + max_lines - 1, symbol_start - 1)
            add_chunk(position, end)
            position = end + 1

        # Large symbols are split into bounded chunks.
        if symbol_end - symbol_start + 1 > max_lines:
            start = symbol_start

            while start <= symbol_end:
                end = min(start + max_lines - 1, symbol_end)

                add_chunk(
                    start,
                    end,
                    symbol.get("qualified_name") or symbol.get("name"),
                    symbol.get("kind"),
                )

                if end == symbol_end:
                    break

                start = end - overlap_lines + 1

            position = symbol_end + 1
            continue

        # Small symbols remain together in one chunk.
        add_chunk(
            symbol_start,
            symbol_end,
            symbol.get("qualified_name") or symbol.get("name"),
            symbol.get("kind"),
        )

        position = symbol_end + 1

    # Add remaining code after the last symbol.
    while position <= len(lines):
        end = min(position + max_lines - 1, len(lines))
        add_chunk(position, end)
        position = end + 1

    return chunks
