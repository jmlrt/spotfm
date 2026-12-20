import logging
import sqlite3
from collections import Counter
from datetime import date

from spotfm import sqlite, utils
from spotfm.spotify.constants import MARKET
from spotfm.spotify.ratelimit import call_with_429_backoff
from spotfm.spotify.track import Track
from spotfm.utils import cache_object, retrieve_object_from_cache

# Cache for snapshot_id column existence check, keyed by database path (as string for consistency)
_snapshot_id_column_cache = {}


def reset_snapshot_id_column_cache():
    """Clear the snapshot_id column existence cache for all databases."""
    _snapshot_id_column_cache.clear()


def _check_snapshot_id_column():
    """Check if snapshot_id column exists in playlists table (cached per database).

    This is a pure existence check — schema migration is handled centrally by
    sqlite.migrate_database_schema(), which runs automatically on first DB connection.
    """
    db_key = str(sqlite.DATABASE)
    cached = _snapshot_id_column_cache.get(db_key)
    if cached is not None:
        return cached

    try:
        sqlite.select_db(sqlite.DATABASE, "SELECT snapshot_id FROM playlists LIMIT 1")
        _snapshot_id_column_cache[db_key] = True
    except sqlite3.OperationalError as e:
        msg = str(e).lower()
        if "no such column" in msg or "no such table" in msg:
            # Column or table is definitively missing — cache negative result
            logging.warning("snapshot_id column missing from playlists table; run database migration.")
            _snapshot_id_column_cache[db_key] = False
        else:
            # Transient error (e.g. database is locked) — don't cache so next call can retry
            logging.warning("Transient error checking snapshot_id column: %s", e)
            return False
    return _snapshot_id_column_cache[db_key]


class Playlist:
    kind = "playlist"

    def __init__(self, playlist_id, client=None, refresh=True):
        self.id = utils.parse_url(playlist_id)
        logging.debug("Initializing Playlist %s", self.id)
        self.name = None
        self.owner = None
        self.raw_tracks = None  # [(track_id, added_at)] loaded from DB or API
        self.tracks = None  # [Track] after hydration; None until update_from_api() is called
        self.updated = None
        self.snapshot_id = None  # Spotify snapshot ID to detect unchanged playlists
        self.snapshot_unchanged = False  # True when snapshot matched DB — skip redundant track sync
        # TODO: self._tracks_names
        # TODO: self._sorted_tracks

    def __repr__(self):
        return f"Playlist({self.owner} - {self.name})"

    def __str__(self):
        return f"{self.owner} - {self.name}"

    @classmethod
    def get_playlist(cls, id, client=None, refresh=False, sync_to_db=True):
        playlist = retrieve_object_from_cache(cls.kind, id)
        if playlist is not None and (client is None or not refresh):
            return playlist

        playlist = Playlist(id, client)
        if client is not None and (not playlist.update_from_db() or refresh):
            playlist.update_from_api(client)
            cache_object(playlist)
            if sync_to_db:
                playlist.sync_to_db(client)
        return playlist

    # TODO
    # @property
    # def tracks(self):
    #     if self._tracks is not None:
    #         return self._tracks
    #     self._tracks = []
    #     for track_id in self.tracks_id:
    #         self._tracks.append(Track.get_track(track_id), client)
    #     return self._tracks

    # TODO
    # @property
    # def tracks_names(self):
    #     if self._tracks_names is not None:
    #         return self._tracks_names
    #     self._tracks_names = []
    #     for track in self.tracks:
    #         self._tracks_names.append(track.__str__())
    #     return self._tracks_names

    # TODO
    # @property
    # def sorted_tracks(self):
    #     if self._sorted_tracks is not None:
    #         return self._sorted_tracks
    #     self._sorted_tracks = sorted(self.tracks)
    #     return self._sorted_tracks

    def get_tracks(self, client, sync_to_db=True):
        raw_tracks_id = [raw_track[0] for raw_track in self.raw_tracks]
        return Track.get_tracks(raw_tracks_id, client, sync_to_db=sync_to_db)

    def update_from_db(self):
        has_snapshot_id = _check_snapshot_id_column()

        try:
            if has_snapshot_id:
                # New schema with snapshot_id
                result = sqlite.select_db(
                    sqlite.DATABASE,
                    "SELECT name, owner, updated_at, snapshot_id FROM playlists WHERE id == ?",
                    (self.id,),
                ).fetchone()
                self.name, self.owner, self.updated, self.snapshot_id = result
            else:
                # Old schema without snapshot_id
                result = sqlite.select_db(
                    sqlite.DATABASE, "SELECT name, owner, updated_at FROM playlists WHERE id == ?", (self.id,)
                ).fetchone()
                self.name, self.owner, self.updated = result
                self.snapshot_id = None
        except TypeError:
            logging.debug("Playlist ID %s not found in database", self.id)
            return False
        results = sqlite.select_db(
            sqlite.DATABASE, "SELECT track_id, added_at FROM playlists_tracks WHERE playlist_id == ?", (self.id,)
        ).fetchall()
        self.raw_tracks = [(col[0], col[1]) for col in results]
        self.tracks = None  # Invalidate stale hydrated tracks to keep state consistent with raw_tracks
        logging.debug("Playlist ID %s retrieved from database", self.id)
        return True

    def update_from_api(self, client):
        self.snapshot_unchanged = False  # Reset before checking; instance may be reused across refreshes
        playlist = call_with_429_backoff(client.playlist, self.id, fields="name,owner.id,snapshot_id", market=MARKET)
        self.name = utils.sanitize_string(playlist["name"])
        logging.info("Fetching playlist %s - %s from api", self.id, self.name)
        self.owner = utils.sanitize_string(playlist["owner"]["id"])
        new_snapshot = playlist.get("snapshot_id")

        # If snapshot_id is not set but DB has it, load it for comparison
        if not self.snapshot_id and _check_snapshot_id_column():
            try:
                result = sqlite.select_db(
                    sqlite.DATABASE, "SELECT snapshot_id FROM playlists WHERE id == ?", (self.id,)
                ).fetchone()
                if result:
                    self.snapshot_id = result[0]
            except sqlite3.OperationalError, TypeError:
                # Column might not exist yet or playlist not in DB
                pass

        # Skip re-fetching playlist items if snapshot hasn't changed
        if self.snapshot_id and self.snapshot_id == new_snapshot:
            logging.info("Playlist %s unchanged (snapshot_id match), skipping API item fetch", self.id)
            # Ensure raw_tracks and tracks are populated for downstream operations (e.g., sync_to_db)
            if self.raw_tracks is None:
                # update_from_db() was not called — fetch track IDs from DB
                results = sqlite.select_db(
                    sqlite.DATABASE,
                    "SELECT track_id, added_at FROM playlists_tracks WHERE playlist_id == ?",
                    (self.id,),
                ).fetchall()
                self.raw_tracks = [(col[0], col[1]) for col in results]
            if self.tracks is None:
                # Hydrate Track objects from raw_tracks (set by update_from_db or just above)
                self.tracks = self.get_tracks(client, sync_to_db=False)
            # Update the last-updated marker to reflect a successful refresh
            self.updated = str(date.today())
            self.snapshot_unchanged = True
            return

        self.snapshot_id = new_snapshot
        results = call_with_429_backoff(
            client.playlist_items,
            self.id,
            fields="items(added_at,track(id,linked_from)),next",
            market=MARKET,
            additional_types=["track"],
        )
        tracks = results["items"]
        while results["next"]:
            results = call_with_429_backoff(client.next, results)
            tracks.extend(results["items"])
        # Use linked_from.id if available (for relinked tracks), otherwise use track.id
        # Spotify relinks tracks based on market availability, but we want the original track ID
        self.raw_tracks = []
        for track in tracks:
            if track["track"] is not None:
                track_data = track["track"]
                # If track is relinked, use the original track ID from linked_from
                track_id = track_data["linked_from"]["id"] if track_data.get("linked_from") else track_data["id"]
                self.raw_tracks.append((track_id, track["added_at"]))
        self.tracks = self.get_tracks(client, sync_to_db=False)
        self.updated = str(date.today())

    def sync_to_db(self, client):
        logging.info("Syncing playlist %s - %s to database", self.id, self.name)
        statements = []

        has_snapshot_id = _check_snapshot_id_column()

        # Update or insert playlist metadata with explicit column names for schema stability
        if has_snapshot_id:
            # New schema with snapshot_id (None is bound as NULL by the parameter)
            statements.append(
                (
                    "INSERT OR REPLACE INTO playlists (id, name, owner, updated_at, snapshot_id) VALUES (?, ?, ?, ?, ?)",
                    (self.id, self.name, self.owner, self.updated, self.snapshot_id),
                )
            )
        else:
            # Old schema without snapshot_id
            statements.append(
                (
                    "INSERT OR REPLACE INTO playlists (id, name, owner, updated_at) VALUES (?, ?, ?, ?)",
                    (self.id, self.name, self.owner, self.updated),
                )
            )

        if self.snapshot_unchanged:
            # Playlist content didn't change — only update metadata, skip track re-sync
            logging.info("Playlist %s - %s snapshot unchanged, skipping track sync", self.id, self.name)
            sqlite.execute_statements(sqlite.DATABASE, statements)
            return

        # Delete all existing tracks for this playlist to handle removed tracks
        statements.append(("DELETE FROM playlists_tracks WHERE playlist_id = ?", (self.id,)))
        # Sync all unique tracks first
        for track in self.tracks:
            track.sync_to_db(client)
        # Insert tracks using raw_tracks to preserve duplicates and added_at dates
        # Use INSERT OR IGNORE in case playlist has same track multiple times
        for track_id, added_at in self.raw_tracks:
            # added_at column is NOT NULL: bind the string form so a None timestamp keeps its
            # membership row (as the old f-string 'None' did) instead of being silently skipped
            statements.append(
                ("INSERT OR IGNORE INTO playlists_tracks VALUES (?, ?, ?)", (self.id, track_id, str(added_at)))
            )
        logging.debug(statements)
        sqlite.execute_statements(sqlite.DATABASE, statements)

    def get_playlist_genres(self):
        genres = []
        for track in self.tracks:
            for genre in track.genres:
                genres.append(genre)
        return Counter(genres)

    def add_tracks(self, tracks, client):
        tracks_id = [track.id for track in tracks]
        batch_size = 50  # Spotify API limit for playlist add items
        tracks_id_batches = [tracks_id[i : i + batch_size] for i in range(0, len(tracks_id), batch_size)]

        logging.info(
            "Adding %d tracks to playlist %s - %s [track_ids: %s]",
            len(tracks_id),
            self.id,
            self.name,
            ",".join(tracks_id),
        )

        successfully_added = []
        for i, batch in enumerate(tracks_id_batches):
            logging.info(f"Batch: {i + 1}/{len(tracks_id_batches)} ({len(batch)} tracks)")
            try:
                client.playlist_add_items(self.id, batch)
                successfully_added.extend(batch)
                logging.debug(f"Successfully added batch {i + 1}/{len(tracks_id_batches)}")
            except TypeError as e:
                logging.error(
                    "Failed to add batch %d/%d to playlist %s - %s: %s [track_ids: %s]",
                    i + 1,
                    len(tracks_id_batches),
                    self.id,
                    self.name,
                    e,
                    ",".join(batch),
                )

        logging.info(
            "Playlist %s - %s: successfully added %d/%d tracks",
            self.id,
            self.name,
            len(successfully_added),
            len(tracks_id),
        )

    def remove_tracks(self, track_ids, client):
        """Remove tracks from playlist and return IDs that were successfully removed.

        Args:
            track_ids: List of track IDs to remove
            client: Spotify API client

        Returns:
            List of track IDs that were successfully removed (empty if all failed)
        """
        batch_size = 100  # Spotify API limit for playlist remove items
        track_ids_batches = [track_ids[i : i + batch_size] for i in range(0, len(track_ids), batch_size)]
        successfully_removed = []

        logging.info(
            "Removing %d tracks from playlist %s - %s [track_ids: %s]",
            len(track_ids),
            self.id,
            self.name,
            ",".join(track_ids),
        )

        for i, batch in enumerate(track_ids_batches):
            logging.info(f"Remove batch: {i + 1}/{len(track_ids_batches)} ({len(batch)} tracks)")
            try:
                client.playlist_remove_all_occurrences_of_items(self.id, batch)
                successfully_removed.extend(batch)
                logging.debug(f"Successfully removed batch {i + 1}/{len(track_ids_batches)}")
            except TypeError as e:
                logging.error(
                    "Failed to remove batch %d/%d from playlist %s - %s: %s [track_ids: %s]",
                    i + 1,
                    len(track_ids_batches),
                    self.id,
                    self.name,
                    e,
                    ",".join(batch),
                )

        logging.info(
            "Playlist %s - %s: successfully removed %d/%d tracks",
            self.id,
            self.name,
            len(successfully_removed),
            len(track_ids),
        )

        return successfully_removed
