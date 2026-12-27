"""Persist durable code-fix approval attempts.

Revision ID: 20261226_0006
Revises: 20261226_0005
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "20261226_0006"
down_revision = "20261226_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "code_fix_approval_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("preview_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("github_repository_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_full_name", sa.String(length=300), nullable=False),
        sa.Column("branch", sa.String(length=255), nullable=False),
        sa.Column("file_path", sa.String(length=1024), nullable=False),
        sa.Column("original_blob_sha", sa.String(length=40), nullable=False),
        sa.Column("suggested_content_sha256", sa.String(length=64), nullable=False),
        sa.Column("expected_blob_sha", sa.String(length=40), nullable=False),
        sa.Column("commit_message", sa.String(length=300), nullable=False),
        sa.Column("approval_marker", sa.String(length=36), nullable=False),
        sa.Column(
            "state",
            sa.String(length=20),
            server_default="prepared",
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dispatch_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resulting_commit_sha", sa.String(length=40), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "state IN "
            "('prepared', 'in_flight', 'retryable', 'uncertain', 'succeeded', "
            "'conflict', 'manual_review', 'expired')",
            name="ck_code_fix_approval_attempts_state",
        ),
        sa.CheckConstraint(
            "length(original_blob_sha) = 40",
            name="ck_code_fix_approval_attempts_original_sha",
        ),
        sa.CheckConstraint(
            "length(suggested_content_sha256) = 64",
            name="ck_code_fix_approval_attempts_content_sha256",
        ),
        sa.CheckConstraint(
            "length(expected_blob_sha) = 40",
            name="ck_code_fix_approval_attempts_expected_blob_sha",
        ),
        sa.ForeignKeyConstraint(
            ["preview_id"],
            ["code_fix_previews.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "preview_id",
            name="uq_code_fix_approval_attempts_preview",
        ),
        sa.UniqueConstraint(
            "approval_marker",
            name="uq_code_fix_approval_attempts_marker",
        ),
    )
    op.create_index(
        "ix_code_fix_approval_attempts_user_id",
        "code_fix_approval_attempts",
        ["user_id"],
    )
    op.create_index(
        "ix_code_fix_approval_attempts_repository_id",
        "code_fix_approval_attempts",
        ["repository_id"],
    )
    op.create_index(
        "ix_code_fix_approval_attempts_state_lease",
        "code_fix_approval_attempts",
        ["state", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_code_fix_approval_attempts_state_lease",
        table_name="code_fix_approval_attempts",
    )
    op.drop_index(
        "ix_code_fix_approval_attempts_repository_id",
        table_name="code_fix_approval_attempts",
    )
    op.drop_index(
        "ix_code_fix_approval_attempts_user_id",
        table_name="code_fix_approval_attempts",
    )
    op.drop_table("code_fix_approval_attempts")
