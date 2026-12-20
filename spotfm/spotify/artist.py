import logging
from datetime import date
from time import sleep

from spotfm import sqlite, utils
from spotfm.spotify.ratelimit import call_with_429_backoff
from spotfm.utils import cache_object, retrieve_object_from_cache


class Artist:
    kind = "artist"

    def __init__(self, id, client=None, refresh=False):
        logging.debug("Initializing Artist %s", id)
        self.id = utils.parse_url(id)
        self.name = None
        self.genres = []
        self.updated = None

    def __repr__(self):
        return f"Artist({self.name})"

    def __str__(self):
        return self.name

    @classmethod
    def get_artist(cls, id, client=None, refresh=False, sync_to_db=True):
        artist = retrieve_object_from_cache(cls.kind, id)
        if artist is not None and (client is None or not refresh):
            return artist

        artist = Artist(id, client)
        if client is not None and (not artist.update_from_db() or refresh):
            artist.update_from_api(client)
            cache_object(artist)
            if sync_to_db:
                artist.sync_to_db()
        return artist

    @classmethod
    def get_artists(cls, artist_ids, client=None, refresh=False, sync_to_db=True, rate_limit=True):
        """Fetch multiple artists efficiently by calling individual API endpoints.

        Args:
            rate_limit: If False, skip inter-call sleep (caller is responsible for rate limiting)
        """
        if not artist_ids:
            return []

        # Remove duplicates while preserving order
        unique_ids = list(dict.fromkeys(artist_ids))

        # Try cache/DB first
        artists_dict = {}
        ids_to_fetch = []

        for artist_id in unique_ids:
            artist = retrieve_object_from_cache(cls.kind, artist_id)
            if artist is not None and (client is None or not refresh):
                artists_dict[artist_id] = artist
            else:
                artist = Artist(artist_id, client)
                if client is not None and (not artist.update_from_db() or refresh):
                    ids_to_fetch.append(artist_id)
                else:
                    artists_dict[artist_id] = artist

        # Fetch missing artists individually (Spotify removed batch endpoint)
        if ids_to_fetch and client is not None:
            for i, artist_id in enumerate(ids_to_fetch):
                try:
                    artist = cls.get_artist(artist_id, client, refresh=refresh, sync_to_db=sync_to_db)
                    if artist.name is not None:
                        artists_dict[artist_id] = artist
                except (KeyError, ValueError) as e:
                    # Artist not found, deleted, or unavailable on Spotify.
                    # Note: transient API errors (429, 5xx) are not auto-retried by the Spotify client
                    # (configured with retries=0) and will be handled by the generic Exception handler below.
                    logging.debug(f"Artist {artist_id} not found or unavailable: {e}")
                except Exception as e:
                    # API/HTTP or other unexpected error - log but continue
                    logging.warning(f"Unexpected error fetching artist {artist_id}: {e}")
                # Rate limiting: sleep between individual calls (if enabled)
                if rate_limit and i < len(ids_to_fetch) - 1:
                    sleep(0.05)

        # Return in original order
        return [artists_dict.get(artist_id) for artist_id in artist_ids if artist_id in artists_dict]

    def update_from_db(self):
        try:
            self.name, self.updated = sqlite.select_db(
                sqlite.DATABASE, "SELECT name, updated_at FROM artists WHERE id == ?", (self.id,)
            ).fetchone()
        except TypeError:
            logging.debug("Artist ID %s not found in database", self.id)
            return False
        results = sqlite.select_db(
            sqlite.DATABASE, "SELECT genre FROM artists_genres WHERE artist_id == ?", (self.id,)
        ).fetchall()
        self.genres = [col[0] for col in results]
        logging.debug("Artist ID %s retrieved from database", self.id)
        return True

    def update_from_api(self, client):
        logging.info("Fetching artist %s from api", self.id)
        artist = call_with_429_backoff(client.artist, self.id)
        self.name = utils.sanitize_string(artist["name"])
        self.genres = [utils.sanitize_string(genre) for genre in artist["genres"]]
        self.updated = str(date.today())

    def sync_to_db(self):
        logging.info("Syncing artist %s to database", self.id)
        statements = []
        statements.append(("INSERT OR IGNORE INTO artists VALUES (?, ?, ?)", (self.id, self.name, self.updated)))
        if len(self.genres) > 0:
            placeholders = ",".join(["(?, ?)"] * len(self.genres))
            params = []
            for genre in self.genres:
                params.extend([self.id, utils.sanitize_string(genre)])
            statements.append((f"INSERT OR IGNORE INTO artists_genres VALUES {placeholders}", tuple(params)))
        logging.debug(statements)
        sqlite.execute_statements(sqlite.DATABASE, statements)
