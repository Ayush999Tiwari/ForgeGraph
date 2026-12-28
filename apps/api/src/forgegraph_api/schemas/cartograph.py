
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CartographImpactRequest(BaseModel):
    changed_files: list[str] = Field(
        min_length=1,
        max_length=100,
    )

    max_depth: int | None = Field(
        default=None,
        ge=1,
    )

    @field_validator("changed_files")
    @classmethod
    def validate_changed_files(cls, values: list[str]) -> list[str]:
        normalized = [path.strip().replace("\\", "/") for path in values]

        if any(not path for path in normalized):
            raise ValueError("Changed file paths cannot be empty.")

        return normalized

class CartographSearchRequest(BaseModel):
    query: str = Field(
        min_length=1,
        max_length=2000,
    )

    mode: Literal[
        "semantic",
        "symbol",
        "hybrid",
    ] = "hybrid"

    limit: int = Field(
        default=10,
        ge=1,
        le=50,
    )

    kind: str | None = Field(
        default=None,
        max_length=100,
    )

    exact: bool = False
