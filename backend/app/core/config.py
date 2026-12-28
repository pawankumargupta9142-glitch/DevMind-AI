
from functools import lru_cache
import os
from pathlib import Path
import secrets
from typing import Literal
from urllib.parse import unquote, urlparse

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class TestDatabaseConfigurationError(ValueError):
    __test__ = False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "DevMind AI API"
    environment: str = "development"
    database_url: str = Field(
        default="postgresql+asyncpg://devmind:devmind@localhost:5432/devmind",
        repr=False,
    )
    cors_origins: list[str] = Field(default_factory=list)
    jwt_secret_key: SecretStr = Field(
        default_factory=lambda: SecretStr(secrets.token_urlsafe(48)),
        repr=False,
    )
    jwt_secret_key_is_explicit: bool = Field(
        default=False,
        exclude=True,
        repr=False,
    )
    access_token_expire_minutes: int = Field(default=30, gt=0, le=1440)
    ai_provider: Literal["openai_compatible"] | None = None
    ai_api_key: SecretStr | None = Field(default=None, repr=False)
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str | None = None
    ai_timeout_seconds: float = Field(default=30, gt=0, le=300)
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = Field(default=None, repr=False)
    github_redirect_uri: str = "http://localhost:8000/api/v1/github/callback"
    github_frontend_callback_url: str = "http://localhost:5173/github/callback"
    github_token_encryption_key: SecretStr | None = Field(default=None, repr=False)
    github_api_base_url: str = "https://api.github.com"
    github_timeout_seconds: float = Field(default=15, gt=0, le=120)

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: object) -> object:
        if not isinstance(value, str):
            return value

        try:
            database_url = make_url(value)
        except Exception:
            return value

        if database_url.drivername == "postgresql":
            database_url = database_url.set(
                drivername="postgresql+asyncpg"
            )
            return database_url.render_as_string(hide_password=False)

        return value

    @field_validator("ai_provider", "ai_model", mode="before")
    @classmethod
    def normalize_optional_ai_settings(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("ai_api_key", mode="before")
    @classmethod
    def normalize_optional_ai_key(cls, value: object) -> object:
        return None if value in (None, "") else value

    @field_validator("github_client_id", mode="before")
    @classmethod
    def normalize_optional_github_client_id(cls, value: object) -> object:
        return None if value in (None, "") else value

    @field_validator(
        "github_client_secret",
        "github_token_encryption_key",
        mode="before",
    )
    @classmethod
    def normalize_optional_github_secrets(cls, value: object) -> object:
        return None if value in (None, "") else value

    @field_validator("github_api_base_url")
    @classmethod
    def validate_github_api_base_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("GITHUB_API_BASE_URL must be an absolute HTTP(S) URL")
        return value.rstrip("/")

    @field_validator("github_redirect_uri")
    @classmethod
    def validate_github_redirect_uri(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("GITHUB_REDIRECT_URI must be an absolute HTTP(S) URL")
        return value

    @field_validator("github_frontend_callback_url")
    @classmethod
    def validate_github_frontend_callback_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                "GITHUB_FRONTEND_CALLBACK_URL must be an absolute HTTP(S) URL "
                "without query or fragment components"
            )
        return value

    @field_validator("ai_base_url")
    @classmethod
    def validate_ai_base_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI_BASE_URL must be an absolute HTTP(S) URL")
        return value.rstrip("/")

    @field_validator("jwt_secret_key", mode="before")
    @classmethod
    def replace_empty_jwt_secret(cls, value: object) -> object:
        return secrets.token_urlsafe(48) if value in (None, "") else value

    @model_validator(mode="before")
    @classmethod
    def require_production_configuration(cls, values: object) -> object:
        if isinstance(values, dict):
            values = values.copy()
            secret = values.get("jwt_secret_key")
            if isinstance(secret, SecretStr):
                secret = secret.get_secret_value()
            values["jwt_secret_key_is_explicit"] = bool(secret)

            environment = values.get("environment", "development")
            if environment == "production" and not values["jwt_secret_key_is_explicit"]:
                raise ValueError("JWT_SECRET_KEY must be configured in production")
            if secret and (
                len(str(secret)) < 32
                or not str(secret).strip()
            ):
                raise ValueError("JWT_SECRET_KEY must contain at least 32 characters")

            if environment == "production":
                database_url = values.get("database_url")
                try:
                    database = make_url(database_url) if isinstance(database_url, str) else None
                except Exception:
                    database = None

                if (
                    database is None
                    or database.drivername != "postgresql+asyncpg"
                    or not database.host
                    or not database.database
                    or not database.username
                    or not database.username.strip()
                    or not database.password
                    or not database.password.strip()
                ):
                    raise ValueError(
                        "DATABASE_URL must explicitly configure PostgreSQL with a user and password in production"
                    )

                origins = values.get("cors_origins")
                if not isinstance(origins, list) or not origins:
                    raise ValueError("CORS_ORIGINS must contain allowed HTTPS origins in production")

                for origin in origins:
                    parsed_origin = urlparse(origin) if isinstance(origin, str) else None
                    if (
                        parsed_origin is None
                        or parsed_origin.scheme != "https"
                        or not parsed_origin.netloc
                        or parsed_origin.username
                        or parsed_origin.password
                        or parsed_origin.path
                        or parsed_origin.query
                        or parsed_origin.fragment
                    ):
                        raise ValueError("CORS_ORIGINS must contain exact HTTPS origins in production")

                github_client_id = values.get("github_client_id")
                github_client_secret = values.get("github_client_secret")
                github_key = values.get("github_token_encryption_key")

                if (
                    not isinstance(github_client_id, str)
                    or not github_client_id.strip()
                    or not isinstance(github_client_secret, str)
                    or not github_client_secret.strip()
                    or not github_key
                ):
                    raise ValueError(
                        "GitHub OAuth credentials and GITHUB_TOKEN_ENCRYPTION_KEY are required in production"
                    )

                if isinstance(github_key, SecretStr):
                    github_key = github_key.get_secret_value()

                try:
                    Fernet(str(github_key).encode("ascii"))
                except (ValueError, UnicodeEncodeError, InvalidToken):
                    raise ValueError(
                        "GITHUB_TOKEN_ENCRYPTION_KEY must be a valid Fernet key in production"
                    ) from None

                for setting_name in (
                    "github_redirect_uri",
                    "github_frontend_callback_url",
                    "github_api_base_url",
                    "ai_base_url",
                ):
                    configured_url = values.get(setting_name)
                    parsed_url = urlparse(configured_url) if isinstance(configured_url, str) else None
                    if (
                        parsed_url is None
                        or parsed_url.scheme != "https"
                        or not parsed_url.netloc
                        or parsed_url.username
                        or parsed_url.password
                    ):
                        raise ValueError(
                            f"{setting_name.upper()} must use HTTPS in production"
                        )

        return values


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_database_url(
    settings: Settings | None = None,
    *,
    test_mode: bool | None = None,
    test_database_url: str | None = None,
) -> str:
    """Select the DB URL; set test variables before importing test modules."""
    settings = settings or get_settings()

    if test_mode is None:
        test_mode = _read_test_mode()

    if not test_mode:
        return settings.database_url

    explicit_test_url = (
        test_database_url
        if test_database_url is not None
        else os.environ.get("TEST_DATABASE_URL")
    )

    if not explicit_test_url or not explicit_test_url.strip():
        raise TestDatabaseConfigurationError(
            "DEVMIND_TEST_MODE requires an explicit TEST_DATABASE_URL"
        )

    try:
        test_url = make_url(explicit_test_url)
        production_url = make_url(settings.database_url)
    except Exception:
        raise TestDatabaseConfigurationError(
            "Database URL configuration is invalid"
        ) from None

    if test_url.drivername != "postgresql+asyncpg":
        raise TestDatabaseConfigurationError(
            "TEST_DATABASE_URL must use the postgresql+asyncpg driver"
        )

    host = unquote(test_url.host or "")
    database = unquote(test_url.database or "")

    if (
        not host.strip()
        or any(character.isspace() for character in host)
        or not database.strip()
    ):
        raise TestDatabaseConfigurationError(
            "TEST_DATABASE_URL must include a non-empty hostname and database name"
        )

    try:
        collides_with_production = (
            _database_identity(test_url) == _database_identity(production_url)
        )
    except Exception:
        raise TestDatabaseConfigurationError(
            "Database URL configuration is invalid"
        ) from None

    if collides_with_production:
        raise TestDatabaseConfigurationError(
            "TEST_DATABASE_URL must not point to the configured DATABASE_URL database"
        )

    return explicit_test_url


def _read_test_mode() -> bool:
    raw_value = os.environ.get("DEVMIND_TEST_MODE", "").strip().lower()

    if raw_value in {"", "0", "false", "no", "off"}:
        return False

    if raw_value in {"1", "true", "yes", "on"}:
        return True

    raise TestDatabaseConfigurationError(
        "DEVMIND_TEST_MODE must be a boolean value"
    )


def _database_identity(url: URL) -> tuple[str, str, int, str]:
    host = unquote(url.host or "").lower().rstrip(".")

    if host in {"localhost", "127.0.0.1", "::1"}:
        host = "local"

    database = unquote(url.database or "")
    port = url.port

    if port is None and url.get_backend_name() == "postgresql":
        port = 5432

    return url.get_backend_name(), host, port or 0, database
