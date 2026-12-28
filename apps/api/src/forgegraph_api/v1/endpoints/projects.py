from datetime import UTC, datetime
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from forgegraph_api.core.dependencies import (
    CurrentUser,
    DbSession,
    RedisPool,
)
from forgegraph_api.core.github_tokens import decrypt_github_token
from forgegraph_api.models import Project, Repository
from forgegraph_api.models.github_connection import GitHubConnection
from forgegraph_api.models.ingestion_job import IngestionJob
from forgegraph_api.schemas.project import (
    ProjectCreate,
    ProjectResponse,
    ProjectUpdate,
)
from forgegraph_api.schemas.repository import (
    GitHubRepositoryImport,
    RepositoryResponse,
)

router = APIRouter(prefix="/projects", tags=["Projects"])


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    payload: ProjectCreate,
    current_user: CurrentUser,
    db: DbSession,
):
    existing_project = await db.execute(
        select(Project).where(
            Project.user_id == current_user.id,
            Project.slug == payload.slug,
        )
    )
    if existing_project.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You already have a project with this slug.",
        )
    project = Project(
        user_id=current_user.id,
        name=payload.name,
        slug=payload.slug,
        description=payload.description,
    )
    db.add(project)
    try:
        await db.commit()
        await db.refresh(project)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A project with this slug already exists.",
        )
    return project


@router.get("", response_model=list[ProjectResponse])
async def get_projects(
    current_user: CurrentUser,
    db: DbSession,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    result = await db.execute(
        select(Project)
        .where(Project.user_id == current_user.id)
        .order_by(Project.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return result.scalars().all()


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return project


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: UUID,
    payload: ProjectUpdate,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    update_data = payload.model_dump(exclude_unset=True)

    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided for update.",
        )

    for field, value in update_data.items():
        setattr(project, field, value)

    try:
        await db.commit()
        await db.refresh(project)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A project with this slug already exists.",
        )

    return project


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project(
    project_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )

    project = result.scalar_one_or_none()

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    await db.delete(project)
    await db.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{project_id}/repositories",
    response_model=list[RepositoryResponse],
)
async def get_project_repositories(
    project_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    project_result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )

    project = project_result.scalar_one_or_none()

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    result = await db.execute(
        select(Repository)
        .where(Repository.project_id == project.id)
        .order_by(Repository.created_at.desc())
    )

    return result.scalars().all()


@router.delete(
    "/{project_id}/repositories/{repository_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def disconnect_repository(
    project_id: UUID,
    repository_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    project_result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )

    project = project_result.scalar_one_or_none()

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    repository_result = await db.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.project_id == project.id,
        )
    )

    repository = repository_result.scalar_one_or_none()

    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found.",
        )

    await db.delete(repository)
    await db.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{project_id}/repositories",
    response_model=RepositoryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def connect_repository(
    project_id: UUID,
    payload: GitHubRepositoryImport,
    current_user: CurrentUser,
    db: DbSession,
):
    # Verify project ownership
    project_result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )

    project = project_result.scalar_one_or_none()

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    # Get connected GitHub account
    connection_result = await db.execute(
        select(GitHubConnection).where(GitHubConnection.user_id == current_user.id)
    )

    connection = connection_result.scalar_one_or_none()

    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GitHub account is not connected.",
        )

    # Decrypt GitHub access token
    try:
        access_token = decrypt_github_token(connection.access_token_encrypted)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to decrypt GitHub credentials.",
        ) from exc

    # Fetch repository directly from GitHub
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            response = await client.get(
                f"https://api.github.com/repositories/{payload.github_repo_id}",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to contact GitHub API.",
            ) from exc

    if response.status_code == 401:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="GitHub token expired or revoked. Reconnect GitHub.",
        )

    if response.status_code == 404:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="GitHub repository not found or inaccessible.",
        )

    if response.status_code == 403:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="GitHub API access denied or rate limit exceeded.",
        )

    if response.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="GitHub repository verification failed.",
        )

    github_repo = response.json()

    # Verify the repository belongs to the connected GitHub account
    if github_repo.get("owner", {}).get("id") is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Invalid GitHub repository response.",
        )

    if github_repo["owner"]["id"] != connection.github_user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only import repositories owned by your connected GitHub account.",
        )

    # Save verified repository metadata
    repository = Repository(
        project_id=project.id,
        provider="github",
        external_id=str(github_repo["id"]),
        name=github_repo["name"],
        full_name=github_repo["full_name"],
        clone_url=github_repo["clone_url"],
        default_branch=github_repo["default_branch"] or "main",
        is_private=github_repo["private"],
    )

    db.add(repository)

    try:
        await db.commit()
        await db.refresh(repository)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This repository is already connected to this project.",
        )

    return repository

@router.post(
    "/{project_id}/repositories/{repository_id}/ingest",
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_repository(
    project_id: UUID,
    repository_id: UUID,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisPool,
):
    # Verify project ownership.
    project_result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.user_id == current_user.id,
        )
    )

    project = project_result.scalar_one_or_none()

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    # Lock the repository row to prevent concurrent ingestion requests.
    repository_result = await db.execute(
        select(Repository)
        .where(
            Repository.id == repository_id,
            Repository.project_id == project.id,
        )
        .with_for_update()
    )

    repository = repository_result.scalar_one_or_none()

    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found.",
        )

    # Prevent duplicate active ingestion jobs.
    active_result = await db.execute(
        select(IngestionJob).where(
            IngestionJob.repository_id == repository.id,
            IngestionJob.status.in_(["queued", "running"]),
        )
    )

    active_job = active_result.scalar_one_or_none()

    if active_job is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Repository ingestion is already active.",
                "job_id": str(active_job.id),
                "status": active_job.status,
            },
        )

    # Create the ingestion job.
    job = IngestionJob(
        repository_id=repository.id,
        status="queued",
        current_stage="queued",
        progress=0,
    )

    db.add(job)

    try:
        await db.commit()
        await db.refresh(job)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Unable to create ingestion job.",
        ) from exc

    # Enqueue the worker task using the database job ID.
    try:
        queued_job = await redis.enqueue_job(
            "process_repository",
            str(job.id),
            str(repository.id),
            _job_id=str(job.id),
        )

        if queued_job is None:
            raise RuntimeError("ARQ did not enqueue the ingestion job.")

    except Exception as exc:
        job.status = "failed"
        job.current_stage = "enqueue_failed"
        job.error_message = "Unable to enqueue repository ingestion."
        job.completed_at = datetime.now(UTC)

        await db.commit()

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to schedule repository ingestion. Please retry.",
        ) from exc

    return {
        "job_id": str(job.id),
        "repository_id": str(repository.id),
        "repository": repository.full_name,
        "status": "queued",
        "message": "Repository ingestion successfully queued.",
    }