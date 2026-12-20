"""Listening history sourced from Spotify's recently-played endpoint.

WHY SPOTIFY INSTEAD OF LAST.FM:
==============================
GET /me/player/recently-played is free (no subscription), account-level (covers
web/desktop/mobile/CarPlay/Connect devices), and returns up to 50 plays per call
WITH timestamps — so "played N times in the last X days" is a local SQLite
GROUP BY, no per-track API calls needed.

CONSTRAINT:
===========
The endpoint only exposes the ~50 most recent plays, so history must be polled
regularly (hourly web job / sync-plays command) and accumulated in the `plays`
table. Polls are incremental: the `after` cursor is the newest stored
played_at_ms. Exact (track_id, played_at_ms) PK collisions dedupe poll overlaps;
the same listen arriving from both the API (ms precision) and an import (second
precision) is deduped on the whole-second window (a track cannot play twice within
one second). Plays made while the poller is down are lost — accepted trade-off.

ONE-TIME SEED:
==============
import_history() loads a Spotify Extended Streaming History export (JSON files
with spotify_track_uri + ts fields) so the play window is populated immediately
instead of waiting `period` days of polls.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from spotfm import sqlite, utils
from spotfm.spotify.ratelimit import call_with_429_backoff

PLAYS_PAGE_SIZE = 50  # GET /me/player/recently-played documented max per call
DEFAULT_PERIOD_DAYS = 90
DEFAULT_PLAYS_MINIMUM = 2
DEFAULT_PERIOD_MINIMUM = 2
# Upper bound for the recent-plays period window: 100 years is beyond any possible
# Spotify history and far below timedelta.max (~2.7M years), so timedelta(days=period)
# can never overflow
MAX_PERIOD_DAYS = 36500
POLL_INTERVAL_SECONDS = 3600  # Hourly recurring poll in the web app

# Raw play log (play_feed): selectable time windows in days ("all" = no cutoff).
# Single source of truth for the window choices — the CLI builds its argparse
# choices from this dict, the web UI renders the selector from it
FEED_WINDOWS = {"7": 7, "30": 30, "90": 90, "all": None}
DEFAULT_FEED_WINDOW = "7"
# Default page size for play_feed (used by the CLI); the web layer passes its own
# pagination.PAGE_SIZE explicitly
FEED_PAGE_SIZE = 100


def _iso_to_ms(played_at):
    """Convert a Spotify ISO 8601 timestamp ("2024-01-01T12:00:00.000Z") to ms since epoch."""
    return int(datetime.fromisoformat(played_at.replace("Z", "+00:00")).timestamp() * 1000)


def _extract_played_track_id(item):
    """Extract the track ID from a recently-played item.

    Mirrors the Liked Songs logic: relinked tracks are stored under their
    original (linked_from) ID to stay consistent with the tracks table.
    Returns None for episodes and unavailable tracks (track null).
    """
    track = item.get("track")
    if not track or track.get("type") != "track" or not track.get("id"):
        return None
    linked_from = track.get("linked_from")
    if linked_from and linked_from.get("id"):
        return linked_from["id"]
    return track["id"]


def _insert_plays(rows):
    """Insert (track_id, played_at, played_at_ms, name, artists) rows, deduped by PK.

    The whole-second overlap guard lives inside the INSERT itself, so the check and
    the write are one atomic statement: a concurrent sync/import that stores the same
    listen between our pre-filter and this insert is still deduped (SQLite serializes
    writers, and a single INSERT ... SELECT ... WHERE NOT EXISTS holds the write lock
    for the whole statement). INSERT OR IGNORE additionally skips exact
    (track_id, played_at_ms) PK collisions.

    Returns the number of rows actually inserted.
    """
    if not rows:
        return 0
    con = sqlite.get_db_connection(sqlite.DATABASE)
    before = con.total_changes
    cur = con.cursor()
    cur.executemany(
        "INSERT OR IGNORE INTO plays (track_id, played_at, played_at_ms, name, artists)"
        " SELECT ?, ?, ?, ?, ?"
        " WHERE NOT EXISTS ("
        "   SELECT 1 FROM plays p"
        "   WHERE p.track_id = ?"
        "     AND p.played_at_ms >= (? / 1000) * 1000"
        "     AND p.played_at_ms < (? / 1000) * 1000 + 1000"
        " )",
        [
            (track_id, played_at, played_at_ms, name, artists, track_id, played_at_ms, played_at_ms)
            for track_id, played_at, played_at_ms, name, artists in rows
        ],
    )
    con.commit()
    return con.total_changes - before


def _drop_same_second_duplicates(rows):
    """Drop rows whose (track_id, whole second) already exists in the plays table.

    Polled plays carry millisecond precision while Extended Streaming History imports
    are second-precision, so the (track_id, played_at_ms) PK cannot dedupe the same
    listen across the two sources. A track cannot be played twice within one second,
    so matching on the whole-second window is a safe cross-source dedupe that keeps
    full ms precision for ordering and cursors.
    """
    if not rows:
        return rows
    con = sqlite.get_db_connection(sqlite.DATABASE)
    cur = con.cursor()
    # One set-based existence check for the whole batch: a per-row query would run
    # once per imported row (hundreds of thousands on a full history import).
    # The PK index on (track_id, played_at_ms) serves each candidate's range lookup.
    # Temp tables live on the thread-local connection, so concurrent jobs never clash.
    cur.execute("DROP TABLE IF EXISTS temp.dedupe_candidates")
    cur.execute("CREATE TEMP TABLE dedupe_candidates (track_id TEXT NOT NULL, second_floor_ms INTEGER NOT NULL)")
    cur.executemany(
        "INSERT INTO dedupe_candidates (track_id, second_floor_ms) VALUES (?, ?)",
        [(track_id, (played_at_ms // 1000) * 1000) for track_id, _, played_at_ms, _, _ in rows],
    )
    existing = {
        (track_id, floor_ms)
        for track_id, floor_ms in cur.execute(
            "SELECT DISTINCT c.track_id, c.second_floor_ms"
            " FROM dedupe_candidates c"
            " JOIN plays p ON p.track_id = c.track_id"
            " AND p.played_at_ms >= c.second_floor_ms AND p.played_at_ms < c.second_floor_ms + 1000"
        )
    }
    cur.execute("DROP TABLE IF EXISTS temp.dedupe_candidates")
    con.commit()
    return [row for row in rows if (row[0], (row[2] // 1000) * 1000) not in existing]


def sync_plays(client):
    """Poll recently-played tracks since the newest stored play and store them.

    One API call in the common case (the `after` cursor makes it incremental).
    Returns the number of newly stored plays.
    """
    row = sqlite.select_db(sqlite.DATABASE, "SELECT MAX(played_at_ms) FROM plays").fetchone()
    after = row[0] if row and row[0] is not None else None
    kwargs = {"limit": PLAYS_PAGE_SIZE}
    if after is not None:
        kwargs["after"] = after
    response = call_with_429_backoff(client.current_user_recently_played, **kwargs)
    items = response.get("items", []) if response else []

    rows = []
    for item in items:
        track_id = _extract_played_track_id(item)
        played_at = item.get("played_at")
        if track_id is None or not played_at:
            continue
        track = item["track"]
        name = utils.sanitize_string(track.get("name") or "")
        artists = ", ".join(utils.sanitize_string(a.get("name") or "") for a in track.get("artists", []))
        # Full millisecond precision: played_at_ms drives ordering and the `after` cursor
        played_at_ms = _iso_to_ms(played_at)
        rows.append((track_id, played_at, played_at_ms, name, artists))

    rows = _drop_same_second_duplicates(rows)
    inserted = _insert_plays(rows)
    logging.info(
        "Command: sync_plays | Fetched %d plays (after cursor %s), stored %d new",
        len(items),
        after,
        inserted,
    )
    return inserted


def resolve_filters(config=None, period=None, plays_minimum=None, period_minimum=None):
    """Resolve recent-plays filters: explicit argument wins, then [plays] config, then defaults.

    Shared by the CLI and the web UI so the fallback chain lives in one place.
    """
    plays_cfg = (config or {}).get("plays", {})
    return {
        "period": period if period is not None else plays_cfg.get("period", DEFAULT_PERIOD_DAYS),
        "plays_minimum": (
            plays_minimum if plays_minimum is not None else plays_cfg.get("plays_minimum", DEFAULT_PLAYS_MINIMUM)
        ),
        "period_minimum": (
            period_minimum if period_minimum is not None else plays_cfg.get("period_minimum", DEFAULT_PERIOD_MINIMUM)
        ),
    }


def recent_plays(
    period=DEFAULT_PERIOD_DAYS,
    plays_minimum=DEFAULT_PLAYS_MINIMUM,
    period_minimum=DEFAULT_PERIOD_MINIMUM,
    playlist_id=None,
):
    """Tracks played often enough to be worth reviewing, from the local plays table.

    Args:
        period: Window in days for the period count
        plays_minimum: Minimum total plays (all stored history) to include
        period_minimum: Minimum plays within the period window (None = no filter)
        playlist_id: Only include tracks present in this playlist (None = all tracks)

    Returns:
        List of dicts: id, artist, title, period_plays, total_plays, url — ordered by
        period_plays descending. Pure local query, no API calls.

    Raises:
        ValueError: if period is not a whole number of days in [1, MAX_PERIOD_DAYS]
    """
    if not isinstance(period, int) or isinstance(period, bool) or not 1 <= period <= MAX_PERIOD_DAYS:
        raise ValueError(f"period must be a whole number of days between 1 and {MAX_PERIOD_DAYS}, got {period!r}")
    cutoff_ms = int((datetime.now(UTC) - timedelta(days=period)).timestamp() * 1000)
    query = """
        SELECT track_id, name, artists,
               COUNT(*) AS total_plays,
               SUM(CASE WHEN played_at_ms >= ? THEN 1 ELSE 0 END) AS period_plays
        FROM plays
    """
    params = [cutoff_ms]
    if playlist_id:
        query += " WHERE track_id IN (SELECT track_id FROM playlists_tracks WHERE playlist_id = ?)"
        params.append(playlist_id)
    query += " GROUP BY track_id HAVING total_plays >= ?"
    params.append(plays_minimum)
    if period_minimum is not None:
        query += " AND period_plays >= ?"
        params.append(period_minimum)
    query += " ORDER BY period_plays DESC, total_plays DESC, artists, name"
    rows = sqlite.query_db_select(sqlite.DATABASE, query, tuple(params))
    return [
        {
            "id": track_id,
            "artist": artists,
            "title": name,
            "period_plays": period_plays,
            "total_plays": total_plays,
            "url": f"https://open.spotify.com/track/{track_id}",
        }
        for track_id, name, artists, total_plays, period_plays in rows
    ]


# Chunk size for IN-clause placeholders in track_playlist_names: far below
# SQLite's bound-variable limit (999 in old builds, 32766 in current ones)
_PLAYLIST_NAMES_CHUNK = 900


def track_playlist_names(track_ids):
    """Map track_id -> list of names of the playlists containing that track.

    Names are sorted case-insensitively; tracks in no playlist are absent from
    the returned dict. Batched IN-clause queries (placeholders are structural
    SQL, values stay bound), chunked to stay below SQLite's variable limit.
    Pure local query, no API calls.
    """
    names = {}
    ids = list(dict.fromkeys(track_ids))
    for start in range(0, len(ids), _PLAYLIST_NAMES_CHUNK):
        chunk = ids[start : start + _PLAYLIST_NAMES_CHUNK]
        placeholders = ",".join("?" * len(chunk))
        rows = sqlite.query_db_select(
            sqlite.DATABASE,
            "SELECT pt.track_id, p.name FROM playlists_tracks pt"
            " JOIN playlists p ON p.id = pt.playlist_id"
            f" WHERE pt.track_id IN ({placeholders})"
            " ORDER BY p.name COLLATE NOCASE",
            tuple(chunk),
        )
        for track_id, name in rows:
            names.setdefault(track_id, []).append(name)
    return names


def play_feed(window=DEFAULT_FEED_WINDOW, page=1, page_size=FEED_PAGE_SIZE):
    """Raw play log: stored plays newest-first, optionally limited to a recent window.

    SQL-backed pagination (COUNT + LIMIT/OFFSET on the played_at_ms index) so the
    full history (hundreds of thousands of rows) is never loaded into memory.
    Shared by the web UI (/plays) and the CLI (plays-feed).

    Args:
        window: One of FEED_WINDOWS keys ("7", "30", "90", "all")
        page: 1-based page number, clamped to the valid range
        page_size: Plays per page

    Returns:
        Dict with plays (list of {artist, title, played_at, url}, newest first),
        window, page (clamped), total_pages, total, page_size.
    """
    if window not in FEED_WINDOWS:
        raise ValueError(f"Invalid window {window!r}: expected one of {sorted(FEED_WINDOWS)}")
    days = FEED_WINDOWS[window]
    where = ""
    params: list = []
    if days is not None:
        cutoff_ms = int((datetime.now(UTC) - timedelta(days=days)).timestamp() * 1000)
        where = "WHERE played_at_ms >= ?"
        params.append(cutoff_ms)

    total = sqlite.query_db_select(sqlite.DATABASE, f"SELECT COUNT(*) FROM plays {where}", tuple(params))[0][0]
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    offset = (page - 1) * page_size

    rows = sqlite.query_db_select(
        sqlite.DATABASE,
        f"SELECT track_id, name, artists, played_at FROM plays {where}"
        " ORDER BY played_at_ms DESC, track_id DESC LIMIT ? OFFSET ?",
        (*params, page_size, offset),
    )
    return {
        "plays": [
            {
                "artist": artists,
                "title": name,
                "played_at": played_at,
                "url": f"https://open.spotify.com/track/{track_id}",
            }
            for track_id, name, artists, played_at in rows
        ],
        "window": window,
        "page": page,
        "total_pages": total_pages,
        "total": total,
        "page_size": page_size,
    }


def import_history(path):
    """One-time import of a Spotify Extended Streaming History export.

    Accepts a single JSON file or a directory of JSON files. Only the extended
    format is supported: entries need `spotify_track_uri` and `ts` fields
    (podcasts, legacy-format entries without a track URI, and zero-duration
    `ms_played` entries are skipped). Rows are deduped against existing plays by
    primary key, plus a whole-second overlap check so a listen already polled at
    ms precision is not counted twice.

    Returns the number of play rows read (before dedup).
    """
    p = Path(path).expanduser()
    if p.is_dir():
        files = sorted(p.glob("*.json"))
    elif p.is_file():
        files = [p]
    else:
        raise FileNotFoundError(f"History export not found: {p}")
    if not files:
        raise FileNotFoundError(f"No JSON files found in: {p}")

    total = 0
    for file in files:
        with open(file, encoding="utf-8") as f:
            entries = json.load(f)
        rows = []
        skipped = 0
        for entry in entries:
            uri = entry.get("spotify_track_uri")
            ts = entry.get("ts")
            if not uri or not ts:
                skipped += 1
                continue
            # Zero-duration entries (skipped tracks) must not count as plays
            ms_played = entry.get("ms_played")
            if ms_played is not None and ms_played <= 0:
                skipped += 1
                continue
            rows.append(
                (
                    utils.parse_url(uri),
                    ts,
                    _iso_to_ms(ts),
                    utils.sanitize_string(entry.get("master_metadata_track_name") or ""),
                    utils.sanitize_string(entry.get("master_metadata_album_artist_name") or ""),
                )
            )
        total += len(rows)
        rows = _drop_same_second_duplicates(rows)
        inserted = _insert_plays(rows)
        logging.info(
            "Command: import_history | %s: read %d plays (%d new, %d skipped: no track URI or zero duration)",
            file.name,
            len(rows),
            inserted,
            skipped,
        )
    logging.info("Command: import_history | Imported %d plays from %d file(s)", total, len(files))
    return total
