import logging
import sys

import requests
import spotipy
from spotipy.oauth2 import CacheFileHandler, SpotifyOAuth
from urllib3.util.retry import Retry

from spotfm import sqlite
from spotfm.spotify.constants import REDIRECT_URI, SCOPE, TOKEN_CACHE_FILE
from spotfm.spotify.misc import resolve_playlist_patterns_to_ids
from spotfm.spotify.playlist import Playlist
from spotfm.spotify.ratelimit import call_with_429_backoff

# TODO:
# - use query params instead of f-strings
#    (https://docs.python.org/3/library/sqlite3.html#sqlite3-placeholders)


def _no_retry_session():
    """Requests session whose adapter never auto-retries and never raises MaxRetryError.

    spotipy's own Retry leaves raise_on_status=True with status_forcelist
    (429, 500, 502, 503, 504): even with retries=0/status_retries=0, a 429/5xx
    response is "retried" once and then surfaces as a synthetic MaxRetryError,
    which spotipy converts to SpotifyException(429) WITHOUT the response
    headers — losing Retry-After. With raise_on_status=False and an empty
    status_forcelist, error responses pass through untouched and spotipy's
    raise_for_status() produces the real SpotifyException with status and
    headers attached. Rate limiting is done via sleep() and explicit 429
    backoff instead.
    """
    session = requests.Session()
    retry = Retry(total=0, status=0, raise_on_status=False, status_forcelist=())
    adapter = requests.adapters.HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class Client:
    def __init__(self, client_id, client_secret, redirect_uri=REDIRECT_URI, scope=SCOPE):
        handler = CacheFileHandler(cache_path=TOKEN_CACHE_FILE)
        self.client = spotipy.Spotify(
            requests_session=_no_retry_session(),
            auth_manager=SpotifyOAuth(
                client_id=client_id,
                client_secret=client_secret,
                redirect_uri=redirect_uri,
                scope=scope,
                cache_handler=handler,
            ),
        )

    def get_playlists_id(self, excluded_playlists=None):
        if excluded_playlists is None:
            excluded_playlists = []
        playlists_ids = []
        user = call_with_429_backoff(self.client.current_user)["id"]

        def filter_playlists(playlists):
            for playlist in playlists["items"]:
                if playlist["owner"]["id"] == user and playlist["id"] not in excluded_playlists:
                    yield playlist["id"]

        playlists = call_with_429_backoff(self.client.current_user_playlists)
        for playlist in filter_playlists(playlists):
            playlists_ids.append(playlist)
        while playlists["next"]:
            playlists = call_with_429_backoff(self.client.next, playlists)
            for playlist in filter_playlists(playlists):
                playlists_ids.append(playlist)

        return playlists_ids

    def update_playlists(self, excluded_playlists=None, playlists_patterns=None):
        """
        Update playlists from Spotify API.

        Refetches playlist metadata and track lists. Track/album/artist
        metadata is preserved in cache/DB since it rarely changes.

        Liked Songs (saved tracks) are NOT synced here: they are a separate
        library with its own sync, triggered by the update-liked command/job.

        Args:
            excluded_playlists: List of playlist IDs to exclude
            playlists_patterns: Playlist ID(s) or SQL LIKE pattern(s) to filter playlists by name
                               Can be a single string or list of strings.
                               Examples: "3iunZ1EyEIWUv3irhm1Au1" (exact ID)
                                        "%Discover%" (name pattern)
                                        ["playlist1", "playlist2"] (multiple patterns)
                               If provided, only updates playlists matching these filters
        """
        if excluded_playlists is None:
            excluded_playlists = []

        if playlists_patterns:
            # Resolve patterns to playlist IDs (supports both exact IDs and LIKE patterns)
            playlist_ids = resolve_playlist_patterns_to_ids(playlists_patterns)
        else:
            # Update all playlists
            playlist_ids = self.get_playlists_id(excluded_playlists)

        total_playlists = len(playlist_ids)
        total_tracks = 0

        for idx, playlist_id in enumerate(playlist_ids, 1):
            print(f"fetching playlist {playlist_id} ({idx}/{total_playlists})", file=sys.stderr, flush=True)
            # sync_to_db=False avoids a redundant sync inside get_playlist; we sync explicitly below.
            # refresh=True fetches latest playlist metadata and track IDs.
            # update_from_db() loads the existing snapshot_id so update_from_api() can skip
            # re-fetching playlist items when the playlist hasn't changed.
            # Track.get_tracks() is called with refresh=False (default) to respect cache.
            playlist = Playlist.get_playlist(playlist_id, self.client, refresh=True, sync_to_db=False)
            playlist.sync_to_db(self.client)
            track_count = len(playlist.raw_tracks) if playlist.raw_tracks else 0
            total_tracks += track_count
            logging.info("Synced %d tracks from playlist %s - %s to database", track_count, playlist.id, playlist.name)

        print(f"synced {total_playlists} playlists ({total_tracks} total tracks)", file=sys.stderr, flush=True)

        # For full updates, remove playlists that are no longer in the user's Spotify library
        # (e.g. playlists deleted since the last sync). Targeted pattern updates leave other
        # playlists intact intentionally, so cleanup is skipped in that case.
        if not playlists_patterns:
            con = sqlite.get_db_connection(sqlite.DATABASE)
            cur = con.cursor()
            if playlist_ids:
                placeholders = ",".join(["?"] * len(playlist_ids))
                cur.execute(f"DELETE FROM playlists_tracks WHERE playlist_id NOT IN ({placeholders})", playlist_ids)
                cur.execute(f"DELETE FROM playlists WHERE id NOT IN ({placeholders})", playlist_ids)
            else:
                # Full update with zero playlists: remove all previously stored playlists
                cur.execute("DELETE FROM playlists_tracks")
                cur.execute("DELETE FROM playlists")
            con.commit()
            logging.info("Cleaned up %d deleted playlists from database", len(playlist_ids))
