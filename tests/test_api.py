"""Batch progress, recent history, guest behaviour and validation."""

from __future__ import annotations

from tests.conftest import FakeClock


def _put(client, headers, episode_id, position, duration, ts, clock: FakeClock | None = None):
    if clock is not None:
        clock.advance(11)
    return client.put(
        f"/api/mini/podcast/episodes/{episode_id}/progress",
        json={"position_sec": position, "duration_sec": duration, "client_ts": ts},
        headers=headers,
    )


def test_batch_progress_preserves_request_order(client, member_headers, clock):
    _put(client, member_headers, "ep-a", 100, 900, "2026-12-13T07:00:00+00:00")
    clock.advance(11)
    _put(client, member_headers, "ep-b", 450, 900, "2026-12-13T07:00:11+00:00")
    clock.advance(11)
    _put(client, member_headers, "ep-c", 900, 900, "2026-12-13T07:00:22+00:00")

    resp = client.get(
        "/api/mini/podcast/progress",
        params={"episode_ids": "ep-c,ep-a,unknown,ep-b"},
        headers=member_headers,
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [i["episode_id"] for i in items] == ["ep-c", "ep-a", "ep-b"]
    assert items[0]["completed"] is True
    assert items[1]["position_sec"] == 100


def test_batch_limit_is_30(client, member_headers):
    ok = ",".join(f"ep-{i}" for i in range(30))
    assert client.get(
        "/api/mini/podcast/progress", params={"episode_ids": ok}, headers=member_headers
    ).status_code == 200

    too_many = ",".join(f"ep-{i}" for i in range(31))
    assert client.get(
        "/api/mini/podcast/progress", params={"episode_ids": too_many}, headers=member_headers
    ).status_code == 422

    assert client.get(
        "/api/mini/podcast/progress", params={"episode_ids": ""}, headers=member_headers
    ).status_code == 422


def test_history_returns_latest_20(client, member_headers, clock):
    for i in range(25):
        clock.advance(11)
        resp = _put(
            client,
            member_headers,
            f"ep-h{i:02d}",
            10 + i,
            900,
            f"2026-12-12T10:{i:02d}:00+00:00",
        )
        assert resp.status_code == 200, resp.text

    history = client.get("/api/mini/podcast/history", headers=member_headers)
    assert history.status_code == 200
    body = history.json()
    assert body["count"] == 20
    assert len(body["items"]) == 20
    # Newest client_ts first.
    assert body["items"][0]["episode_id"] == "ep-h24"
    assert body["items"][-1]["episode_id"] == "ep-h05"


def test_history_is_per_user(client, member_headers, clock):
    _put(client, member_headers, "ep-mine", 10, 900, "2026-12-13T08:00:00+00:00")
    other = {"X-User-Id": "user-999"}
    assert client.get("/api/mini/podcast/history", headers=other).json()["count"] == 0
    assert client.get("/api/mini/podcast/history", headers=member_headers).json()["count"] == 1


def test_guest_writes_are_not_persisted(client, db_factory, clock):
    from sqlalchemy import func, select

    from app.models import ListeningProgress

    resp = client.put(
        "/api/mini/podcast/episodes/ep-guest/progress",
        json={"position_sec": 120, "duration_sec": 600, "client_ts": "2026-12-13T09:00:00+00:00"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["persisted"] is False
    assert body["applied"] is False
    assert body["reason"] == "guest"

    with db_factory() as db:
        assert db.execute(select(func.count()).select_from(ListeningProgress)).scalar_one() == 0

    assert client.get(
        "/api/mini/podcast/progress", params={"episode_ids": "ep-guest"}
    ).json()["items"] == []
    assert client.get("/api/mini/podcast/history").json()["count"] == 0


def test_invalid_payloads_rejected(client, member_headers):
    url = "/api/mini/podcast/episodes/ep-x/progress"
    assert client.put(
        url,
        json={"position_sec": -1, "duration_sec": 600, "client_ts": "2026-12-13T00:00:00+00:00"},
        headers=member_headers,
    ).status_code == 422
    assert client.put(
        url,
        json={"position_sec": 1, "duration_sec": 0, "client_ts": "2026-12-13T00:00:00+00:00"},
        headers=member_headers,
    ).status_code == 422
    # Naive timestamp is ambiguous across devices -> reject.
    assert client.put(
        url,
        json={"position_sec": 1, "duration_sec": 600, "client_ts": "2026-12-13T00:00:00"},
        headers=member_headers,
    ).status_code == 422


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}
