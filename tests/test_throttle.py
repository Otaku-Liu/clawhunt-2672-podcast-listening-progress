"""Acceptance criterion 2: 10s throttle -> 202 and no DB mutation."""

from __future__ import annotations

from sqlalchemy import func, select

from app.models import ListeningProgress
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
    client, db_factory, member_headers, clock: FakeClock
):
    first = client.put(
        URL,
        json={"position_sec": 60, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:00+00:00"},
        headers=member_headers,
    )
    assert first.status_code == 200, first.text
    assert _count(db_factory) == 1
    before = _row(db_factory)
    snapshot = (
        before.position_sec,
        before.max_position_sec,
        before.completed,
        before.last_played_at,
        before.updated_at,
    )

    clock.advance(3)  # still inside the 10s window
    second = client.put(
        URL,
        json={"position_sec": 600, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:03+00:00"},
        headers=member_headers,
    )
    assert second.status_code == 202, second.text
    assert second.json()["reason"] == "rate_limited"
    assert second.json()["persisted"] is False
    assert second.headers["Retry-After"] == "10"
    assert _count(db_factory) == 1

    after = _row(db_factory)
    assert (
        after.position_sec,
        after.max_position_sec,
        after.completed,
        after.last_played_at,
        after.updated_at,
    ) == snapshot

    # Exactly at the window boundary the write is accepted again.
    clock.advance(8)  # total 11s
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
