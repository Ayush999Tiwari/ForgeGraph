from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class RepositoryCreate(BaseModel):
    provider: str = "github"
    external_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=150)
    full_name: str = Field(min_length=3, max_length=255)
    clone_url: str = Field(min_length=1, max_length=500)
    default_branch: str = Field(default="main", max_length=150)
    is_private: bool = False

    @field_validator("provider")
    @classmethod
    def validate_provider(cls, value: str) -> str:
        if value != "github":
            raise ValueError("Only GitHub repositories are currently supported.")
        return value

    @field_validator("clone_url")
    @classmethod
    def validate_clone_url(cls, value: str) -> str:
        parsed = urlsplit(value)

        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.port is not None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Only valid HTTPS GitHub repository URLs are allowed.")

        parts = parsed.path.strip("/").split("/")

        if len(parts) != 2:
            raise ValueError("URL must point to a GitHub owner/repository.")

        owner, repository = parts
        repository = repository.removesuffix(".git")

        if not owner or not repository:
            raise ValueError("Invalid GitHub repository URL.")

        return f"https://github.com/{owner}/{repository}.git"

    @model_validator(mode="after")
    def validate_repository_identity(self):
        parts = urlsplit(self.clone_url).path.strip("/").split("/")
        owner = parts[0].lower()
        repository = parts[1].removesuffix(".git").lower()

        if self.full_name.strip().lower() != f"{owner}/{repository}":
            raise ValueError("Repository full_name must match the GitHub clone URL.")

        return self


class RepositoryResponse(BaseModel):
    id: UUID
    project_id: UUID
    provider: str
    external_id: str
    name: str
    full_name: str
    clone_url: str
    default_branch: str
    is_private: bool
    last_indexed_commit_sha: str | None
    indexed_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class GitHubRepositoryImport(BaseModel):
    github_repo_id: int = Field(gt=0)
