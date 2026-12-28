import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from forgegraph_api.core.config import settings
from forgegraph_api.core.logging import configure_logging
from forgegraph_api.core.queue import create_redis_pool
from forgegraph_api.v1.router import api_router

configure_logging()
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("ForgeGraph API starting")
    redis = await create_redis_pool()
    app.state.redis = redis
    logger.info("Redis connection established")
    try:
        yield
    finally:
        await redis.aclose()
        logger.info("Redis connection closed")
        logger.info("ForgeGraph API shutting down")

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    debug=settings.debug,
    description="AI-powered software engineering platform",
    lifespan=lifespan,
)
app.include_router(api_router)
