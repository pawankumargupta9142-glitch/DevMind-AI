"""Persist approval parent commits and reconciliation leases.

Revision ID: 20261226_0009
Revises: 20261226_0008
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "20261226_0009"
down_revision = "20261226_0008"
branch_labels = None
depends_on = None


_PREVIOUS_STATE_FIELDS_CHECK = (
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

_STATE_FIELDS_CHECK = _PREVIOUS_STATE_FIELDS_CHECK.replace(
    ") OR ("
    "state IN ('retryable', 'uncertain')",
    ") OR ("
    "state = 'reconciling' AND attempt_count > 0 "
    "AND original_parent_sha IS NOT NULL "
    "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NOT NULL "
    "AND lease_expires_at > dispatch_started_at "
    "AND resulting_commit_sha IS NULL AND completed_at IS NULL"
    ") OR ("
    "state IN ('retryable', 'uncertain')",
)


def _hex_digest_check(column: str, length: int) -> str:
    expression = f"lower({column})"
    for character in "0123456789abcdef":
        expression = f"replace({expression}, '{character}', '')"
    return f"length({column}) = {length} AND length({expression}) = 0"


def upgrade() -> None:
    op.add_column(
        "code_fix_approval_attempts",
        sa.Column("original_parent_sha", sa.String(length=40), nullable=True),
    )
    with op.batch_alter_table("code_fix_approval_attempts") as batch_op:
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_state",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_state",
            "state IN "
            "('prepared', 'in_flight', 'reconciling', 'retryable', 'uncertain', "
            "'succeeded', 'conflict', 'manual_review', 'expired')",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_original_parent_sha",
            "original_parent_sha IS NULL OR "
            f"({_hex_digest_check('original_parent_sha', 40)})",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_state_fields",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_state_fields",
            _STATE_FIELDS_CHECK,
        )


def downgrade() -> None:
    with op.batch_alter_table("code_fix_approval_attempts") as batch_op:
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_state_fields",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_state_fields",
            _PREVIOUS_STATE_FIELDS_CHECK,
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_original_parent_sha",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_code_fix_approval_attempts_state",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_code_fix_approval_attempts_state",
            "state IN "
            "('prepared', 'in_flight', 'retryable', 'uncertain', 'succeeded', "
            "'conflict', 'manual_review', 'expired')",
        )
        batch_op.drop_column("original_parent_sha")
