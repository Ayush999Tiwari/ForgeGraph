
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.core.config import settings
from forgegraph_api.core.github_tokens import (
    decrypt_github_token,
    encrypt_github_token,
)
from forgegraph_api.models.github_connection import GitHubConnection


async def get_valid_github_access_token(
    connection: GitHubConnection,
    db: AsyncSession,
) -> str:
    now = datetime.now(UTC)

    # Reuse the existing token if it is not close to expiry.
    if (
        connection.access_token_expires_at is None
        or connection.access_token_expires_at > now + timedelta(minutes=5)
    ):
        return decrypt_github_token(
            connection.access_token_encrypted
        )

    if (
        not connection.refresh_token_encrypted
        or (
            connection.refresh_token_expires_at is not None
            and connection.refresh_token_expires_at <= now
        )
    ):
        raise ValueError("GitHub authorization expired. Reconnect GitHub.")

    refresh_token = decrypt_github_token(
        connection.refresh_token_encrypted
    )

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": settings.github_client_id,
                "client_secret": settings.github_client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            headers={"Accept": "application/json"},
        )

    if response.status_code != 200:
        raise ValueError("Unable to refresh GitHub authorization.")

    token_data = response.json()

    new_access_token = token_data.get("access_token")
    new_refresh_token = token_data.get("refresh_token")

    if not new_access_token or not new_refresh_token:
        raise ValueError("GitHub returned an invalid refresh response.")

    expires_in = token_data.get("expires_in")
    refresh_expires_in = token_data.get("refresh_token_expires_in")

    if not expires_in or not refresh_expires_in:
        raise ValueError("GitHub returned incomplete token expiry information.")

    connection.access_token_encrypted = encrypt_github_token(
        new_access_token
    )
    connection.refresh_token_encrypted = encrypt_github_token(
        new_refresh_token
    )
    connection.access_token_expires_at = now + timedelta(
        seconds=int(expires_in)
    )
    connection.refresh_token_expires_at = now + timedelta(
        seconds=int(refresh_expires_in)
    )

    await db.commit()

    return new_access_token
