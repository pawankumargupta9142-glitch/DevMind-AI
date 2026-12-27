from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.base import Base
from app.models.code_fix_approval_attempt import CodeFixApprovalAttempt
from app.models.code_fix_preview import CodeFixPreview
from app.models.github_connection import GitHubConnection
from app.models.repository import Repository
from app.models.user import User


@pytest.fixture
def database():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _persist_owner_repository_preview(
    session: Session,
    *,
    user_id: uuid.UUID | None = None,
    repository_id: uuid.UUID | None = None,
    preview_id: uuid.UUID | None = None,
) -> tuple[User, Repository, CodeFixPreview]:
    user_id = user_id or uuid.uuid4()
    repository_id = repository_id or uuid.uuid4()
    preview_id = preview_id or uuid.uuid4()
    connection_id = uuid.uuid4()
    user = User(
        id=user_id,
        email=f"{user_id}@example.test",
        password_hash="test-hash",
    )
    connection = GitHubConnection(
        id=connection_id,
        user_id=user_id,
        github_user_id=user_id.int % 1_000_000,
        github_login=f"user-{user_id.hex[:8]}",
        access_token_encrypted="encrypted-test-token",
        scopes="repo",
    )
    repository = Repository(
        id=repository_id,
        user_id=user_id,
        connection_id=connection_id,
        github_repository_id=repository_id.int % 1_000_000,
        full_name=f"owner-{user_id.hex[:8]}/repo-{repository_id.hex[:8]}",
        name=f"repo-{repository_id.hex[:8]}",
        html_url="https://github.com/example/repo",
        is_private=True,
        default_branch="main",
    )
    preview = CodeFixPreview(
        id=preview_id,
        user_id=user_id,
        repository_id=repository_id,
        branch="main",
        file_path="src/main.py",
        related_finding_title="Reviewed finding",
        original_sha="a" * 40,
        original_code="before\n",
        suggested_code="after\n",
        explanation="Reviewed test change.",
        diff="diff",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
    )
    session.add_all([user, connection])
    session.flush()
    session.add(repository)
    session.flush()
    session.add(preview)
    session.flush()
    return user, repository, preview


def _attempt(
    user: User,
    repository: Repository,
    preview: CodeFixPreview,
    **overrides: object,
) -> CodeFixApprovalAttempt:
    marker = str(uuid.uuid4())
    values: dict[str, object] = {
        "preview_id": preview.id,
        "user_id": user.id,
        "repository_id": repository.id,
        "github_repository_id": repository.github_repository_id,
        "repository_full_name": repository.full_name,
        "branch": preview.branch,
        "file_path": preview.file_path,
        "original_blob_sha": "a" * 40,
        "suggested_content_sha256": "b" * 64,
        "expected_blob_sha": "c" * 40,
        "commit_message": f"Apply reviewed fix\n\nDevMind-Approval-Attempt: {marker}",
        "approval_marker": marker,
    }
    values.update(overrides)
    return CodeFixApprovalAttempt(**values)


def _dispatched_fields() -> dict[str, object]:
    dispatched_at = datetime.now(timezone.utc)
    return {
        "attempt_count": 1,
        "dispatch_started_at": dispatched_at,
        "lease_expires_at": dispatched_at + timedelta(minutes=2),
    }


def test_approval_attempt_stores_immutable_intent_and_valid_initial_state(
    database,
) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        attempt = _attempt(user, repository, preview)
        session.add(attempt)
        session.commit()
        persisted = session.scalar(
            select(CodeFixApprovalAttempt).where(
                CodeFixApprovalAttempt.id == attempt.id
            )
        )

        assert persisted is not None
        assert persisted.state == "prepared"
        assert persisted.attempt_count == 0
        assert persisted.lease_expires_at is None
        assert persisted.dispatch_started_at is None
        assert persisted.resulting_commit_sha is None
        assert persisted.completed_at is None
        assert not hasattr(persisted, "access_token")


def test_approval_attempt_rejects_orm_intent_mutation(database) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        attempt = _attempt(user, repository, preview)
        session.add(attempt)
        session.commit()
        attempt.commit_message = "Changed after approval"

        with pytest.raises(ValueError, match="intent is immutable"):
            session.flush()


def test_original_parent_sha_can_only_be_initialized_once(database) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        attempt = _attempt(user, repository, preview)
        session.add(attempt)
        session.commit()

        attempt.original_parent_sha = "c" * 40
        session.commit()
        attempt.original_parent_sha = "d" * 40
        with pytest.raises(ValueError, match="intent is immutable"):
            session.flush()


def test_operational_fields_remain_mutable(database) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        attempt = _attempt(user, repository, preview)
        session.add(attempt)
        session.commit()
        attempt.state = "in_flight"
        attempt.attempt_count = 1
        attempt.dispatch_started_at = datetime.now(timezone.utc)
        attempt.lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=2)
        session.commit()
        assert attempt.state == "in_flight"


def test_approval_attempt_rejects_invalid_state(database) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        session.add(_attempt(user, repository, preview, state="not-a-valid-state"))
        with pytest.raises(IntegrityError):
            session.commit()


@pytest.mark.parametrize(
    "state_fields",
    [
        {"state": "in_flight"},
        {"state": "in_flight", "attempt_count": 1},
        {"state": "retryable", **_dispatched_fields()},
        {
            "state": "succeeded",
            **_dispatched_fields(),
            "lease_expires_at": None,
            "resulting_commit_sha": None,
            "completed_at": datetime.now(timezone.utc),
        },
        {
            "state": "succeeded",
            **_dispatched_fields(),
            "lease_expires_at": None,
            "resulting_commit_sha": "d" * 40,
        },
        {
            "state": "expired",
            "attempt_count": 1,
            "completed_at": datetime.now(timezone.utc),
        },
    ],
)
def test_approval_attempt_rejects_invalid_state_field_combinations(
    database,
    state_fields: dict[str, object],
) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        session.add(_attempt(user, repository, preview, **state_fields))
        with pytest.raises(IntegrityError):
            session.commit()


@pytest.mark.parametrize(
    "lease_offset",
    [timedelta(0), timedelta(seconds=-1)],
)
def test_in_flight_attempt_rejects_lease_not_after_dispatch(
    database,
    lease_offset: timedelta,
) -> None:
    dispatched_at = datetime.now(timezone.utc)
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        session.add(
            _attempt(
                user,
                repository,
                preview,
                state="in_flight",
                attempt_count=1,
                dispatch_started_at=dispatched_at,
                lease_expires_at=dispatched_at + lease_offset,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


@pytest.mark.parametrize(
    "state_fields",
    [
        {},
        {"state": "in_flight", **_dispatched_fields()},
        {
            "state": "retryable",
            **{**_dispatched_fields(), "lease_expires_at": None},
        },
        {
            "state": "uncertain",
            **{**_dispatched_fields(), "lease_expires_at": None},
        },
        {
            "state": "succeeded",
            **{**_dispatched_fields(), "lease_expires_at": None},
            "resulting_commit_sha": "d" * 40,
            "completed_at": datetime.now(timezone.utc),
        },
        {
            "state": "conflict",
            "completed_at": datetime.now(timezone.utc),
        },
        {
            "state": "manual_review",
            **{**_dispatched_fields(), "lease_expires_at": None},
            "completed_at": datetime.now(timezone.utc),
        },
        {
            "state": "expired",
            "completed_at": datetime.now(timezone.utc),
        },
    ],
)
def test_approval_attempt_accepts_valid_state_field_combinations(
    database,
    state_fields: dict[str, object],
) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        attempt = _attempt(user, repository, preview, **state_fields)
        session.add(attempt)
        session.commit()
        assert attempt.state == state_fields.get("state", "prepared")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("original_blob_sha", "g" * 40),
        ("original_blob_sha", "a" * 39),
        ("suggested_content_sha256", "z" * 64),
        ("suggested_content_sha256", "b" * 63),
        ("expected_blob_sha", "h" * 40),
        ("expected_blob_sha", "c" * 41),
        ("original_parent_sha", "j" * 40),
        ("resulting_commit_sha", "x" * 40),
    ],
)
def test_approval_attempt_rejects_invalid_hex_digests(
    database,
    field: str,
    value: str,
) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        fields: dict[str, object] = {field: value}
        if field == "resulting_commit_sha":
            fields.update(
                {
                    "state": "succeeded",
                    **{**_dispatched_fields(), "lease_expires_at": None},
                    "completed_at": datetime.now(timezone.utc),
                }
            )
        session.add(_attempt(user, repository, preview, **fields))
        with pytest.raises(IntegrityError):
            session.commit()


def test_duplicate_preview_attempt_is_rejected(database) -> None:
    with Session(database) as session:
        user, repository, preview = _persist_owner_repository_preview(session)
        session.add(_attempt(user, repository, preview))
        session.commit()
        duplicate = _attempt(
            user,
            repository,
            preview,
            approval_marker=str(uuid.uuid4()),
        )
        session.add(duplicate)
        with pytest.raises(IntegrityError):
            session.commit()


def test_duplicate_approval_marker_is_rejected(database) -> None:
    with Session(database) as session:
        user, repository, preview_one = _persist_owner_repository_preview(session)
        preview_two = CodeFixPreview(
            id=uuid.uuid4(),
            user_id=user.id,
            repository_id=repository.id,
            branch="main",
            file_path="src/other.py",
            related_finding_title="Second reviewed finding",
            original_sha="a" * 40,
            original_code="before\n",
            suggested_code="after\n",
            explanation="Reviewed test change.",
            diff="diff",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
        )
        session.add(preview_two)
        session.flush()
        marker = str(uuid.uuid4())
        session.add(
            _attempt(
                user,
                repository,
                preview_one,
                approval_marker=marker,
                commit_message=f"Fix\n\nDevMind-Approval-Attempt: {marker}",
            )
        )
        session.commit()
        session.add(
            _attempt(
                user,
                repository,
                preview_two,
                approval_marker=marker,
                commit_message=f"Fix\n\nDevMind-Approval-Attempt: {marker}",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_attempt_requires_existing_parent_rows(database) -> None:
    with Session(database) as session:
        session.add(
            CodeFixApprovalAttempt(
                preview_id=uuid.uuid4(),
                user_id=uuid.uuid4(),
                repository_id=uuid.uuid4(),
                github_repository_id=123,
                repository_full_name="owner/repo",
                branch="main",
                file_path="src/main.py",
                original_blob_sha="a" * 40,
                suggested_content_sha256="b" * 64,
                expected_blob_sha="c" * 40,
                commit_message="Fix",
                approval_marker=str(uuid.uuid4()),
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


@pytest.mark.parametrize("mismatch", ["user", "repository"])
def test_attempt_rejects_preview_owner_or_repository_mismatch(
    database,
    mismatch: str,
) -> None:
    with Session(database) as session:
        owner, owner_repository, preview = _persist_owner_repository_preview(session)
        other_user, other_repository, _ = _persist_owner_repository_preview(session)
        if mismatch == "user":
            invalid_attempt = _attempt(
                other_user,
                owner_repository,
                preview,
            )
        else:
            invalid_attempt = _attempt(
                owner,
                other_repository,
                preview,
            )
        session.add(invalid_attempt)
        with pytest.raises(IntegrityError):
            session.commit()
