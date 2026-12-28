
from functools import lru_cache

from fastembed import TextEmbedding

MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIMENSIONS = 384
EMBEDDING_BATCH_SIZE = 64


@lru_cache(maxsize=1)
def get_embedding_model() -> TextEmbedding:
    """Load and reuse the local embedding model."""
    return TextEmbedding(model_name=MODEL_NAME)


def generate_embeddings(
    texts: list[str],
) -> list[list[float]]:
    """
    Generate normalized 384-dimensional embeddings.

    Returns vectors in the same order as the input texts.
    """
    if not texts:
        return []

    model = get_embedding_model()

    embeddings: list[list[float]] = []

    for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[start : start + EMBEDDING_BATCH_SIZE]

        batch_embeddings = model.embed(
            batch,
            batch_size=EMBEDDING_BATCH_SIZE,
        )

        embeddings.extend(
            embedding.tolist()
            for embedding in batch_embeddings
        )

    for embedding in embeddings:
        if len(embedding) != EMBEDDING_DIMENSIONS:
            raise ValueError(
                f"Expected {EMBEDDING_DIMENSIONS} dimensions, "
                f"received {len(embedding)}."
            )

    return embeddings
