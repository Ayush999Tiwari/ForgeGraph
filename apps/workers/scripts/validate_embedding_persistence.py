
import asyncio

from sqlalchemy import text

from forgegraph_worker.database import SessionLocal


async def main():    
    async with SessionLocal() as db:
        result = await db.execute(
            text(
                """
                SELECT
                    '[0.1,0.1,0.1]'::vector
                    <=> '[0.1,0.1,0.1]'::vector
                    AS distance
                """
            )
        )

        distance = result.scalar_one()

        print("PGVECTOR VALIDATION")
        print("=" * 40)
        print("Vector operation successful")
        print("Identical vector distance:", distance)

        assert distance == 0.0

        print("\nPostgreSQL vector operations passed.")

    from forgegraph_worker.database import close_database

    await close_database()


if __name__ == "__main__":
    asyncio.run(main())
