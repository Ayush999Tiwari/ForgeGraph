
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from forgegraph_api.core.base import Base


class ExecutionLLMRound(Base):
    __tablename__ = "execution_llm_rounds"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("executions.id", ondelete="CASCADE"),
        nullable=False,
    )

    round_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    request_messages: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )

    tool_definitions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )

    tool_choice: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="auto",
        server_default="auto",
    )

    assistant_message: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
    )
    provider: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    model: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    prompt_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    completion_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    total_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    cached_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    cost: Mapped[Decimal | None] = mapped_column(
        Numeric(20, 12),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        server_default="pending",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "execution_id",
            "round_number",
            name="uq_execution_llm_round",
        ),
        CheckConstraint(
            "status IN ('pending', 'responded', 'completed')",
            name="ck_execution_llm_round_status",
        ),
        Index(
            "ix_execution_llm_rounds_execution_status",
            "execution_id",
            "status",
        ),
    )
