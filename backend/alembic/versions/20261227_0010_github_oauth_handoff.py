"""Persist one-time GitHub OAuth state and handoff transactions.

Revision ID: 20261227_0010
Revises: 20261226_0009
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0010"
down_revision = "20261226_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "github_oauth_transactions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("state_jti_hash", sa.String(length=64), nullable=False),
        sa.Column("state_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state_consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("handoff_code_hash", sa.String(length=64), nullable=True),
        sa.Column("handoff_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("handoff_redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("github_login", sa.String(length=100), nullable=True),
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
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "state_jti_hash",
            name="uq_github_oauth_transactions_state_jti_hash",
        ),
        sa.UniqueConstraint(
            "handoff_code_hash",
            name="uq_github_oauth_transactions_handoff_code_hash",
        ),
    )
    op.create_index(
        "ix_github_oauth_transactions_user_purpose",
        "github_oauth_transactions",
        ["user_id", "purpose"],
    )
    op.create_index(
        "ix_github_oauth_transactions_state_expires_at",
        "github_oauth_transactions",
        ["state_expires_at"],
    )
    op.create_index(
        "ix_github_oauth_transactions_handoff_expires_at",
        "github_oauth_transactions",
        ["handoff_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_github_oauth_transactions_handoff_expires_at",
        table_name="github_oauth_transactions",
    )
    op.drop_index(
        "ix_github_oauth_transactions_state_expires_at",
        table_name="github_oauth_transactions",
    )
    op.drop_index(
        "ix_github_oauth_transactions_user_purpose",
        table_name="github_oauth_transactions",
    )
    op.drop_table("github_oauth_transactions")
