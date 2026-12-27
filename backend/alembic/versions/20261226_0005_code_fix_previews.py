"""Create reviewed code-fix previews.

Revision ID: 20261226_0005
Revises: 20261221_0004
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "20261226_0005"
down_revision = "20261221_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "code_fix_previews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("branch", sa.String(length=255), nullable=False),
        sa.Column("file_path", sa.String(length=1024), nullable=False),
        sa.Column("related_finding_title", sa.String(length=200), nullable=False),
        sa.Column("original_sha", sa.String(length=40), nullable=False),
        sa.Column("original_code", sa.Text(), nullable=False),
        sa.Column("suggested_code", sa.Text(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("diff", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("commit_sha", sa.String(length=40), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'stale')",
            name="ck_code_fix_previews_status",
        ),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_code_fix_previews_user_id",
        "code_fix_previews",
        ["user_id"],
    )
    op.create_index(
        "ix_code_fix_previews_repository_id",
        "code_fix_previews",
        ["repository_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_code_fix_previews_repository_id", table_name="code_fix_previews")
    op.drop_index("ix_code_fix_previews_user_id", table_name="code_fix_previews")
    op.drop_table("code_fix_previews")
