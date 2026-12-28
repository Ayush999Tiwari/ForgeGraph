
from dataclasses import asdict, dataclass, field
from typing import Literal

SymbolKind = Literal[
    "class",
    "function",
    "method",
    "interface",
    "struct",
    "enum",
    "trait",
    "module",
]


@dataclass(slots=True)
class SourceRange:
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int


@dataclass(slots=True)
class Symbol:
    name: str
    kind: SymbolKind
    language: str
    qualified_name: str
    source_range: SourceRange
    parent: str | None = None
    children: list["Symbol"] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class ImportReference:
    statement: str
    language: str
    start_line: int
    end_line: int

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class Dependency:
    source: str
    target: str
    line: int
    language: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class UnresolvedDependency:
    source: str
    statement: str
    language: str
    line: int

    def to_dict(self) -> dict:
        return asdict(self)
