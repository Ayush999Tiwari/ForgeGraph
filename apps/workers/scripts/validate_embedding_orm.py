
import asyncio
from uuid import uuid4

from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    IndexedFile,
    RepositoryIndex,
)
from forgegraph_api.models.repository import Repository
from sqlalchemy import select

from forgegraph_worker.database import SessionLocal, close_database


async def main():
    async with SessionLocal() as db:
        transaction = await db.begin()

        try:
            repository_result = await db.execute(
                select(Repository.id).limit(1)
            )
            repository_id = repository_result.scalar_one_or_none()

            if repository_id is None:
                raise RuntimeError(
                    "No repository exists. Connect and import a GitHub repository first."
                )

            index = RepositoryIndex(
                id=uuid4(),
                repository_id=repository_id,
                commit_sha=uuid4().hex,
                status="indexing",
                file_count=1,
                metadata_json={},
            )

            db.add(index)
            await db.flush()

            indexed_file = IndexedFile(
                id=uuid4(),
                index_id=index.id,
                file_path="__embedding_validation__.py",
                language="python",
                has_syntax_errors=False,
                symbol_count=0,
                import_count=0,
            )

            db.add(indexed_file)
            await db.flush()

            vector = [0.1] * 384

            embedding = CodeEmbedding(
                id=uuid4(),
                indexed_file_id=indexed_file.id,
                chunk_index=0,
                content="def hello(): return 'ForgeGraph'",
                embedding=vector,
                model_name="BAAI/bge-small-en-v1.5",
                start_line=1,
                end_line=1,
            )

            db.add(embedding)
            await db.flush()

            result = await db.execute(
                select(CodeEmbedding).where(
                    CodeEmbedding.id == embedding.id
                )
            )

            saved_embedding = result.scalar_one()

            print("EMBEDDING ORM VALIDATION")
            print("=" * 45)
            print("Record inserted and retrieved successfully.")
            print("Embedding ID:", saved_embedding.id)
            print("Vector dimensions:", len(saved_embedding.embedding))
            print("Model:", saved_embedding.model_name)

            assert len(saved_embedding.embedding) == 384

            await transaction.rollback()

            print("\nTransaction rolled back.")
            print("No test records were retained.")

        except Exception:
            if transaction.is_active:
                await transaction.rollback()
            raise

    await close_database()


if __name__ == "__main__":
    asyncio.run(main())
