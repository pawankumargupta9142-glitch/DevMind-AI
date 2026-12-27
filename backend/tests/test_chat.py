import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.v1.chat import get_ai_service
from app.core.base import Base
from app.core.database import get_db
from app.main import app
from app.services.ai_service import (
    AIConfigurationError,
    AIRateLimitError,
    AIService,
    AISettings,
)


class MockAIService:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []
        self.response = "Mocked provider response"
        self.error: Exception | None = None

    async def complete(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        return self.response


@pytest.fixture
def mock_ai() -> MockAIService:
    return MockAIService()


@pytest.fixture
def client(tmp_path: Path, mock_ai: MockAIService) -> Iterator[TestClient]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'chat-tests.db'}",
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
    app.dependency_overrides[get_ai_service] = lambda: mock_ai
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_ai_service, None)
        asyncio.run(engine.dispose())


def create_access_token(client: TestClient, email: str) -> str:
    registered = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Correct Horse Battery 42!"},
    )
    assert registered.status_code == 201
    logged_in = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Correct Horse Battery 42!"},
    )
    assert logged_in.status_code == 200
    return logged_in.json()["access_token"]


def test_chat_requires_authentication(client: TestClient) -> None:
    response = client.post("/api/v1/chat", json={"message": "Hello"})

    assert response.status_code == 401


def test_chat_persists_real_provider_response_and_history(
    client: TestClient,
    mock_ai: MockAIService,
) -> None:
    token = create_access_token(client, "chat@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    first = client.post(
        "/api/v1/chat",
        headers=headers,
        json={"message": "How does a dict work?"},
    )
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["message"]["content"] == mock_ai.response
    conversation_id = first_body["conversation_id"]

    second = client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": conversation_id,
            "message": "Give an example.",
        },
    )
    assert second.status_code == 200
    assert any(
        message["content"] == "How does a dict work?"
        for message in mock_ai.calls[-1]
    )
    assert any(
        message["content"] == mock_ai.response
        for message in mock_ai.calls[-1]
    )

    history = client.get(
        f"/api/v1/chat/history/{conversation_id}",
        headers=headers,
    )
    assert history.status_code == 200
    assert [message["role"] for message in history.json()["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_conversation_history_is_isolated_between_users(client: TestClient) -> None:
    owner_token = create_access_token(client, "owner@example.com")
    other_token = create_access_token(client, "other@example.com")
    response = client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"message": "Private conversation"},
    )
    conversation_id = response.json()["conversation_id"]

    history = client.get(
        f"/api/v1/chat/history/{conversation_id}",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert history.status_code == 404


@pytest.mark.parametrize(
    ("exception", "status_code"),
    [
        (AIRateLimitError("provider rate limit"), 429),
        (AIConfigurationError("AI is not configured"), 503),
    ],
)
def test_provider_errors_are_reported_without_persisting_fake_replies(
    client: TestClient,
    mock_ai: MockAIService,
    exception: Exception,
    status_code: int,
) -> None:
    token = create_access_token(client, "errors@example.com")
    mock_ai.error = exception

    response = client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Do not fabricate an answer."},
    )

    assert response.status_code == status_code
    assert response.json()["detail"] == str(exception)
    assert response.json()["detail"] != mock_ai.response


def test_unconfigured_provider_returns_setup_error(
    client: TestClient,
    mock_ai: MockAIService,
) -> None:
    token = create_access_token(client, "unconfigured@example.com")
    app.dependency_overrides[get_ai_service] = lambda: AIService(
        AISettings(
            provider=None,
            api_key=None,
            base_url="https://provider.example/v1",
            model=None,
            timeout_seconds=5,
        )
    )

    response = client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"message": "Do not invent a response."},
    )

    assert response.status_code == 503
    assert "AI is not configured" in response.json()["detail"]
    assert mock_ai.calls == []
    app.dependency_overrides[get_ai_service] = lambda: mock_ai


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        (
            "/api/v1/chat/explain-code",
            {"code": "print('hello')", "language": "python"},
        ),
        (
            "/api/v1/chat/generate-code",
            {"message": "Write a sorting function"},
        ),
        (
            "/api/v1/chat/debug-code",
            {"code": "x = 1 / 0", "language": "python"},
        ),
    ],
)
def test_specialized_chat_endpoints_call_provider(
    client: TestClient,
    mock_ai: MockAIService,
    path: str,
    payload: dict[str, Any],
) -> None:
    token = create_access_token(client, "tasks@example.com")

    response = client.post(
        path,
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()["message"]["content"] == mock_ai.response
    assert len(mock_ai.calls) == 1
