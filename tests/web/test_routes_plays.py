"""Tests for the /plays web routes (local play-history query + sync job trigger)."""

import time
from datetime import UTC

import pytest

from spotfm import sqlite
from spotfm.web.jobs import JobStatus, get_job


def _seed_plays():
    from datetime import datetime, timedelta

    now = datetime.now(UTC)

    def _row(days_ago, track_id, name, artists):
        ts = now - timedelta(days=days_ago)
        return (track_id, ts.isoformat().replace("+00:00", "Z"), int(ts.timestamp() * 1000), name, artists)

    sqlite.execute_many(
        sqlite.DATABASE,
        "INSERT OR IGNORE INTO plays (track_id, played_at, played_at_ms, name, artists) VALUES (?, ?, ?, ?, ?)",
        [
            _row(1, "t1", "Song One", "Artist A"),
            _row(2, "t1", "Song One", "Artist A"),
            _row(1, "t2", "Song Two", "Artist B"),
        ],
    )


@pytest.mark.unit
def test_plays_form_shown_by_default(authed_client):
    resp = authed_client.get("/plays")
    assert resp.status_code == 200
    assert "Show plays" in resp.text
    assert "Sync plays now" in resp.text


@pytest.mark.unit
def test_plays_form_posts(authed_client):
    """The form must submit via POST — GET must never query with user params."""
    resp = authed_client.get("/plays")
    assert resp.status_code == 200
    assert 'method="post"' in resp.text


@pytest.mark.unit
def test_plays_query_returns_tracks_meeting_thresholds(authed_client):
    _seed_plays()
    resp = authed_client.post("/plays", data={"period": "90", "plays_minimum": "2", "period_minimum": "2"})
    assert resp.status_code == 200
    assert "Song One" in resp.text
    assert "Song Two" not in resp.text  # only 1 play


@pytest.mark.unit
def test_plays_query_respects_period(authed_client):
    _seed_plays()
    # 1-day window: neither track has 2 plays within it
    resp = authed_client.post("/plays", data={"period": "1", "plays_minimum": "2", "period_minimum": "2"})
    assert resp.status_code == 200
    assert "No plays found" in resp.text


@pytest.mark.unit
def test_newest_play_displayed_by_timestamp_not_text_sort(authed_client):
    """Mixed-precision timestamps: an imported second-precision "...00Z" must not be
    displayed as newer than a polled ms-precision "...00.500Z" play."""
    from spotfm.spotify.plays import _iso_to_ms

    sqlite.execute_many(
        sqlite.DATABASE,
        "INSERT OR IGNORE INTO plays (track_id, played_at, played_at_ms, name, artists) VALUES (?, ?, ?, ?, ?)",
        [
            ("t1", "2026-03-10T10:00:00Z", _iso_to_ms("2026-03-10T10:00:00Z"), "Imported", "A"),
            ("t2", "2026-03-10T10:00:00.500Z", _iso_to_ms("2026-03-10T10:00:00.500Z"), "Polled", "B"),
        ],
    )
    resp = authed_client.get("/plays")
    assert resp.status_code == 200
    assert "newest: 2026-03-10T10:00:00.500Z" in resp.text


@pytest.mark.unit
def test_sync_plays_job_spawns_and_stores(authed_client, app, monkeypatch):
    from unittest.mock import MagicMock

    mock_client = MagicMock()
    # the route passes sp_client.client to sync_plays
    mock_client.client.current_user_recently_played.return_value = {
        "items": [
            {
                "track": {"id": "t9", "type": "track", "name": "Fresh", "artists": [{"name": "New Artist"}]},
                "played_at": "2026-03-15T10:00:00.000Z",
            }
        ]
    }
    monkeypatch.setattr(app.state, "spotify_client", mock_client)
    resp = authed_client.post("/jobs/sync-plays", follow_redirects=False)
    assert resp.status_code == 302
    assert "/jobs/" in resp.headers["location"]
    job_id = resp.headers["location"].rsplit("/", 1)[-1]

    deadline = time.time() + 5
    while time.time() < deadline:
        job = get_job(job_id)
        if job and job.status in (JobStatus.DONE, JobStatus.FAILED):
            break
        time.sleep(0.05)
    job = get_job(job_id)
    assert job.status == JobStatus.DONE
    rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id, name, artists FROM plays")
    assert rows == [("t9", "Fresh", "New Artist")]


@pytest.mark.unit
def test_sync_plays_running_guard(authed_client, app, monkeypatch):
    from spotfm.web import jobs as jobs_module

    running = jobs_module.create_job("sync-plays")
    running.status = JobStatus.RUNNING
    resp = authed_client.post("/jobs/sync-plays", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == f"/jobs/{running.id}"
