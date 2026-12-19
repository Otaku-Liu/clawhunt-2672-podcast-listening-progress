"""Acceptance criterion 2: 10s throttle -> 202 and no DB mutation."""

from __future__ import annotations

from sqlalchemy import func, select

from app.models import ListeningProgress
from app.rate_limit import limiter_key
from tests.conftest import FakeClock

URL = "/api/mini/podcast/episodes/ep-200/progress"


def _count(db_factory) -> int:
    with db_factory() as db:
        return db.execute(select(func.count()).select_from(ListeningProgress)).scalar_one()


def _row(db_factory):
    with db_factory() as db:
        return db.execute(
            select(ListeningProgress).where(ListeningProgress.episode_id == "ep-200")
        ).scalar_one()


def test_second_write_within_window_returns_202_without_mutation(
    client, db_factory, member_headers, clock: FakeClock, redis_service, sql_statements
):
    first = client.put(
        URL,
        json={"position_sec": 60, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:00+00:00"},
        headers=member_headers,
    )
    assert first.status_code == 200, first.text
    assert _count(db_factory) == 1
    before = _row(db_factory)
    snapshot = {col.name: getattr(before, col.name) for col in ListeningProgress.__table__.columns}
    key = limiter_key(member_headers["X-User-Id"], "ep-200")
    if redis_service is not None:
        assert redis_service.get(key) == "1"
        assert 0 < redis_service.pttl(key) <= 10_000

    clock.advance(3)  # still inside the 10s window
    sql_statements.clear()
    second = client.put(
        URL,
        json={"position_sec": 600, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:03+00:00"},
        headers=member_headers,
    )
    assert second.status_code == 202, second.text
    assert second.json()["reason"] == "rate_limited"
    assert second.json()["persisted"] is False
    assert second.headers["Retry-After"] == "10"
    assert not sql_statements, "Throttled request must not execute SQL"
    assert _count(db_factory) == 1

    after = _row(db_factory)
    assert {col.name: getattr(after, col.name) for col in ListeningProgress.__table__.columns} == snapshot

    # After the actual 10-second window the write is accepted again.
    clock.advance(8)  # total 11s
    if redis_service is not None:
        assert redis_service.exists(key) == 0
    third = client.put(
        URL,
        json={"position_sec": 640, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:11+00:00"},
        headers=member_headers,
    )
    assert third.status_code == 200, third.text
    assert third.json()["applied"] is True
    assert _row(db_factory).position_sec == 640


def test_throttle_is_scoped_per_episode_and_user(client, member_headers, clock: FakeClock):
    payload = {"position_sec": 10, "duration_sec": 600, "client_ts": "2026-12-13T02:00:00+00:00"}
    assert client.put(
        "/api/mini/podcast/episodes/ep-201/progress", json=payload, headers=member_headers
    ).status_code == 200
    # Different episode -> new window, accepted.
    assert client.put(
        "/api/mini/podcast/episodes/ep-202/progress", json=payload, headers=member_headers
    ).status_code == 200
    # Different user, same episode -> new window, accepted.
    other = dict(member_headers, **{"X-User-Id": "user-002"})
    assert client.put(
        "/api/mini/podcast/episodes/ep-201/progress", json=payload, headers=other
    ).status_code == 200
    # Same user + episode -> throttled.
    assert client.put(
        "/api/mini/podcast/episodes/ep-201/progress", json=payload, headers=member_headers
    ).status_code == 202
