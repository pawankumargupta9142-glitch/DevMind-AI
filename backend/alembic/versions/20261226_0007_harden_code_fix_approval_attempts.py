"""Harden code-fix approval attempt constraints.

Revision ID: 20261226_0007
Revises: 20261226_0006
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "20261226_0007"
down_revision = "20261226_0006"
branch_labels = None
depends_on = None


_ATTEMPT_STATES = (
    "prepared",
    "in_flight",
    "retryable",
    "uncertain",
    "succeeded",
    "conflict",
    "manual_review",
    "expired",
)


def _hex_digest_check(column: str, length: int) -> str:
    expression = f"lower({column})"
    for character in "0123456789abcdef":
        expression = f"replace({expression}, '{character}', '')"
    return f"length({column}) = {length} AND length({expression}) = 0"


def _state_fields_check() -> str:
    return (
        "("
        "state = 'prepared' AND attempt_count = 0 "
        "AND dispatch_started_at IS NULL AND lease_expires_at IS NULL "
        "AND resulting_commit_sha IS NULL AND completed_at IS NULL"
        ") OR ("
        "state = 'in_flight' AND attempt_count > 0 "
        "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NOT NULL "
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
        ")"
    )


def upgrade() -> None:
    with op.batch_alter_table("repositories") as batch_op:
        batch_op.create_unique_constraint(
            "uq_repositories_id_user",
            ["id", "user_id"],
        )

    with op.batch_alter_table("code_fix_previews") as batch_op:
        batch_op.create_unique_constraint(
            "uq_code_fix_previews_id_user_repository",
            ["id", "user_id", "repository_id"],
        )
        batch_op.create_foreign_key(
            "fk_code_fix_previews_repository_owner",
            "repositories",
            ["repository_id", "user_id"],
            ["id", "user_id"],
            ondelete="CASCADE",
        )

    with op.batch_alter_table("code_fix_approval_attempts") as batch_op:
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_original_sha",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_content_sha256",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_expected_blob_sha",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_original_sha",
            _hex_digest_check("original_blob_sha", 40),
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_content_sha256",
            _hex_digest_check("suggested_content_sha256", 64),
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_expected_blob_sha",
            _hex_digest_check("expected_blob_sha", 40),
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_result_commit_sha",
            "resulting_commit_sha IS NULL OR "
            f"({_hex_digest_check('resulting_commit_sha', 40)})",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_attempt_count",
            "attempt_count >= 0",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_state_fields",
            _state_fields_check(),
        )
        batch_op.create_foreign_key(
            "fk_code_fix_approval_attempts_preview_owner_repository",
            "code_fix_previews",
            ["preview_id", "user_id", "repository_id"],
            ["id", "user_id", "repository_id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_code_fix_approval_attempts_repository_owner",
            "repositories",
            ["repository_id", "user_id"],
            ["id", "user_id"],
            ondelete="CASCADE",
        )


def downgrade() -> None:
    with op.batch_alter_table("code_fix_approval_attempts") as batch_op:
        batch_op.drop_constraint(
            "fk_code_fix_approval_attempts_repository_owner",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "fk_code_fix_approval_attempts_preview_owner_repository",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_state_fields",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_attempt_count",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_result_commit_sha",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_expected_blob_sha",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_content_sha256",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_original_sha",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_original_sha",
            "length(original_blob_sha) = 40",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_content_sha256",
            "length(suggested_content_sha256) = 64",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_expected_blob_sha",
            "length(expected_blob_sha) = 40",
        )

    with op.batch_alter_table("code_fix_previews") as batch_op:
        batch_op.drop_constraint(
            "fk_code_fix_previews_repository_owner",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "uq_code_fix_previews_id_user_repository",
            type_="unique",
        )

    with op.batch_alter_table("repositories") as batch_op:
        batch_op.drop_constraint("uq_repositories_id_user", type_="unique")
