import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.base import Base


class GitHubOAuthTransaction(Base):
    __tablename__ = "github_oauth_transactions"
    __table_args__ = (
        UniqueConstraint(
            "state_jti_hash",
            name="uq_github_oauth_transactions_state_jti_hash",
        ),
        UniqueConstraint(
            "handoff_code_hash",
            name="uq_github_oauth_transactions_handoff_code_hash",
        ),
        Index(
            "ix_github_oauth_transactions_user_purpose",
            "user_id",
            "purpose",
        ),
        Index(
            "ix_github_oauth_transactions_state_expires_at",
            "state_expires_at",
        ),
        Index(
            "ix_github_oauth_transactions_handoff_expires_at",
            "handoff_expires_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    state_jti_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    state_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    state_consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handoff_code_hash: Mapped[str | None] = mapped_column(
        String(64),
    )
    handoff_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handoff_redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    github_login: Mapped[str | None] = mapped_column(String(100))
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

    user: Mapped["User"] = relationship()
