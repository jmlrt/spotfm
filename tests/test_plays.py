"""Unit tests for spotfm.spotify.plays (listening history from Spotify recently-played)."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from spotfm import sqlite, utils
from spotfm.spotify import plays


def _ms(iso):
    return plays._iso_to_ms(iso)


def _now_ms():
    return int(datetime.now(UTC).timestamp() * 1000)


def _days_ago_ms(days, hours=0):
    return int((datetime.now(UTC) - timedelta(days=days, hours=hours)).timestamp() * 1000)


def _insert_play(track_id, played_at, name="Song", artists="Artist", played_at_ms=None):
    sqlite.execute_many(
        sqlite.DATABASE,
        "INSERT OR IGNORE INTO plays (track_id, played_at, played_at_ms, name, artists) VALUES (?, ?, ?, ?, ?)",
        [(track_id, played_at, played_at_ms if played_at_ms is not None else _ms(played_at), name, artists)],
    )


def _insert_playlist(playlist_id, name):
    sqlite.execute_many(
        sqlite.DATABASE,
        "INSERT OR IGNORE INTO playlists (id, name, owner, updated_at) VALUES (?, ?, ?, ?)",
        [(playlist_id, name, "owner", "2026-01-01T00:00:00Z")],
    )


def _link_track_to_playlist(playlist_id, track_id):
    sqlite.execute_many(
        sqlite.DATABASE,
        "INSERT OR IGNORE INTO playlists_tracks (playlist_id, track_id, added_at) VALUES (?, ?, ?)",
        [(playlist_id, track_id, "2026-01-01T00:00:00Z")],
    )


def _recently_played_item(track_id, played_at, name="Song", artists=None, track_type="track", linked_from=None):
    track = {
        "id": track_id,
        "type": track_type,
        "name": name,
        "artists": [{"name": a} for a in (artists or ["Artist"])],
    }
    if linked_from:
        track["linked_from"] = {"id": linked_from}
    return {"track": track, "played_at": played_at}


@pytest.fixture
def db(temp_database, monkeypatch):
    # Patch utils.DATABASE and make sure sqlite.DATABASE delegates to it via module
    # __getattr__: other test modules monkeypatch sqlite.DATABASE directly, which leaves
    # a stale real module attribute behind that would shadow the delegation.
    monkeypatch.setattr(utils, "DATABASE", temp_database)
    had_real_attr = "DATABASE" in vars(sqlite)
    old_real_attr = vars(sqlite).get("DATABASE")
    vars(sqlite).pop("DATABASE", None)
    sqlite.close_db_connection()
    sqlite._reset_migration_state_for_tests()
    # Trigger migration so the plays table exists
    sqlite.get_db_connection(sqlite.DATABASE)
    yield temp_database
    sqlite.close_db_connection()
    sqlite._reset_migration_state_for_tests()
    if had_real_attr:
        vars(sqlite)["DATABASE"] = old_real_attr


@pytest.mark.unit
class TestSyncPlays:
    def test_first_poll_without_cursor_stores_plays(self, db):
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [
                _recently_played_item("t1", "2026-03-10T10:00:00.000Z", name="One", artists=["A1", "A2"]),
                _recently_played_item("t2", "2026-03-10T09:00:00.000Z", name="Two"),
            ]
        }
        inserted = plays.sync_plays(client)
        assert inserted == 2
        client.current_user_recently_played.assert_called_once_with(limit=plays.PLAYS_PAGE_SIZE)
        rows = sqlite.query_db_select(
            sqlite.DATABASE, "SELECT track_id, name, artists, played_at_ms FROM plays ORDER BY played_at_ms"
        )
        assert rows == [
            ("t2", "Two", "Artist", _ms("2026-03-10T09:00:00.000Z")),
            ("t1", "One", "A1, A2", _ms("2026-03-10T10:00:00.000Z")),
        ]

    def test_incremental_poll_uses_newest_stored_play_as_cursor_and_dedupes(self, db):
        _insert_play("t1", "2026-03-10T10:00:00.000Z")
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [
                # Overlap with the stored play: deduped by PK
                _recently_played_item("t1", "2026-03-10T10:00:00.000Z"),
                _recently_played_item("t2", "2026-03-10T11:00:00.000Z"),
            ]
        }
        inserted = plays.sync_plays(client)
        assert inserted == 1
        client.current_user_recently_played.assert_called_once_with(
            limit=plays.PLAYS_PAGE_SIZE, after=_ms("2026-03-10T10:00:00.000Z")
        )
        count = sqlite.query_db_select(sqlite.DATABASE, "SELECT COUNT(*) FROM plays")[0][0]
        assert count == 2

    def test_skips_episodes_and_unavailable_tracks(self, db):
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [
                {"track": None, "played_at": "2026-03-10T10:00:00.000Z"},  # unavailable
                _recently_played_item("ep1", "2026-03-10T10:30:00.000Z", track_type="episode"),
                _recently_played_item("t1", "2026-03-10T11:00:00.000Z"),
            ]
        }
        inserted = plays.sync_plays(client)
        assert inserted == 1
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id FROM plays")
        assert rows == [("t1",)]

    def test_relinked_track_stored_under_original_id(self, db):
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [_recently_played_item("t_new", "2026-03-10T10:00:00.000Z", linked_from="t_old")]
        }
        plays.sync_plays(client)
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id FROM plays")
        assert rows == [("t_old",)]

    def test_empty_response(self, db):
        client = MagicMock()
        client.current_user_recently_played.return_value = {"items": []}
        assert plays.sync_plays(client) == 0

    def test_poll_preserves_millisecond_precision(self, db):
        """played_at_ms keeps full ms precision: it drives feed ordering and the `after` cursor."""
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [_recently_played_item("t1", "2026-03-10T10:00:00.500Z")]
        }
        inserted = plays.sync_plays(client)
        assert inserted == 1
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT played_at, played_at_ms FROM plays")
        assert rows == [("2026-03-10T10:00:00.500Z", _ms("2026-03-10T10:00:00.500Z"))]

    def test_poll_dedupes_same_listen_imported_at_second_precision(self, db, tmp_path):
        """A polled play with ms precision must not double-count the same listen already
        imported at second precision (Extended Streaming History has no sub-second ts)."""
        export = tmp_path / "export.json"
        export.write_text(
            json.dumps(
                [
                    {
                        "ts": "2026-03-10T10:00:00Z",
                        "spotify_track_uri": "spotify:track:t1",
                        "master_metadata_track_name": "S",
                        "master_metadata_album_artist_name": "A",
                        "ms_played": 180000,
                    }
                ]
            ),
            encoding="utf-8",
        )
        plays.import_history(export)
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [_recently_played_item("t1", "2026-03-10T10:00:00.500Z")]
        }
        inserted = plays.sync_plays(client)
        assert inserted == 0  # same listen, different API precision -> same-second dedupe
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT played_at_ms FROM plays")
        assert rows == [(_ms("2026-03-10T10:00:00Z"),)]


@pytest.mark.unit
class TestRecentPlays:
    def test_counts_period_and_total_with_thresholds(self, db):
        recent = "2026-03-14T10:00:00.000Z"
        old = (datetime.now(UTC) - timedelta(days=100)).isoformat().replace("+00:00", "Z")
        # t1: 2 plays in period, 3 total -> included with defaults (period 90, min 2/2)
        _insert_play("t1", recent, name="InWindow", played_at_ms=_days_ago_ms(1))
        _insert_play("t1", recent, name="InWindow", played_at_ms=_days_ago_ms(2))
        _insert_play("t1", old, name="InWindow", played_at_ms=_days_ago_ms(100))
        # t2: 2 plays but both outside the window -> excluded by period_minimum
        _insert_play("t2", old, name="OldOnly", played_at_ms=_days_ago_ms(95))
        _insert_play("t2", old, name="OldOnly", played_at_ms=_days_ago_ms(100))
        # t3: only 1 play -> excluded by plays_minimum
        _insert_play("t3", recent, name="Once", played_at_ms=_days_ago_ms(1))

        results = plays.recent_plays(period=90, plays_minimum=2, period_minimum=2)
        assert len(results) == 1
        r = results[0]
        assert r["title"] == "InWindow"
        assert r["artist"] == "Artist"
        assert r["period_plays"] == 2
        assert r["total_plays"] == 3
        assert r["url"] == "https://open.spotify.com/track/t1"

    def test_period_minimum_none_disables_period_filter(self, db):
        old = (datetime.now(UTC) - timedelta(days=200)).isoformat().replace("+00:00", "Z")
        _insert_play("t1", old, played_at_ms=_days_ago_ms(200))
        _insert_play("t1", old, played_at_ms=_days_ago_ms(201))
        results = plays.recent_plays(period=90, plays_minimum=2, period_minimum=None)
        assert len(results) == 1
        assert results[0]["period_plays"] == 0
        assert results[0]["total_plays"] == 2

    def test_ordering_by_period_plays_desc(self, db):
        for i in range(3):
            _insert_play("t_many", "2026-03-14T10:00:00.000Z", name="Many", played_at_ms=_days_ago_ms(1, i))
        _insert_play("t_few", "2026-03-14T10:00:00.000Z", name="Few", played_at_ms=_days_ago_ms(1))
        _insert_play("t_few", "2026-03-14T10:00:00.000Z", name="Few", played_at_ms=_days_ago_ms(2))
        results = plays.recent_plays(period=90, plays_minimum=2, period_minimum=1)
        assert [r["title"] for r in results] == ["Many", "Few"]

    def test_empty_table_returns_empty_list(self, db):
        assert plays.recent_plays() == []

    def test_playlist_id_filters_to_member_tracks(self, db):
        recent = "2026-03-14T10:00:00.000Z"
        for tid, name in (("t1", "InP1"), ("t2", "InP2")):
            _insert_play(tid, recent, name=name, played_at_ms=_days_ago_ms(1))
            _insert_play(tid, recent, name=name, played_at_ms=_days_ago_ms(2))
        _insert_playlist("p1", "Playlist One")
        _insert_playlist("p2", "Playlist Two")
        _link_track_to_playlist("p1", "t1")
        _link_track_to_playlist("p2", "t2")

        results = plays.recent_plays(playlist_id="p1")
        assert [r["title"] for r in results] == ["InP1"]
        assert results[0]["id"] == "t1"
        assert [r["title"] for r in plays.recent_plays(playlist_id="p2")] == ["InP2"]
        assert [r["title"] for r in plays.recent_plays(playlist_id=None)] == ["InP1", "InP2"]
        assert plays.recent_plays(playlist_id="unknown") == []

    @pytest.mark.parametrize("period", [0, -5, plays.MAX_PERIOD_DAYS + 1, 1_000_000_000, 2.5, "90"])
    def test_invalid_period_rejected(self, db, period):
        """period=0 or huge values must raise ValueError, not overflow timedelta (HTTP 500 in web)."""
        with pytest.raises(ValueError, match="period must be a whole number of days"):
            plays.recent_plays(period=period)


@pytest.mark.unit
class TestTrackPlaylistNames:
    def test_maps_tracks_to_sorted_playlist_names(self, db):
        _insert_playlist("p1", "b-list")
        _insert_playlist("p2", "A-list")
        _insert_playlist("p3", "C-list")
        _link_track_to_playlist("p1", "t1")
        _link_track_to_playlist("p2", "t1")
        _link_track_to_playlist("p3", "t2")

        # Case-insensitive name ordering; t3 is in no playlist -> absent from the map
        assert plays.track_playlist_names(["t1", "t2", "t3"]) == {"t1": ["A-list", "b-list"], "t2": ["C-list"]}

    def test_empty_input_returns_empty_dict(self, db):
        assert plays.track_playlist_names([]) == {}

    def test_duplicate_and_unknown_ids(self, db):
        _insert_playlist("p1", "Only")
        _link_track_to_playlist("p1", "t1")
        assert plays.track_playlist_names(["t1", "t1", "ghost"]) == {"t1": ["Only"]}


@pytest.mark.unit
class TestPlayFeed:
    def test_returns_plays_newest_first_with_url(self, db):
        _insert_play("t1", "2026-03-10T10:00:00.000Z", name="Old", played_at_ms=_days_ago_ms(3))
        _insert_play("t2", "2026-03-12T10:00:00.000Z", name="New", artists="Artist B", played_at_ms=_days_ago_ms(1))
        feed = plays.play_feed(window="all")
        assert [p["title"] for p in feed["plays"]] == ["New", "Old"]
        assert feed["plays"][0]["artist"] == "Artist B"
        assert feed["plays"][0]["url"] == "https://open.spotify.com/track/t2"
        assert feed["total"] == 2
        assert feed["total_pages"] == 1
        assert feed["page"] == 1

    def test_window_filters_by_age(self, db):
        _insert_play("t1", "2026-03-14T10:00:00.000Z", name="D1", played_at_ms=_days_ago_ms(1))
        _insert_play("t2", "2026-03-10T10:00:00.000Z", name="D10", played_at_ms=_days_ago_ms(10))
        _insert_play("t3", "2026-02-10T10:00:00.000Z", name="D40", played_at_ms=_days_ago_ms(40))
        _insert_play("t4", "2025-12-10T10:00:00.000Z", name="D100", played_at_ms=_days_ago_ms(100))

        assert [p["title"] for p in plays.play_feed(window="7")["plays"]] == ["D1"]
        assert [p["title"] for p in plays.play_feed(window="30")["plays"]] == ["D1", "D10"]
        assert [p["title"] for p in plays.play_feed(window="90")["plays"]] == ["D1", "D10", "D40"]
        assert [p["title"] for p in plays.play_feed(window="all")["plays"]] == ["D1", "D10", "D40", "D100"]

    def test_subsecond_ordering_across_precisions(self, db):
        """Mixed-precision timestamps order by played_at_ms: a polled play at .500 sorts
        after an imported play in the same second, not by track ID or text sort."""
        base = _ms("2026-03-10T10:00:00Z")
        _insert_play("t1", "2026-03-10T10:00:00.000Z", name="Imported", played_at_ms=base)
        _insert_play("t2", "2026-03-10T10:00:00.500Z", name="Polled", played_at_ms=base + 500)
        feed = plays.play_feed(window="all")
        assert [p["title"] for p in feed["plays"]] == ["Polled", "Imported"]

    def test_invalid_window_raises(self, db):
        with pytest.raises(ValueError, match="Invalid window"):
            plays.play_feed(window="bogus")

    def test_pagination_slices_and_clamps_page(self, db):
        for i in range(1, 6):
            _insert_play(f"t{i}", "2026-03-14T10:00:00.000Z", name=f"P{i}", played_at_ms=_days_ago_ms(i))
        feed = plays.play_feed(window="all", page=1, page_size=2)
        assert feed["total"] == 5
        assert feed["total_pages"] == 3
        assert [p["title"] for p in feed["plays"]] == ["P1", "P2"]
        # Page beyond the end clamps to the last page
        feed = plays.play_feed(window="all", page=99, page_size=2)
        assert feed["page"] == 3
        assert [p["title"] for p in feed["plays"]] == ["P5"]

    def test_empty_table(self, db):
        feed = plays.play_feed()
        assert feed["plays"] == []
        assert feed["total"] == 0
        assert feed["total_pages"] == 1
        assert feed["page"] == 1


@pytest.mark.unit
class TestImportHistory:
    def _write_export(self, path, entries):
        path.write_text(json.dumps(entries), encoding="utf-8")

    def test_imports_extended_format_entries(self, db, tmp_path):
        export = tmp_path / "endsong_0.json"
        self._write_export(
            export,
            [
                {
                    "ts": "2026-01-05T20:00:00Z",
                    "spotify_track_uri": "spotify:track:abc123",
                    "master_metadata_track_name": "Imported Song",
                    "master_metadata_album_artist_name": "Imported Artist",
                    "ms_played": 180000,
                },
                {"ts": "2026-01-05T21:00:00Z", "episode_name": "Podcast"},  # no track URI -> skipped
            ],
        )
        total = plays.import_history(export)
        assert total == 1
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id, name, artists, played_at FROM plays")
        assert rows == [("abc123", "Imported Song", "Imported Artist", "2026-01-05T20:00:00Z")]

    def test_import_directory_and_dedupe_on_rerun(self, db, tmp_path):
        self._write_export(
            tmp_path / "a.json",
            [
                {
                    "ts": "2026-01-05T20:00:00Z",
                    "spotify_track_uri": "spotify:track:t1",
                    "master_metadata_track_name": "S",
                    "master_metadata_album_artist_name": "A",
                }
            ],
        )
        self._write_export(
            tmp_path / "b.json",
            [
                {
                    "ts": "2026-01-06T20:00:00Z",
                    "spotify_track_uri": "spotify:track:t2",
                    "master_metadata_track_name": "S2",
                    "master_metadata_album_artist_name": "A2",
                }
            ],
        )
        assert plays.import_history(tmp_path) == 2
        # Re-import plus one overlapping file: PK dedupes
        assert plays.import_history(tmp_path) == 2
        count = sqlite.query_db_select(sqlite.DATABASE, "SELECT COUNT(*) FROM plays")[0][0]
        assert count == 2

    def test_zero_duration_entries_are_skipped(self, db, tmp_path):
        export = tmp_path / "export.json"
        self._write_export(
            export,
            [
                {
                    "ts": "2026-01-05T20:00:00Z",
                    "spotify_track_uri": "spotify:track:skipped",
                    "master_metadata_track_name": "Skipped",
                    "master_metadata_album_artist_name": "A",
                    "ms_played": 0,  # track was skipped, not listened to
                },
                {
                    "ts": "2026-01-05T21:00:00Z",
                    "spotify_track_uri": "spotify:track:t1",
                    "master_metadata_track_name": "S",
                    "master_metadata_album_artist_name": "A",
                    "ms_played": 200000,
                },
            ],
        )
        assert plays.import_history(export) == 1
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id FROM plays")
        assert rows == [("t1",)]

    def test_import_skips_listen_already_polled_in_same_second(self, db, tmp_path):
        """Import runs after polling: an export entry at second precision must not
        double-count a listen already stored at ms precision; the polled row wins."""
        client = MagicMock()
        client.current_user_recently_played.return_value = {
            "items": [_recently_played_item("t1", "2026-03-10T10:00:00.500Z")]
        }
        assert plays.sync_plays(client) == 1
        export = tmp_path / "export.json"
        self._write_export(
            export,
            [
                {
                    "ts": "2026-03-10T10:00:00Z",  # same listen as the polled .500Z play
                    "spotify_track_uri": "spotify:track:t1",
                    "master_metadata_track_name": "S",
                    "master_metadata_album_artist_name": "A",
                    "ms_played": 180000,
                },
                {
                    "ts": "2026-03-10T11:00:00Z",  # genuinely new listen
                    "spotify_track_uri": "spotify:track:t2",
                    "master_metadata_track_name": "S2",
                    "master_metadata_album_artist_name": "A2",
                    "ms_played": 200000,
                },
            ],
        )
        assert plays.import_history(export) == 2  # rows read, before dedup
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id, played_at_ms FROM plays ORDER BY played_at_ms")
        assert rows == [
            ("t1", _ms("2026-03-10T10:00:00.500Z")),
            ("t2", _ms("2026-03-10T11:00:00Z")),
        ]

    def test_insert_plays_dedupes_same_second_atomically(self, db):
        """The whole-second overlap guard lives inside the INSERT statement, so even a
        row that bypassed the batch pre-filter (e.g. a concurrent import/poll racing
        between check and write) is deduped: the check and write are one statement."""
        _insert_play("t1", "2026-03-10T10:00:00.500Z")  # polled row, ms precision
        # Second-precision import row in the same whole second, inserted directly
        inserted = plays._insert_plays([("t1", "2026-03-10T10:00:00Z", _ms("2026-03-10T10:00:00Z"), "S", "A")])
        assert inserted == 0
        # A row in a different second is still stored
        inserted = plays._insert_plays([("t1", "2026-03-10T10:00:01Z", _ms("2026-03-10T10:00:01Z"), "S", "A")])
        assert inserted == 1
        rows = sqlite.query_db_select(sqlite.DATABASE, "SELECT track_id, played_at_ms FROM plays ORDER BY played_at_ms")
        assert rows == [
            ("t1", _ms("2026-03-10T10:00:00.500Z")),
            ("t1", _ms("2026-03-10T10:00:01Z")),
        ]

    def test_missing_path_raises(self, db, tmp_path):
        with pytest.raises(FileNotFoundError):
            plays.import_history(tmp_path / "nope.json")

    def test_empty_directory_raises(self, db, tmp_path):
        empty = tmp_path / "empty_dir"
        empty.mkdir()
        with pytest.raises(FileNotFoundError):
            plays.import_history(empty)


@pytest.mark.unit
class TestPlays429Backoff:
    """sync_plays wraps current_user_recently_played() with 429 Retry-After backoff."""

    def test_429_then_success(self, db, monkeypatch):
        from spotipy.exceptions import SpotifyException

        from spotfm.spotify import ratelimit

        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        client = MagicMock()
        client.current_user_recently_played.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "2"}),
            {"items": []},
        ]

        result = plays.sync_plays(client)

        assert result == 0
        assert client.current_user_recently_played.call_count == 2
        assert sleeps == [2 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_exhausted_reraises(self, db, monkeypatch):
        from spotipy.exceptions import SpotifyException

        from spotfm.spotify import ratelimit

        monkeypatch.setattr(ratelimit, "sleep", lambda s: None)
        client = MagicMock()
        client.current_user_recently_played.side_effect = SpotifyException(
            429, -1, "rate limited", headers={"Retry-After": "1"}
        )

        with pytest.raises(SpotifyException) as exc_info:
            plays.sync_plays(client)

        assert exc_info.value.http_status == 429
        assert client.current_user_recently_played.call_count == ratelimit.RATE_LIMIT_MAX_ATTEMPTS
