from forgegraph_api.cartograph.embedding_service import (
    MODEL_NAME,
    generate_embeddings,
)

from forgegraph_worker.cartograph.chunker import chunk_source_code


def generate_file_embeddings(
    parsed_file: dict,
    source_code: str,
) -> list[dict]:
    """Generate embeddings for all chunks in one source file."""

    chunks = chunk_source_code(
        source_code=source_code,
        symbols=parsed_file.get("symbols", []),
    )

    if not chunks:
        return []

    vectors = generate_embeddings([chunk.content for chunk in chunks])

    if len(vectors) != len(chunks):
        raise ValueError("Embedding count does not match chunk count.")

    return [
        {
            "chunk_index": chunk.chunk_index,
            "content": chunk.content,
            "embedding": vector,
            "model_name": MODEL_NAME,
            "start_line": chunk.start_line,
            "end_line": chunk.end_line,
        }
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]


def generate_repository_embeddings(
    parsed_files: list[dict],
) -> dict[str, list[dict]]:
    """
    Generate embeddings for all successfully parsed repository files.

    Returns a mapping of file path to its embedding records.
    """

    embeddings_by_file: dict[str, list[dict]] = {}

    for parsed_file in parsed_files:
        source_code = parsed_file.get("source_code")

        if source_code is None:
            raise ValueError(f"Source code missing for {parsed_file['file_path']}")

        embeddings_by_file[parsed_file["file_path"]] = generate_file_embeddings(
            parsed_file=parsed_file,
            source_code=source_code,
        )

    return embeddings_by_file
