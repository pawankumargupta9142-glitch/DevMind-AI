from collections.abc import AsyncIterator
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.main import app
from app.core.database import get_db


def test_root_returns_welcome_status() -> None:
    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {
        "message": "Welcome to DevMind AI",
        "status": "running",
        "version": "1.0.0",
    }


class HealthySession:
    async def execute(self, _: Any) -> None:
        return None


class BrokenSession:
    async def execute(self, _: Any) -> None:
        raise SQLAlchemyError("database connection details")


async def healthy_db() -> AsyncIterator[HealthySession]:
    yield HealthySession()


async def failing_db() -> AsyncIterator[BrokenSession]:
    yield BrokenSession()


def test_health_returns_service_status() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "devmind-ai-api"}


def test_readiness_returns_database_status() -> None:
    app.dependency_overrides[get_db] = healthy_db
    try:
        with TestClient(app) as client:
            response = client.get("/health/ready")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_readiness_returns_safe_error_when_database_is_unavailable() -> None:
    app.dependency_overrides[get_db] = failing_db
    try:
        with TestClient(app) as client:
            response = client.get("/health/ready")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unavailable"}
    assert "connection details" not in response.text
