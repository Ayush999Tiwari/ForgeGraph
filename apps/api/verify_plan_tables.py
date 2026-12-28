import asyncio

from sqlalchemy import text

from forgegraph_api.core.database import engine


async def main():
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text("""
                    SELECT tablename
                    FROM pg_tables
                    WHERE schemaname = 'public'
                    AND tablename IN (
                        'execution_plans',
                        'execution_plan_steps'
                    )
                    ORDER BY tablename
                """)
            )
            print("Verified tables:", [row[0] for row in result])
    finally:
        await engine.dispose()

asyncio.run(main())
