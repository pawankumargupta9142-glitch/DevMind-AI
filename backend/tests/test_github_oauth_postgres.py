import asyncio
from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from postgres_test_guard import require_disposable_postgres_test_url

_test_database_url = require_disposable_postgres_test_url()

from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.api.v1 import github as github_api
from app.core.config import Settings
from app.core.github_security import (
    create_github_oauth_state,
    github_oauth_state_claims,
    hash_oauth_value,
)
from app.models.github_oauth_transaction import GitHubOAuthTransaction
from app.models.user import User
from app.schemas.github import GitHubOAuthExchangeRequest
from app.services.github_service import OAuthToken

pytestmark = pytest.mark.postgres_integration


class MockOAuthGitHubService:
    def __init__(self) -> None:
        self.exchange_calls: list[str] = []

    def authorization_url(self, state: str) -> str:
        return f"https://github.test/authorize?state={state}"

    async def exchange_code(self, code: str) -> OAuthToken:
        self.exchange_calls.append(code)
        return OAuthToken(
            access_token="mock-github-access-token",
            refresh_token=None,
            expires_at=None,
            scopes="read:user repo",
        )

    async def get_authenticated_user(self, _token: str) -> dict[str, object]:
        return {"id": 987654, "login": "postgres-oauth-test"}


@pytest.fixture
def postgres_session_factory():
    engine = create_async_engine(_test_database_url, poolclass=NullPool)
    factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        yield factory
    finally:
        asyncio.run(engine.dispose())


@pytest.fixture
def oauth_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    import app.core.github_security as github_security

    settings = Settings(
        jwt_secret_key="oauth-postgres-test-secret-" + "x" * 32,
        github_token_encryption_key=Fernet.generate_key().decode("ascii"),
        github_frontend_callback_url="http://localhost:5173/github/callback",
    )
    monkeypatch.setattr(github_security, "get_settings", lambda: settings)
    monkeypatch.setattr(github_api, "get_settings", lambda: settings)
    return settings


async def _create_user(
    factory: async_sessionmaker[AsyncSession],
) -> uuid.UUID:
    user_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            User(
                id=user_id,
                email=f"github-oauth-{user_id.hex}@example.test",
                password_hash="integration-test-only",
            )
        )
        await session.commit()
    return user_id


async def _create_state_transaction(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    *,
    expires_at: datetime | None = None,
) -> str:
    state = create_github_oauth_state(user_id)
    _, state_jti, state_expiry = github_oauth_state_claims(state)
    async with factory() as session:
        session.add(
            GitHubOAuthTransaction(
                user_id=user_id,
                purpose=github_api.GITHUB_OAUTH_STATE_PURPOSE,
                state_jti_hash=hash_oauth_value(state_jti),
                state_expires_at=expires_at or state_expiry,
            )
        )
        await session.commit()
    return state


async def _create_handoff_transaction(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    handoff_code: str,
    *,
    expires_at: datetime | None = None,
) -> None:
    state = create_github_oauth_state(user_id)
    _, state_jti, state_expiry = github_oauth_state_claims(state)
    async with factory() as session:
        session.add(
            GitHubOAuthTransaction(
                user_id=user_id,
                purpose=github_api.GITHUB_OAUTH_STATE_PURPOSE,
                state_jti_hash=hash_oauth_value(state_jti),
                state_expires_at=state_expiry,
                state_consumed_at=datetime.now(timezone.utc),
                handoff_code_hash=hash_oauth_value(handoff_code),
                handoff_expires_at=expires_at
                or datetime.now(timezone.utc) + timedelta(minutes=2),
                github_login="postgres-oauth-test",
            )
        )
        await session.commit()


async def _delete_test_users(
    factory: async_sessionmaker[AsyncSession],
    user_ids: list[uuid.UUID],
) -> None:
    if not user_ids:
        return
    async with factory() as session:
        await session.execute(delete(User).where(User.id.in_(user_ids)))
        await session.commit()


def test_postgres_schema_matches_github_oauth_handoff_revision(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def verify() -> None:
        async with postgres_session_factory() as session:
            revision = await session.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            assert revision == "20261227_0010"

            connection = await session.connection()

            def inspect_schema(sync_connection):
                inspector = inspect(sync_connection)
                columns = {
                    column["name"]: column
                    for column in inspector.get_columns("github_oauth_transactions")
                }
                expected_columns = {
                    "id",
                    "user_id",
                    "purpose",
                    "state_jti_hash",
                    "state_expires_at",
                    "state_consumed_at",
                    "handoff_code_hash",
                    "handoff_expires_at",
                    "handoff_redeemed_at",
                    "github_login",
                    "created_at",
                    "updated_at",
                }
                assert set(columns) == expected_columns
                for required in (
                    "id",
                    "user_id",
                    "purpose",
                    "state_jti_hash",
                    "state_expires_at",
                    "created_at",
                    "updated_at",
                ):
                    assert not columns[required]["nullable"]
                for optional in (
                    "state_consumed_at",
                    "handoff_code_hash",
                    "handoff_expires_at",
                    "handoff_redeemed_at",
                    "github_login",
                ):
                    assert columns[optional]["nullable"]

                assert str(columns["id"]["type"]).upper() == "UUID"
                assert str(columns["user_id"]["type"]).upper() == "UUID"
                assert columns["purpose"]["type"].length == 32
                assert columns["state_jti_hash"]["type"].length == 64
                assert columns["handoff_code_hash"]["type"].length == 64
                assert columns["github_login"]["type"].length == 100
                for timestamp_column in (
                    "state_expires_at",
                    "state_consumed_at",
                    "handoff_expires_at",
                    "handoff_redeemed_at",
                    "created_at",
                    "updated_at",
                ):
                    assert columns[timestamp_column]["type"].timezone

                constraints = {
                    item["name"]: set(item["column_names"])
                    for item in inspector.get_unique_constraints(
                        "github_oauth_transactions"
                    )
                }
                assert constraints[
                    "uq_github_oauth_transactions_state_jti_hash"
                ] == {"state_jti_hash"}
                assert constraints[
                    "uq_github_oauth_transactions_handoff_code_hash"
                ] == {"handoff_code_hash"}

                indexes = {
                    item["name"]: tuple(item["column_names"])
                    for item in inspector.get_indexes("github_oauth_transactions")
                }
                expected_indexes = {
                    "ix_github_oauth_transactions_user_purpose": ("user_id", "purpose"),
                    "ix_github_oauth_transactions_state_expires_at": (
                        "state_expires_at",
                    ),
                    "ix_github_oauth_transactions_handoff_expires_at": (
                        "handoff_expires_at",
                    ),
                }
                for index_name, index_columns in expected_indexes.items():
                    assert indexes.get(index_name) == index_columns

            await connection.run_sync(inspect_schema)

    asyncio.run(verify())


def test_postgres_concurrent_oauth_callbacks_consume_state_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    oauth_settings: Settings,
) -> None:
    async def verify() -> None:
        user_id = await _create_user(postgres_session_factory)
        service = MockOAuthGitHubService()
        try:
            state = await _create_state_transaction(postgres_session_factory, user_id)
            barrier = asyncio.Barrier(2)

            async def callback():
                await barrier.wait()
                async with postgres_session_factory() as session:
                    return await github_api.github_oauth_callback(
                        state=state,
                        session=session,
                        service=service,
                        code="mock-code",
                        error=None,
                    )

            outcomes = await asyncio.gather(
                callback(),
                callback(),
                return_exceptions=True,
            )
            assert sum(getattr(item, "status_code", None) == 303 for item in outcomes) == 1
            errors = [item for item in outcomes if isinstance(item, HTTPException)]
            assert len(errors) == 1
            assert errors[0].status_code == 400
            assert service.exchange_calls == ["mock-code"]
        finally:
            await _delete_test_users(postgres_session_factory, [user_id])

    asyncio.run(verify())


def test_postgres_concurrent_handoff_redemptions_allow_only_one_winner(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    oauth_settings: Settings,
) -> None:
    async def verify() -> None:
        user_id = await _create_user(postgres_session_factory)
        handoff_code = "test-handoff-" + uuid.uuid4().hex + uuid.uuid4().hex
        try:
            await _create_handoff_transaction(
                postgres_session_factory,
                user_id,
                handoff_code,
            )
            barrier = asyncio.Barrier(2)

            async def redeem():
                await barrier.wait()
                async with postgres_session_factory() as session:
                    return await github_api.exchange_github_oauth_handoff(
                        GitHubOAuthExchangeRequest(handoff_code=handoff_code),
                        session=session,
                        current_user=User(
                            id=user_id,
                            email="unused@example.test",
                            password_hash="unused",
                        ),
                    )

            outcomes = await asyncio.gather(
                redeem(),
                redeem(),
                return_exceptions=True,
            )
            successes = [
                item for item in outcomes
                if getattr(item, "connected", False) is True
            ]
            errors = [item for item in outcomes if isinstance(item, HTTPException)]
            assert len(successes) == 1
            assert successes[0].github_login == "postgres-oauth-test"
            assert len(errors) == 1
            assert errors[0].status_code == 400
        finally:
            await _delete_test_users(postgres_session_factory, [user_id])

    asyncio.run(verify())


def test_postgres_expired_oauth_state_is_rejected_before_provider_exchange(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    oauth_settings: Settings,
) -> None:
    async def verify() -> None:
        user_id = await _create_user(postgres_session_factory)
        service = MockOAuthGitHubService()
        try:
            state = await _create_state_transaction(
                postgres_session_factory,
                user_id,
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
            async with postgres_session_factory() as session:
                with pytest.raises(HTTPException) as exc_info:
                    await github_api.github_oauth_callback(
                        state=state,
                        session=session,
                        service=service,
                        code="mock-code",
                        error=None,
                    )
            assert exc_info.value.status_code == 400
            assert service.exchange_calls == []
        finally:
            await _delete_test_users(postgres_session_factory, [user_id])

    asyncio.run(verify())


def test_postgres_expired_handoff_is_rejected(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    oauth_settings: Settings,
) -> None:
    async def verify() -> None:
        user_id = await _create_user(postgres_session_factory)
        handoff_code = "test-expired-handoff-" + uuid.uuid4().hex
        try:
            await _create_handoff_transaction(
                postgres_session_factory,
                user_id,
                handoff_code,
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
            async with postgres_session_factory() as session:
                with pytest.raises(HTTPException) as exc_info:
                    await github_api.exchange_github_oauth_handoff(
                        GitHubOAuthExchangeRequest(handoff_code=handoff_code),
                        session=session,
                        current_user=User(
                            id=user_id,
                            email="unused@example.test",
                            password_hash="unused",
                        ),
                    )
            assert exc_info.value.status_code == 400
        finally:
            await _delete_test_users(postgres_session_factory, [user_id])

    asyncio.run(verify())


def test_postgres_handoff_cannot_be_redeemed_by_another_user(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    oauth_settings: Settings,
) -> None:
    async def verify() -> None:
        owner_id = await _create_user(postgres_session_factory)
        other_id = await _create_user(postgres_session_factory)
        handoff_code = "test-cross-user-handoff-" + uuid.uuid4().hex
        try:
            await _create_handoff_transaction(
                postgres_session_factory,
                owner_id,
                handoff_code,
            )
            async with postgres_session_factory() as session:
                with pytest.raises(HTTPException) as exc_info:
                    await github_api.exchange_github_oauth_handoff(
                        GitHubOAuthExchangeRequest(handoff_code=handoff_code),
                        session=session,
                        current_user=User(
                            id=other_id,
                            email="unused-other@example.test",
                            password_hash="unused",
                        ),
                    )
            assert exc_info.value.status_code == 400
            async with postgres_session_factory() as session:
                stored = await session.scalar(
                    select(GitHubOAuthTransaction.handoff_redeemed_at).where(
                        GitHubOAuthTransaction.handoff_code_hash
                        == hash_oauth_value(handoff_code)
                    )
                )
            assert stored is None
        finally:
            await _delete_test_users(postgres_session_factory, [owner_id, other_id])

    asyncio.run(verify())
