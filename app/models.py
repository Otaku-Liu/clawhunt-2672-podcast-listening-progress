"""ORM models for the podcast listening-progress module."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ListeningProgress(Base):
    """Per-user, per-episode playback position.

    Not an analytics source of truth: listening statistics are derived from
    playback events elsewhere. This table only powers "continue listening"
    and progress bars in list views.
    """

    __tablename__ = "listening_progress"
    __table_args__ = (
        UniqueConstraint("user_id", "episode_id", name="uq_listening_progress_user_episode"),
        Index("ix_listening_progress_user_last_played", "user_id", "last_played_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    episode_id: Mapped[str] = mapped_column(String(64), nullable=False)

    position_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Monotonic high-water mark: never decreases.
    max_position_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Stores the *client* playback timestamp of the newest accepted write
    # (max client_ts). Used to reject out-of-order writes.
    last_played_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
