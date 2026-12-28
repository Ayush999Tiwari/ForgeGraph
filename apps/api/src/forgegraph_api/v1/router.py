from fastapi import APIRouter

from forgegraph_api.v1.endpoints.auth import router as auth_router
from forgegraph_api.v1.endpoints.cartograph import router as cartograph_router
from forgegraph_api.v1.endpoints.conversations import (
    router as conversations_router,
)
from forgegraph_api.v1.endpoints.executions import (
    router as executions_router,
)
from forgegraph_api.v1.endpoints.github import router as github_router
from forgegraph_api.v1.endpoints.health import router as health_router
from forgegraph_api.v1.endpoints.projects import router as projects_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(projects_router)
api_router.include_router(github_router)
api_router.include_router(cartograph_router)
api_router.include_router(conversations_router)
api_router.include_router(executions_router)