"""Regression tests for the CLI presentation layer.

These guard against commands silently producing no output when presentation
is moved out of the business-logic modules (e.g. dupes returning structured
data that must still be printed by the CLI dispatch).
"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import spotfm.cli as cli
from spotfm.spotify import client as spotify_client_module
from spotfm.spotify import dupes as spotify_dupes


@pytest.fixture
def cli_config():
    return {"spotify": {"client_id": "id", "client_secret": "secret", "excluded_playlists": ["ex1"]}}


def _run_spotify_command(monkeypatch, command, config, **arg_overrides):
    monkeypatch.setattr(spotify_client_module, "Client", MagicMock())
    arg_values = {
        "command": command,
        "playlists": None,
        "file": None,
        "output": None,
        "start_date": None,
        "end_date": None,
        "genre": None,
        "threshold": 95,
        "log_counts": False,
        "period": None,
        "plays_minimum": None,
        "period_minimum": None,
        "interactive": False,
        "window": "7",
        "page": 1,
    }
    arg_values.update(arg_overrides)
    cli.spotify_cli(SimpleNamespace(**arg_values), config)


@pytest.mark.unit
def test_find_duplicate_ids_prints_csv_rows(capsys, monkeypatch, cli_config):
    """find-duplicate-ids must print CSV rows (playlists,artists,track) to stdout."""
    duplicates = [
        {
            "type": "id",
            "track": "tid1",
            "track_name": "Track, One",
            "artists": "Artist A",
            "count": 2,
            "playlists": "PL1, PL2",
        },
        {"type": "id", "track": "tid2", "track_name": "Track Two", "artists": "", "count": 3, "playlists": "PL3"},
    ]
    monkeypatch.setattr(spotify_dupes, "find_duplicate_ids", lambda excluded_playlist_ids: duplicates)

    _run_spotify_command(monkeypatch, "find-duplicate-ids", cli_config)
    out = capsys.readouterr().out

    # Fields containing commas are quoted; empty artists stay an empty field
    assert '"PL1, PL2",Artist A,"Track, One"' in out
    assert "PL3,,Track Two" in out


@pytest.mark.unit
def test_find_duplicate_ids_no_results_prints_nothing(capsys, monkeypatch, cli_config):
    monkeypatch.setattr(spotify_dupes, "find_duplicate_ids", lambda excluded_playlist_ids: [])

    _run_spotify_command(monkeypatch, "find-duplicate-ids", cli_config)
    out = capsys.readouterr().out
    assert out == ""


@pytest.mark.unit
def test_find_duplicate_ids_passes_excluded_playlists(monkeypatch, cli_config):
    """Excluded playlists from config must be forwarded to the dupes module."""
    recorded = {}
    monkeypatch.setattr(
        spotify_dupes,
        "find_duplicate_ids",
        lambda excluded_playlist_ids: recorded.update(excluded=excluded_playlist_ids) or [],
    )

    _run_spotify_command(monkeypatch, "find-duplicate-ids", cli_config)
    assert recorded["excluded"] == ["ex1"]


@pytest.mark.unit
def test_find_duplicate_names_prints_csv_rows(capsys, monkeypatch, cli_config):
    """find-duplicate-names must print CSV rows (playlists1,playlists2,artists1,artists2,track1,track2,score)."""
    duplicates = [
        {
            "track1": "Song A",
            "artists1": "Artist X",
            "playlists1": "P1",
            "track2": "Song B",
            "artists2": "Artist Y",
            "playlists2": "P2",
            "score": 96.5,
            "ratio_type": "full",
        }
    ]
    monkeypatch.setattr(spotify_dupes, "find_duplicate_names", lambda excluded_playlist_ids, threshold: duplicates)

    _run_spotify_command(monkeypatch, "find-duplicate-names", cli_config)
    out = capsys.readouterr().out

    assert "P1,P2,Artist X,Artist Y,Song A,Song B,96.50" in out


@pytest.mark.unit
def test_find_duplicate_names_passes_threshold(monkeypatch, cli_config):
    """--threshold must be forwarded to find_duplicate_names."""
    recorded = {}
    monkeypatch.setattr(
        spotify_dupes,
        "find_duplicate_names",
        lambda excluded_playlist_ids, threshold: recorded.update(threshold=threshold) or [],
    )

    _run_spotify_command(monkeypatch, "find-duplicate-names", cli_config, threshold=90)
    assert recorded["threshold"] == 90


@pytest.mark.unit
def test_cli_output_not_tty_still_prints(capsys, monkeypatch, cli_config):
    """Piped stdout must still receive rows — the output must not depend on isatty()."""
    assert not sys.stdout.isatty()
    monkeypatch.setattr(
        spotify_dupes,
        "find_duplicate_ids",
        lambda excluded_playlist_ids: [
            {
                "type": "id",
                "track": "tid",
                "track_name": "Track One",
                "artists": "Artist A",
                "count": 2,
                "playlists": "PL1",
            },
        ],
    )

    _run_spotify_command(monkeypatch, "find-duplicate-ids", cli_config)
    assert "PL1,Artist A,Track One" in capsys.readouterr().out


@pytest.mark.unit
def test_find_liked_only_prints_rows(capsys, monkeypatch, cli_config):
    """find-liked-only must print liked-only tracks to stdout."""
    from spotfm.spotify import misc as spotify_misc

    tracks = [
        {
            "track_id": "t1",
            "track_name": "Track One",
            "release_year": "2020",
            "album_name": "Album",
            "liked": True,
            "artist_names": "Artist A",
            "artist_genres": "rap",
        }
    ]
    monkeypatch.setattr(spotify_misc, "find_liked_only_tracks", lambda output_file=None: tracks)

    _run_spotify_command(monkeypatch, "find-liked-only", cli_config)
    out = capsys.readouterr().out
    assert "Artist A - Track One - Album - 2020 - rap" in out


@pytest.mark.unit
def test_count_tracks_prints_total_and_liked(capsys, monkeypatch, cli_config):
    """count-tracks prints both the total and the liked count."""
    from spotfm.spotify import misc as spotify_misc

    monkeypatch.setattr(spotify_misc, "count_tracks", lambda playlists_patterns=None: 5)
    monkeypatch.setattr(spotify_misc, "count_liked_tracks", lambda: 3)

    _run_spotify_command(monkeypatch, "count-tracks", cli_config)
    out = capsys.readouterr().out
    assert "tracks: 5" in out
    assert "liked tracks: 3" in out


@pytest.mark.unit
def test_update_playlists_does_not_sync_liked(monkeypatch, cli_config):
    """update-playlists is playlists-only; the liked sync is the update-liked command."""
    monkeypatch.setattr(spotify_client_module, "Client", MagicMock())

    _run_spotify_command(monkeypatch, "update-playlists", cli_config)
    client = spotify_client_module.Client.return_value
    client.update_playlists.assert_called_once_with(["ex1"], None)


@pytest.mark.unit
def test_update_liked_runs_standalone_sync(monkeypatch, cli_config):
    """update-liked syncs Liked Songs alone and logs counts, without touching playlists."""
    from spotfm.spotify import misc as spotify_misc

    synced = {}
    logged = {}
    monkeypatch.setattr(spotify_misc, "update_liked_tracks", lambda client: synced.setdefault("client", client))
    monkeypatch.setattr(spotify_misc, "log_track_counts", lambda config: logged.setdefault("called", True))

    _run_spotify_command(monkeypatch, "update-liked", cli_config)

    client = spotify_client_module.Client.return_value
    assert synced["client"] is client.client
    client.update_playlists.assert_not_called()
    assert logged.get("called") is True  # mirrors the web update-liked job


@pytest.mark.unit
def test_sync_plays_calls_poller_and_prints_count(capsys, monkeypatch, cli_config):
    """sync-plays must poll recently-played via the Spotify client and print stored count."""
    from spotfm.spotify import plays as spotify_plays

    calls = {}
    monkeypatch.setattr(spotify_plays, "sync_plays", lambda client: (calls.setdefault("client", client), 7)[1])

    _run_spotify_command(monkeypatch, "sync-plays", cli_config)

    client = spotify_client_module.Client.return_value
    assert calls["client"] is client.client
    assert "Stored 7 new plays." in capsys.readouterr().out


@pytest.mark.unit
def test_recent_plays_prints_formatted_rows(capsys, monkeypatch, cli_config):
    """recent-plays must print 'artist - title - period_plays - total_plays - url' rows."""
    from spotfm.spotify import plays as spotify_plays

    monkeypatch.setattr(
        spotify_plays,
        "recent_plays",
        lambda **kwargs: [
            {
                "artist": "A",
                "title": "T",
                "period_plays": 3,
                "total_plays": 5,
                "url": "https://open.spotify.com/track/x",
            }
        ],
    )
    _run_spotify_command(monkeypatch, "recent-plays", cli_config)
    out = capsys.readouterr().out
    assert "A - T - 3 - 5 - https://open.spotify.com/track/x" in out


@pytest.mark.unit
def test_recent_plays_uses_config_defaults(monkeypatch, cli_config):
    """recent-plays falls back to [plays] config values when flags are not passed."""
    from spotfm.spotify import plays as spotify_plays

    seen = {}
    monkeypatch.setattr(spotify_plays, "recent_plays", lambda **kwargs: seen.update(kwargs) or [])
    config = {**cli_config, "plays": {"period": 30, "plays_minimum": 4, "period_minimum": 3}}

    _run_spotify_command(monkeypatch, "recent-plays", config)

    assert seen == {"period": 30, "plays_minimum": 4, "period_minimum": 3}


@pytest.mark.unit
def test_plays_feed_prints_rows_and_pagination(capsys, monkeypatch, cli_config):
    """plays-feed must print 'played_at - artist - title - url' rows plus a page summary."""
    from spotfm.spotify import plays as spotify_plays

    seen = {}

    def _fake_feed(window, page):
        seen.update(window=window, page=page)
        return {
            "plays": [
                {
                    "played_at": "2026-03-14T10:00:00.000Z",
                    "artist": "A",
                    "title": "T",
                    "url": "https://open.spotify.com/track/x",
                }
            ],
            "window": window,
            "page": page,
            "total_pages": 4,
            "total": 350,
        }

    monkeypatch.setattr(spotify_plays, "play_feed", _fake_feed)

    _run_spotify_command(monkeypatch, "plays-feed", cli_config, window="30", page=2)

    assert seen == {"window": "30", "page": 2}
    out = capsys.readouterr().out
    assert "2026-03-14T10:00:00.000Z - A - T - https://open.spotify.com/track/x" in out
    assert "Page 2/4 — 350 plays (last 30 days)" in out


@pytest.mark.unit
def test_plays_feed_no_results(capsys, monkeypatch, cli_config):
    from spotfm.spotify import plays as spotify_plays

    monkeypatch.setattr(
        spotify_plays,
        "play_feed",
        lambda window, page: {"plays": [], "window": window, "page": 1, "total_pages": 1, "total": 0},
    )
    _run_spotify_command(monkeypatch, "plays-feed", cli_config)
    assert "No plays found." in capsys.readouterr().out


@pytest.mark.unit
def test_import_history_requires_file(capsys, monkeypatch, cli_config):
    _run_spotify_command(monkeypatch, "import-history", cli_config)
    assert "requires -f/--file" in capsys.readouterr().out


@pytest.mark.unit
def test_import_history_calls_importer(capsys, monkeypatch, cli_config, tmp_path):
    from spotfm.spotify import plays as spotify_plays

    export = tmp_path / "export.json"
    export.write_text("[]")
    seen = {}
    monkeypatch.setattr(spotify_plays, "import_history", lambda path: (seen.setdefault("path", path), 12)[1])

    _run_spotify_command(monkeypatch, "import-history", cli_config, file=str(export))

    assert seen["path"] == str(export)
    assert "Read 12 plays" in capsys.readouterr().out


@pytest.mark.unit
class TestCommandFlagScoping:
    """Flags must be rejected with exit code 2 when used with commands that don't take them."""

    @pytest.mark.parametrize(
        "argv",
        [
            ["spotify", "count-tracks", "--window", "30"],
            ["spotify", "count-tracks", "--page", "2"],
            ["spotify", "count-tracks", "--period", "7"],
            ["spotify", "count-tracks", "-s", "3"],
            ["spotify", "count-tracks", "--period-minimum", "2"],
            ["spotify", "count-tracks", "-i"],
            ["spotify", "update-playlists", "--window", "30"],
            ["spotify", "update-playlists", "-t", "90"],
            ["spotify", "count-tracks", "--log-counts"],
            ["spotify", "sync-plays", "-f", "somefile.json"],
            ["spotify", "sync-plays", "--genre", "rock"],
            ["spotify", "sync-plays", "-o", "out.csv"],
            ["spotify", "find-duplicate-ids", "--window", "30"],
            ["spotify", "update-liked", "--page", "2"],
            ["spotify", "count-tracks", "--start-date", "2020-01-01"],
        ],
    )
    def test_unrelated_flag_rejected(self, argv):
        with pytest.raises(SystemExit) as exc_info:
            cli.build_parser().parse_args(argv)
        assert exc_info.value.code == 2

    @pytest.mark.parametrize(
        "argv,checks",
        [
            (
                ["spotify", "plays-feed", "--window", "30", "--page", "2"],
                {"command": "plays-feed", "window": "30", "page": 2},
            ),
            (["spotify", "recent-plays", "--period", "7"], {"command": "recent-plays", "period": 7}),
            (
                ["spotify", "recent-plays", "-s", "3", "--period-minimum", "2", "-i"],
                {"command": "recent-plays", "plays_minimum": 3, "period_minimum": 2, "interactive": True},
            ),
            (["spotify", "import-history", "-f", "x.json"], {"command": "import-history", "file": "x.json"}),
            (
                ["spotify", "update-playlists", "--log-counts", "-p", "pl1"],
                {"command": "update-playlists", "log_counts": True, "playlists": ["pl1"]},
            ),
            (["spotify", "find-duplicate-names", "-t", "90"], {"command": "find-duplicate-names", "threshold": 90}),
            (
                ["spotify", "find-tracks", "--genre", "rock", "--start-date", "2020-01-01", "-o", "o.csv"],
                {"command": "find-tracks", "genre": "rock", "start_date": "2020-01-01", "output": "o.csv"},
            ),
            (
                ["spotify", "remove-tracks-from-playlist", "-p", "pl1", "-f", "rm.txt"],
                {"command": "remove-tracks-from-playlist"},
            ),
            (["spotify", "count-tracks"], {"command": "count-tracks"}),
            (["spotify", "sync-plays"], {"command": "sync-plays"}),
        ],
    )
    def test_valid_combos_still_parse(self, argv, checks):
        args = cli.build_parser().parse_args(argv)
        for key, expected in checks.items():
            assert getattr(args, key) == expected

    def test_unknown_command_rejected(self):
        with pytest.raises(SystemExit) as exc_info:
            cli.build_parser().parse_args(["spotify", "not-a-command"])
        assert exc_info.value.code == 2
