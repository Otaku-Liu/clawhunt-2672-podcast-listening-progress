"""Acceptance criterion 3: completed flips at 90% of duration."""

from __future__ import annotations

from sqlalchemy import select

from app.models import ListeningProgress
from tests.conftest import FakeClock


def _row(db_factory):
    with db_factory() as db:
        return db.execute(select(ListeningProgress)).scalar_one()


def test_completed_at_90_percent(client, db_factory, member_headers, clock: FakeClock):
    url = "/api/mini/podcast/episodes/ep-300/progress"

    below = client.put(
        url,
        json={"position_sec": 899, "duration_sec": 1000, "client_ts": "2026-12-13T03:00:00+00:00"},
        headers=member_headers,
    )
    assert below.status_code == 200
    assert below.json()["completed"] is False
    assert _row(db_factory).completed is False

    clock.advance(11)
    at_threshold = client.put(
        url,
        json={"position_sec": 900, "duration_sec": 1000, "client_ts": "2026-12-13T03:00:11+00:00"},
        headers=member_headers,
    )
    assert at_threshold.status_code == 200
    body = at_threshold.json()
    assert body["completed"] is True
    assert body["completed_at"] is not None

    row = _row(db_factory)
    assert row.completed is True
    assert row.completed_at is not None


def test_ended_flag_completes_before_threshold(client, db_factory, member_headers):
    resp = client.put(
        "/api/mini/podcast/episodes/ep-301/progress",
        json={
            "position_sec": 60,
            "duration_sec": 1800,
            "client_ts": "2026-12-13T04:00:00+00:00",
            "ended": True,
        },
        headers=member_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["completed"] is True
    assert _row(db_factory).completed is True


def test_completed_is_sticky(client, db_factory, member_headers, clock: FakeClock):
    url = "/api/mini/podcast/episodes/ep-302/progress"
    client.put(
        url,
        json={"position_sec": 950, "duration_sec": 1000, "client_ts": "2026-12-13T05:00:00+00:00"},
        headers=member_headers,
    )
    clock.advance(11)
    rewind = client.put(
        url,
        json={"position_sec": 100, "duration_sec": 1000, "client_ts": "2026-12-13T05:00:11+00:00"},
        headers=member_headers,
    )
    assert rewind.status_code == 200
    body = rewind.json()
    assert body["completed"] is True
    assert _row(db_factory).completed is True


def test_completion_boundary_rounding(client, member_headers):
    # 90% of an odd duration must not be rounded down: 89.1 -> at least 891s.
    resp = client.put(
        "/api/mini/podcast/episodes/ep-303/progress",
        json={"position_sec": 891, "duration_sec": 990, "client_ts": "2026-12-13T06:00:00+00:00"},
        headers=member_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["completed"] is True
