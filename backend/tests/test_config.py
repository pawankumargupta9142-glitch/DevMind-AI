from pathlib import Path
import os
import subprocess
import sys
import textwrap

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.core.config import (
    Settings,
    TestDatabaseConfigurationError,
    get_database_url,
)


def test_settings_parse_cors_origins() -> None:
    settings = Settings(
        app_name="Test API",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        cors_origins=["http://localhost:3000"],
    )

    assert settings.app_name == "Test API"
    assert settings.cors_origins == ["http://localhost:3000"]
    assert "pass" not in repr(settings)


def test_production_requires_configured_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(environment="production", jwt_secret_key="", _env_file=None)


def test_production_rejects_whitespace_only_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            environment="production",
            jwt_secret_key=" " * 40,
            _env_file=None,
        )


def _production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "production",
        "database_url": "postgresql+asyncpg://app:fake-password@db.internal/devmind",
        "cors_origins": ["https://devmind.example"],
        "jwt_secret_key": "fake-production-jwt-secret-" + "x" * 32,
        "github_client_id": "fake-client-id",
        "github_client_secret": "fake-client-secret",
        "github_redirect_uri": "https://api.example/api/v1/github/callback",
        "github_frontend_callback_url": "https://devmind.example/github/callback",
        "github_api_base_url": "https://api.github.com",
        "ai_base_url": "https://api.openai.com/v1",
        "github_token_encryption_key": Fernet.generate_key().decode("ascii"),
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)


def test_production_requires_database_credentials() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        _production_settings(database_url="postgresql+asyncpg://db.internal/devmind")
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        _production_settings(
            database_url="postgresql+asyncpg://app:%20%20@db.internal/devmind",
        )


def test_production_requires_exact_https_cors_origins() -> None:
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        _production_settings(cors_origins=["*"])
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        _production_settings(cors_origins=["http://devmind.example"])


def test_production_requires_github_credentials_and_valid_encryption_key() -> None:
    with pytest.raises(ValidationError, match="GITHUB_TOKEN_ENCRYPTION_KEY"):
        _production_settings(github_token_encryption_key=None)
    with pytest.raises(ValidationError, match="valid Fernet key"):
        _production_settings(github_token_encryption_key="not-a-fernet-key")
    with pytest.raises(ValidationError, match="GitHub OAuth credentials"):
        _production_settings(github_client_id=" ")


@pytest.mark.parametrize(
    "setting_name",
    [
        "github_redirect_uri",
        "github_frontend_callback_url",
        "github_api_base_url",
        "ai_base_url",
    ],
)
def test_production_integration_urls_require_https(setting_name: str) -> None:
    with pytest.raises(ValidationError, match=setting_name.upper()):
        _production_settings(**{setting_name: "http://example.test/callback"})


def test_valid_production_configuration_is_accepted() -> None:
    settings = _production_settings()

    assert settings.environment == "production"
    assert settings.cors_origins == ["https://devmind.example"]


def test_jwt_secret_is_redacted_from_settings_repr() -> None:
    settings = Settings(jwt_secret_key="a" * 48)

    assert "a" * 48 not in repr(settings)


def test_dotenv_path_is_independent_of_working_directory() -> None:
    env_file = Path(Settings.model_config["env_file"])

    assert env_file.is_absolute()
    assert env_file == Path(__file__).resolve().parents[1] / ".env"


def test_test_database_selection_requires_explicit_postgres_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEVMIND_TEST_MODE", "1")
    test_url = "postgresql+asyncpg://tester:secret@localhost:5433/devmind_test"
    monkeypatch.setenv("TEST_DATABASE_URL", test_url)
    settings = Settings(
        database_url="postgresql+asyncpg://prod:secret@prod.example/devmind",
        _env_file=None,
    )

    assert get_database_url(settings) == test_url


def test_test_mode_fails_when_test_database_url_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEVMIND_TEST_MODE", "1")
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    settings = Settings(
        database_url="postgresql+asyncpg://prod:secret@prod.example/devmind",
        _env_file=None,
    )

    with pytest.raises(
        TestDatabaseConfigurationError,
        match="requires an explicit TEST_DATABASE_URL",
    ):
        get_database_url(settings)


def test_test_database_rejects_production_database_collision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEVMIND_TEST_MODE", "true")
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://other-user:other-secret@DB.EXAMPLE:5432/prod%5Fdb",
    )
    settings = Settings(
        database_url="postgresql+asyncpg://prod:secret@db.example/prod_db",
        _env_file=None,
    )

    with pytest.raises(
        TestDatabaseConfigurationError,
        match="must not point to the configured DATABASE_URL database",
    ) as exc_info:
        get_database_url(settings)

    assert "secret" not in str(exc_info.value)
    assert "other-secret" not in str(exc_info.value)
    assert "db.example" not in str(exc_info.value)


@pytest.mark.parametrize(
    "test_url",
    [
        "postgresql+asyncpg:///devmind_test",
        "postgresql+asyncpg://%20%20/devmind_test",
        "postgresql+asyncpg://tester@localhost",
        "postgresql+asyncpg://tester@localhost/",
        "postgresql+asyncpg://tester@localhost/%20%20",
        "postgresql+asyncpg://tester@localhost:not-a-port/devmind_test",
        "not-a-valid-url",
        "postgresql://tester@localhost/devmind_test",
        "",
        "   ",
    ],
)
def test_test_database_url_invalid_or_incomplete_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    test_url: str,
) -> None:
    monkeypatch.setenv("DEVMIND_TEST_MODE", "1")
    monkeypatch.setenv("TEST_DATABASE_URL", test_url)
    settings = Settings(
        database_url="postgresql+asyncpg://prod@prod.example/production",
        _env_file=None,
    )

    with pytest.raises(TestDatabaseConfigurationError):
        get_database_url(settings)


def test_test_database_allows_different_postgres_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEVMIND_TEST_MODE", "1")
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://test-user:test-secret@db.example:5433/prod_db",
    )
    settings = Settings(
        database_url="postgresql+asyncpg://prod:prod-secret@DB.EXAMPLE/prod_db",
        _env_file=None,
    )

    assert get_database_url(settings).endswith(":5433/prod_db")


def test_application_database_url_behavior_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEVMIND_TEST_MODE", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    production_url = "postgresql+asyncpg://prod:secret@db.example/prod_db"
    settings = Settings(database_url=production_url, _env_file=None)

    assert get_database_url(settings) == production_url


def test_test_url_is_not_silently_replaced_by_production_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEVMIND_TEST_MODE", "1")
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://tester@localhost/devmind_test",
    )
    settings = Settings(
        database_url="postgresql+asyncpg://prod@localhost/devmind",
        _env_file=None,
    )

    with pytest.raises(
        TestDatabaseConfigurationError,
        match="must use the postgresql\\+asyncpg driver",
    ):
        get_database_url(settings)


def _run_isolated_configuration_check(
    code: str,
    *,
    test_mode: bool,
) -> None:
    environment = os.environ.copy()
    environment["DATABASE_URL"] = (
        "postgresql+asyncpg://prod-user:prod-password@prod.example/prod_db"
    )
    environment["TEST_DATABASE_URL"] = (
        "postgresql+asyncpg://test-user:test-password@localhost:55432/test_db"
    )
    environment["DEVMIND_TEST_MODE"] = "1" if test_mode else "0"
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, "isolated configuration check failed"
    assert result.stdout.strip() == "CONFIGURATION_OK"
    assert "prod-password" not in result.stdout + result.stderr
    assert "test-password" not in result.stdout + result.stderr


def test_import_time_application_engine_uses_test_url_when_enabled() -> None:
    _run_isolated_configuration_check(
        """
        from app.core.database import engine

        url = engine.url
        if not (
            url.drivername == "postgresql+asyncpg"
            and url.host == "localhost"
            and url.port == 55432
            and url.database == "test_db"
            and url.username == "test-user"
        ):
            raise SystemExit("test engine did not select the explicit test URL")
        print("CONFIGURATION_OK")
        """,
        test_mode=True,
    )


def test_import_time_application_engine_preserves_production_url() -> None:
    _run_isolated_configuration_check(
        """
        from app.core.database import engine

        url = engine.url
        if not (
            url.drivername == "postgresql+asyncpg"
            and url.host == "prod.example"
            and url.database == "prod_db"
            and url.username == "prod-user"
        ):
            raise SystemExit("normal engine selection changed")
        print("CONFIGURATION_OK")
        """,
        test_mode=False,
    )


@pytest.mark.parametrize("mode", ["offline", "online"])
def test_alembic_uses_explicit_test_url_without_connecting_or_migrating(
    mode: str,
) -> None:
    _run_isolated_configuration_check(
        f"""
        import contextlib
        import runpy
        import sys
        import types

        observed = {{}}
        test_mode = {mode!r}

        class FakeConfig:
            config_file_name = None
            config_ini_section = "alembic"

            def set_main_option(self, key, value):
                observed[key] = value

            def get_section(self, section, default):
                return dict(observed)

        fake_context = types.SimpleNamespace(
            config=FakeConfig(),
            is_offline_mode=lambda: test_mode == "offline",
            configure=lambda **kwargs: observed.update(context_options=kwargs),
            begin_transaction=contextlib.nullcontext,
            run_migrations=lambda: None,
        )
        fake_alembic = types.ModuleType("alembic")
        fake_alembic.context = fake_context
        sys.modules["alembic"] = fake_alembic
        sys.modules["alembic.context"] = fake_context

        import sqlalchemy.ext.asyncio as sqlalchemy_async

        class FakeConnection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def run_sync(self, callback):
                callback(self)

        class FakeEngine:
            def connect(self):
                return FakeConnection()

            async def dispose(self):
                pass

        def fake_engine_from_config(section, **kwargs):
            observed["online_url"] = section["sqlalchemy.url"]
            return FakeEngine()

        sqlalchemy_async.async_engine_from_config = fake_engine_from_config
        runpy.run_path("alembic/env.py")

        expected = (
            "postgresql+asyncpg://test-user:test-password@localhost:55432/test_db"
        )
        if observed.get("sqlalchemy.url") != expected:
            raise SystemExit("Alembic did not select the explicit test URL")
        if test_mode == "offline":
            if observed["context_options"].get("url") != expected:
                raise SystemExit("Alembic offline URL mismatch")
        elif observed.get("online_url") != expected:
            raise SystemExit("Alembic online URL mismatch")
        print("CONFIGURATION_OK")
        """,
        test_mode=True,
    )
