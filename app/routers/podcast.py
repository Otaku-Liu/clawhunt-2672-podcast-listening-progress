"""Podcast listening-progress endpoints."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import Principal, get_principal
from ..config import settings
from ..db import get_db
from ..models import ListeningProgress, utcnow
from ..rate_limit import limiter_key
from ..schemas import (
    HistoryResponse,
    ProgressBatch,
    ProgressItem,
    ProgressWrite,
    ProgressWriteResult,
)

router = APIRouter(prefix="/api/mini/podcast", tags=["podcast"])

COMPLETION_RATIO_NUM = 9
COMPLETION_RATIO_DEN = 10


def _as_utc(value: datetime) -> datetime:
    """Normalise to UTC; SQLite returns naive datetimes."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _to_item(row: ListeningProgress) -> ProgressItem:
    return ProgressItem(
        episode_id=row.episode_id,
        position_sec=row.position_sec,
        max_position_sec=row.max_position_sec,
        completed=row.completed,
        completed_at=_as_utc(row.completed_at) if row.completed_at else None,
        last_played_at=_as_utc(row.last_played_at) if row.last_played_at else None,
    )


def _to_result(row: ListeningProgress, *, applied: bool, reason: str | None = None) -> ProgressWriteResult:
    return ProgressWriteResult(
        episode_id=row.episode_id,
        applied=applied,
        reason=reason,
        position_sec=row.position_sec,
        max_position_sec=row.max_position_sec,
        completed=row.completed,
        completed_at=_as_utc(row.completed_at) if row.completed_at else None,
        last_played_at=_as_utc(row.last_played_at) if row.last_played_at else None,
    )


def _load(db: Session, user_id: str, episode_id: str, *, lock: bool) -> ListeningProgress | None:
    stmt = select(ListeningProgress).where(
        ListeningProgress.user_id == user_id,
        ListeningProgress.episode_id == episode_id,
        ListeningProgress.deleted_at.is_(None),
    )
    if lock and db.bind is not None and db.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _apply(
    row: ListeningProgress | None,
    payload: ProgressWrite,
    principal: Principal,
    episode_id: str,
) -> ListeningProgress:
    client_ts = _as_utc(payload.client_ts)
    threshold_hit = payload.position_sec * COMPLETION_RATIO_DEN >= payload.duration_sec * COMPLETION_RATIO_NUM
    now = utcnow()

    if row is None:
        row = ListeningProgress(
            org_id=principal.org_id,
            site_id=principal.site_id,
            user_id=principal.user_id or "",
            episode_id=episode_id,
            created_by=principal.user_id or "",
            position_sec=payload.position_sec,
            max_position_sec=payload.position_sec,
            completed=False,
            last_played_at=client_ts,
        )

    row.position_sec = payload.position_sec
    row.max_position_sec = max(row.max_position_sec, payload.position_sec)
    if not row.completed and (threshold_hit or payload.ended):
        row.completed = True
        row.completed_at = now
    if row.last_played_at is None or client_ts > _as_utc(row.last_played_at):
        row.last_played_at = client_ts
    row.updated_at = now
    return row


@router.put(
    "/episodes/{episode_id}/progress",
    response_model=ProgressWriteResult,
    responses={202: {"description": "Throttled: accepted but not persisted"}},
)
def put_progress(
    episode_id: str,
    payload: ProgressWrite,
    request: Request,
    response: Response,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if principal.is_guest:
        # Guests are never persisted.
        return ProgressWriteResult(
            episode_id=episode_id, applied=False, persisted=False, reason="guest"
        )

    limiter = request.app.state.rate_limiter
    if not limiter.hit(limiter_key(principal.user_id, episode_id), settings.rate_limit_seconds):
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "episode_id": episode_id,
                "applied": False,
                "persisted": False,
                "reason": "rate_limited",
            },
            headers={"Retry-After": str(settings.rate_limit_seconds)},
        )

    client_ts = _as_utc(payload.client_ts)
    for attempt in range(2):
        row = _load(db, principal.user_id, episode_id, lock=True)
        if row is not None and row.last_played_at is not None:
            if client_ts <= _as_utc(row.last_played_at):
                # Out-of-order (stale) write: ignore completely.
                return _to_result(row, applied=False, reason="stale_client_ts")

        row = _apply(row, payload, principal, episode_id)
        if row.id is None:
            db.add(row)
        try:
            db.commit()
            break
        except IntegrityError:
            # Concurrent first write for the same (user, episode): retry as update.
            db.rollback()
            if attempt == 1:
                raise
    db.refresh(row)
    return _to_result(row, applied=True)


def _parse_episode_ids(raw: str) -> list[str]:
    ids: list[str] = []
    for chunk in raw.split(","):
        value = chunk.strip()
        if not value:
            continue
        if len(value) > 64:
            raise HTTPException(status_code=422, detail="episode_id too long")
        if value not in ids:
            ids.append(value)
    if not ids:
        raise HTTPException(status_code=422, detail="episode_ids is required")
    if len(ids) > settings.batch_limit:
        raise HTTPException(
            status_code=422,
            detail=f"at most {settings.batch_limit} episode_ids per request",
        )
    return ids


@router.get("/progress", response_model=ProgressBatch)
def get_progress(
    episode_ids: str = Query(..., description="Comma separated, max 30"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    ids = _parse_episode_ids(episode_ids)
    if principal.is_guest:
        return ProgressBatch(items=[])

    rows = db.execute(
        select(ListeningProgress).where(
            ListeningProgress.user_id == principal.user_id,
            ListeningProgress.episode_id.in_(ids),
            ListeningProgress.deleted_at.is_(None),
        )
    ).scalars().all()
    by_episode = {row.episode_id: row for row in rows}
    # Preserve the caller's ordering; unknown episodes are simply omitted.
    return ProgressBatch(
        items=[_to_item(by_episode[eid]) for eid in ids if eid in by_episode]
    )


@router.get("/history", response_model=HistoryResponse)
def get_history(
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    if principal.is_guest:
        return HistoryResponse(items=[], count=0)

    rows = db.execute(
        select(ListeningProgress)
        .where(
            ListeningProgress.user_id == principal.user_id,
            ListeningProgress.deleted_at.is_(None),
        )
        .order_by(ListeningProgress.last_played_at.desc())
        .limit(settings.history_limit)
    ).scalars().all()
    items = [_to_item(row) for row in rows]
    return HistoryResponse(items=items, count=len(items))
