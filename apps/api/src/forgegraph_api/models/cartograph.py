from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from forgegraph_api.core.base import Base


class RepositoryIndex(Base):
    __tablename__ = "repository_indexes"

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "commit_sha",
            name="uq_repository_index_commit",
        ),
        Index("ix_repository_indexes_repository_id", "repository_id"),
        Index("ix_repository_indexes_status", "status"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    repository_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False
    )
    file_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    symbol_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    dependency_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    metadata_json: Mapped[dict] = mapped_column(
        JSONB, default=dict, nullable=False
    )
    indexed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class IndexedFile(Base):
    __tablename__ = "indexed_files"

    __table_args__ = (
        UniqueConstraint(
            "index_id",
            "file_path",
            name="uq_indexed_file_path",
        ),
        Index("ix_indexed_files_language", "language"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    index_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("repository_indexes.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    language: Mapped[str] = mapped_column(String(50), nullable=False)
    has_syntax_errors: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    symbol_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    import_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    imports_json: Mapped[list[dict]] = mapped_column(
        JSONB,
        default=list,
        nullable=False,
    )


class IndexedSymbol(Base):
    __tablename__ = "indexed_symbols"

    __table_args__ = (
        Index("ix_indexed_symbols_name", "name"),
        Index("ix_indexed_symbols_qualified_name", "qualified_name"),
        Index("ix_indexed_symbols_kind", "kind"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    indexed_file_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    language: Mapped[str] = mapped_column(String(50), nullable=False)
    qualified_name: Mapped[str] = mapped_column(
        String(1000), nullable=False
    )
    parent: Mapped[str | None] = mapped_column(
        String(1000), nullable=True
    )
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    start_byte: Mapped[int] = mapped_column(Integer, nullable=False)
    end_byte: Mapped[int] = mapped_column(Integer, nullable=False)


class DependencyEdge(Base):
    __tablename__ = "dependency_edges"

    __table_args__ = (
        UniqueConstraint(
            "source_file_id",
            "target_file_id",
            "import_line",
            name="uq_dependency_edge",
        ),
        Index("ix_dependency_edges_target", "target_file_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    source_file_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_file_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    import_line: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str] = mapped_column(String(50), nullable=False)


class UnresolvedImport(Base):
    __tablename__ = "unresolved_imports"

    __table_args__ = (
        Index("ix_unresolved_imports_file_id", "indexed_file_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    indexed_file_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(50), nullable=False)
    import_line: Mapped[int] = mapped_column(Integer, nullable=False)

class CodeEmbedding(Base):
    __tablename__ = "code_embeddings"

    __table_args__ = (
        UniqueConstraint(
            "indexed_file_id",
            "chunk_index",
            name="uq_code_embedding_file_chunk",
        ),
        Index(
            "ix_code_embeddings_indexed_file_id",
            "indexed_file_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    indexed_file_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    embedding: Mapped[list[float]] = mapped_column(
        Vector(384),
        nullable=False,
    )
    model_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    start_line: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    end_line: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

class SymbolReference(Base):
    __tablename__ = "symbol_references"

    __table_args__ = (
        Index("ix_symbol_references_source_symbol", "source_symbol_id"),
        Index("ix_symbol_references_target_symbol", "target_symbol_id"),
        Index("ix_symbol_references_source_file", "source_file_id"),
        Index("ix_symbol_references_target_file", "target_file_id"),
        Index("ix_symbol_references_target_name", "target_name"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    source_symbol_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_symbols.id", ondelete="CASCADE"),
        nullable=True,
    )
    target_symbol_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_symbols.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_file_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_file_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("indexed_files.id", ondelete="SET NULL"),
        nullable=True,
    )
    reference_kind: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    target_name: Mapped[str] = mapped_column(
        String(1000),
        nullable=False,
    )
    resolution_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    start_byte: Mapped[int] = mapped_column(Integer, nullable=False)
    end_byte: Mapped[int] = mapped_column(Integer, nullable=False)
