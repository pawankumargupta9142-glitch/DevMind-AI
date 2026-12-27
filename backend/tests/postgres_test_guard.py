import os

import pytest
from sqlalchemy.engine import make_url


EXPECTED_POSTGRES_TARGET = (
    "postgresql+asyncpg",
    "127.0.0.1",
    55432,
    "devmind_test",
    "devmind_test_user",
)


def require_disposable_postgres_test_url() -> str:
    if os.environ.get("DEVMIND_TEST_MODE") != "1":
        pytest.skip(
            "PostgreSQL integration tests require DEVMIND_TEST_MODE=1",
            allow_module_level=True,
        )

    explicit_url = os.environ.get("TEST_DATABASE_URL")
    if not explicit_url or not explicit_url.strip():
        pytest.fail(
            "PostgreSQL integration tests require an explicit TEST_DATABASE_URL",
            pytrace=False,
        )

    try:
        target = make_url(explicit_url)
    except Exception:
        pytest.fail(
            "TEST_DATABASE_URL is invalid; refusing PostgreSQL integration tests",
            pytrace=False,
        )

    actual_target = (
        target.drivername,
        target.host,
        target.port,
        target.database,
        target.username,
    )
    if (
        actual_target != EXPECTED_POSTGRES_TARGET
        or not target.password
    ):
        pytest.fail(
            "PostgreSQL integration tests refuse any target except the exact "
            "local disposable database with its required user and password",
            pytrace=False,
        )

    return explicit_url
