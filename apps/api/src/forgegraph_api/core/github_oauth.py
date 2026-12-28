import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.github_oauth_state import GitHubOAuthState


def hash_oauth_state(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


async def create_github_oauth_state(
    user_id: UUID,
    db: AsyncSession,
) -> str:
    state = secrets.token_urlsafe(32)

    state_record = GitHubOAuthState(
        user_id=user_id,
        state_hash=hash_oauth_state(state),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )

    db.add(state_record)
    await db.commit()

    return state


async def verify_github_oauth_state(
    state: str,
    db: AsyncSession,
) -> UUID:
    result = await db.execute(
        select(GitHubOAuthState)
        .where(
            GitHubOAuthState.state_hash == hash_oauth_state(state),
        )
        .with_for_update()
    )

    state_record = result.scalar_one_or_none()
    now = datetime.now(UTC)

    if (
        state_record is None
        or state_record.used_at is not None
        or state_record.expires_at <= now
    ):
        raise ValueError("Invalid, expired, or already used OAuth state.")

    state_record.used_at = now
    user_id = state_record.user_id

    await db.commit()

    return user_id
