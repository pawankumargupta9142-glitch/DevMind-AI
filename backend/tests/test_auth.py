import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.base import Base
from app.core.database import get_db
from app.main import app
from app.models.user import User


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    database_path = tmp_path / "auth-tests.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path}",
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
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)
        asyncio.run(engine.dispose())


def register(client: TestClient, email: str = "dev@example.com") -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Correct Horse Battery 42!"},
    )
    assert response.status_code == 201
    return response.json()


def test_registration_persists_hashed_password_and_hides_hash(
    client: TestClient,
    tmp_path: Path,
) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "Dev@Example.com", "password": "Correct Horse Battery 42!"},
    )

    assert response.status_code == 201
    assert response.json()["email"] == "dev@example.com"
    assert "password" not in response.json()
    assert "password_hash" not in response.json()
    with sqlite3.connect(tmp_path / "auth-tests.db") as connection:
        password_hash = connection.execute(
            "SELECT password_hash FROM users WHERE email = ?",
            ("dev@example.com",),
        ).fetchone()[0]
    assert password_hash.startswith("$argon2id$")
    assert password_hash != "Correct Horse Battery 42!"


def test_duplicate_registration_is_rejected_case_insensitively(
    client: TestClient,
) -> None:
    register(client)

    response = client.post(
        "/api/v1/auth/register",
        json={"email": "DEV@example.com", "password": "Different Password 43!"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "An account with this email already exists"


def test_login_returns_token_and_authenticates_profile(client: TestClient) -> None:
    user = register(client)
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "dev@example.com", "password": "Correct Horse Battery 42!"},
    )

    assert response.status_code == 200
    token = response.json()["access_token"]
    assert response.json()["token_type"] == "bearer"

    profile = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert profile.status_code == 200
    assert profile.json() == {"id": user["id"], "email": "dev@example.com"}


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("dev@example.com", "Wrong Password 43!"),
        ("missing@example.com", "Correct Horse Battery 42!"),
    ],
)
def test_invalid_credentials_return_same_unauthorized_response(
    client: TestClient,
    email: str,
    password: str,
) -> None:
    register(client)

    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid email or password"
    assert response.headers["www-authenticate"] == "Bearer"


def test_profile_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/v1/users/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_profile_rejects_malformed_access_token(client: TestClient) -> None:
    response = client.get(
        "/api/v1/users/me",
        headers={"Authorization": "Bearer not-a-jwt"},
    )

    assert response.status_code == 401


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": "Correct Horse Battery 42!"},
        {"email": "valid@example.com", "password": "short"},
        {"email": "valid@example.com", "password": "            "},
    ],
)
def test_registration_rejects_invalid_input(
    client: TestClient,
    payload: dict[str, str],
) -> None:
    response = client.post("/api/v1/auth/register", json=payload)

    assert response.status_code == 422
