"""Unit tests for spotfm.spotify.playlist module."""

import contextlib
import sqlite3
from collections import Counter
from unittest.mock import patch

import pytest
from freezegun import freeze_time

from spotfm import sqlite, utils
from spotfm.spotify.artist import Artist
from spotfm.spotify.playlist import Playlist
from spotfm.spotify.track import Track


@pytest.mark.unit
class TestPlaylistInit:
    """Tests for Playlist initialization."""

    def test_playlist_init_with_url(self):
        """Test Playlist initialization with Spotify URL."""
        url = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
        playlist = Playlist(url)

        assert playlist.id == "37i9dQZF1DXcBWIGoYBM5M"
        assert playlist.name is None
        assert playlist.owner is None
        assert playlist.raw_tracks is None

    def test_playlist_init_with_id(self):
        """Test Playlist initialization with plain ID."""
        playlist = Playlist("test_playlist_id")

        assert playlist.id == "test_playlist_id"
        assert playlist.kind == "playlist"


@pytest.mark.unit
class TestPlaylistRepresentation:
    """Tests for Playlist string representations."""

    def test_playlist_repr(self):
        """Test Playlist __repr__ method."""
        playlist = Playlist("playlist1")
        playlist.owner = "user123"
        playlist.name = "Rock Classics"

        assert repr(playlist) == "Playlist(user123 - Rock Classics)"

    def test_playlist_str(self):
        """Test Playlist __str__ method."""
        playlist = Playlist("playlist1")
        playlist.owner = "spotify"
        playlist.name = "Today's Top Hits"

        assert str(playlist) == "spotify - Today's Top Hits"


@pytest.mark.unit
class TestPlaylistUpdateFromDb:
    """Tests for Playlist.update_from_db method."""

    def test_update_from_db_success(self, temp_database, monkeypatch):
        """Test successful update from database."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)

        # Insert test data
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        cursor.execute("INSERT INTO playlists VALUES ('playlist1', 'Test Playlist', 'user123', '2024-01-01')")
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist1', 'track1', '2024-01-01T00:00:00Z')")
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist1', 'track2', '2024-01-02T00:00:00Z')")
        conn.commit()
        conn.close()

        playlist = Playlist("playlist1")
        result = playlist.update_from_db()

        assert result is True
        assert playlist.name == "Test Playlist"
        assert playlist.owner == "user123"
        assert playlist.updated == "2024-01-01"
        assert len(playlist.raw_tracks) == 2
        assert playlist.tracks is None  # tracks are not hydrated by update_from_db()

    def test_update_from_db_not_found(self, temp_database, monkeypatch):
        """Test update from database when playlist not found."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)

        playlist = Playlist("nonexistent")
        result = playlist.update_from_db()

        assert result is False
        assert playlist.name is None

    def test_update_from_db_reads_snapshot_id(self, temp_database, monkeypatch):
        """Test that update_from_db reads snapshot_id when column exists."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)

        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        with contextlib.suppress(sqlite3.OperationalError):
            cursor.execute("ALTER TABLE playlists ADD COLUMN snapshot_id TEXT")
        cursor.execute(
            "INSERT INTO playlists (id, name, owner, updated_at, snapshot_id) VALUES ('playlist1', 'Test', 'user1', '2024-01-01', 'snap_abc')"
        )
        conn.commit()
        conn.close()

        playlist = Playlist("playlist1")
        result = playlist.update_from_db()

        assert result is True
        assert playlist.snapshot_id == "snap_abc"


@pytest.mark.unit
class TestPlaylistUpdateFromApi:
    """Tests for Playlist.update_from_api method."""

    @freeze_time("2024-03-15")
    def test_update_from_api_success(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test successful update from API."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        mock_spotify_client.playlist.return_value = {
            "id": "playlist123",
            "name": "My Playlist",
            "owner": {"id": "user123"},
        }

        mock_spotify_client.playlist_items.return_value = {
            "items": [
                {
                    "track": {"id": "track1"},
                    "added_at": "2024-01-01T00:00:00Z",
                },
                {
                    "track": {"id": "track2"},
                    "added_at": "2024-01-02T00:00:00Z",
                },
            ],
            "next": None,
        }

        # Mock individual track API responses
        def mock_track_response(id, market):
            return {
                "id": id,
                "name": f"Track {id[-1]}",
                "album": {"id": f"album{id[-1]}", "name": f"Album {id[-1]}"},
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.track.side_effect = mock_track_response

        # Mock individual album API responses
        def mock_album_response(id, market):
            return {
                "id": id,
                "name": f"Album {id[-1]}",
                "release_date": "2024-01-01",
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.album.side_effect = mock_album_response

        # Mock individual artist API responses
        def mock_artist_response(id):
            return {
                "id": id,
                "name": f"Artist {id[-1]}",
                "genres": ["rock"] if id[-1] == "1" else ["pop"],
            }

        mock_spotify_client.artist.side_effect = mock_artist_response

        playlist = Playlist("playlist123")

        with patch("spotfm.spotify.track.sleep"):
            playlist.update_from_api(mock_spotify_client)

        assert playlist.name == "My Playlist"
        assert playlist.owner == "user123"
        assert playlist.updated == "2024-03-15"
        assert len(playlist.raw_tracks) == 2
        assert len(playlist.tracks) == 2

    @freeze_time("2024-03-15")
    def test_update_from_api_sanitizes_name(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test that playlist name is sanitized."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        mock_spotify_client.playlist.return_value = {
            "id": "playlist123",
            "name": "John's Favorites",
            "owner": {"id": "user123"},
        }

        mock_spotify_client.playlist_items.return_value = {
            "items": [],
            "next": None,
        }

        playlist = Playlist("playlist123")
        playlist.update_from_api(mock_spotify_client)

        assert "'" not in playlist.name
        assert playlist.name == "Johns Favorites"

    @freeze_time("2024-03-15")
    def test_update_from_api_paginated_results(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test handling paginated playlist items."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        mock_spotify_client.playlist.return_value = {
            "id": "playlist123",
            "name": "Big Playlist",
            "owner": {"id": "user123"},
        }

        # First page
        first_page = {
            "items": [{"track": {"id": "track1"}, "added_at": "2024-01-01T00:00:00Z"}],
            "next": "next_url",
        }

        # Second page
        second_page = {
            "items": [{"track": {"id": "track2"}, "added_at": "2024-01-02T00:00:00Z"}],
            "next": None,
        }

        mock_spotify_client.playlist_items.return_value = first_page
        mock_spotify_client.next.return_value = second_page

        # Mock individual track API responses
        def mock_track_response(id, market):
            return {
                "id": id,
                "name": f"Track {id[-1]}",
                "album": {"id": f"album{id[-1]}", "name": f"Album {id[-1]}"},
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.track.side_effect = mock_track_response

        # Mock individual album API responses
        def mock_album_response(id, market):
            return {
                "id": id,
                "name": f"Album {id[-1]}",
                "release_date": "2024-01-01",
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.album.side_effect = mock_album_response

        # Mock individual artist API responses
        def mock_artist_response(id):
            return {"id": id, "name": f"Artist {id[-1]}", "genres": []}

        mock_spotify_client.artist.side_effect = mock_artist_response

        playlist = Playlist("playlist123")

        with patch("spotfm.spotify.track.sleep"):
            playlist.update_from_api(mock_spotify_client)

        assert len(playlist.raw_tracks) == 2
        mock_spotify_client.next.assert_called_once()

    @freeze_time("2024-03-15")
    def test_update_from_api_handles_relinked_tracks(
        self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client
    ):
        """Test that relinked tracks use the original track ID from linked_from."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        mock_spotify_client.playlist.return_value = {
            "id": "playlist123",
            "name": "Test Playlist",
            "owner": {"id": "user123"},
        }

        # Simulate a relinked track scenario
        # Track was originally track2, but Spotify relinked it to track1 for this market
        mock_spotify_client.playlist_items.return_value = {
            "items": [
                {
                    "track": {
                        "id": "track1",  # Relinked track ID
                        "linked_from": {"id": "track2"},  # Original track ID
                    },
                    "added_at": "2024-01-01T00:00:00Z",
                }
            ],
            "next": None,
        }

        # Mock individual track API response
        mock_spotify_client.track.return_value = {
            "id": "track2",
            "name": "Track 2",
            "album": {"id": "album2", "name": "Album 2"},
            "artists": [{"id": "artist2", "name": "Artist 2"}],
        }

        # Mock individual album API response
        mock_spotify_client.album.return_value = {
            "id": "album2",
            "name": "Album 2",
            "release_date": "2024-01-01",
            "artists": [{"id": "artist2", "name": "Artist 2"}],
        }

        # Mock individual artist API response
        mock_spotify_client.artist.return_value = {
            "id": "artist2",
            "name": "Artist 2",
            "genres": ["pop"],
        }

        playlist = Playlist("playlist123")

        with patch("spotfm.spotify.track.sleep"):
            playlist.update_from_api(mock_spotify_client)

        # Should use the original track ID from linked_from
        assert len(playlist.raw_tracks) == 1
        assert playlist.raw_tracks[0][0] == "track2"  # Original track ID, not track1
        assert playlist.raw_tracks[0][1] == "2024-01-01T00:00:00Z"

    @freeze_time("2024-03-15")
    def test_update_from_api_filters_null_tracks(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test that null tracks are filtered out."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        mock_spotify_client.playlist.return_value = {
            "id": "playlist123",
            "name": "Playlist with Nulls",
            "owner": {"id": "user123"},
        }

        mock_spotify_client.playlist_items.return_value = {
            "items": [
                {"track": {"id": "track1"}, "added_at": "2024-01-01T00:00:00Z"},
                {"track": None, "added_at": "2024-01-02T00:00:00Z"},  # Removed track
                {"track": {"id": "track2"}, "added_at": "2024-01-03T00:00:00Z"},
            ],
            "next": None,
        }

        # Mock individual track API responses
        def mock_track_response(id, market):
            return {
                "id": id,
                "name": f"Track {id[-1]}",
                "album": {"id": f"album{id[-1]}", "name": f"Album {id[-1]}"},
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.track.side_effect = mock_track_response

        # Mock individual album API responses
        def mock_album_response(id, market):
            return {
                "id": id,
                "name": f"Album {id[-1]}",
                "release_date": "2024-01-01",
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.album.side_effect = mock_album_response

        # Mock individual artist API responses
        def mock_artist_response(id):
            return {"id": id, "name": f"Artist {id[-1]}", "genres": []}

        mock_spotify_client.artist.side_effect = mock_artist_response

        playlist = Playlist("playlist123")

        with patch("spotfm.spotify.track.sleep"):
            playlist.update_from_api(mock_spotify_client)

        # Should only have 2 tracks (null track filtered out)
        assert len(playlist.raw_tracks) == 2

    @freeze_time("2024-03-15")
    def test_update_from_api_skips_on_snapshot_id_match(
        self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client
    ):
        """Test that update_from_api returns early when snapshot_id matches (unchanged playlist)."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        # Setup: Populate DB with playlist, tracks, albums, artists (all needed for DB hydration)
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO playlists (id, name, owner, updated_at) VALUES ('playlist123', 'Test Playlist', 'user123', '2024-01-01')"
        )
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist123', 'track1', '2024-01-01T00:00:00Z')")
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist123', 'track2', '2024-01-01T00:00:00Z')")
        # Insert full track/album/artist data so Track.get_tracks() loads from DB without API calls
        cursor.execute("INSERT INTO artists VALUES ('artist1', 'Artist 1', '2024-01-01')")
        cursor.execute("INSERT INTO artists_genres VALUES ('artist1', 'pop')")
        cursor.execute("INSERT INTO albums VALUES ('album1', 'Album 1', '2024-01-01', '2024-01-01')")
        cursor.execute("INSERT INTO tracks VALUES ('track1', 'Track 1', '2024-01-01', '2024-01-01', '2024-01-01')")
        cursor.execute("INSERT INTO tracks VALUES ('track2', 'Track 2', '2024-01-01', '2024-01-01', '2024-01-01')")
        cursor.execute("INSERT INTO tracks_artists VALUES ('track1', 'artist1')")
        cursor.execute("INSERT INTO tracks_artists VALUES ('track2', 'artist1')")
        cursor.execute("INSERT INTO albums_tracks VALUES ('album1', 'track1')")
        cursor.execute("INSERT INTO albums_tracks VALUES ('album1', 'track2')")
        conn.commit()
        conn.close()

        # Create a playlist with snapshot_id already set (simulating post-update_from_db state)
        playlist = Playlist("playlist123")
        playlist.name = "Test Playlist"
        playlist.owner = "user123"
        playlist.updated = "2024-01-01"
        playlist.snapshot_id = "snapshot_abc"
        playlist.raw_tracks = [("track1", "2024-01-01T00:00:00Z"), ("track2", "2024-01-01T00:00:00Z")]

        # Mock API response - returns same snapshot_id (unchanged)
        mock_spotify_client.playlist.return_value = {
            "name": "Test Playlist",
            "owner": {"id": "user123"},
            "snapshot_id": "snapshot_abc",  # Same snapshot (no change)
        }

        # Call update_from_api with unchanged snapshot_id
        with patch("spotfm.spotify.track.sleep"):
            playlist.update_from_api(mock_spotify_client)

        # Verify that neither playlist_items nor track batch API was called (optimization working)
        mock_spotify_client.playlist.assert_called_once()
        mock_spotify_client.playlist_items.assert_not_called()
        mock_spotify_client.tracks.assert_not_called()  # Tracks loaded from DB, not API

        # Verify state is correct for downstream sync_to_db
        assert playlist.snapshot_id == "snapshot_abc"
        assert playlist.updated == "2024-03-15"
        assert playlist.raw_tracks is not None
        assert len(playlist.raw_tracks) == 2
        assert playlist.tracks is not None  # Should be hydrated Track objects
        assert len(playlist.tracks) == 2

    def test_update_from_api_with_snapshot_id_column_in_db(
        self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client
    ):
        """Test update_from_api when snapshot_id column exists in database."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        # Setup: Add snapshot_id column and populate DB including full track/album/artist data
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        with contextlib.suppress(sqlite3.OperationalError):
            cursor.execute("ALTER TABLE playlists ADD COLUMN snapshot_id TEXT")
        cursor.execute(
            "INSERT INTO playlists (id, name, owner, updated_at, snapshot_id) VALUES ('playlist456', 'Old Playlist', 'user456', '2024-01-01', 'snapshot_xyz')"
        )
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist456', 'track1', '2024-01-01T00:00:00Z')")
        # Insert full track/album/artist data so Track.get_tracks() loads from DB without API calls
        cursor.execute("INSERT INTO artists VALUES ('artist1', 'Artist 1', '2024-01-01')")
        cursor.execute("INSERT INTO artists_genres VALUES ('artist1', 'pop')")
        cursor.execute("INSERT INTO albums VALUES ('album1', 'Album 1', '2024-01-01', '2024-01-01')")
        cursor.execute("INSERT INTO tracks VALUES ('track1', 'Track 1', '2024-01-01', '2024-01-01', '2024-01-01')")
        cursor.execute("INSERT INTO tracks_artists VALUES ('track1', 'artist1')")
        cursor.execute("INSERT INTO albums_tracks VALUES ('album1', 'track1')")
        conn.commit()
        conn.close()

        # Create playlist without pre-loading snapshot_id (fresh instance)
        playlist = Playlist("playlist456")

        # Mock API response - returns same snapshot_id
        mock_spotify_client.playlist.return_value = {
            "name": "Old Playlist",
            "owner": {"id": "user456"},
            "snapshot_id": "snapshot_xyz",  # Same snapshot
        }

        # Call update_from_api - should load snapshot_id from DB and skip playlist_items
        with patch("spotfm.spotify.track.sleep"):
            playlist.update_from_api(mock_spotify_client)

        # Verify optimization worked: snapshot_id loaded from DB, no item or track API calls
        assert playlist.snapshot_id == "snapshot_xyz"
        mock_spotify_client.playlist_items.assert_not_called()
        mock_spotify_client.tracks.assert_not_called()  # Tracks loaded from DB, not API
        assert playlist.tracks is not None
        assert len(playlist.tracks) == 1


@pytest.mark.unit
class TestPlaylistSyncToDb:
    """Tests for Playlist.sync_to_db method."""

    def test_sync_to_db_success(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test syncing playlist to database."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        playlist = Playlist("playlist123")
        playlist.name = "Test Playlist"
        playlist.owner = "user123"
        playlist.updated = "2024-01-01"
        playlist.raw_tracks = [("track1", "2024-01-01T00:00:00Z")]

        # Create mock tracks
        track1 = Track("track1")
        track1.name = "Track 1"
        track1.album_id = "album1"
        track1.updated = "2024-01-01"
        track1.artists = []

        playlist.tracks = [track1]

        # Mock album.get_album
        with patch("spotfm.spotify.track.Album.get_album"):
            playlist.sync_to_db(mock_spotify_client)

        # Verify playlist was inserted
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        playlist_data = cursor.execute(
            "SELECT id, name, owner, updated_at FROM playlists WHERE id = 'playlist123'"
        ).fetchone()
        playlist_tracks = cursor.execute("SELECT * FROM playlists_tracks WHERE playlist_id = 'playlist123'").fetchall()
        conn.close()

        assert playlist_data == ("playlist123", "Test Playlist", "user123", "2024-01-01")
        assert len(playlist_tracks) == 1
        assert playlist_tracks[0] == ("playlist123", "track1", "2024-01-01T00:00:00Z")

    def test_sync_to_db_removes_old_tracks(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test that sync_to_db removes tracks that are no longer in the playlist."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        # First sync: playlist with 3 tracks
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        cursor.execute("INSERT INTO playlists VALUES ('playlist123', 'Test Playlist', 'user123', '2024-01-01')")
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist123', 'track1', '2024-01-01T00:00:00Z')")
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist123', 'track2', '2024-01-02T00:00:00Z')")
        cursor.execute("INSERT INTO playlists_tracks VALUES ('playlist123', 'track3', '2024-01-03T00:00:00Z')")
        conn.commit()
        conn.close()

        # Second sync: playlist now only has track1 and track3 (track2 was removed)
        playlist = Playlist("playlist123")
        playlist.name = "Test Playlist"
        playlist.owner = "user123"
        playlist.updated = "2024-01-02"
        playlist.raw_tracks = [("track1", "2024-01-01T00:00:00Z"), ("track3", "2024-01-03T00:00:00Z")]

        track1 = Track("track1")
        track1.name = "Track 1"
        track1.album_id = "album1"
        track1.updated = "2024-01-01"
        track1.artists = []

        track3 = Track("track3")
        track3.name = "Track 3"
        track3.album_id = "album3"
        track3.updated = "2024-01-03"
        track3.artists = []

        playlist.tracks = [track1, track3]

        # Mock album.get_album
        with patch("spotfm.spotify.track.Album.get_album"):
            playlist.sync_to_db(mock_spotify_client)

        # Verify track2 was removed
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        playlist_tracks = cursor.execute(
            "SELECT track_id FROM playlists_tracks WHERE playlist_id = 'playlist123' ORDER BY track_id"
        ).fetchall()
        conn.close()

        # Should only have track1 and track3, track2 should be deleted
        assert len(playlist_tracks) == 2
        assert playlist_tracks[0][0] == "track1"
        assert playlist_tracks[1][0] == "track3"

    def test_sync_to_db_handles_duplicate_tracks(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test that sync_to_db handles playlists with the same track multiple times."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        # Playlist with track1 added twice (same track, different added_at timestamps)
        playlist = Playlist("playlist123")
        playlist.name = "Test Playlist"
        playlist.owner = "user123"
        playlist.updated = "2024-01-01"
        playlist.raw_tracks = [("track1", "2024-01-01T00:00:00Z"), ("track1", "2024-01-05T00:00:00Z")]

        track1 = Track("track1")
        track1.name = "Track 1"
        track1.album_id = "album1"
        track1.updated = "2024-01-01"
        track1.artists = []

        # tracks list should only have unique tracks
        playlist.tracks = [track1]

        # Mock album.get_album
        with patch("spotfm.spotify.track.Album.get_album"):
            playlist.sync_to_db(mock_spotify_client)

        # Verify only one entry is stored (first occurrence due to INSERT OR IGNORE)
        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        playlist_tracks = cursor.execute(
            "SELECT track_id, added_at FROM playlists_tracks WHERE playlist_id = 'playlist123'"
        ).fetchall()
        conn.close()

        # Should only have one entry (first one wins with INSERT OR IGNORE)
        assert len(playlist_tracks) == 1
        assert playlist_tracks[0] == ("track1", "2024-01-01T00:00:00Z")

    def test_sync_to_db_persists_snapshot_id(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test that sync_to_db writes snapshot_id when the column exists."""
        from spotfm.spotify.playlist import reset_snapshot_id_column_cache

        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)
        reset_snapshot_id_column_cache()

        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        with contextlib.suppress(sqlite3.OperationalError):
            cursor.execute("ALTER TABLE playlists ADD COLUMN snapshot_id TEXT")
        conn.commit()
        conn.close()

        playlist = Playlist("playlist123")
        playlist.name = "Test Playlist"
        playlist.owner = "user123"
        playlist.updated = "2024-01-01"
        playlist.snapshot_id = "snap_xyz"
        playlist.raw_tracks = [("track1", "2024-01-01T00:00:00Z")]

        track1 = Track("track1")
        track1.name = "Track 1"
        track1.album_id = "album1"
        track1.updated = "2024-01-01"
        track1.artists = []
        playlist.tracks = [track1]

        with patch("spotfm.spotify.track.Album.get_album"):
            playlist.sync_to_db(mock_spotify_client)

        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        row = cursor.execute("SELECT snapshot_id FROM playlists WHERE id = 'playlist123'").fetchone()
        conn.close()

        assert row is not None
        assert row[0] == "snap_xyz"


@pytest.mark.unit
class TestSnapshotIdColumnCache:
    """Tests for snapshot_id column cache management."""

    def test_reset_snapshot_id_column_cache(self, temp_database, monkeypatch):
        """Test that reset_snapshot_id_column_cache clears the cached value."""
        from spotfm.spotify import playlist as playlist_module

        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)

        # Populate cache by checking column existence
        playlist_module._check_snapshot_id_column()
        assert str(temp_database) in playlist_module._snapshot_id_column_cache

        # Reset should clear it
        playlist_module.reset_snapshot_id_column_cache()
        assert playlist_module._snapshot_id_column_cache == {}


@pytest.mark.unit
class TestPlaylistGetPlaylist:
    """Tests for Playlist.get_playlist class method."""

    def test_get_playlist_from_cache(self, temp_cache_dir, monkeypatch):
        """Test getting playlist from cache."""
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        # Create and cache a playlist
        cached_playlist = Playlist("cached123")
        cached_playlist.name = "Cached Playlist"
        cached_playlist.owner = "user123"
        utils.cache_object(cached_playlist)

        # Retrieve from cache
        playlist = Playlist.get_playlist("cached123")

        assert playlist.name == "Cached Playlist"
        assert playlist.owner == "user123"


@pytest.mark.unit
class TestPlaylistGetTracks:
    """Tests for Playlist.get_tracks method."""

    def test_get_tracks_success(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Test getting tracks from playlist."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        playlist = Playlist("playlist123")
        playlist.raw_tracks = [("track1", "2024-01-01"), ("track2", "2024-01-02")]

        # Mock individual track API responses
        def mock_track_response(id, market):
            return {
                "id": id,
                "name": f"Track {id[-1]}",
                "album": {"id": f"album{id[-1]}", "name": f"Album {id[-1]}"},
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.track.side_effect = mock_track_response

        # Mock individual album API responses
        def mock_album_response(id, market):
            return {
                "id": id,
                "name": f"Album {id[-1]}",
                "release_date": "2024-01-01",
                "artists": [{"id": f"artist{id[-1]}", "name": f"Artist {id[-1]}"}],
            }

        mock_spotify_client.album.side_effect = mock_album_response

        # Mock individual artist API responses
        def mock_artist_response(id):
            return {"id": id, "name": f"Artist {id[-1]}", "genres": []}

        mock_spotify_client.artist.side_effect = mock_artist_response

        with patch("spotfm.spotify.track.sleep"):
            tracks = playlist.get_tracks(mock_spotify_client)

        assert len(tracks) == 2


@pytest.mark.unit
class TestPlaylistGetPlaylistGenres:
    """Tests for Playlist.get_playlist_genres method."""

    def test_get_playlist_genres_success(self):
        """Test getting genre counts from playlist."""
        playlist = Playlist("playlist123")

        # Create mock tracks with artists and genres
        track1 = Track("track1")
        artist1 = Artist("artist1")
        artist1.genres = ["rock", "alternative"]
        track1.artists = [artist1]

        track2 = Track("track2")
        artist2 = Artist("artist2")
        artist2.genres = ["rock", "pop"]
        track2.artists = [artist2]

        playlist.tracks = [track1, track2]

        genres = playlist.get_playlist_genres()

        assert isinstance(genres, Counter)
        assert genres["rock"] == 2
        assert genres["alternative"] == 1
        assert genres["pop"] == 1


@pytest.mark.unit
class TestPlaylistAddTracks:
    """Tests for Playlist.add_tracks method."""

    def test_add_tracks_single_batch(self, mock_spotify_client):
        """Test adding tracks in single batch."""
        playlist = Playlist("playlist123")

        track1 = Track("track1")
        track1.id = "track1"

        track2 = Track("track2")
        track2.id = "track2"

        tracks = [track1, track2]

        playlist.add_tracks(tracks, mock_spotify_client)

        mock_spotify_client.playlist_add_items.assert_called_once_with("playlist123", ["track1", "track2"])

    def test_add_tracks_multiple_batches(self, mock_spotify_client):
        """Test adding tracks across multiple batches."""
        playlist = Playlist("playlist123")

        # Create 5 tracks with batch_size of 2
        tracks = []
        for i in range(1, 6):
            track = Track(f"track{i}")
            track.id = f"track{i}"
            tracks.append(track)

        playlist.add_tracks(tracks, mock_spotify_client)

        # Should make 1 call (5 tracks fit in default batch_size of 50)
        assert mock_spotify_client.playlist_add_items.call_count == 1

    def test_add_tracks_handles_errors(self, mock_spotify_client):
        """Test that errors are caught and logged."""
        playlist = Playlist("playlist123")

        track = Track("track1")
        track.id = "track1"

        mock_spotify_client.playlist_add_items.side_effect = TypeError("Test error")

        # Should not raise, just print error
        playlist.add_tracks([track], mock_spotify_client)


@pytest.mark.unit
class TestPlaylistRemoveTracks:
    """Tests for Playlist.remove_tracks method."""

    def test_remove_tracks_single_batch(self, mock_spotify_client):
        """Test removing tracks in single batch."""
        playlist = Playlist("playlist123")
        track_ids = ["track1", "track2"]

        result = playlist.remove_tracks(track_ids, mock_spotify_client)

        mock_spotify_client.playlist_remove_all_occurrences_of_items.assert_called_once_with(
            "playlist123", ["track1", "track2"]
        )
        assert result == track_ids

    def test_remove_tracks_multiple_batches(self, mock_spotify_client):
        """Test removing tracks across multiple batches."""
        playlist = Playlist("playlist123")

        # Create 250 track IDs to exceed batch_size of 100
        track_ids = [f"track{i}" for i in range(1, 251)]

        playlist.remove_tracks(track_ids, mock_spotify_client)

        # Should make 3 calls: 100 + 100 + 50
        assert mock_spotify_client.playlist_remove_all_occurrences_of_items.call_count == 3

    def test_remove_tracks_batch_size_100(self, mock_spotify_client):
        """Test that batches are limited to 100 items."""
        playlist = Playlist("playlist123")

        # Create 150 track IDs
        track_ids = [f"track{i}" for i in range(1, 151)]

        playlist.remove_tracks(track_ids, mock_spotify_client)

        # Should make 2 calls: 100 + 50
        assert mock_spotify_client.playlist_remove_all_occurrences_of_items.call_count == 2

        # Verify call arguments
        calls = mock_spotify_client.playlist_remove_all_occurrences_of_items.call_args_list
        assert len(calls[0][0][1]) == 100  # First batch has 100 items
        assert len(calls[1][0][1]) == 50  # Second batch has 50 items

    def test_remove_tracks_handles_errors(self, mock_spotify_client):
        """Test that errors are caught and return empty list."""
        playlist = Playlist("playlist123")

        track_ids = ["track1"]

        mock_spotify_client.playlist_remove_all_occurrences_of_items.side_effect = TypeError("Test error")

        # Should not raise, return empty list for failed batch
        result = playlist.remove_tracks(track_ids, mock_spotify_client)
        assert result == []

    def test_remove_tracks_partial_failure(self, mock_spotify_client):
        """Test partial failure with multiple batches."""
        playlist = Playlist("playlist123")

        # Create 250 track IDs to get 3 batches
        track_ids = [f"track{i}" for i in range(1, 251)]

        # Fail on second batch
        side_effects = [None, TypeError("Batch 2 failed"), None]
        mock_spotify_client.playlist_remove_all_occurrences_of_items.side_effect = side_effects

        # Should return tracks from successful batches (100 + 50 = 150)
        result = playlist.remove_tracks(track_ids, mock_spotify_client)
        assert len(result) == 150
        assert result == track_ids[:100] + track_ids[200:]

    def test_remove_tracks_empty_list(self, mock_spotify_client):
        """Test removing empty track list."""
        playlist = Playlist("playlist123")

        result = playlist.remove_tracks([], mock_spotify_client)

        # Should not call API and return empty list
        mock_spotify_client.playlist_remove_all_occurrences_of_items.assert_not_called()
        assert result == []


@pytest.mark.unit
class TestParameterizedQueries:
    """Regression tests for issue #65: values must be bound as parameters, never interpolated into SQL."""

    def test_sync_to_db_with_quotes_in_values(self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client):
        """Playlist id/name/snapshot_id containing quotes are stored verbatim."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        playlist = Playlist("playlist'1")
        playlist.name = "It's a Playlist"
        playlist.owner = "user'1"
        playlist.updated = "2024-01-01"
        playlist.snapshot_id = "snap'1"
        playlist.raw_tracks = [("track'1", "2024-01-01T00:00:00Z")]

        track1 = Track("track'1")
        track1.name = "Track 1"
        track1.album_id = "album1"
        track1.updated = "2024-01-01"
        track1.artists = []
        playlist.tracks = [track1]

        with patch("spotfm.spotify.track.Album.get_album"):
            playlist.sync_to_db(mock_spotify_client)

        conn = sqlite3.connect(str(temp_database))
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT id, name, owner, snapshot_id FROM playlists WHERE id = ?", ("playlist'1",)
        ).fetchone()
        pt = cursor.execute(
            "SELECT playlist_id, track_id, added_at FROM playlists_tracks WHERE playlist_id = ?", ("playlist'1",)
        ).fetchone()
        conn.close()

        assert row == ("playlist'1", "It's a Playlist", "user'1", "snap'1")
        assert pt == ("playlist'1", "track'1", "2024-01-01T00:00:00Z")

    def test_update_from_db_with_quote_in_id(self, temp_database, monkeypatch):
        """update_from_db reads back a playlist whose id contains a quote."""
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)

        conn = sqlite3.connect(temp_database)
        conn.execute(
            "INSERT INTO playlists VALUES (?, ?, ?, ?)", ("playlist'1", "Quote Playlist", "user1", "2024-01-01")
        )
        conn.execute("INSERT INTO playlists_tracks VALUES (?, ?, ?)", ("playlist'1", "track1", "2024-01-01T00:00:00Z"))
        conn.commit()
        conn.close()

        playlist = Playlist("playlist'1")
        assert playlist.update_from_db() is True
        assert playlist.name == "Quote Playlist"
        assert playlist.raw_tracks == [("track1", "2024-01-01T00:00:00Z")]

    def test_sync_to_db_with_none_added_at_keeps_membership(
        self, temp_database, temp_cache_dir, monkeypatch, mock_spotify_client
    ):
        """Regression test: added_at=None must not drop the playlists_tracks row.

        playlists_tracks.added_at is NOT NULL, so binding NULL makes INSERT OR IGNORE
        silently skip the row after the membership DELETE — losing the track from the
        playlist. The old f-string code stored the literal 'None'; keep that behavior.
        """
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)

        playlist = Playlist("playlist1")
        playlist.name = "Test Playlist"
        playlist.owner = "user1"
        playlist.updated = "2024-01-01"
        playlist.snapshot_id = "snap1"
        playlist.raw_tracks = [("track1", None)]

        track1 = Track("track1")
        track1.name = "Track 1"
        track1.album_id = "album1"
        track1.updated = "2024-01-01"
        track1.artists = []
        playlist.tracks = [track1]

        with patch("spotfm.spotify.track.Album.get_album"):
            playlist.sync_to_db(mock_spotify_client)

        conn = sqlite3.connect(str(temp_database))
        row = conn.execute(
            "SELECT playlist_id, track_id, added_at FROM playlists_tracks WHERE playlist_id = ?", ("playlist1",)
        ).fetchone()
        conn.close()

        assert row == ("playlist1", "track1", "None")


@pytest.mark.unit
class TestPlaylist429Backoff:
    """update_from_api wraps client.playlist/playlist_items/next with 429 backoff."""

    @pytest.fixture(autouse=True)
    def _isolate_db(self, temp_database, monkeypatch):
        """Redirect DB access to a temp database.

        update_from_api() calls _check_snapshot_id_column() which opens and
        migrates sqlite.DATABASE. Without isolation, these tests could modify
        a developer's real database.
        """
        monkeypatch.setattr(utils, "DATABASE", temp_database)
        monkeypatch.setattr(sqlite, "DATABASE", temp_database)
        sqlite.migrate_database_schema(temp_database)

    def test_playlist_metadata_429_then_success(self, monkeypatch):
        from unittest.mock import MagicMock

        from spotipy.exceptions import SpotifyException

        from spotfm.spotify import ratelimit

        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        client = MagicMock()
        client.playlist.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "2"}),
            {"name": "PL", "owner": {"id": "user1"}, "snapshot_id": "snap1"},
        ]
        client.playlist_items.return_value = {"items": [], "next": None}

        playlist = Playlist("pl1")
        playlist.update_from_api(client)

        assert playlist.name == "PL"
        assert client.playlist.call_count == 2
        assert sleeps == [2 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_playlist_items_429_then_success(self, monkeypatch):
        from unittest.mock import MagicMock

        from spotipy.exceptions import SpotifyException

        from spotfm.spotify import ratelimit

        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        client = MagicMock()
        client.playlist.return_value = {"name": "PL", "owner": {"id": "user1"}, "snapshot_id": "snap1"}
        client.playlist_items.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "3"}),
            {"items": [], "next": None},
        ]

        playlist = Playlist("pl1")
        playlist.update_from_api(client)

        assert client.playlist_items.call_count == 2
        assert sleeps == [3 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_next_page_429_then_success(self, monkeypatch):
        from unittest.mock import MagicMock

        from spotipy.exceptions import SpotifyException

        from spotfm.spotify import ratelimit

        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        client = MagicMock()
        client.playlist.return_value = {"name": "PL", "owner": {"id": "user1"}, "snapshot_id": "snap1"}
        client.playlist_items.return_value = {"items": [], "next": "page2"}
        client.next.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "1"}),
            {"items": [], "next": None},
        ]

        playlist = Playlist("pl1")
        playlist.update_from_api(client)

        assert client.next.call_count == 2
        assert sleeps == [1 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_exhausted_reraises(self, monkeypatch):
        from unittest.mock import MagicMock

        from spotipy.exceptions import SpotifyException

        from spotfm.spotify import ratelimit

        monkeypatch.setattr(ratelimit, "sleep", lambda s: None)
        client = MagicMock()
        client.playlist.side_effect = SpotifyException(429, -1, "rate limited", headers={"Retry-After": "1"})

        playlist = Playlist("pl1")
        with pytest.raises(SpotifyException) as exc_info:
            playlist.update_from_api(client)

        assert exc_info.value.http_status == 429
        assert client.playlist.call_count == ratelimit.RATE_LIMIT_MAX_ATTEMPTS
