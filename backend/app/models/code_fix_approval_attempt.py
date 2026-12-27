import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    event,
    func,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base import Base


_ATTEMPT_STATES = (
    "prepared",
    "in_flight",
    "reconciling",
    "retryable",
    "uncertain",
    "succeeded",
    "conflict",
    "manual_review",
    "expired",
)
_IMMUTABLE_INTENT_FIELDS = (
    "preview_id",
    "user_id",
    "repository_id",
    "github_repository_id",
    "repository_full_name",
    "branch",
    "file_path",
    "original_blob_sha",
    "suggested_content_sha256",
    "expected_blob_sha",
    "original_parent_sha",
    "commit_message",
    "approval_marker",
)
_MUTABLE_OPERATIONAL_FIELDS = (
    "state",
    "attempt_count",
    "lease_expires_at",
    "dispatch_started_at",
    "resulting_commit_sha",
    "last_error_code",
    "completed_at",
    "updated_at",
)


def _hex_digest_check(column: str, length: int) -> str:
    allowed = "0123456789abcdef"
    expression = f"lower({column})"
    for character in allowed:
        expression = f"replace({expression}, '{character}', '')"
    return f"length({column}) = {length} AND length({expression}) = 0"


_RESULT_SHA_VALID = (
    "resulting_commit_sha IS NULL OR "
    f"({_hex_digest_check('resulting_commit_sha', 40)})"
)


class CodeFixApprovalAttempt(Base):
    __tablename__ = "code_fix_approval_attempts"
    __table_args__ = (
        UniqueConstraint("preview_id", name="uq_code_fix_approval_attempts_preview"),
        UniqueConstraint("approval_marker", name="uq_code_fix_approval_attempts_marker"),
        CheckConstraint(
            f"state IN ({', '.join(repr(state) for state in _ATTEMPT_STATES)})",
            name="ck_code_fix_approval_attempts_state",
        ),
        CheckConstraint(
            _hex_digest_check("original_blob_sha", 40),
            name="ck_code_fix_approval_attempts_original_sha",
        ),
        CheckConstraint(
            _hex_digest_check("suggested_content_sha256", 64),
            name="ck_code_fix_approval_attempts_content_sha256",
        ),
        CheckConstraint(
            _hex_digest_check("expected_blob_sha", 40),
            name="ck_code_fix_approval_attempts_expected_blob_sha",
        ),
        CheckConstraint(
            _RESULT_SHA_VALID,
            name="ck_code_fix_approval_attempts_result_commit_sha",
        ),
        CheckConstraint(
            "original_parent_sha IS NULL OR "
            f"({_hex_digest_check('original_parent_sha', 40)})",
            name="ck_code_fix_approval_attempts_original_parent_sha",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_code_fix_approval_attempts_attempt_count",
        ),
        CheckConstraint(
            "("
            "state = 'prepared' AND attempt_count = 0 "
            "AND dispatch_started_at IS NULL AND lease_expires_at IS NULL "
            "AND resulting_commit_sha IS NULL AND completed_at IS NULL"
            ") OR ("
            "state = 'in_flight' AND attempt_count > 0 "
            "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND lease_expires_at > dispatch_started_at "
            "AND resulting_commit_sha IS NULL AND completed_at IS NULL"
            ") OR ("
            "state = 'reconciling' AND attempt_count > 0 "
            "AND original_parent_sha IS NOT NULL "
            "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND lease_expires_at > dispatch_started_at "
            "AND resulting_commit_sha IS NULL AND completed_at IS NULL"
            ") OR ("
            "state IN ('retryable', 'uncertain') AND attempt_count > 0 "
            "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NULL "
            "AND resulting_commit_sha IS NULL AND completed_at IS NULL"
            ") OR ("
            "state = 'succeeded' AND attempt_count > 0 "
            "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NULL "
            "AND resulting_commit_sha IS NOT NULL AND completed_at IS NOT NULL"
            ") OR ("
            "state = 'conflict' AND lease_expires_at IS NULL "
            "AND resulting_commit_sha IS NULL AND completed_at IS NOT NULL "
            "AND ((attempt_count = 0 AND dispatch_started_at IS NULL) "
            "OR (attempt_count > 0 AND dispatch_started_at IS NOT NULL))"
            ") OR ("
            "state = 'manual_review' AND attempt_count > 0 "
            "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NULL "
            "AND resulting_commit_sha IS NULL AND completed_at IS NOT NULL"
            ") OR ("
            "state = 'expired' AND attempt_count = 0 "
            "AND dispatch_started_at IS NULL AND lease_expires_at IS NULL "
            "AND resulting_commit_sha IS NULL AND completed_at IS NOT NULL"
            ")",
            name="ck_code_fix_approval_attempts_state_fields",
        ),
        ForeignKeyConstraint(
            ["preview_id", "user_id", "repository_id"],
            [
                "code_fix_previews.id",
                "code_fix_previews.user_id",
                "code_fix_previews.repository_id",
            ],
            ondelete="CASCADE",
            name="fk_code_fix_approval_attempts_preview_owner_repository",
        ),
        ForeignKeyConstraint(
            ["repository_id", "user_id"],
            ["repositories.id", "repositories.user_id"],
            ondelete="CASCADE",
            name="fk_code_fix_approval_attempts_repository_owner",
        ),
        Index(
            "ix_code_fix_approval_attempts_state_lease",
            "state",
            "lease_expires_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    preview_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("code_fix_previews.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    github_repository_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    repository_full_name: Mapped[str] = mapped_column(String(300), nullable=False)
    branch: Mapped[str] = mapped_column(String(255), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    original_blob_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    suggested_content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_blob_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    original_parent_sha: Mapped[str | None] = mapped_column(
        String(40),
        active_history=True,
    )
    commit_message: Mapped[str] = mapped_column(String(300), nullable=False)
    approval_marker: Mapped[str] = mapped_column(String(36), nullable=False)
    state: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="prepared",
        server_default="prepared",
    )
    attempt_count: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    dispatch_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    resulting_commit_sha: Mapped[str | None] = mapped_column(String(40))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


@event.listens_for(CodeFixApprovalAttempt, "before_update")
def _prevent_approval_intent_mutation(
    _mapper: object,
    _connection: object,
    attempt: CodeFixApprovalAttempt,
) -> None:
    """Keep intent immutable except initial parent SHA; bulk SQL bypasses this guard."""
    state = inspect(attempt)
    parent_sha_initialized = (
        state.attrs["original_parent_sha"].history.has_changes()
        and attempt.state == "prepared"
        and state.attrs["original_parent_sha"].history.deleted == [None]
        and state.attrs["original_parent_sha"].history.added
        and state.attrs["original_parent_sha"].history.added[0] is not None
    )
    changed_fields = [
        field
        for field in _IMMUTABLE_INTENT_FIELDS
        if state.attrs[field].history.has_changes()
        and not (field == "original_parent_sha" and parent_sha_initialized)
    ]
    if changed_fields:
        raise ValueError("Approval attempt intent is immutable")
    changed_non_operational_fields = [
        field
        for field in state.attrs.keys()
        if field not in _MUTABLE_OPERATIONAL_FIELDS
        and not (field == "original_parent_sha" and parent_sha_initialized)
        and state.attrs[field].history.has_changes()
    ]
    if changed_non_operational_fields:
        raise ValueError("Only operational approval attempt fields may be updated")
