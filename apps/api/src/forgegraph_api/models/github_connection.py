import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from forgegraph_api.core.base import Base


class GitHubConnection(Base):
    __tablename__ = "github_connections"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            name="uq_github_connection_user",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    github_user_id: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )
    github_username: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    access_token_encrypted: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
    )
    refresh_token_encrypted: Mapped[str | None] = mapped_column(
        String(2000),
        nullable=True,
    )
    access_token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
