from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from forgegraph_api.core.base import Base


class Sandbox(Base):
    __tablename__ = "sandboxes"

    __table_args__ = (
        CheckConstraint(
            "status IN ("
            "'provisioning', 'ready', 'running', 'stopping', "
            "'stopped', 'failed', 'cleanup_pending', 'removed'"
            ")",
            name="ck_sandboxes_status",
        ),
        Index("ix_sandboxes_execution_id", "execution_id"),
        Index("ix_sandboxes_status", "status"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    execution_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("executions.id", ondelete="CASCADE"),
        nullable=False,
    )
    claim_generation: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    container_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        unique=True,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="provisioning",
    )

    error_message: Mapped[str | None] = mapped_column(
        String(2000),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )