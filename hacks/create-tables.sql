-- DROP TABLE playlists;
CREATE TABLE IF NOT EXISTS playlists(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  owner TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  snapshot_id TEXT          -- Spotify snapshot ID to detect unchanged playlists
);

-- DROP TABLE tracks;
-- Tracks table with lifecycle tracking
-- created_at: When track was first discovered (never changes)
-- last_seen_at: Last time track appeared in any playlist (updated on sync)
-- NOTE: Orphaned tracks (not in playlists_tracks) are INTENTIONALLY preserved
--       to prevent re-discovery by discover_from_playlists feature.
--       DO NOT delete orphaned tracks without understanding impact on discovery.
CREATE TABLE IF NOT EXISTS tracks(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_at TEXT,      -- When first discovered
  last_seen_at TEXT,    -- Last seen in any playlist
  liked INTEGER DEFAULT 0, -- 1 when in Liked Songs (saved tracks)
  liked_at TEXT,        -- When the track was saved to Liked Songs (Spotify added_at)
  duration_ms INTEGER   -- Track duration from the Spotify API payload (duplicate categorization)
);

-- DROP TABLE albums;
CREATE TABLE IF NOT EXISTS albums(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  release_date TEXT,
  updated_at TEXT NOT NULL
);;

-- DROP TABLE artists;
CREATE TABLE IF NOT EXISTS artists(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- DROP TABLE playlists_tracks;
CREATE TABLE IF NOT EXISTS playlists_tracks(
  playlist_id TEXT NOT NULL,
  track_id TEXT NOT NULL,
  added_at TEXT NOT NULL,
  PRIMARY KEY (playlist_id, track_id),
  FOREIGN KEY (playlist_id) REFERENCES playlists (id),
  FOREIGN KEY (track_id) REFERENCES tracks (id)
);

-- DROP TABLE tracks_artists;
CREATE TABLE IF NOT EXISTS tracks_artists(
  track_id TEXT NOT NULL,
  artist_id TEXT NOT NULL,
  PRIMARY KEY (track_id, artist_id),
  FOREIGN KEY (track_id) REFERENCES tracks (id),
  FOREIGN KEY (artist_id) REFERENCES artists (id)
);

-- DROP TABLE albums_tracks;
CREATE TABLE IF NOT EXISTS albums_tracks(
  album_id TEXT NOT NULL,
  track_id TEXT NOT NULL,
  PRIMARY KEY (album_id, track_id),
  FOREIGN KEY (album_id) REFERENCES albums (id),
  FOREIGN KEY (track_id) REFERENCES tracks (id)
);

-- DROP TABLE artists_genres;
CREATE TABLE IF NOT EXISTS artists_genres(
  artist_id TEXT NOT NULL,
  genre TEXT NOT NULL,
  PRIMARY KEY (artist_id, genre),
  FOREIGN KEY (artist_id) REFERENCES artists (id)
);

-- DROP TABLE albums_artists;
CREATE TABLE IF NOT EXISTS albums_artists(
   album_id TEXT NOT NULL,
   artist_id TEXT NOT NULL,
   PRIMARY KEY (album_id, artist_id),
   FOREIGN KEY (album_id) REFERENCES albums (id),
   FOREIGN KEY (artist_id) REFERENCES artists (id)
 );

-- Persisted sync state for Liked Songs (single row, id = 1)
CREATE TABLE IF NOT EXISTS liked_sync_state(
  id INTEGER PRIMARY KEY CHECK (id = 1),
  spotify_total INTEGER,   -- Last Spotify saved-tracks total observed by update_liked_tracks
  newest_added_at TEXT     -- added_at of the top item at the last sync
);

-- DROP TABLE plays;
-- Listening history, polled from GET /me/player/recently-played (sync-plays)
-- or imported once from a Spotify Extended Streaming History export (import-history).
-- played_at: ISO 8601 UTC timestamp as returned by Spotify (display only — never sort by it as text,
--   mixed second/ms precision breaks lexical order; use played_at_ms instead)
-- played_at_ms: same instant in ms since epoch (full precision for polled plays, second precision
--   for imports), used as the `after` cursor for incremental polls and as the numeric
--   ordering/dedup key
-- name/artists are denormalized from the API payload so play counting never needs API calls
CREATE TABLE IF NOT EXISTS plays(
  track_id TEXT NOT NULL,
  played_at TEXT NOT NULL,
  played_at_ms INTEGER NOT NULL,
  name TEXT NOT NULL,
  artists TEXT NOT NULL,
  PRIMARY KEY (track_id, played_at_ms)
);

CREATE INDEX IF NOT EXISTS idx_plays_played_at ON plays(played_at_ms);
