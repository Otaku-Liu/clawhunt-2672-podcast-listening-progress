"""Acceptance criterion 1: out-of-order writes keep the later client_ts."""

from __future__ import annotations

from sqlalchemy import select

from app.models import ListeningProgress
from tests.conftest import FakeClock


def _row(db_factory, user_id: str, episode_id: str):
    with db_factory() as db:
        return db.execute(
            select(ListeningProgress).where(
                ListeningProgress.user_id == user_id,
                ListeningProgress.episode_id == episode_id,
            )
        ).scalar_one_or_none()


def test_out_of_order_write_keeps_later_client_ts(
    client, db_factory, member_headers, clock: FakeClock, integration_mode, sql_statements
):
    url = "/api/mini/podcast/episodes/ep-100/progress"

    newer = client.put(
        url,
        json={"position_sec": 300, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:30+00:00"},
        headers=member_headers,
    )
    assert newer.status_code == 200, newer.text
    assert newer.json()["applied"] is True

    # Advance past the throttle window so the stale write is actually evaluated.
    clock.advance(11)

    sql_statements.clear()
    stale = client.put(
        url,
        json={"position_sec": 120, "duration_sec": 1800, "client_ts": "2026-12-13T01:00:10+00:00"},
        headers=member_headers,
    )
    assert stale.status_code == 200, stale.text
    body = stale.json()
    assert body["applied"] is False
    assert body["reason"] == "stale_client_ts"
    # Response reflects the stored (newer) state.
    assert body["position_sec"] == 300
    assert body["max_position_sec"] == 300
    if integration_mode:
        assert any("FOR UPDATE" in sql.upper() for sql in sql_statements), "Expected PostgreSQL row lock"

    row = _row(db_factory, "user-001", "ep-100")
    assert row is not None
    assert row.position_sec == 300
    assert row.max_position_sec == 300
    assert row.last_played_at is not None
    assert row.last_played_at.replace(tzinfo=None).isoformat() == "2026-12-13T01:00:30"

    # A genuinely newer write is still accepted afterwards.
    clock.advance(11)
    latest = client.put(
        url,
        json={"position_sec": 420, "duration_sec": 1800, "client_ts": "2026-12-13T01:02:00+00:00"},
        headers=member_headers,
    )
    assert latest.status_code == 200
    assert latest.json()["applied"] is True
    row = _row(db_factory, "user-001", "ep-100")
    assert row.position_sec == 420
    assert row.last_played_at.replace(tzinfo=None).isoformat() == "2026-12-13T01:02:00"


def test_equal_client_ts_is_ignored(client, db_factory, member_headers, clock: FakeClock):
    url = "/api/mini/podcast/episodes/ep-101/progress"
    payload = {"position_sec": 90, "duration_sec": 600, "client_ts": "2026-12-13T00:00:00+00:00"}
    assert client.put(url, json=payload, headers=member_headers).status_code == 200

    clock.advance(11)
    duplicate = dict(payload, position_sec=95)
    resp = client.put(url, json=duplicate, headers=member_headers)
    assert resp.status_code == 200
    assert resp.json()["applied"] is False

    row = _row(db_factory, "user-001", "ep-101")
    assert row.position_sec == 90


def test_max_position_never_decreases_when_seeking_back(
    client, db_factory, member_headers, clock: FakeClock
):
    url = "/api/mini/podcast/episodes/ep-102/progress"
    client.put(
        url,
        json={"position_sec": 500, "duration_sec": 1800, "client_ts": "2026-12-13T00:10:00+00:00"},
        headers=member_headers,
    )
    clock.advance(11)
    seek_back = client.put(
        url,
        json={"position_sec": 30, "duration_sec": 1800, "client_ts": "2026-12-13T00:11:00+00:00"},
        headers=member_headers,
    )
    assert seek_back.status_code == 200
    body = seek_back.json()
    assert body["applied"] is True
    assert body["position_sec"] == 30
    assert body["max_position_sec"] == 500

    row = _row(db_factory, "user-001", "ep-102")
    assert row.position_sec == 30
    assert row.max_position_sec == 500
