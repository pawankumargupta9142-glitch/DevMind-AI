import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.v1.github import get_github_service
from app.dependencies.ai import get_ai_service
from app.core.base import Base
from app.core.config import Settings
from app.core.database import get_db
from app.core.github_security import (
    decrypt_github_token,
    encrypt_github_token,
    github_oauth_state_claims,
    github_oauth_state_diagnostics,
    hash_oauth_value,
    validate_github_oauth_state,
)
from app.main import app
from app.models.github_connection import GitHubConnection
from app.models.repository import Repository
from app.services.github_service import (
    GitHubApprovalCommit,
    GitHubApprovalHistory,
    GitHubConflictError,
    GitHubConfigurationError,
    GitHubFileError,
    GitHubInvalidTokenError,
    GitHubOAuthError,
    GitHubPermissionError,
    GitHubRateLimitError,
    GitHubResourceNotFoundError,
    GitHubService,
    GitHubSettings,
    GitHubFileContent,
    GitHubUnavailableError,
    OAuthToken,
)
from app.schemas.code_fix import CodeFixRequest
from app.services.ai_service import AIConfigurationError, AIProviderResponseError
from app.services.ai_service import AIProviderPayloadTooLargeError
from app.services.code_diff import generate_code_diff
from app.services.repository_analyzer import MAX_ANALYSIS_REQUEST_BYTES
from app.services.repository_analyzer import (
    MAX_ANALYSIS_COMPLETION_TOKENS,
    RepositoryAnalyzer,
)
from app.services.code_fixer import (
    MAX_CODE_FIX_FILE_BYTES,
    MAX_CODE_FIX_REQUEST_BYTES,
    resolve_related_source_context,
)


VALID_REPOSITORY = {
    "id": 123,
    "name": "sample",
    "full_name": "octocat/sample",
    "html_url": "https://github.com/octocat/sample",
    "private": True,
    "description": "Sample project",
    "default_branch": "main",
    "language": "Python",
    "updated_at": "2026-12-21T12:00:00Z",
}


class MockGitHubService:
    def __init__(self) -> None:
        self.exchange_calls: list[str] = []
        self.revoke_calls: list[str] = []
        self.repositories = [VALID_REPOSITORY]
        self.files = [
            {"path": "src/main.py", "size": 20, "sha": "abc"},
            {"path": "README.md", "size": 10, "sha": "def"},
        ]
        self.file_content = "print('safe')\n"
        self.file_contents: dict[str, str] = {}
        self.file_errors: dict[str, Exception] = {}
        self.file_reads: list[tuple[str, int]] = []
        self.file_refs: list[tuple[str, str | None]] = []
        self.file_shas: dict[str, str] = {}
        self.file_updates: list[dict[str, str]] = []
        self.update_error: Exception | None = None
        self.update_accept_then_timeout = False
        self.tree_reads: list[tuple[str, str, str, str]] = []
        self.error: Exception | None = None
        self.expected_access_token = "ghs-access-secret"
        self.refresh_calls: list[str] = []
        self.branch_head_sha = "c" * 40
        self.approval_history: GitHubApprovalHistory | None = None
        self.approval_history_error: Exception | None = None
        self.approval_history_overrides: dict[str, Any] = {}
        self.approval_commit_overrides: dict[str, Any] = {}

    def authorization_url(self, state: str) -> str:
        return (
            "https://github.com/login/oauth/authorize?"
            f"state={state}&scope=read%3Auser+repo"
        )

    async def exchange_code(self, code: str) -> Any:
        self.exchange_calls.append(code)
        if self.error:
            raise self.error
        from app.services.github_service import OAuthToken

        return OAuthToken(
            access_token="ghs-access-secret",
            refresh_token="ghr-refresh-secret",
            expires_at=None,
            scopes="read:user,repo",
        )

    async def get_authenticated_user(self, token: str) -> dict[str, Any]:
        if self.error:
            raise self.error
        assert token == self.expected_access_token
        return {"id": 77, "login": "octocat"}

    async def list_repositories(self, token: str) -> list[dict[str, Any]]:
        if self.error:
            raise self.error
        assert token == self.expected_access_token
        return self.repositories

    async def refresh_token(self, refresh_token: str) -> OAuthToken:
        self.refresh_calls.append(refresh_token)
        self.expected_access_token = "ghs-refreshed-access"
        return OAuthToken(
            access_token=self.expected_access_token,
            refresh_token="ghr-rotated-refresh",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            scopes="repo",
        )

    async def get_tree(
        self,
        token: str,
        owner: str,
        name: str,
        branch: str,
        *,
        include_manifests: bool = False,
    ) -> list[dict[str, Any]]:
        if self.error:
            raise self.error
        self.tree_reads.append((token, owner, name, branch))
        assert (token, owner, name, branch) == (
            self.expected_access_token,
            "octocat",
            "sample",
            "main",
        )
        if include_manifests:
            return self.files
        return [
            item
            for item in self.files
            if GitHubService.is_supported_path(item["path"])
            or item["path"].rsplit("/", 1)[-1].lower().startswith("readme.")
        ]

    async def read_file(
        self,
        token: str,
        owner: str,
        name: str,
        path: str,
        *,
        include_manifests: bool = False,
        max_bytes: int = 512 * 1024,
        ref: str | None = None,
    ) -> str:
        if self.error:
            raise self.error
        assert (token, owner, name) == (
            self.expected_access_token,
            "octocat",
            "sample",
        )
        self.file_reads.append((path, max_bytes))
        self.file_refs.append((path, ref))
        if path in self.file_errors:
            raise self.file_errors[path]
        if path.rsplit("/", 1)[-1].lower() == "requirements.txt":
            return "fastapi>=0.100\n"
        content = self.file_contents.get(path, self.file_content)
        if len(content.encode("utf-8")) > max_bytes:
            raise GitHubFileError("File exceeds the allowed size")
        return content

    async def get_file(
        self,
        token: str,
        owner: str,
        name: str,
        path: str,
        *,
        include_manifests: bool = False,
        max_bytes: int = 512 * 1024,
        ref: str | None = None,
    ) -> GitHubFileContent:
        content = await self.read_file(
            token,
            owner,
            name,
            path,
            include_manifests=include_manifests,
            max_bytes=max_bytes,
            ref=ref,
        )
        return GitHubFileContent(
            path=path,
            content=content,
            sha=self.file_shas.get(path, "a" * 40),
        )

    async def get_branch_head_sha(
        self,
        token: str,
        owner: str,
        name: str,
        branch: str,
    ) -> str:
        assert token == self.expected_access_token
        assert (owner, name) == ("octocat", "sample")
        assert branch == "main"
        return self.branch_head_sha

    async def get_approval_commit_history(
        self,
        token: str,
        owner: str,
        name: str,
        *,
        branch: str,
        path: str,
        marker: str,
    ) -> GitHubApprovalHistory:
        assert token == self.expected_access_token
        assert (owner, name) == ("octocat", "sample")
        if self.approval_history_error is not None:
            raise self.approval_history_error
        if self.approval_history is not None:
            commits = tuple(
                replace(commit, **self.approval_commit_overrides)
                for commit in self.approval_history.commits
            )
            return replace(
                self.approval_history,
                commits=commits,
                **self.approval_history_overrides,
            )
        content = self.file_contents[path].encode("utf-8")
        blob = b"blob " + str(len(content)).encode("ascii") + b"\0" + content
        commit_sha = "b" * 40
        history = GitHubApprovalHistory(
            repository_full_name="octocat/sample",
            branch=branch,
            path=path,
            commits=(
                GitHubApprovalCommit(
                    sha=commit_sha,
                    parent_shas=(self.branch_head_sha,),
                    message=f"Apply change\n\nDevMind-Approval: {marker}",
                    path=path,
                    blob_sha=hashlib.sha1(blob).hexdigest(),
                ),
            ),
            complete=True,
        )
        commits = tuple(
            replace(commit, **self.approval_commit_overrides)
            for commit in history.commits
        )
        return replace(
            history,
            commits=commits,
            **self.approval_history_overrides,
        )

    async def update_file(
        self,
        token: str,
        owner: str,
        name: str,
        path: str,
        content: str,
        *,
        sha: str,
        message: str,
        branch: str,
    ) -> str:
        if self.update_error:
            raise self.update_error
        assert token == self.expected_access_token
        assert (owner, name) == ("octocat", "sample")
        current_sha = self.file_shas.get(path, "a" * 40)
        if sha != current_sha:
            raise GitHubConflictError("stale")
        self.file_updates.append(
            {
                "path": path,
                "content": content,
                "sha": sha,
                "message": message,
                "branch": branch,
            }
        )
        self.file_contents[path] = content
        new_sha = "b" * 40
        self.file_shas[path] = new_sha
        if self.update_accept_then_timeout:
            raise GitHubUnavailableError("GitHub update outcome is unknown")
        return new_sha

    async def read_readme(
        self,
        token: str,
        owner: str,
        name: str,
    ) -> tuple[str, str]:
        if self.error:
            raise self.error
        assert (token, owner, name) == (
            self.expected_access_token,
            "octocat",
            "sample",
        )
        return "README.md", self.file_content

    async def revoke_token(self, token: str) -> None:
        self.revoke_calls.append(token)


class MockAIService:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []
        self.response = json.dumps(
            {
                "project_summary": "A small Python repository.",
                "technologies": ["Python"],
                "bugs": [],
                "security_issues": [],
                "performance_issues": [],
                "code_quality": [],
                "recommendations": [
                    {
                        "title": "Add automated tests",
                        "priority": "medium",
                        "description": "Cover the main application behavior.",
                    }
                ],
                "overall_score": 82,
            }
        )
        self.error: Exception | None = None
        self.payload_too_large_once = False
        self.payload_too_large_always = False
        self.request_sizes: list[int] = []
        self.response_formats: list[dict[str, Any] | None] = []
        self.completion_token_limits: list[int | None] = []

    def request_size_bytes(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict[str, Any] | None = None,
        max_completion_tokens: int | None = None,
    ) -> int:
        return len(
            json.dumps(
                {
                    "model": "openai/gpt-oss-120b",
                    "messages": messages,
                    "response_format": response_format,
                    "max_completion_tokens": max_completion_tokens,
                },
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_request_bytes: int | None = None,
        response_format: dict[str, Any] | None = None,
        max_completion_tokens: int | None = None,
    ) -> str:
        serialized_size = self.request_size_bytes(
            messages,
            response_format=response_format,
            max_completion_tokens=max_completion_tokens,
        )
        if (
            max_request_bytes is not None
            and serialized_size > max_request_bytes
        ):
            raise AIProviderPayloadTooLargeError(
                "The serialized AI request exceeds the configured size limit"
            )
        self.calls.append(messages)
        self.request_sizes.append(serialized_size)
        self.response_formats.append(response_format)
        self.completion_token_limits.append(max_completion_tokens)
        if self.payload_too_large_always or self.payload_too_large_once:
            self.payload_too_large_once = False
            raise AIProviderPayloadTooLargeError(
                "The AI provider rejected the request because it was too large"
            )
        if self.error is not None:
            raise self.error
        return self.response


@pytest.fixture
def github_service() -> MockGitHubService:
    return MockGitHubService()


@pytest.fixture
def mock_ai() -> MockAIService:
    return MockAIService()


@pytest.fixture
def client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> Iterator[TestClient]:
    import app.core.github_security as github_security

    encryption_key = Fernet.generate_key()
    settings = Settings(
        jwt_secret_key="j" * 48,
        github_token_encryption_key=encryption_key.decode("ascii"),
    )
    monkeypatch.setattr(github_security, "get_settings", lambda: settings)

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'github-tests.db'}",
        poolclass=NullPool,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def create_tables() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create_tables())

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_github_service] = lambda: github_service
    app.dependency_overrides[get_ai_service] = lambda: mock_ai
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_github_service, None)
        app.dependency_overrides.pop(get_ai_service, None)
        asyncio.run(engine.dispose())


def register_and_login(client: TestClient, email: str) -> str:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Correct Horse Battery 42!"},
    )
    assert response.status_code == 201
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Correct Horse Battery 42!"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def _read_persisted_preview(
    database_path: Path,
    preview_id: str,
) -> tuple[str, str | None, str | None]:
    preview_key = preview_id.replace("-", "")
    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT status, commit_sha, approved_at "
            "FROM code_fix_previews WHERE id = ?",
            (preview_key,),
        ).fetchone()
    assert row is not None
    return row


def connect_github(
    client: TestClient,
    token: str,
    github_service: MockGitHubService,
) -> str:
    auth = {"Authorization": f"Bearer {token}"}
    begin = client.post("/api/v1/github/connect", headers=auth)
    assert begin.status_code == 200
    state = begin.json()["state"]
    callback = client.get(
        "/api/v1/github/callback",
        params={"code": "oauth-code", "state": state},
        follow_redirects=False,
    )
    assert callback.status_code == 303
    assert callback.headers["cache-control"] == "no-store"
    assert callback.headers["referrer-policy"] == "no-referrer"
    location = urlparse(callback.headers["location"])
    assert location.query == ""
    handoff_code = parse_qs(location.fragment)["handoff"][0]
    exchange = client.post(
        "/api/v1/github/oauth/exchange",
        headers=auth,
        json={"handoff_code": handoff_code},
    )
    assert exchange.status_code == 200
    assert exchange.json() == {"connected": True, "github_login": "octocat"}
    return state


def test_oauth_state_is_signed_and_validated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.core.github_security as github_security

    settings = Settings(jwt_secret_key="s" * 48)
    monkeypatch.setattr(github_security, "get_settings", lambda: settings)

    import jwt

    user_id = uuid4()
    state = github_security.create_github_oauth_state(user_id)
    assert validate_github_oauth_state(state) == user_id

    expired_state = jwt.encode(
        {
            "sub": str(user_id),
            "purpose": "github_oauth",
            "jti": "expired-test",
            "iat": datetime.now(timezone.utc) - timedelta(minutes=20),
            "exp": datetime.now(timezone.utc) - timedelta(minutes=10),
            "iss": "devmind-ai",
        },
        settings.jwt_secret_key.get_secret_value(),
        algorithm="HS256",
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        validate_github_oauth_state(expired_state)

    invalid_state = jwt.encode(
        {
            "sub": str(user_id),
            "purpose": "github_oauth",
            "jti": "invalid-test",
            "iat": datetime.now(timezone.utc),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
            "iss": "devmind-ai",
        },
        "x" * 48,
        algorithm="HS256",
    )
    with pytest.raises(jwt.InvalidTokenError):
        validate_github_oauth_state(invalid_state)

    with pytest.raises(jwt.DecodeError):
        validate_github_oauth_state("not.a-valid.jwt")


def test_oauth_state_requires_an_explicit_stable_jwt_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.core.github_security as github_security

    settings = Settings(jwt_secret_key="")
    monkeypatch.setattr(github_security, "get_settings", lambda: settings)

    with pytest.raises(GitHubConfigurationError, match="JWT_SECRET_KEY"):
        github_security.create_github_oauth_state(uuid4())


def test_oauth_connect_and_callback_encrypt_tokens_and_hide_them(
    client: TestClient,
    github_service: MockGitHubService,
    tmp_path: Path,
) -> None:
    token = register_and_login(client, "github@example.com")
    auth = {"Authorization": f"Bearer {token}"}
    response = client.post("/api/v1/github/connect", headers=auth)

    assert response.status_code == 200
    query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    assert query["state"] == [response.json()["state"]]
    assert query["scope"] == ["read:user repo"]

    state_from_authorization_url = query["state"][0]
    assert state_from_authorization_url == response.json()["state"]
    callback = client.get(
        "/api/v1/github/callback",
        params={"code": "one-time-code", "state": state_from_authorization_url},
        follow_redirects=False,
    )
    assert callback.status_code == 303
    assert callback.headers["cache-control"] == "no-store"
    assert callback.headers["referrer-policy"] == "no-referrer"
    location = urlparse(callback.headers["location"])
    assert location.query == ""
    assert location.fragment.startswith("handoff=")
    assert "access_token" not in callback.text
    assert "ghs-access-secret" not in callback.headers["location"]
    handoff_code = parse_qs(location.fragment)["handoff"][0]
    exchange = client.post(
        "/api/v1/github/oauth/exchange",
        headers=auth,
        json={"handoff_code": handoff_code},
    )
    assert exchange.status_code == 200
    assert exchange.json() == {"connected": True, "github_login": "octocat"}
    assert "ghs-access-secret" not in exchange.text
    assert github_service.exchange_calls == ["one-time-code"]
    _, state_jti, _ = github_oauth_state_claims(state_from_authorization_url)
    with sqlite3.connect(tmp_path / "github-tests.db") as db:
        stored = db.execute(
            "SELECT access_token_encrypted FROM github_connections"
        ).fetchone()[0]
        oauth_values = db.execute(
            "SELECT state_jti_hash, handoff_code_hash, state_consumed_at, "
            "handoff_redeemed_at FROM github_oauth_transactions"
        ).fetchone()
    assert stored != "ghs-access-secret"
    assert decrypt_github_token(stored) == "ghs-access-secret"
    assert oauth_values[0] == hash_oauth_value(state_jti)
    assert oauth_values[1] == hash_oauth_value(handoff_code)
    assert oauth_values[0] != state_jti
    assert oauth_values[1] != handoff_code
    assert oauth_values[2] is not None
    assert oauth_values[3] is not None


def test_oauth_state_url_encoding_round_trip_and_safe_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.core.github_security as github_security

    settings = Settings(jwt_secret_key="s" * 48)
    monkeypatch.setattr(github_security, "get_settings", lambda: settings)

    from uuid import uuid4

    from app.services.github_service import GitHubService, GitHubSettings

    user_id = uuid4()
    state = github_security.create_github_oauth_state(user_id)
    service = GitHubService(
        GitHubSettings(
            client_id="client-id",
            client_secret="client-secret",
            redirect_uri="http://127.0.0.1:8000/api/v1/github/callback",
            api_base_url="https://api.github.com",
            timeout_seconds=5,
        )
    )
    authorization_url = service.authorization_url(state)
    state_from_url = parse_qs(urlparse(authorization_url).query)["state"][0]

    assert state_from_url == state
    assert validate_github_oauth_state(state_from_url) == user_id
    diagnostics = github_oauth_state_diagnostics(state_from_url)
    assert diagnostics["state_length"] == len(state)
    assert len(diagnostics["segment_lengths"]) == 3
    assert "state" not in diagnostics


def test_oauth_callback_rejects_invalid_state(
    client: TestClient,
    github_service: MockGitHubService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    invalid_state = "invalid-state"
    authorization_code = "one-time-oauth-code"
    response = client.get(
        "/api/v1/github/callback",
        params={"code": authorization_code, "state": invalid_state},
    )
    assert response.status_code == 400
    assert github_service.exchange_calls == []
    assert invalid_state not in caplog.text
    assert authorization_code not in caplog.text


def _begin_github_oauth(client: TestClient, token: str) -> str:
    response = client.post(
        "/api/v1/github/connect",
        headers={"Authorization": "Bearer " + token},
    )
    assert response.status_code == 200
    return response.json()["state"]


def _github_callback(
    client: TestClient,
    state: str,
    *,
    code: str | None = "test-code",
    error: str | None = None,
):
    params = {"state": state}
    if code is not None:
        params["code"] = code
    if error is not None:
        params["error"] = error
    return client.get(
        "/api/v1/github/callback",
        params=params,
        follow_redirects=False,
    )


def _handoff_code(response) -> str:
    assert response.status_code == 303
    location = urlparse(response.headers["location"])
    assert location.query == ""
    return parse_qs(location.fragment)["handoff"][0]


def test_oauth_state_replay_is_rejected(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "state-replay@example.com")
    state = _begin_github_oauth(client, token)

    first = _github_callback(client, state)
    replay = _github_callback(client, state)

    assert first.status_code == 303
    assert replay.status_code == 400
    assert github_service.exchange_calls == ["test-code"]


def test_expired_oauth_state_is_rejected_before_provider_exchange(
    client: TestClient,
    github_service: MockGitHubService,
    tmp_path: Path,
) -> None:
    token = register_and_login(client, "state-expired@example.com")
    state = _begin_github_oauth(client, token)
    _, state_jti, _ = github_oauth_state_claims(state)
    with sqlite3.connect(tmp_path / "github-tests.db") as db:
        db.execute(
            "UPDATE github_oauth_transactions SET state_expires_at = ? "
            "WHERE state_jti_hash = ?",
            ("2000-01-01 00:00:00.000000", hash_oauth_value(state_jti)),
        )

    response = _github_callback(client, state)

    assert response.status_code == 400
    assert github_service.exchange_calls == []


def test_concurrent_oauth_callbacks_consume_state_once(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "state-concurrent@example.com")
    state = _begin_github_oauth(client, token)
    barrier = threading.Barrier(2)

    def callback():
        barrier.wait(timeout=5)
        return _github_callback(client, state)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: callback(), range(2)))

    assert sorted(response.status_code for response in responses) == [303, 400]
    assert github_service.exchange_calls == ["test-code"]


def test_github_denial_consumes_state_and_redirects_safe_result(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "oauth-denied@example.com")
    state = _begin_github_oauth(client, token)

    denied = _github_callback(
        client,
        state,
        code=None,
        error="access_denied",
    )

    assert denied.status_code == 303
    assert urlparse(denied.headers["location"]).fragment == "result=denied"
    assert "access_denied" not in denied.headers["location"]
    assert github_service.exchange_calls == []
    assert _github_callback(client, state).status_code == 400


def test_github_exchange_failure_creates_no_redeemable_handoff(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "oauth-exchange-failure@example.com")
    state = _begin_github_oauth(client, token)
    github_service.error = GitHubOAuthError("provider response secret")

    response = _github_callback(client, state)

    assert response.status_code == 303
    assert urlparse(response.headers["location"]).fragment == "result=error"
    assert "provider response secret" not in response.headers["location"]
    assert "handoff=" not in response.headers["location"]
    github_service.error = None
    redemption = client.post(
        "/api/v1/github/oauth/exchange",
        headers={"Authorization": "Bearer " + token},
        json={"handoff_code": "x" * 43},
    )
    assert redemption.status_code == 400


def test_handoff_is_single_use_and_connection_status_is_safe(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "handoff-replay@example.com")
    state = _begin_github_oauth(client, token)
    code = _handoff_code(_github_callback(client, state))
    headers = {"Authorization": "Bearer " + token}

    status_before = client.get("/api/v1/github/connection", headers=headers)
    redeemed = client.post(
        "/api/v1/github/oauth/exchange",
        headers=headers,
        json={"handoff_code": code},
    )
    replay = client.post(
        "/api/v1/github/oauth/exchange",
        headers=headers,
        json={"handoff_code": code},
    )
    status_after = client.get("/api/v1/github/connection", headers=headers)

    assert status_before.status_code == 200
    assert status_before.json() == {"connected": True, "github_login": "octocat"}
    assert redeemed.status_code == 200
    assert redeemed.json() == {"connected": True, "github_login": "octocat"}
    assert replay.status_code == 400
    assert status_after.json() == {"connected": True, "github_login": "octocat"}
    assert "ghs-access-secret" not in status_after.text


def test_handoff_exchange_and_connection_status_require_authentication(
    client: TestClient,
) -> None:
    status_response = client.get("/api/v1/github/connection")
    exchange_response = client.post(
        "/api/v1/github/oauth/exchange",
        json={"handoff_code": "x" * 43},
    )

    assert status_response.status_code == 401
    assert exchange_response.status_code == 401


def test_expired_handoff_is_rejected(
    client: TestClient,
    github_service: MockGitHubService,
    tmp_path: Path,
) -> None:
    token = register_and_login(client, "handoff-expired@example.com")
    state = _begin_github_oauth(client, token)
    code = _handoff_code(_github_callback(client, state))
    with sqlite3.connect(tmp_path / "github-tests.db") as db:
        db.execute(
            "UPDATE github_oauth_transactions SET handoff_expires_at = ? "
            "WHERE handoff_code_hash = ?",
            ("2000-01-01 00:00:00.000000", hash_oauth_value(code)),
        )

    response = client.post(
        "/api/v1/github/oauth/exchange",
        headers={"Authorization": "Bearer " + token},
        json={"handoff_code": code},
    )

    assert response.status_code == 400


def test_handoff_cannot_be_redeemed_by_another_user(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    owner_token = register_and_login(client, "handoff-owner@example.com")
    state = _begin_github_oauth(client, owner_token)
    code = _handoff_code(_github_callback(client, state))
    other_token = register_and_login(client, "handoff-other@example.com")

    response = client.post(
        "/api/v1/github/oauth/exchange",
        headers={"Authorization": "Bearer " + other_token},
        json={"handoff_code": code},
    )

    assert response.status_code == 400
    owner_status = client.get(
        "/api/v1/github/connection",
        headers={"Authorization": "Bearer " + owner_token},
    )
    assert owner_status.json() == {"connected": True, "github_login": "octocat"}


def test_concurrent_handoff_redemptions_allow_only_one_winner(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "handoff-concurrent@example.com")
    state = _begin_github_oauth(client, token)
    code = _handoff_code(_github_callback(client, state))
    barrier = threading.Barrier(2)
    headers = {"Authorization": "Bearer " + token}

    def redeem():
        barrier.wait(timeout=5)
        return client.post(
            "/api/v1/github/oauth/exchange",
            headers=headers,
            json={"handoff_code": code},
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: redeem(), range(2)))

    assert sorted(response.status_code for response in responses) == [200, 400]


def test_list_repository_and_private_metadata_are_user_scoped(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "repo-owner@example.com")
    connect_github(client, token, github_service)
    auth = {"Authorization": f"Bearer {token}"}

    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    assert listing.json()[0]["is_private"] is True
    assert listing.json()[0]["default_branch"] == "main"
    assert "ghs-access-secret" not in listing.text
    repository_id = listing.json()[0]["id"]

    details = client.get(f"/api/v1/repositories/{repository_id}", headers=auth)
    assert details.status_code == 200
    assert details.json()["full_name"] == "octocat/sample"


def test_repository_isolation_between_users(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    owner_token = register_and_login(client, "repo-owner@example.com")
    connect_github(client, owner_token, github_service)
    listed = client.get(
        "/api/v1/github/repositories",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    repository_id = listed.json()[0]["id"]

    other_token = register_and_login(client, "repo-other@example.com")
    details = client.get(
        f"/api/v1/repositories/{repository_id}",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert details.status_code == 404


def test_repository_tree_file_and_readme_retrieval(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "files@example.com")
    connect_github(client, token, github_service)
    auth = {"Authorization": f"Bearer {token}"}
    repository = client.get("/api/v1/github/repositories", headers=auth).json()[0]
    repository_id = repository["id"]

    tree = client.get(f"/api/v1/repositories/{repository_id}/tree", headers=auth)
    assert tree.status_code == 200
    assert [entry["path"] for entry in tree.json()["files"]] == [
        "src/main.py",
        "README.md",
    ]

    content = client.get(
        f"/api/v1/repositories/{repository_id}/files/content",
        params={"path": "src/main.py"},
        headers=auth,
    )
    assert content.status_code == 200
    assert content.json()["content"] == github_service.file_content

    readme = client.get(
        f"/api/v1/repositories/{repository_id}/readme",
        headers=auth,
    )
    assert readme.status_code == 200
    assert readme.json()["path"] == "README.md"


def test_repository_analysis_uses_github_files_and_returns_structured_findings(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_response = client.get("/api/v1/github/repositories", headers=auth)
    assert repository_response.status_code == 200, repository_response.text
    repository = repository_response.json()[0]

    github_service.files = [
        {"path": "src/main.py", "size": 20, "sha": "source"},
        {"path": "README.md", "size": 10, "sha": "readme"},
        {"path": "requirements.txt", "size": 12, "sha": "manifest"},
    ]
    github_service.file_content = "import os\nprint('review me')\n"
    existing_tree = client.get(
        f"/api/v1/repositories/{repository['id']}/tree",
        headers=auth,
    )
    assert existing_tree.status_code == 200
    assert [item["path"] for item in existing_tree.json()["files"]] == [
        "src/main.py",
        "README.md",
    ]

    response = client.post(
        f"/api/v1/repositories/{repository['id']}/analyze",
        headers=auth,
        json={"max_files": 3},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["repository_id"] == repository["id"]
    assert result["project_summary"] == "A small Python repository."
    assert result["technologies"] == ["Python"]
    assert result["overall_score"] == 82
    assert result["files_analyzed"] == 3
    assert result["files_omitted"] == 0
    structured_format = mock_ai.response_formats[0]
    assert structured_format is not None
    assert structured_format["type"] == "json_schema"
    assert structured_format["json_schema"]["name"] == "repository_analysis"
    assert structured_format["json_schema"]["strict"] is True
    assert mock_ai.completion_token_limits[0] == MAX_ANALYSIS_COMPLETION_TOKENS
    _assert_groq_schema_is_strict(structured_format["json_schema"]["schema"])

    prompt_context = json.loads(mock_ai.calls[0][1]["content"].split(
        "Repository context:\n", 1
    )[1])
    analyzed_paths = {file["path"] for file in prompt_context["files"]}
    assert analyzed_paths == {"README.md", "requirements.txt", "src/main.py"}
    assert "untrusted data" in mock_ai.calls[0][0]["content"].lower()
    assert "ghs-access-secret" not in response.text


def test_repository_analysis_maps_missing_ai_configuration(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis-config@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_response = client.get("/api/v1/github/repositories", headers=auth)
    assert repository_response.status_code == 200, repository_response.text
    repository = repository_response.json()[0]
    mock_ai.error = AIConfigurationError(
        "AI is not configured. Set AI_PROVIDER, AI_API_KEY, and AI_MODEL."
    )

    response = client.post(
        f"/api/v1/repositories/{repository['id']}/analyze",
        headers=auth,
        json={},
    )

    assert response.status_code == 503
    assert "AI is not configured" in response.json()["detail"]


def test_repository_analysis_rejects_invalid_provider_json(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis-json@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_response = client.get("/api/v1/github/repositories", headers=auth)
    assert repository_response.status_code == 200, repository_response.text
    repository = repository_response.json()[0]
    mock_ai.response = "This is not structured JSON."

    response = client.post(
        f"/api/v1/repositories/{repository['id']}/analyze",
        headers=auth,
        json={},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == (
        "The AI provider returned an invalid repository analysis"
    )


@pytest.mark.parametrize(
    "analysis_payload",
    [
        {
            "project_summary": "Missing required output fields.",
            "technologies": [],
        },
        {
            "project_summary": "Invalid severity.",
            "technologies": [],
            "bugs": [
                {
                    "title": "Finding",
                    "severity": "urgent",
                    "description": "Not a supported severity.",
                    "file_path": None,
                    "line_number": None,
                    "evidence": None,
                    "recommendation": "Use a supported value.",
                    "confidence": 0.8,
                }
            ],
            "security_issues": [],
            "performance_issues": [],
            "code_quality": [],
            "recommendations": [],
            "overall_score": 50,
        },
    ],
)
def test_repository_analysis_still_validates_provider_output(
    analysis_payload: dict[str, Any],
) -> None:
    from app.services.ai_service import AIProviderResponseError

    mock_ai = MockAIService()
    analyzer = RepositoryAnalyzer(mock_ai)
    mock_ai.response = json.dumps(analysis_payload)

    async def run() -> None:
        with pytest.raises(AIProviderResponseError, match="invalid repository analysis"):
            await analyzer.analyze(
                repository_id=str(uuid4()),
                repository_name="octocat/sample",
                description=None,
                default_branch="main",
                structure=[],
                files=[{"path": "README.md", "content": "# Sample"}],
                omitted_files=[],
            )

    asyncio.run(run())


def _assert_groq_schema_is_strict(schema: dict[str, Any]) -> None:
    assert "$defs" not in schema
    assert "$ref" not in json.dumps(schema)

    def inspect(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert set(node.get("required", [])) == set(node.get("properties", {}))
            if "anyOf" in node:
                assert any(option.get("type") == "null" for option in node["anyOf"])
            for value in node.values():
                inspect(value)
        elif isinstance(node, list):
            for value in node:
                inspect(value)

    inspect(schema)


def test_repository_analysis_validates_file_limit(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    user_token = register_and_login(client, "analysis-limit@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_response = client.get("/api/v1/github/repositories", headers=auth)
    assert repository_response.status_code == 200, repository_response.text
    repository = repository_response.json()[0]

    response = client.post(
        f"/api/v1/repositories/{repository['id']}/analyze",
        headers=auth,
        json={"max_files": 51},
    )

    assert response.status_code == 422


def test_repository_analysis_reports_files_omitted_from_large_repository(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis-large@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    github_service.files = [
        {"path": "README.md", "size": 1000, "sha": "readme"},
        *[
            {"path": f"src/module_{index}.py", "size": 1000, "sha": str(index)}
            for index in range(30)
        ],
    ]
    github_service.file_content = "x" * 1000

    response = client.post(
        f"/api/v1/repositories/{repository_id}/analyze",
        headers=auth,
        json={"max_files": 25},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["files_analyzed"] <= 25
    assert result["files_omitted"] == len(result["omitted_files"])
    assert result["files_omitted"] > 0
    assert "src/module_3.py" in result["omitted_files"]


def test_repository_analysis_omits_individual_files_over_size_limit(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    user_token = register_and_login(client, "analysis-file-size@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    github_service.files = [
        {"path": "src/large.py", "size": 9 * 1024, "sha": "large"},
        {"path": "src/small.py", "size": 100, "sha": "small"},
    ]

    response = client.post(
        f"/api/v1/repositories/{repository_id}/analyze",
        headers=auth,
        json={},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["files_analyzed"] == 1
    assert result["files_omitted"] == 1
    assert result["omitted_files"] == ["src/large.py"]


def test_repository_analysis_keeps_serialized_request_within_budget(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis-budget@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    github_service.files = [
        {"path": "src/one.py", "size": 8 * 1024, "sha": "one"},
        {"path": "src/two.py", "size": 8 * 1024, "sha": "two"},
        {"path": "src/three.py", "size": 8 * 1024, "sha": "three"},
    ]
    github_service.file_content = ('"\\\n' * 3000)[:8 * 1024]

    response = client.post(
        f"/api/v1/repositories/{repository_id}/analyze",
        headers=auth,
        json={"max_files": 3},
    )

    assert response.status_code == 200
    assert mock_ai.request_sizes
    assert all(size <= MAX_ANALYSIS_REQUEST_BYTES for size in mock_ai.request_sizes)
    for messages in mock_ai.calls:
        prompt_context = json.loads(
            messages[1]["content"].split("Repository context:\n", 1)[1]
        )
        context_files = prompt_context["files"]
        assert sum(
            len(item["content"].encode("utf-8")) for item in context_files
        ) <= 24 * 1024
        assert all(
            len(item["content"].encode("utf-8")) <= 8 * 1024
            for item in context_files
        )
    assert response.json()["files_omitted"] > 0


def test_repository_analysis_retries_provider_413_once_with_fewer_files(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis-retry@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    github_service.files = [
        {"path": "README.md", "size": 15, "sha": "readme"},
        {"path": "src/main.py", "size": 20, "sha": "source"},
        {"path": "requirements.txt", "size": 12, "sha": "manifest"},
    ]
    mock_ai.payload_too_large_once = True

    response = client.post(
        f"/api/v1/repositories/{repository_id}/analyze",
        headers=auth,
        json={"max_files": 3},
    )

    assert response.status_code == 200
    assert len(mock_ai.calls) == 2
    result = response.json()
    assert result["files_analyzed"] == 1
    assert result["files_omitted"] == 2
    assert set(result["omitted_files"]) == {
        "src/main.py",
        "requirements.txt",
    }


def test_repository_analysis_retries_provider_413_only_once(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "analysis-retry-limit@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    mock_ai.payload_too_large_always = True

    response = client.post(
        f"/api/v1/repositories/{repository_id}/analyze",
        headers=auth,
        json={},
    )

    assert response.status_code == 502
    assert len(mock_ai.calls) == 2


def test_repository_analysis_requires_authentication(
    client: TestClient,
) -> None:
    response = client.post(
        f"/api/v1/repositories/{uuid4()}/analyze",
        json={},
    )

    assert response.status_code == 401


def test_repository_analysis_hides_repositories_from_other_users(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    owner_token = register_and_login(client, "analysis-owner@example.com")
    connect_github(client, owner_token, github_service)
    owner_auth = {"Authorization": f"Bearer {owner_token}"}
    listing = client.get("/api/v1/github/repositories", headers=owner_auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]

    other_token = register_and_login(client, "analysis-other@example.com")
    response = client.post(
        f"/api/v1/repositories/{repository_id}/analyze",
        headers={"Authorization": f"Bearer {other_token}"},
        json={},
    )

    assert response.status_code == 404


def test_code_fix_returns_suggestion_without_modifying_github(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    original_code = "def divide(a, b):\n    return a / b\n"
    github_service.file_content = original_code
    suggested_code = (
        "def divide(a, b):\n"
        "    if b == 0:\n"
        "        raise ValueError('b must not be zero')\n"
        "    return a / b\n"
    )
    mock_ai.response = json.dumps(
        {
            "suggested_code": suggested_code,
            "explanation": "Reject a zero divisor before division.",
        }
    )
    request = CodeFixRequest(
        file_path="src/main.py",
        finding_title="Division may receive zero",
        severity="medium",
        finding_description="The divisor is not checked before division.",
        recommendation="Handle a zero divisor explicitly.",
        evidence="return a / b",
        line_number=2,
        confidence=0.92,
    )

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json=request.model_dump(),
    )

    assert response.status_code == 200
    result = response.json()
    assert result == {
        "repository_id": repository_id,
        "file_path": "src/main.py",
        "related_finding_title": "Division may receive zero",
        "original_code": original_code,
        "suggested_code": suggested_code,
        "explanation": "Reject a zero divisor before division.",
        "related_files": [],
        "omitted_related_files": [],
        "context_warnings": [],
    }
    assert mock_ai.calls
    assert mock_ai.response_formats[-1]["json_schema"]["name"] == "code_fix"
    assert github_service.file_reads == [("src/main.py", MAX_CODE_FIX_FILE_BYTES)]
    assert len(github_service.tree_reads) == 1
    assert github_service.revoke_calls == []
    assert "ghs-access-secret" not in response.text


def test_code_fix_uses_imported_dependency_apis_to_fix_related_calls(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-dependencies@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    anomaly_code = (
        "class AnomalyDetector:\n"
        "    def detect(self, value):\n"
        "        return [value]\n"
    )
    memory_code = (
        "class MemoryManager:\n"
        "    def add_data(self, result):\n"
        "        self.items.append(result)\n"
        "\n"
        "    def get_data(self, limit=None):\n"
        "        return self.items[-limit:] if limit else self.items\n"
    )
    generator_code = (
        "class DataGenerator:\n"
        "    def generate(self, value):\n"
        "        return float(value)\n"
    )
    backend_layout_source = (
        "from core.anomaly_detector import AnomalyDetector\n"
        "from core.memory_manager import MemoryManager\n"
        "from stream.data_generator import DataGenerator\n"
        "\n"
        "def run(value):\n"
        "    self.detector = AnomalyDetector()\n"
        "    self.memory = MemoryManager()\n"
        "    generated = DataGenerator().generate(value)\n"
        "    result = self.detector.inspect(generated)\n"
        "    self.memory.add(result)\n"
        "    return self.memory.recent(limit=5)\n"
    )
    backend_suggested_source = (
        backend_layout_source.replace(
            "self.detector.inspect(generated)",
            "self.detector.detect(generated)",
        )
        .replace("self.memory.add(result)", "self.memory.add_data(result)")
        .replace("self.memory.recent(limit=5)", "self.memory.get_data(limit=5)")
    )
    github_service.files.extend(
        [
            {
                "path": "backend/core/anomaly_detector.py",
                "size": len(anomaly_code),
                "sha": "anomaly",
            },
            {
                "path": "backend/core/memory_manager.py",
                "size": len(memory_code),
                "sha": "memory",
            },
            {
                "path": "backend/stream/data_generator.py",
                "size": len(generator_code),
                "sha": "generator",
            },
        ]
    )
    github_service.file_contents["backend/main.py"] = backend_layout_source
    github_service.file_contents["backend/core/anomaly_detector.py"] = anomaly_code
    github_service.file_contents["backend/core/memory_manager.py"] = memory_code
    github_service.file_contents["backend/stream/data_generator.py"] = generator_code
    mock_ai.response = json.dumps(
        {
            "suggested_code": backend_suggested_source,
            "explanation": (
                "Changed inspect to detect, add to add_data, and recent to "
                "get_data, matching the definitions in the imported backend "
                "dependency files."
            ),
        }
    )

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json={
            "file_path": "backend/main.py",
            "finding_title": "Incorrect imported method names",
            "severity": "high",
            "finding_description": "Calls do not match the imported classes.",
            "recommendation": "Use the methods defined by the imported classes.",
            "confidence": 0.95,
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["original_code"] == backend_layout_source
    assert result["suggested_code"] == backend_suggested_source
    assert result["related_files"] == [
        "backend/core/anomaly_detector.py",
        "backend/core/memory_manager.py",
        "backend/stream/data_generator.py",
    ]
    assert result["omitted_related_files"] == []
    assert result["context_warnings"] == []
    submitted_prompt = mock_ai.calls[-1][1]["content"]
    assert '"backend/core/anomaly_detector.py"' in submitted_prompt
    assert '"backend/core/memory_manager.py"' in submitted_prompt
    assert '"backend/stream/data_generator.py"' in submitted_prompt
    assert "def detect(" in submitted_prompt
    assert "def add_data(" in submitted_prompt
    assert "def get_data(" in submitted_prompt
    assert github_service.file_reads == [
        ("backend/main.py", MAX_CODE_FIX_FILE_BYTES),
        ("backend/core/anomaly_detector.py", 8 * 1024),
        ("backend/core/memory_manager.py", 8 * 1024),
        ("backend/stream/data_generator.py", 8 * 1024),
    ]


def test_code_fix_reports_imported_files_omitted_by_context_size_limit(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-omitted-context@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    original_code = "from src.data_generator import DataGenerator\n"
    github_service.file_contents["src/main.py"] = original_code
    github_service.files.append(
        {"path": "src/data_generator.py", "size": 9 * 1024, "sha": "large"}
    )
    mock_ai.response = json.dumps(
        {
            "suggested_code": original_code,
            "explanation": (
                "The imported DataGenerator definition was excluded by the "
                "dependency context size limit, so no speculative code change "
                "was made."
            ),
        }
    )

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Incorrect generated values",
            "severity": "medium",
            "finding_description": "Generated values are incompatible.",
            "recommendation": "Check the generator implementation.",
            "confidence": 0.8,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["related_files"] == []
    assert response.json()["omitted_related_files"] == ["src/data_generator.py"]
    assert any(
        "exceeds the dependency context size limit" in warning
        for warning in response.json()["context_warnings"]
    )
    assert ("src/data_generator.py", 8 * 1024) not in github_service.file_reads
    assert '"src/data_generator.py"' in mock_ai.calls[-1][1]["content"]


def test_code_fix_python_stdlib_imports_are_not_reported_as_dependencies() -> None:
    source = (
        "from datetime import datetime, timezone\n"
        "import datetime.datetime\n"
        "import os\n"
        "from os import path\n"
        "from pathlib import Path\n"
        "from core.anomaly_detector import AnomalyDetector\n"
        "import vendor.metrics\n"
    )
    paths, unresolved, capped = resolve_related_source_context(
        "backend/main.py",
        source,
        [
            "backend/core/anomaly_detector.py",
            "backend/vendor/metrics.py",
        ],
    )

    assert paths == [
        "backend/core/anomaly_detector.py",
        "backend/vendor/metrics.py",
    ]
    assert unresolved == []
    assert capped == []


def test_code_diff_preview_reports_unified_added_and_removed_lines() -> None:
    result = generate_code_diff(
        "backend/main.py",
        "def value():\n    return 1\n",
        "def value():\n    return 2\n    return 3\n",
    )

    assert result.file_path == "backend/main.py"
    assert result.unified_diff.startswith(
        "--- a/backend/main.py\n+++ b/backend/main.py\n"
    )
    assert result.added_lines == ["    return 2", "    return 3"]
    assert result.removed_lines == ["    return 1"]


def test_code_fix_keeps_unresolved_third_party_imports_visible() -> None:
    source = (
        "from datetime import datetime, timezone\n"
        "import os\n"
        "from pathlib import Path\n"
        "import third_party_package.api\n"
        "from local_feature import worker\n"
    )
    paths, unresolved, capped = resolve_related_source_context(
        "backend/main.py",
        source,
        [],
    )

    assert paths == []
    assert unresolved == [
        "third_party_package.api",
        "local_feature:worker",
    ]
    assert capped == []


def test_code_fix_warns_when_imported_dependency_cannot_be_fetched(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-fetch-warning@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    source = "from core.anomaly_detector import AnomalyDetector\n"
    dependency_path = "backend/core/anomaly_detector.py"
    github_service.files.append(
        {"path": dependency_path, "size": 45, "sha": "missing-dependency"}
    )
    github_service.file_contents["backend/main.py"] = source
    github_service.file_errors[dependency_path] = GitHubResourceNotFoundError(
        "not found"
    )
    mock_ai.response = json.dumps(
        {
            "suggested_code": source,
            "explanation": "No change was made because the dependency was unavailable.",
        }
    )

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json={
            "file_path": "backend/main.py",
            "finding_title": "Check detector method",
            "severity": "medium",
            "finding_description": "An imported method may not exist.",
            "recommendation": "Verify against the imported class.",
            "confidence": 0.7,
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["related_files"] == []
    assert result["omitted_related_files"] == [dependency_path]
    assert any(
        dependency_path in warning and "could not be fetched or decoded" in warning
        for warning in result["context_warnings"]
    )
    assert dependency_path in mock_ai.calls[-1][1]["content"]


def test_code_fix_preview_requires_separate_approval_to_write(
    client: TestClient,
    tmp_path: Path,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-preview-approve@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    original_code = "def value():\n    return 1\n"
    suggested_code = "def value():\n    return 2\n"
    github_service.file_contents["src/main.py"] = original_code
    mock_ai.response = json.dumps(
        {
            "suggested_code": suggested_code,
            "explanation": "Correct the return value.",
        }
    )
    request = {
        "file_path": "src/main.py",
        "finding_title": "Incorrect value",
        "severity": "low",
        "finding_description": "The return value is incorrect.",
        "recommendation": "Return the intended value.",
        "confidence": 0.9,
    }

    preview_response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json=request,
    )

    assert preview_response.status_code == 201, preview_response.text
    preview = preview_response.json()
    assert preview["status"] == "pending"
    assert preview["branch"] == "main"
    assert preview["file_path"] == "src/main.py"
    assert preview["diff"].startswith("--- a/src/main.py\n+++ b/src/main.py")
    assert preview["added_lines"] == ["    return 2"]
    assert preview["removed_lines"] == ["    return 1"]
    assert github_service.file_updates == []
    assert github_service.file_refs[-1] == ("src/main.py", "main")
    assert "maxLength" not in json.dumps(
        mock_ai.response_formats[-1]["json_schema"]["schema"]
    )

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview['preview_id']}/approve",
        headers=auth,
        json={"commit_message": "Fix return value"},
    )

    assert approval.status_code == 200, approval.text
    assert approval.json() == {
        "preview_id": preview["preview_id"],
        "repository_id": repository_id,
        "file_path": "src/main.py",
        "status": "approved",
        "commit_sha": "b" * 40,
        "branch": "main",
    }
    assert len(github_service.file_updates) == 1
    update = github_service.file_updates[0]
    assert update == {
        "path": "src/main.py",
        "content": suggested_code,
        "sha": "a" * 40,
        "branch": "main",
        "message": update["message"],
    }
    assert update["message"].startswith(
        "Fix return value\n\nDevMind-Approval: "
    )
    assert github_service.file_refs[-1] == ("src/main.py", "c" * 40)
    with sqlite3.connect(tmp_path / "github-tests.db") as connection:
        attempt = connection.execute(
            "SELECT state, original_parent_sha, approval_marker, commit_message "
            "FROM code_fix_approval_attempts WHERE preview_id = ?",
            (preview["preview_id"].replace("-", ""),),
        ).fetchone()
    assert attempt is not None
    assert attempt[0:2] == ("succeeded", "c" * 40)
    assert update["message"] == (
        f"Fix return value\n\nDevMind-Approval: {attempt[2]}"
    )
    assert attempt[3] == update["message"]
    assert "ghs-access-secret" not in approval.text


@pytest.mark.parametrize(
    ("failure", "expected_state"),
    [
        ("wrong_parent", "manual_review"),
        ("wrong_blob", "manual_review"),
        ("branch_race", "manual_review"),
        ("incomplete_history", "manual_review"),
        ("history_api_error", "manual_review"),
    ],
)
def test_code_fix_approval_requires_verified_post_write_commit(
    client: TestClient,
    tmp_path: Path,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
    failure: str,
    expected_state: str,
) -> None:
    email = f"code-fix-post-write-{failure}@example.com"
    user_token = register_and_login(client, email)
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_id = client.get(
        "/api/v1/github/repositories",
        headers=auth,
    ).json()[0]["id"]
    mock_ai.response = json.dumps(
        {
            "suggested_code": "def value():\n    return 2\n",
            "explanation": "Correct the return value.",
        }
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Incorrect value",
            "severity": "low",
            "finding_description": "The return value is incorrect.",
            "recommendation": "Return the intended value.",
            "confidence": 0.9,
        },
    )
    assert preview.status_code == 201, preview.text
    preview_id = preview.json()["preview_id"]

    if failure == "wrong_parent":
        github_service.approval_commit_overrides = {
            "parent_shas": ("d" * 40,),
        }
    elif failure == "wrong_blob":
        github_service.approval_commit_overrides = {"blob_sha": "e" * 40}
    elif failure == "branch_race":
        github_service.approval_history_overrides = {"branch": "release"}
    elif failure == "incomplete_history":
        github_service.approval_history_overrides = {"complete": False}
    else:
        github_service.approval_history_error = GitHubUnavailableError(
            "History is unavailable"
        )

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview_id}/approve",
        headers=auth,
        json={"commit_message": "Fix return value"},
    )

    assert approval.status_code == 502
    assert "manual review" in approval.json()["detail"]
    assert len(github_service.file_updates) == 1
    with sqlite3.connect(tmp_path / "github-tests.db") as connection:
        attempt = connection.execute(
            "SELECT state FROM code_fix_approval_attempts WHERE preview_id = ?",
            (preview_id.replace("-", ""),),
        ).fetchone()
    assert attempt == (expected_state,)


def test_code_fix_approval_timeout_after_accepted_write_is_not_retried(
    client: TestClient,
    tmp_path: Path,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(
        client,
        "code-fix-accepted-timeout@example.com",
    )
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_id = client.get(
        "/api/v1/github/repositories",
        headers=auth,
    ).json()[0]["id"]
    mock_ai.response = json.dumps(
        {"suggested_code": "print('approved')\n", "explanation": "Update output."}
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Update output",
            "severity": "low",
            "finding_description": "Output should change.",
            "recommendation": "Set the approved output.",
            "confidence": 0.8,
        },
    )
    assert preview.status_code == 201, preview.text
    preview_id = preview.json()["preview_id"]
    github_service.update_accept_then_timeout = True
    approval_path = (
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview_id}/approve"
    )

    first = client.post(
        approval_path,
        headers=auth,
        json={"commit_message": "Apply output update"},
    )
    second = client.post(
        approval_path,
        headers=auth,
        json={"commit_message": "Apply output update again"},
    )

    assert first.status_code == 503
    assert second.status_code == 409
    assert len(github_service.file_updates) == 1
    with sqlite3.connect(tmp_path / "github-tests.db") as connection:
        attempt = connection.execute(
            "SELECT state FROM code_fix_approval_attempts WHERE preview_id = ?",
            (preview_id.replace("-", ""),),
        ).fetchone()
    assert attempt == ("uncertain",)


def test_code_fix_approval_rejects_and_persists_expired_preview(
    client: TestClient,
    tmp_path: Path,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-expired-preview@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_id = client.get(
        "/api/v1/github/repositories",
        headers=auth,
    ).json()[0]["id"]
    mock_ai.response = json.dumps(
        {"suggested_code": "print('expired')\n", "explanation": "Expired fix."}
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Expired finding",
            "severity": "low",
            "finding_description": "The preview should expire.",
            "recommendation": "Apply the proposed output.",
            "confidence": 0.8,
        },
    )
    assert preview.status_code == 201, preview.text
    preview_id = preview.json()["preview_id"]
    database_path = tmp_path / "github-tests.db"
    preview_key = preview_id.replace("-", "")
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE code_fix_previews "
            "SET expires_at = '2000-01-01 00:00:00.000000' WHERE id = ?",
            (preview_key,),
        )
        connection.commit()

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview_id}/approve",
        headers=auth,
        json={"commit_message": "Apply expired preview"},
    )

    assert approval.status_code == 410
    assert approval.json()["detail"] == "Code fix preview has expired"
    assert _read_persisted_preview(database_path, preview_id) == (
        "stale",
        None,
        None,
    )
    assert github_service.file_updates == []


def test_code_fix_preview_and_approval_require_authentication(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-auth-required@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_id = client.get(
        "/api/v1/github/repositories",
        headers=auth,
    ).json()[0]["id"]
    request = {
        "file_path": "src/main.py",
        "finding_title": "Authentication check",
        "severity": "low",
        "finding_description": "Verify endpoint authentication.",
        "recommendation": "Require an authenticated user.",
        "confidence": 0.8,
    }

    unauthenticated_preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        json=request,
    )
    assert unauthenticated_preview.status_code == 401

    mock_ai.response = json.dumps(
        {"suggested_code": "print('reviewed')\n", "explanation": "Review change."}
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json=request,
    )
    assert preview.status_code == 201, preview.text

    unauthenticated_approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview.json()['preview_id']}/approve",
        json={"commit_message": "Unauthenticated approval"},
    )

    assert unauthenticated_approval.status_code == 401
    assert github_service.file_updates == []


def test_code_fix_approval_update_failure_rolls_back_pending_status(
    client: TestClient,
    tmp_path: Path,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-update-rollback@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    repository_id = client.get(
        "/api/v1/github/repositories",
        headers=auth,
    ).json()[0]["id"]
    mock_ai.response = json.dumps(
        {"suggested_code": "print('reviewed')\n", "explanation": "Review change."}
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Update output",
            "severity": "low",
            "finding_description": "Update the output.",
            "recommendation": "Use the reviewed output.",
            "confidence": 0.8,
        },
    )
    assert preview.status_code == 201, preview.text
    preview_id = preview.json()["preview_id"]
    github_service.update_error = GitHubPermissionError(
        "Missing Contents write permission"
    )

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview_id}/approve",
        headers=auth,
        json={"commit_message": "Apply reviewed output"},
    )

    assert approval.status_code == 403
    assert _read_persisted_preview(
        tmp_path / "github-tests.db",
        preview_id,
    ) == ("pending", None, None)
    assert github_service.file_updates == []


def test_code_fix_approval_rejects_stale_github_file(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-stale@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    repository_id = listing.json()[0]["id"]
    github_service.file_contents["src/main.py"] = "print('before')\n"
    mock_ai.response = json.dumps(
        {
            "suggested_code": "print('suggested')\n",
            "explanation": "Update the print value.",
        }
    )
    preview_response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Outdated value",
            "severity": "low",
            "finding_description": "Value is outdated.",
            "recommendation": "Change the value.",
            "confidence": 0.8,
        },
    )
    assert preview_response.status_code == 201
    preview_id = preview_response.json()["preview_id"]
    github_service.file_contents["src/main.py"] = "print('external change')\n"
    github_service.file_shas["src/main.py"] = "c" * 40

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview_id}/approve",
        headers=auth,
        json={"commit_message": "Apply proposed fix"},
    )

    assert approval.status_code == 409
    assert "changed after this preview" in approval.json()["detail"]
    assert github_service.file_updates == []


def test_code_fix_approval_marks_conflicting_update_stale(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-conflict@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    repository_id = listing.json()[0]["id"]
    mock_ai.response = json.dumps(
        {
            "suggested_code": "print('reviewed')\n",
            "explanation": "Use the reviewed output.",
        }
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Output differs",
            "severity": "low",
            "finding_description": "The output should change.",
            "recommendation": "Set the expected output.",
            "confidence": 0.8,
        },
    )
    assert preview.status_code == 201
    github_service.update_error = GitHubConflictError("simulated conflict")

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview.json()['preview_id']}/approve",
        headers=auth,
        json={"commit_message": "Apply reviewed output"},
    )

    assert approval.status_code == 409
    assert github_service.file_updates == []


@pytest.mark.parametrize(
    ("update_error", "expected_status", "expected_detail"),
    [
        (
            GitHubInvalidTokenError("GitHub authorization is invalid"),
            401,
            "GitHub authorization is invalid; reconnect your account",
        ),
        (
            GitHubPermissionError("Missing Contents write permission"),
            403,
            "GitHub denied this operation; check repository write permissions",
        ),
    ],
)
def test_code_fix_approval_distinguishes_authentication_and_permission_errors(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
    update_error: Exception,
    expected_status: int,
    expected_detail: str,
) -> None:
    user_token = register_and_login(
        client,
        f"code-fix-approval-error-{expected_status}@example.com",
    )
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    mock_ai.response = json.dumps(
        {
            "suggested_code": "print('reviewed')\n",
            "explanation": "Apply the reviewed change.",
        }
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Update output",
            "severity": "low",
            "finding_description": "Update the output.",
            "recommendation": "Use the reviewed output.",
            "confidence": 0.8,
        },
    )
    assert preview.status_code == 201, preview.text
    github_service.update_error = update_error

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview.json()['preview_id']}/approve",
        headers=auth,
        json={"commit_message": "Apply reviewed output"},
    )

    assert approval.status_code == expected_status
    assert approval.json()["detail"] == expected_detail
    assert github_service.file_updates == []
    assert "ghs-access-secret" not in approval.text


def test_code_fix_preview_and_approval_enforce_user_ownership(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    owner_token = register_and_login(client, "code-fix-preview-owner@example.com")
    connect_github(client, owner_token, github_service)
    owner_auth = {"Authorization": f"Bearer {owner_token}"}
    listing = client.get("/api/v1/github/repositories", headers=owner_auth)
    repository_id = listing.json()[0]["id"]
    mock_ai.response = json.dumps(
        {"suggested_code": "print('safe')\n", "explanation": "No change."}
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=owner_auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Review",
            "severity": "low",
            "finding_description": "Review code.",
            "recommendation": "Keep as is.",
            "confidence": 0.6,
        },
    )
    assert preview.status_code == 201
    other_token = register_and_login(client, "code-fix-preview-other@example.com")

    approval = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview.json()['preview_id']}/approve",
        headers={"Authorization": f"Bearer {other_token}"},
        json={"commit_message": "Unauthorized change"},
    )

    assert approval.status_code == 404
    assert github_service.file_updates == []


def test_code_fix_preview_returns_safe_provider_error(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-preview-provider-error@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200, listing.text
    repository_id = listing.json()[0]["id"]
    mock_ai.error = AIProviderResponseError(
        "The AI provider returned HTTP 400: Invalid schema: maxLength is unsupported"
    )

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Review",
            "severity": "low",
            "finding_description": "Review the source.",
            "recommendation": "Use a compatible strict schema.",
            "confidence": 0.7,
        },
    )

    assert response.status_code == 502
    assert response.json()["detail"].endswith("maxLength is unsupported")
    assert "ghs-access-secret" not in response.text


def test_code_fix_approval_is_single_use(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-single-use@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    repository_id = listing.json()[0]["id"]
    mock_ai.response = json.dumps(
        {"suggested_code": "print('approved')\n", "explanation": "Update output."}
    )
    preview = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code/preview",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Update output",
            "severity": "low",
            "finding_description": "Output should change.",
            "recommendation": "Set the approved output.",
            "confidence": 0.8,
        },
    )
    assert preview.status_code == 201
    preview_id = preview.json()["preview_id"]
    approval_path = (
        f"/api/v1/repositories/{repository_id}/fix-code/previews/"
        f"{preview_id}/approve"
    )
    approved = client.post(
        approval_path,
        headers=auth,
        json={"commit_message": "Apply output update"},
    )
    repeated = client.post(
        approval_path,
        headers=auth,
        json={"commit_message": "Apply output update again"},
    )

    assert approved.status_code == 200
    assert repeated.status_code == 409
    assert len(github_service.file_updates) == 1


def test_code_fix_rejects_unsupported_paths_and_requires_authentication(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    user_token = register_and_login(client, "code-fix-path@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    payload = {
        "file_path": "../secret.py",
        "finding_title": "Problem",
        "severity": "low",
        "finding_description": "Description",
        "recommendation": "Fix it",
        "confidence": 0.5,
    }

    unauthenticated = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        json=payload,
    )
    assert unauthenticated.status_code == 401

    unsupported = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json=payload,
    )
    assert unsupported.status_code == 415


def test_code_fix_rejects_oversized_file_before_ai_call(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-size@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    github_service.file_content = "x" * (16 * 1024 + 1)

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Potential issue",
            "severity": "low",
            "finding_description": "Description",
            "recommendation": "Review the code",
            "confidence": 0.5,
        },
    )

    assert response.status_code == 413
    assert mock_ai.calls == []


def test_code_fix_rejects_oversized_serialized_request(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_token = register_and_login(client, "code-fix-request-size@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200, listing.text
    repository_id = listing.json()[0]["id"]
    monkeypatch.setattr(
        mock_ai,
        "request_size_bytes",
        lambda *args, **kwargs: MAX_CODE_FIX_REQUEST_BYTES + 1,
    )

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Potential issue",
            "severity": "low",
            "finding_description": "Description",
            "recommendation": "Review the code",
            "confidence": 0.5,
        },
    )

    assert response.status_code == 413
    assert mock_ai.calls == []


def test_code_fix_rejects_invalid_ai_output(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    user_token = register_and_login(client, "code-fix-invalid-output@example.com")
    connect_github(client, user_token, github_service)
    auth = {"Authorization": f"Bearer {user_token}"}
    listing = client.get("/api/v1/github/repositories", headers=auth)
    assert listing.status_code == 200, listing.text
    repository_id = listing.json()[0]["id"]
    mock_ai.response = "{}"

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers=auth,
        json={
            "file_path": "src/main.py",
            "finding_title": "Potential issue",
            "severity": "low",
            "finding_description": "Description",
            "recommendation": "Review the code",
            "confidence": 0.5,
        },
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "The AI provider returned an invalid code-fix suggestion"
    }


def test_code_fix_enforces_repository_ownership(
    client: TestClient,
    github_service: MockGitHubService,
    mock_ai: MockAIService,
) -> None:
    owner_token = register_and_login(client, "code-fix-owner@example.com")
    connect_github(client, owner_token, github_service)
    listing = client.get(
        "/api/v1/github/repositories",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert listing.status_code == 200
    repository_id = listing.json()[0]["id"]
    other_token = register_and_login(client, "code-fix-other@example.com")

    response = client.post(
        f"/api/v1/repositories/{repository_id}/fix-code",
        headers={"Authorization": f"Bearer {other_token}"},
        json={
            "file_path": "src/main.py",
            "finding_title": "Potential issue",
            "severity": "low",
            "finding_description": "Description",
            "recommendation": "Review the code",
            "confidence": 0.5,
        },
    )

    assert response.status_code == 404
    assert mock_ai.calls == []


def test_invalid_token_and_rate_limit_errors_are_not_leaked(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "errors@example.com")
    connect_github(client, token, github_service)
    auth = {"Authorization": f"Bearer {token}"}
    github_service.error = GitHubInvalidTokenError("secret token value")
    invalid = client.get("/api/v1/github/repositories", headers=auth)
    assert invalid.status_code == 401
    assert "secret token value" not in invalid.text

    github_service.error = GitHubRateLimitError("provider payload secret")
    limited = client.get("/api/v1/github/repositories", headers=auth)
    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "60"
    assert "provider payload secret" not in limited.text


def test_disconnect_removes_connection_and_revokes_token(
    client: TestClient,
    github_service: MockGitHubService,
) -> None:
    token = register_and_login(client, "disconnect@example.com")
    connect_github(client, token, github_service)

    response = client.delete(
        "/api/v1/github/disconnect",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.json() == {"disconnected": True, "token_revoked": True}
    assert github_service.revoke_calls == ["ghs-access-secret"]
    missing = client.get(
        "/api/v1/github/repositories",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing.status_code == 404


def test_expiring_github_token_is_refreshed_and_rotated(
    client: TestClient,
    github_service: MockGitHubService,
    tmp_path: Path,
) -> None:
    token = register_and_login(client, "refresh@example.com")
    connect_github(client, token, github_service)
    with sqlite3.connect(tmp_path / "github-tests.db") as db:
        db.execute(
            "UPDATE github_connections "
            "SET access_token_encrypted = ?, refresh_token_encrypted = ?, expires_at = ?",
            (
                encrypt_github_token("expired-access"),
                encrypt_github_token("old-refresh"),
                (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
            ),
        )
        db.commit()

    listing = client.get(
        "/api/v1/github/repositories",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert listing.status_code == 200
    assert github_service.refresh_calls == ["old-refresh"]
    with sqlite3.connect(tmp_path / "github-tests.db") as db:
        stored_access, stored_refresh = db.execute(
            "SELECT access_token_encrypted, refresh_token_encrypted "
            "FROM github_connections"
        ).fetchone()
    assert decrypt_github_token(stored_access) == "ghs-refreshed-access"
    assert decrypt_github_token(stored_refresh) == "ghr-rotated-refresh"


def test_github_service_rejects_unsafe_paths_and_binary_files() -> None:
    assert not GitHubService.is_safe_path("../secret.py")
    assert not GitHubService.is_safe_path(r"..\secret.py")
    assert GitHubService.is_safe_path("src/main.py")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "type": "file",
                "size": 3,
                "content": base64.b64encode(b"a\x00b").decode(),
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as http_client:
            service = GitHubService(
                GitHubSettings(
                    client_id="id",
                    client_secret="secret",
                    redirect_uri="https://app.example/callback",
                    api_base_url="https://api.github.com",
                    timeout_seconds=2,
                ),
                client=http_client,
            )
            with pytest.raises(GitHubFileError):
                await service.read_file("token", "owner", "repo", "../secret.py")
            with pytest.raises(GitHubFileError, match="binary"):
                await service.read_file("token", "owner", "repo", "main.py")

    asyncio.run(run())


def test_github_service_decodes_repository_source_content() -> None:
    source = (
        "class AnomalyDetector:\n"
        "    def detect(self, value):\n"
        "        return value\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["ref"] == "release/v1"
        return httpx.Response(
            200,
            json={
                "type": "file",
                "size": len(source.encode("utf-8")),
                "content": base64.b64encode(source.encode("utf-8")).decode("ascii"),
                "encoding": "base64",
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as http_client:
            service = GitHubService(
                GitHubSettings(
                    client_id="id",
                    client_secret="secret",
                    redirect_uri="https://app.example/callback",
                    api_base_url="https://api.github.com",
                    timeout_seconds=2,
                ),
                client=http_client,
            )
            content = await service.read_file(
                "token",
                "owner",
                "repo",
                "backend/core/anomaly_detector.py",
                max_bytes=8 * 1024,
                ref="release/v1",
            )
            assert content == source

    asyncio.run(run())


def test_github_service_updates_file_with_current_sha_and_selected_branch() -> None:
    source = "print('approved')\n"
    commit_sha = "b" * 40

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/repos/octocat/sample/contents/backend/main.py"
        assert request.headers["Authorization"] == "Bearer access-secret"
        payload = json.loads(request.content)
        assert payload == {
            "message": "Apply reviewed fix",
            "content": base64.b64encode(source.encode()).decode("ascii"),
            "sha": "a" * 40,
            "branch": "release/v1",
        }
        return httpx.Response(
            200,
            json={"commit": {"sha": commit_sha}},
        )

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as http_client:
            service = GitHubService(
                GitHubSettings(
                    client_id="id",
                    client_secret="secret",
                    redirect_uri="https://app.example/callback",
                    api_base_url="https://api.github.com",
                    timeout_seconds=2,
                ),
                client=http_client,
            )
            assert await service.update_file(
                "access-secret",
                "octocat",
                "sample",
                "backend/main.py",
                source,
                sha="a" * 40,
                message="Apply reviewed fix",
                branch="release/v1",
            ) == commit_sha

    asyncio.run(run())


def test_github_service_reports_file_update_conflicts() -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(409)),
        ) as http_client:
            service = GitHubService(
                GitHubSettings(
                    client_id="id",
                    client_secret="secret",
                    redirect_uri="https://app.example/callback",
                    api_base_url="https://api.github.com",
                    timeout_seconds=2,
                ),
                client=http_client,
            )
            with pytest.raises(GitHubConflictError):
                await service.update_file(
                    "access-secret",
                    "octocat",
                    "sample",
                    "main.py",
                    "print('approved')\n",
                    sha="a" * 40,
                    message="Apply reviewed fix",
                    branch="main",
                )

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (401, GitHubInvalidTokenError),
        (403, GitHubPermissionError),
        (409, GitHubConflictError),
    ],
)
def test_github_service_maps_file_update_statuses_with_stage_logging(
    status_code: int,
    error_type: type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(status_code, json={"message": "private detail"})
            ),
        ) as http_client:
            service = GitHubService(
                GitHubSettings(
                    client_id="id",
                    client_secret="secret",
                    redirect_uri="https://app.example/callback",
                    api_base_url="https://api.github.com",
                    timeout_seconds=2,
                ),
                client=http_client,
            )
            with pytest.raises(error_type):
                await service.update_file(
                    "never-log-this-token",
                    "octocat",
                    "sample",
                    "main.py",
                    "print('approved')\n",
                    sha="a" * 40,
                    message="Apply reviewed fix",
                    branch="main",
                )

    asyncio.run(run())
    assert f"status={status_code}" in caplog.text
    assert "stage=contents_update" in caplog.text
    assert error_type.__name__ in caplog.text
    assert "never-log-this-token" not in caplog.text
    assert "private detail" not in caplog.text


def test_github_service_maps_http_invalid_token_and_rate_limit() -> None:
    async def run() -> None:
        for response, error_type in (
            (httpx.Response(401), GitHubInvalidTokenError),
            (
                httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}),
                GitHubRateLimitError,
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _, response=response: response),
            ) as http_client:
                service = GitHubService(
                    GitHubSettings(
                        client_id="id",
                        client_secret="secret",
                        redirect_uri="https://app.example/callback",
                        api_base_url="https://api.github.com",
                        timeout_seconds=2,
                    ),
                    client=http_client,
                )
                with pytest.raises(error_type):
                    await service.list_repositories("token")

    asyncio.run(run())


def test_github_service_paginates_repository_listing() -> None:
    requested_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer token"
        page = parse_qs(request.url.query.decode())["page"][0]
        requested_pages.append(page)
        count = 100 if page == "1" else 1
        repositories = [
            {
                **VALID_REPOSITORY,
                "id": index + (1 if page == "1" else 1000),
                "name": f"sample-{index}",
                "full_name": f"octocat/sample-{index}",
            }
            for index in range(count)
        ]
        return httpx.Response(200, json=repositories)

    async def run() -> int:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as http_client:
            service = GitHubService(
                GitHubSettings(
                    client_id="id",
                    client_secret="secret",
                    redirect_uri="https://app.example/callback",
                    api_base_url="https://api.github.com",
                    timeout_seconds=2,
                ),
                client=http_client,
            )
            return len(await service.list_repositories("token"))

    assert asyncio.run(run()) == 101
    assert requested_pages == ["1", "2"]
