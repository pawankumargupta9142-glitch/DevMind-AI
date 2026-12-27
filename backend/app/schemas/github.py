from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class GitHubConnectResponse(BaseModel):
    authorization_url: HttpUrl
    state: str


class GitHubCallbackResponse(BaseModel):
    connected: bool
    github_login: str


class GitHubDisconnectResponse(BaseModel):
    disconnected: bool
    token_revoked: bool


class GitHubOAuthExchangeRequest(BaseModel):
    handoff_code: str = Field(min_length=32, max_length=256)


class GitHubOAuthExchangeResponse(BaseModel):
    connected: bool
    github_login: str


class GitHubConnectionStatusResponse(BaseModel):
    connected: bool
    github_login: str | None


class RepositoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    github_repository_id: int
    full_name: str
    name: str
    html_url: HttpUrl
    is_private: bool
    description: str | None
    default_branch: str
    language: str | None
    github_updated_at: datetime | None


class RepositoryFileEntry(BaseModel):
    path: str
    size: int = Field(ge=0)


class RepositoryTreeResponse(BaseModel):
    repository_id: UUID
    files: list[RepositoryFileEntry]


class RepositoryFileResponse(BaseModel):
    repository_id: UUID
    path: str
    content: str
