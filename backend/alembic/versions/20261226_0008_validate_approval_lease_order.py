"""Require approval leases to follow dispatch start.

Revision ID: 20261226_0008
Revises: 20261226_0007
Create Date: 2026-12-26
"""

from alembic import op

revision = "20261226_0008"
down_revision = "20261226_0007"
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
    "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NOT NULL ",
    "AND dispatch_started_at IS NOT NULL AND lease_expires_at IS NOT NULL "
    "AND lease_expires_at > dispatch_started_at ",
)


def upgrade() -> None:
    with op.batch_alter_table("code_fix_approval_attempts") as batch_op:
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
