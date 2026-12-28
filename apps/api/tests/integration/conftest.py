
import os

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@pytest.fixture(scope="session")
def test_database_url():
    url = os.getenv("FORGEGRAPH_TEST_DATABASE_URL")

    if not url:
        raise RuntimeError(
            "FORGEGRAPH_TEST_DATABASE_URL environment variable "
            "must point to forgegraph_test."
        )

    if not url.endswith("/forgegraph_test"):
        raise RuntimeError(
            "Integration tests must use the forgegraph_test database."
        )

    return url


@pytest_asyncio.fixture
async def test_engine(test_database_url):
    engine = create_async_engine(
        test_database_url,
        echo=False,
        pool_pre_ping=True,
    )

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(test_engine):
    connection = await test_engine.connect()
    transaction = await connection.begin()

    session_factory = async_sessionmaker(
        bind=connection,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    async with session_factory() as session:
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
            await connection.close()
