"""Request/response schemas for the listening-progress API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class ProgressWrite(BaseModel):
    position_sec: int = Field(ge=0)
    duration_sec: int = Field(gt=0)
    client_ts: datetime
    # Optional: native players signal end-of-media explicitly; when true the
    # record is marked completed regardless of the 90% threshold.
    ended: bool = False

    @field_validator("client_ts")
    @classmethod
    def _require_tz(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("client_ts must include a timezone offset")
        return value


class ProgressItem(BaseModel):
    episode_id: str
    position_sec: int
    max_position_sec: int
    completed: bool
    completed_at: datetime | None = None
    last_played_at: datetime | None = None


class ProgressWriteResult(BaseModel):
    episode_id: str
    applied: bool
    persisted: bool = True
    reason: str | None = None
    position_sec: int | None = None
    max_position_sec: int | None = None
    completed: bool | None = None
    completed_at: datetime | None = None
    last_played_at: datetime | None = None


class ProgressBatch(BaseModel):
    items: list[ProgressItem]


class HistoryResponse(BaseModel):
    items: list[ProgressItem]
    count: int
