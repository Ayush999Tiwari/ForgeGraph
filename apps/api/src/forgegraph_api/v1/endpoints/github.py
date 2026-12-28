import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from forgegraph_api.core.config import settings
from forgegraph_api.core.dependencies import CurrentUser, DbSession
from forgegraph_api.core.github_oauth import (
    create_github_oauth_state,
    verify_github_oauth_state,
)
from forgegraph_api.core.github_tokens import (
    decrypt_github_token,
    encrypt_github_token,
)
from forgegraph_api.models.github_connection import GitHubConnection

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/github", tags=["GitHub Integration"])


@router.get("/connect")
async def connect_github(
    current_user: CurrentUser,
    db: DbSession,
):
    state = await create_github_oauth_state(current_user.id, db)

    params = {
        "client_id": settings.github_client_id,
        "redirect_uri": settings.github_redirect_uri,
        "scope": "read:user user:email repo",
        "state": state,
    }

    authorization_url = (
        f"https://github.com/login/oauth/authorize?{urlencode(params)}"
    )

    return RedirectResponse(
        url=authorization_url,
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/callback")
async def github_callback(
    db: DbSession,
    code: str = Query(..., min_length=1),
    state: str = Query(..., min_length=1),
):
    try:
        user_id = await verify_github_oauth_state(state, db)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    token_url = "https://github.com/login/oauth/access_token"

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            token_response = await client.post(
                token_url,
                data={
                    "client_id": settings.github_client_id,
                    "client_secret": settings.github_client_secret,
                    "code": code,
                    "redirect_uri": settings.github_redirect_uri,
                },
                headers={
                    "Accept": "application/json",
                },
            )

            token_response.raise_for_status()
            token_data = token_response.json()

            access_token = token_data.get("access_token")

            if not access_token:
                logger.error(
                    "GitHub OAuth returned no access token. "
                    "Response keys: %s",
                    list(token_data.keys()),
                )

                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="GitHub did not return an access token.",
                )

            user_response = await client.get(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )

            user_response.raise_for_status()
            github_user = user_response.json()

        except httpx.HTTPStatusError as exc:
            logger.error(
                "GitHub OAuth HTTP error: status=%s response=%s",
                exc.response.status_code,
                exc.response.text[:1000],
            )

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "GitHub rejected the OAuth request. "
                    "Check API logs for details."
                ),
            ) from exc

        except httpx.HTTPError as exc:
            logger.exception("GitHub OAuth network error")

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to contact GitHub OAuth service.",
            ) from exc

    github_user_id = github_user.get("id")
    github_username = github_user.get("login")

    if not github_user_id or not github_username:
        logger.error("GitHub returned an invalid user response.")

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Invalid GitHub user response.",
        )

    now = datetime.now(UTC)

    expires_in = token_data.get("expires_in")
    refresh_expires_in = token_data.get("refresh_token_expires_in")

    access_expires_at = (
        now + timedelta(seconds=int(expires_in))
        if expires_in
        else None
    )

    refresh_expires_at = (
        now + timedelta(seconds=int(refresh_expires_in))
        if refresh_expires_in
        else None
    )

    result = await db.execute(
        select(GitHubConnection).where(
            GitHubConnection.user_id == user_id
        )
    )

    connection = result.scalar_one_or_none()

    encrypted_access_token = encrypt_github_token(access_token)

    refresh_token = token_data.get("refresh_token")

    encrypted_refresh_token = (
        encrypt_github_token(refresh_token)
        if refresh_token
        else None
    )

    if connection is None:
        connection = GitHubConnection(
            user_id=user_id,
            github_user_id=github_user_id,
            github_username=github_username,
            access_token_encrypted=encrypted_access_token,
            refresh_token_encrypted=encrypted_refresh_token,
            access_token_expires_at=access_expires_at,
            refresh_token_expires_at=refresh_expires_at,
        )

        db.add(connection)

    else:
        connection.github_user_id = github_user_id
        connection.github_username = github_username
        connection.access_token_encrypted = encrypted_access_token
        connection.refresh_token_encrypted = encrypted_refresh_token
        connection.access_token_expires_at = access_expires_at
        connection.refresh_token_expires_at = refresh_expires_at

    await db.commit()

    logger.info(
        "GitHub account connected successfully: username=%s user_id=%s",
        github_username,
        github_user_id,
    )

    return {
        "status": "connected",
        "github_username": github_username,
        "github_user_id": github_user_id,
    }


@router.get("/status")
async def github_status(
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(GitHubConnection).where(
            GitHubConnection.user_id == current_user.id
        )
    )

    connection = result.scalar_one_or_none()

    if connection is None:
        return {
            "connected": False,
            "github_username": None,
            "github_user_id": None,
        }

    return {
        "connected": True,
        "github_username": connection.github_username,
        "github_user_id": connection.github_user_id,
        "connected_at": connection.created_at,
        "updated_at": connection.updated_at,
    }


@router.delete("/disconnect")
async def disconnect_github(
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(GitHubConnection).where(
            GitHubConnection.user_id == current_user.id
        )
    )

    connection = result.scalar_one_or_none()

    if connection is None:
        return {
            "disconnected": False,
            "message": "GitHub account is not connected.",
        }

    try:
        access_token = decrypt_github_token(
            connection.access_token_encrypted
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to decrypt stored GitHub credentials.",
        ) from exc

    revoke_url = (
        f"https://api.github.com/applications/"
        f"{settings.github_client_id}/grant"
    )

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            response = await client.request(
                "DELETE",
                revoke_url,
                auth=(
                    settings.github_client_id,
                    settings.github_client_secret,
                ),
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json={
                    "access_token": access_token,
                },
            )

        except httpx.HTTPError as exc:
            logger.exception("GitHub token revocation network error")

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to contact GitHub to revoke authorization.",
            ) from exc

    if response.status_code != 204:
        logger.error(
            "GitHub revocation failed: status=%s response=%s",
            response.status_code,
            response.text[:1000],
        )

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="GitHub authorization revocation failed.",
        )

    await db.delete(connection)
    await db.commit()

    return {
        "disconnected": True,
        "github_username": connection.github_username,
        "message": "GitHub account disconnected successfully.",
    }


@router.get("/repositories")
async def list_github_repositories(
    current_user: CurrentUser,
    db: DbSession,
    page: int = Query(1, ge=1),
    per_page: int = Query(30, ge=1, le=100),
):
    result = await db.execute(
        select(GitHubConnection).where(
            GitHubConnection.user_id == current_user.id
        )
    )

    connection = result.scalar_one_or_none()

    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GitHub account is not connected.",
        )

    try:
        access_token = decrypt_github_token(
            connection.access_token_encrypted
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to decrypt stored GitHub credentials.",
        ) from exc

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            response = await client.get(
                "https://api.github.com/user/repos",
                params={
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": per_page,
                    "page": page,
                },
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )

        except httpx.HTTPError as exc:
            logger.exception("GitHub repository retrieval network error")

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to contact GitHub API.",
            ) from exc

    if response.status_code == 401:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="GitHub token is expired or revoked. Please reconnect GitHub.",
        )

    if response.status_code == 403:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="GitHub API access denied or rate limit exceeded.",
        )

    if response.status_code != 200:
        logger.error(
            "GitHub repository API error: status=%s response=%s",
            response.status_code,
            response.text[:1000],
        )

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="GitHub repository retrieval failed.",
        )

    repositories = response.json()

    return {
        "page": page,
        "per_page": per_page,
        "has_more": 'rel="next"' in response.headers.get("Link", ""),
        "total_returned": len(repositories),
        "repositories": [
            {
                "github_id": repo["id"],
                "name": repo["name"],
                "full_name": repo["full_name"],
                "description": repo["description"],
                "html_url": repo["html_url"],
                "clone_url": repo["clone_url"],
                "default_branch": repo["default_branch"],
                "is_private": repo["private"],
                "is_fork": repo["fork"],
                "is_archived": repo["archived"],
                "language": repo["language"],
                "stars": repo["stargazers_count"],
                "updated_at": repo["updated_at"],
            }
            for repo in repositories
        ],
    }