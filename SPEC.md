# spotfm Specification

**This document is the source of truth for spotfm's architecture, design decisions, and features.**

Last updated: 2026-03-15

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Core Architecture](#core-architecture)
3. [Data Model](#data-model)
4. [Caching Strategy](#caching-strategy)
5. [Entity Lifecycle](#entity-lifecycle)
6. [Orphaned Tracks & Track Lifecycle](#orphaned-tracks--track-lifecycle)
7. [Liked Songs (Saved Tracks) Support](#liked-songs-saved-tracks-support)
8. [Features & Commands](#features--commands)
9. [Critical Design Decisions](#critical-design-decisions)
10. [Testing Strategy](#testing-strategy)
11. [Future Enhancements](#future-enhancements)

---

## Project Overview

**spotfm** is a Python library and CLI tool for interacting with the Spotify API. It enables users to:

- Manage Spotify playlists
- Discover new tracks from existing playlists
- Find duplicate tracks (by ID or similarity)
- Analyze music library with offline database queries
- Track listening history from Spotify (recently played)

### Philosophy

- **Offline-first**: Data syncs to local SQLite for querying without API calls
- **Smart caching**: Three-tier caching reduces API usage and improves performance
- **Lifecycle tracking**: Tracks maintain timestamps to enable intelligent discovery
- **Intentional deletion**: Tracks intentionally removed are never re-discovered

### Technologies

- **Language**: Python 3.14+ (PEP 758 bracketless exception syntax)
- **APIs**: Spotify Web API (spotipy)
- **Database**: SQLite with lifecycle tracking
- **Caching**: Pickle files for individual entities
- **Testing**: pytest with 240+ tests, ≥90% coverage target
- **Build**: uv (fast Python package manager), hatchling (build backend)

---

## Core Architecture

### Module Organization

```
spotfm/
├── cli.py              # CLI entry point, argument parsing
├── spotify/
│   ├── client.py       # Spotify API wrapper, playlist filtering
│   ├── track.py        # Track entity with lifecycle tracking
│   ├── album.py        # Album entity with relationships
│   ├── artist.py       # Artist entity with genres
│   ├── playlist.py     # Playlist entity with batch operations
│   ├── dupes.py        # Duplicate detection (ID, fuzzy match)
│   ├── misc.py         # High-level commands (discover, add, remove, count)
│   ├── plays.py        # Listening history (recently-played poll, play counts, history import)
│   └── constants.py    # SCOPE, MARKET, etc.
├── sqlite.py           # SQLite singleton connection, schema migrations
└── utils.py            # Config parsing, caching, string sanitization
```

### Key Design Principles

1. **Separation of Concerns**: CLI logic separate from business logic
2. **Entity Pattern**: All Spotify entities follow identical lifecycle pattern
3. **Caching Hierarchy**: Multiple cache levels reduce API calls
4. **Singleton Connection**: Single persistent SQLite connection for performance
5. **Idempotent Operations**: Safe to run commands multiple times
6. **Rate Limiting**: Sleep calls protect against Spotify 429 errors

---

## Data Model

### Core Entities

#### Track
- `id`: Spotify track ID (primary key)
- `name`: Track title
- `album_id`: Reference to Album
- `artists_id`: List of Artist IDs (many-to-many)
- `release_date`: Album release date
- `updated_at`: Last API update timestamp
- `created_at`: First discovery timestamp (immutable)
- `last_seen_at`: Last appearance in any playlist (updated on sync)
- `liked`: 1 when the track is in Liked Songs (saved tracks), 0 otherwise
- `liked_at`: When the track was saved to Liked Songs (Spotify `added_at`)
- `genres`: Aggregated from artists (not stored, computed)

#### Album
- `id`: Spotify album ID (primary key)
- `name`: Album title
- `release_date`: Release date
- `artists_id`: List of Artist IDs
- `updated_at`: Last API update timestamp

#### Artist
- `id`: Spotify artist ID (primary key)
- `name`: Artist name
- `genres`: List of genres
- `updated_at`: Last API update timestamp

#### Playlist
- `id`: Spotify playlist ID (primary key)
- `name`: Playlist name
- `owner`: Playlist owner ID
- `snapshot_id`: Spotify snapshot ID for change detection
- `updated_at`: Last API update timestamp

### Relationship Tables

- `playlists_tracks`: Many-to-many with `added_at` timestamp
- `tracks_artists`: Links tracks to artists
- `albums_tracks`: Links albums to tracks
- `albums_artists`: Links albums to artists
- `artists_genres`: Links artists to genres (many genres per artist)

### Sync State Tables

- `liked_sync_state`: single row (`id = 1`); `spotify_total` and `newest_added_at` observed
  at the last liked sync — the fast-path comparison state (see [Liked Songs Support](#liked-songs-saved-tracks-support))

### Listening History

- `plays`: rows polled from `GET /me/player/recently-played` (`sync-plays`, hourly web job) or
  imported once from a Spotify Extended Streaming History export (`import-history`)
  - `track_id` + `played_at_ms` (primary key, dedupes overlapping polls); `played_at` ISO string,
    `played_at_ms` ms-since-epoch used as the incremental `after` cursor
  - `name`/`artists` denormalized from the API payload so play counting never needs API calls
  - Indexed on `played_at_ms`

---

## Caching Strategy

spotfm implements **three-tier caching** to minimize API calls:

### Tier 1: Pickle Cache
- **Location**: `~/.cache/spotfm/{kind}/{id}.pickle`
- **Speed**: Fastest (file I/O only)
- **Scope**: Individual entities only
- **Lifetime**: Persistent across sessions

### Tier 2: SQLite Database
- **Location**: `~/.spotfm/spotify.db`
- **Speed**: Fast (local queries)
- **Scope**: All entities and relationships
- **Lifetime**: Persistent across sessions
- **Benefit**: Offline querying, relationship navigation

### Tier 3: Spotify API
- **Speed**: Slow (network latency + rate limiting)
- **Rate limit**: ~10 requests/second
- **Sleep pattern**:
  - Track fetches via `Track.get_tracks()`: 0.1s between individual track API calls
  - Album fetches via `Album.get_albums()`: 0.05s between album API calls
  - Artist fetches via `Artist.get_artists()`: 0.05s between artist API calls
  - Note: Spotify removed batch endpoints (Feb 2026); all fetches now use individual endpoints
  - Proactive rate limiting prevents 429 Too Many Requests errors
- **Fallback**: Used when data not in Tier 1 or 2, or `refresh=True`

### Cache Hit Order

```
get_track(id, client)
  ↓ (1) Check pickle cache
  ├─ Hit: return cached track
  ├─ Miss: (2) Check SQLite database
  │    ├─ Hit: load from DB, write to pickle, return
  │    └─ Miss: (3) Fetch from Spotify API
  │         ├─ Update cache and DB
  │         └─ Return fresh track
```

---

## Entity Lifecycle

All entities (Track, Album, Artist, Playlist) follow this lifecycle:

### 1. Entry Point: `get_{entity}(id, client, refresh=False, sync_to_db=True)`

```python
from spotfm.spotify.track import Track

track = Track.get_track("spotify:track:123", client)
```

**Parameters:**
- `id`: Spotify ID or full URI
- `client`: Spotipy client instance
- `refresh`: Force fetch from API (skip cache)
- `sync_to_db`: Save to database after loading

### 2. Loading Phase

a. **Cache load via `utils.retrieve_object_from_cache(kind, id)`**: Load from pickle file
   - If exists and not stale: return early

b. **`update_from_db(client)`**: Load from SQLite
   - If exists: populate from database, write pickle, return

c. **`update_from_api(client)`**: Fetch from Spotify API
   - Make API call with rate limiting
   - Populate all attributes
   - Load related entities (recursive calls to get_album, get_artists)

### 3. Persistence: `sync_to_db()`

- Save entity to SQLite
- Insert/update relationships (album, artists, genres)
- Update `updated_at` timestamp
- Set `created_at` on first insert (immutable)
- Update `last_seen_at` on every sync

---

## Orphaned Tracks & Track Lifecycle

### Orphaned Tracks (CRITICAL)

**Definition**: Tracks in the `tracks` table but not in any playlist (zero rows in `playlists_tracks`)

**Purpose**: Serve as a "negative cache" to prevent re-discovering intentionally removed tracks

**Behavior**: `discover_from_playlists` skips orphaned tracks

**Lifecycle**:
1. User adds track to playlist → created in database
2. User removes track from playlist → becomes orphaned
3. `discover_from_playlists` runs → skips orphaned track
4. Track accumulates in database (never deleted)
5. If user re-adds track to new playlist → `last_seen_at` updates

**Why never delete orphaned tracks**:
- User intentionally removed the track → don't re-discover
- Deleting would cause re-discovery on next run → user frustration
- Tracks not seen in 90+ days could be cleaned with explicit opt-in

### Track Lifecycle Timestamps

- **`created_at`**: Set on first discovery, never changes (immutable)
- **`last_seen_at`**: Updated every time track appears in a playlist
- **Purpose**: Enable intelligent discovery and optional cleanup

---

## Liked Songs (Saved Tracks) Support

Liked Songs is the Spotify saved-tracks library, not a playlist: `current_user_playlists`
never returns it, so it has its own sync, `misc.update_liked_tracks()`, triggered
exclusively by the standalone `update-liked` command / web button. `update-playlists`
is playlists-only.

### Storage

- `tracks.liked` (0/1) and `tracks.liked_at` (Spotify `added_at`) — added by the automatic
  schema migration; a column on `tracks` keeps queries simple and survives the
  `update_playlists` cleanup (which deletes playlists not in the library).
- Unliked tracks keep their `tracks` row with `liked = 0` (negative cache, consistent with
  orphan handling); `liked_at` is kept for history.
- `Track.sync_to_db()` preserves `liked`/`liked_at` across playlist re-syncs (COALESCE on the
  existing row); liked state is only ever changed by `update_liked_tracks` via explicit UPDATEs.
- Relinked tracks are stored under their original ID (`linked_from`), consistent with playlist sync.

### Change Detection (no snapshot for the saved library)

Spotify exposes no snapshot for saved tracks. The sync relies on three API primitives:

1. **Fast path (no changes)**: `GET /me/tracks` returns items most-recent-first. Nothing
   changed — 1 API request, no DB writes — when the first page matches the state observed at
   the last sync (persisted in `liked_sync_state`: same `total` and same top `added_at`), or
   when the total matches the stored liked count and the top item's `added_at` is not newer
   than `MAX(liked_at)`. The stored state matters because unavailable items (track null)
   count in the API total and can be the newest item, but never get a `tracks` row — the
   liked count alone can stay permanently below the API total. Either signal is only
   trusted when the first page's `added_at` ordering is valid.
2. **Additions**: walk pages collecting items with `added_at > MAX(liked_at)`, stopping at the
   first older item. Metadata is fetched only for tracks missing a `tracks` row (most liked
   tracks are already synced via playlists and cost no API calls). Two fetch quirks are
   handled: pickle-cache hits from `Track.get_tracks()` are persisted explicitly (cache hits
   return without a DB write), and relinked additions are hydrated under their original ID
   from the raw saved item (fetching them would persist under the market replacement ID,
   leaving the original ID without a row).
3. **Removals**: no signal exists. Whenever the fast path fails, all stored liked IDs are
   verified with `GET /me/library/contains` (40 IDs/request, the API limit — spotipy routes
   the saved-tracks contains check there, not to the deprecated `/me/tracks/contains`, which
   allowed 50). IDs returning false get `liked = 0`.
4. **Ordering violation fallback**: each fetched page's `added_at` ordering is validated
   before the threshold cutoff is applied. If `added_at` is observed to increase (the
   newest-first assumption broken), the cutoff is disabled and the walk completes as a
   full walk — the only safe fallback. Violations in pages beyond the cutoff are
   unobservable; any observed violation is treated as making the result untrustworthy.

**API budget (~11,000 liked tracks)**: 1 request when unchanged, ~275 when something changed
(1-2 pages + contains sweep at 40 ids/request), ~220 pages + per-track fetches for tracks
not already in DB on first sync.

**Known limitation**: a track whose metadata fetch fails during a sync (API error,
unavailable) stays unmarked forever — the threshold walk stops at the newest stored
`liked_at` and never revisits older additions. The deficit self-heals only via a full walk
(an observed ordering violation) or a database rebuild. Same-ms `added_at` ties at the
threshold are also skipped by the `<=` cutoff.

### Interaction with other features

- **discover_from_playlists**: liked-only tracks are now in the DB, so discover treats them as
  known/orphaned and skips them (accepted behavior change: you already like them).
- **find-tracks / web /tracks**: `find_tracks_by_criteria` uses LEFT JOINs; `playlist_patterns=None`
  returns playlist members and liked tracks (mirroring count-tracks union semantics — pure
  orphans, tracks neither in a playlist nor liked, are excluded), `NO_PLAYLIST_PATTERN`
  ("none") selects tracks in zero playlists (the explicit window into the negative cache),
  and `liked=True/False` filters by liked state. The web /tracks page exposes both as
  filters plus a Liked column.
- **count-tracks**: total is the union of playlist tracks and liked tracks (pure orphans
  excluded); a separate liked count is printed and logged as a 4th CSV column
  (`liked_tracks`) in `log_track_counts`.
- **find-liked-only**: CLI command listing liked tracks in zero playlists (with `-o` CSV export).

---

## Features & Commands

### Spotify Commands

#### `update-playlists`
**Purpose**: Sync all configured playlists from Spotify to local database

**Behavior**:
1. Fetch all playlists from Spotify
2. For each playlist: fetch all tracks via paginated API calls
3. Create/update Track, Album, Artist entities
4. Update `playlists_tracks` relationships with `added_at` timestamps
5. Log progress and summary
6. (Optional with `--log-counts`) Append track counts to CSV log file

Playlists only: Liked Songs are not synced here (see the `update-liked` command).

**Rate limiting**: 0.1s between individual track API calls (Spotify batch endpoints removed Feb 2026)

**Options**:
- `--log-counts`: After update completes, log track counts to CSV file
  - Appends row with timestamp, total track count and liked track count
  - Optionally tracks secondary pattern (e.g., "IR%" for new tracks)
  - CSV location: `~/.spotfm/track-counts.csv` (configurable via `track_counts_log`)
  - Pattern tracking: Optional via `new_tracks_pattern` config

**Configuration** (optional in `spotfm.toml`):
```toml
[spotify]
# Track count logging (both optional)
track_counts_log = "~/.spotfm/track-counts.csv"  # CSV log location
new_tracks_pattern = "IR%"                        # Pattern for secondary count (e.g., "IR%", "New%")
```

**Examples**:
```bash
# Basic: Just update playlists
spfm spotify update-playlists

# Update and log counts (logs total tracks only)
spfm spotify update-playlists --log-counts

# With pattern configured in spotfm.toml, logs both total and pattern-specific counts
spfm spotify update-playlists --log-counts
```

#### `update-liked`
**Purpose**: Sync Liked Songs (saved tracks) — the only trigger for the liked sync

**Behavior**: the incremental liked sync described in
[Liked Songs Support](#liked-songs-saved-tracks-support): 1 API request when
nothing changed, `added_at` threshold walk for additions, contains sweep for
removals, and track-count logging at the end.

**Web**: an "Update liked songs" button (dashboard and playlists pages) starts
an `update-liked` job equivalent to the command.

**Log Output Examples**:
Without pattern configured:
```csv
timestamp;total_tracks;pattern_tracks
2026-03-15 09:30;14204;
2026-03-15 14:45;14205;
```

With `new_tracks_pattern = "IR%"` configured:
```csv
timestamp;total_tracks;pattern_tracks
2026-03-15 09:30;14204;3637
2026-03-15 14:45;14205;3640
```

#### `discover-from-playlists`
**Purpose**: Find new tracks in source playlists and add to discover playlist

**Algorithm**:
1. Load all tracks from source playlists
2. Create Track objects (cache hits → skip API calls)
3. Query database for orphaned tracks
4. Filter: new tracks = source tracks - database tracks - orphaned tracks
5. Add filtered tracks to destination playlist
6. Sync destination playlist to database

**Orphaned Track Handling**:
- Skip any track that exists in `tracks` table but no playlists
- Preserves user's intentional removals

**Example**:
```bash
spfm spotify discover-from-playlists
```

#### `remove-tracks-from-playlist`
**Purpose**: Remove tracks from a Spotify playlist using a file of track IDs

**Behavior**:
1. Read track IDs from file (supports Spotify URLs and plain IDs)
2. Batch remove from Spotify playlist (batch size: 100 per API call)
3. Remove from local database `playlists_tracks` table
4. **Preserve orphaned tracks** in `tracks` table (negative cache for discover)

**Database Impact**:
- Removes entries from `playlists_tracks` table
- Does NOT delete from `tracks` table (tracks become orphaned)
- Orphaned tracks prevent re-discovery on future runs
- Aligns with discover workflow: deleted tracks should stay deleted

**Example**:
```bash
# Create file with track IDs (one per line)
echo "4iV5W9uYEdYUVa79Axb7Rh" > remove.txt
echo "spotify:track:1301WleyT98MSxVHPZCA6M" >> remove.txt

# Remove from playlist
spfm spotify remove-tracks-from-playlist -p <playlist_id> -f remove.txt
```

#### `find-duplicate-ids`
**Purpose**: Find tracks appearing in multiple playlists (exact ID match)

**Implementation**:
- Query database only (no API calls)
- GROUP BY track_id, find where count(playlists) > 1
- Outputs CSV-compatible comma-separated format (playlists,artists,track) with ANSI color codes
- Results sorted alphabetically by playlists, then artists, then track name

**Example**:
```bash
spfm spotify find-duplicate-ids
spfm spotify find-duplicate-ids > dupes.csv  # Pipe to file (includes ANSI codes)
spfm spotify find-duplicate-ids | sed 's/\x1b\[[0-9;]*m//g' > dupes.csv  # Strip colors
```

#### `find-duplicate-names`
**Purpose**: Find similar tracks using fuzzy string matching

**Implementation**:
- Query all tracks from database
- Use rapidfuzz with 4 algorithms: ratio, partial_ratio, token_sort_ratio, token_set_ratio
- Configurable similarity threshold (0-100, default 95)
- Outputs CSV-compatible comma-separated format (playlists1,playlists2,artists1,artists2,track1,track2,score) with ANSI color codes
- Results sorted alphabetically by playlist pairs, artists, and track names
- Playlist pairs normalized to alphabetical order for consistent output

**Example**:
```bash
spfm spotify find-duplicate-names -t 90
spfm spotify find-duplicate-names > similar.csv  # Pipe to file (includes ANSI codes)
spfm spotify find-duplicate-names | sed 's/\x1b\[[0-9;]*m//g' > similar.csv  # Strip colors
```

**Two-Pass Algorithm**:
- **Pass 1** (Prefix-based): Groups tracks by first 3 characters, compares within groups
  - Reduces comparisons from O(n²) to manageable size
  - Fast for "common variations" like "Song", "Song Remix", "Song Edit"
- **Pass 2** (Cross-prefix): Checks tracks with shared artists across different prefixes
  - Catches variations like "Song (Original Mix)" vs "SONG (Dub Remix)"
  - Lower threshold (90 by default) since artist match is already confirmed

**Playlist Pair Normalization**:
- Playlist names are sorted alphabetically before joining (e.g., "IR-Inbox,Discover" not "Discover,IR-Inbox")
- Ensures consistent output regardless of discovery order
- Prevents duplicate rows for same pair discovered in different orders

**CSV Output Quoting**:
- Uses Python's csv.writer with QUOTE_MINIMAL to properly escape special characters
- Handles commas, quotes, and newlines in playlist/artist/track names
- ANSI color codes only added when outputting to TTY (terminal)

#### `find-relinked-tracks`
**Purpose**: Find tracks that Spotify replaced (relinked due to artist merges, etc.)

**Implementation**:
- Query tracks with relink information from Spotify API
- Export to CSV with original and new track IDs

### Play History Commands

#### `sync-plays`
**Purpose**: Poll `GET /me/player/recently-played` and store new plays in the `plays` table

- Incremental: the `after` cursor is the newest stored `played_at_ms`; one API call (max 50 items) in the common case
- `(track_id, played_at_ms)` primary key dedupes overlaps; relinked tracks stored under their original (`linked_from`) ID
- Episodes and unavailable tracks are skipped
- Runs hourly as a recurring web-app job while the container is up; plays made while the poller is down are lost (accepted trade-off — the endpoint only retains the ~50 most recent plays)
- Requires the `user-read-recently-played` OAuth scope (part of `SCOPE`)

#### `recent-plays`
**Purpose**: List tracks played often enough to review, from the local `plays` table (no API calls)

**Parameters**:
- `--period`: Period in days for the in-period count (default: config or 90)
- `-s, --plays-minimum`: Minimum total plays to include (default: config or 2)
- `--period-minimum`: Minimum plays within the period window (default: config or 2)
- `-i, --interactive`: Open results in `$EDITOR` with automatic deduplication (default: false)

**Config Defaults** (optional in `spotfm.toml`):
```toml
[plays]
period = 90
plays_minimum = 2
period_minimum = 2
poll_interval_seconds = 3600
```

**Output**: List of tracks with format: `Artist - Title - period_plays - total_plays - url`

**Examples**:
```bash
# Tracks played at least twice in the last 90 days
spfm spotify recent-plays

# Custom window and thresholds
spfm spotify recent-plays --period 30 -s 3 --period-minimum 2

# Interactive mode with deduplication in editor
spfm spotify recent-plays -i
```

#### `import-history`
**Purpose**: One-time seed of the `plays` table from a Spotify Extended Streaming History export

```bash
spfm spotify import-history -f ~/Downloads/my_spotify_data   # directory of JSON files
```

- Requires the extended format (entries with `spotify_track_uri` + `ts`); podcasts and legacy entries are skipped
- Deduped against existing plays by primary key, plus a whole-second overlap check so a listen already polled at ms precision is not counted twice

#### `plays-feed`
**Purpose**: Raw play log, newest first, from the local `plays` table (no API calls)

- `--window`: `7`, `30`, `90`, or `all` (default: 7); `--page`: 1-based page number (default: 1)
- SQL-backed LIMIT/OFFSET pagination (100 per page) so the full history is never loaded into memory

### Play History Web Pages

- `/plays`: raw play log — time-window selector (7/30/90/all days, default 7), paginated 100/page, timestamps displayed in the browser's timezone
- `/plays/frequent`: the threshold view (tracks played at least N times, equivalent to `recent-plays`), with the same filters as the CLI command
- Both share the core `play_feed()` / `recent_plays()` queries in `spotfm/spotify/plays.py`; a "Sync plays now" button starts a `sync-plays` job (also polled hourly automatically while the app runs)

---

## Critical Design Decisions

### 1. Orphaned Tracks as Negative Cache

**Decision**: Keep deleted tracks in database, skip them in discovery

**Rationale**:
- User removes track intentionally
- Next discovery run should not re-add it
- Prevents "why does this keep coming back?" frustration
- One-way flow: discovery adds, user removes, discovery respects removal

**Alternative Considered**: Delete tracks from database
- ❌ Would cause re-discovery of removed tracks
- ❌ Loses information about what user removed
- ❌ No way to prevent repeated re-adding

### 2. Three-Tier Caching

**Decision**: Pickle + SQLite + API hierarchy

**Rationale**:
- Pickle: Fast for single-entity lookups
- SQLite: Fast for complex queries and offline use
- API: Authoritative source, used as last resort

**Alternative Considered**: Only API calls with in-memory cache
- ❌ No offline querying capability
- ❌ Requires API calls for every operation
- ❌ Slow for large playlists

### 3. Singleton Database Connection

**Decision**: Global module-level SQLite connection, reused by all code

**Rationale**:
- SQLite file-based mode is single-writer, thread-limited
- Persistent connection reduces overhead
- Automatic cleanup via atexit handler

**Alternative Considered**: Connection pool
- ❌ SQLite doesn't benefit from pooling (file-based)
- ❌ More complexity
- ❌ Concurrent writes still blocked

### 4. String Sanitization for SQL Safety

**Decision**: All SQL uses parameterized statements (`?` placeholders); values are bound, never interpolated. `utils.sanitize_string()` still strips single quotes from user-facing strings as defense-in-depth.

**Rationale**:
- F-string SQL fully migrated to parameterized queries (#65): `sqlite.select_db()`/`query_db_select()` with params, `sqlite.execute_statements()` for multi-statement writes, `sqlite.execute_many()` for batched writes
- Only structural SQL (e.g. `?`-placeholder lists for IN clauses) is built with f-strings; values always go through parameters
- Sanitize at CLI boundary as defense-in-depth

**Example**:
```python
from spotfm.utils import sanitize_string

playlist_name = sanitize_string(user_input)  # Removes single quotes
```

### 5. Rate Limiting via Sleep Calls, Parallel Execution & 429 Backoff

**Decision**: Strategic sleep() calls to prevent Spotify 429 errors; parallel execution for improved performance; reactive Retry-After backoff for when 429s do occur

**Rate Limiting Strategy**:
- **Spotify general rate**: ~10 requests/second (0.1s sleep between operations)
- **Spotify album/artist metadata**: ~20 requests/second (0.05s sleep for faster hydration)
- **Parallelized track fetching**: ThreadPoolExecutor maintains ~10 req/s via submission-based rate limiting

**Locations & Implementation**:

**Track Fetching (Phase 2) - Parallelized**:
- ThreadPoolExecutor with 5 workers, 0.1s submission delay (implemented in Track.get_tracks parallel fetch phase)
- Parallelizes individual `client.track()` API calls while maintaining ~10 Spotify req/s effective rate
- 35-40% performance improvement (2.5 min → 1.5 min for 500+ new tracks)
- Rate limiting via submission delay (0.1s between task submissions) maintains same total API load as sequential

**Album/Artist Batch Fetches**:
- Individual API calls: 0.05s sleep between album/artist API calls (~20 req/s) (Album.get_albums and Artist.get_artists methods)
- Sequential after parallel track phase (sequential post-processing step in Track.get_tracks)
- Faster rate acceptable since these are already-discovered metadata (lower priority than new tracks)

**Other Operations**:
- Playlist track additions: 0.1s between each track addition (playlist modification helpers in misc.py)
- Liked Songs sync: 0.1s between `/me/tracks` pages, between 40-URI contains chunks, and between relinked hydrations (`misc.update_liked_tracks`; relinked hydrations can burst a few single-entity fetches internally)

**Implementation Details**:
- ThreadPoolExecutor hides 200ms network latency across 5 concurrent workers
- Sequential DB sync after parallel fetches (SQLite is single-writer)
- Error handling: individual fetch failures logged and skipped
- Thread-safe for read-only operations (spotipy's requests.Session)

**Rationale**:
- Spotify rate limit: ~10 requests/second
- Individual endpoints required (batch endpoints removed Feb 2026)
- Parallel execution doesn't increase API load, just hides network latency
- Proactive sleep prevents 429 Too Many Requests errors
- No retries configured (client uses retries=0); sleep is the primary strategy. The client
  injects a `requests.Session` with `Retry(total=0, status=0, raise_on_status=False,
  status_forcelist=())` so 429/5xx responses surface as real `SpotifyException`s with
  headers (Retry-After) intact — spotipy's own adapter would turn them into synthetic
  header-less errors. This invariant is pinned by `tests/test_client.py`.

**Reactive 429 Retry-After backoff** (issue #82):
- Shared helper `call_with_429_backoff(fn, *args, **kwargs)` in `spotfm/spotify/ratelimit.py`
  (a neutral module with no spotfm.spotify imports, avoiding cycles). On
  `SpotifyException(http_status=429)` it sleeps `Retry-After` (0 if missing/malformed)
  plus `RATE_LIMIT_BACKOFF_MARGIN` (0.5s), retrying up to `RATE_LIMIT_MAX_ATTEMPTS` (5)
  attempts; re-raises the last 429 when exhausted; non-429 errors propagate immediately.
- Wrapped call sites: client `current_user()`/`current_user_playlists()`/`next()`;
  playlist `playlist()`/`playlist_items()`/`next()`; track `update_from_api()`;
  album `update_from_api()`; artist `update_from_api()`; plays `sync_plays()`;
  misc discover-path `playlist_items()`/`next()`/`track()` and all liked-sync calls.
- Intentionally unprotected: per-track 429s inside the `Track.get_tracks()`
  ThreadPoolExecutor — the per-track handler swallows the error (silent skip, retried
  next sync). Wrapping each worker would multiply request pressure against the shared
  rate budget when many concurrent workers all hit 429 simultaneously.
- Also intentionally unprotected: playlist write endpoints (`add_tracks` /
  `remove_tracks` calling `client.playlist_add_items()` /
  `client.playlist_remove_all_occurrences_of_items()`). A 429 on a write raises
  `SpotifyException` which propagates uncaught (the `except TypeError` handlers
  don't catch it), aborting the entire operation. Writes are user-initiated
  and infrequent, unlike the high-volume read paths above; the caller can
  retry the whole operation.

**Do not remove** rate-limiting sleep without understanding impact.

### 6. Logging Architecture: Dual-Handler Strategy

**Decision**: Separate root logger into two independent handlers (console + file) with different levels

**Strategy**:
- **Root logger**: Starts at INFO level (captures all INFO+ records from all code)
- **Console handler**: Defaults to WARNING, configurable via flags
  - `--info`: Sets console to INFO (operational debugging visible)
  - `-v`/`--verbose`: Sets console to DEBUG (developer details) + root to DEBUG (enable debug records)
- **File handler**: Always at INFO, writes to `~/.spotfm/spotfm.log` (audit trail)
  - RotatingFileHandler: 1MB max size with 3 backups
  - UTF-8 encoding for non-ASCII track/playlist names
  - Graceful fallback if filesystem unavailable (permission denied, read-only home, etc.)

**Rationale**:
- **Visibility**: Progress output visible by default without flags (user doesn't need --info to see what's happening)
- **Auditability**: All INFO+ events captured to file for debugging and issue remediation
- **Performance**: LogRecords only created when root logger level allows (DEBUG level only with -v)
- **Internationalization**: UTF-8 encoding handles non-Latin characters in track metadata
- **Resilience**: Graceful degradation if audit log can't be written

**Implementation Details**:
```python
# cli.py logging setup
root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)  # Enable INFO+ records

# File handler: always captures INFO+
file_handler = RotatingFileHandler(
    ~/.spotfm/spotfm.log,
    maxBytes=1_000_000,
    backupCount=3,
    encoding="utf-8"
)
file_handler.setLevel(logging.INFO)

# Console handler: user-configurable (default WARNING)
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.WARNING)  # Default: errors only

# After arg parsing, adjust levels based on flags
if args.info:
    console_handler.setLevel(logging.INFO)
if args.verbose:
    console_handler.setLevel(logging.DEBUG)
    root_logger.setLevel(logging.DEBUG)  # Enable debug records
```

**Log Destinations**:
| Trigger | Destination | Level | Content |
|---------|-----------|-------|---------|
| Default | stderr (progress prints) | always | Real-time progress feedback |
| Default | ~/.spotfm/spotfm.log | INFO | API calls, DB changes, operations |
| `--info` | stderr | INFO | Operational details |
| `-v` | stderr | DEBUG | Entity lifecycle, raw SQL |

**Alternative Considered**: Single logger level for both handlers
- ❌ Would require --info to see audit log (users can't run long operations without flags)
- ❌ Or audit log would capture DEBUG noise (defeats the purpose)
- ❌ Performance overhead from creating unused DEBUG LogRecords

---

## Testing Strategy

### Test Organization

Tests are organized by type and marked accordingly:

- `@pytest.mark.unit`: Fast unit tests, no I/O
- `@pytest.mark.integration`: Integration tests using temp databases
- `@pytest.mark.slow`: Long-running tests

### Database Isolation (CRITICAL)

All tests MUST use temporary databases:

```python
def test_track_sync(self, temp_database, temp_cache_dir, monkeypatch):
    monkeypatch.setattr(utils, "DATABASE", temp_database)
    monkeypatch.setattr(utils, "CACHE_DIR", temp_cache_dir)
    # Now test uses temp database, not ~/.spotfm/spotify.db
```

### Fixtures

**conftest.py** provides:
- `temp_database`: Fresh SQLite with complete schema
- `temp_cache_dir`: Temporary cache directory
- `mock_spotify_client`: Mock Spotipy client with sample responses
- `sample_*_data`: Sample entity data for testing
- `reset_module_state`: Auto-run cleanup (clears global caches)

### Coverage Requirements

- **Target**: ≥90% coverage on modified code
- **Measurement**: Branch coverage (lines + branches)
- **Enforcement**: Pre-commit validation

### CI/CD

GitHub Actions runs on all PRs:
- Python 3.14 (only supported version)
- Multiple platforms (Ubuntu, macOS)
- Full test suite

---

## Future Enhancements

See [TODO.md](TODO.md) for detailed specifications:

### Planned Features (Priority Order)

1. **Logging Improvements** (HIGH)
   - Better progress output during long operations
   - Summary results (e.g., "discovered 12 new tracks from Indie Mix")
   - Less noise in standard output mode

2. **Duplicate Detection Improvements** (MEDIUM)
   - Smart suffix parsing (ignore "- 2011 remaster", "- Nouvelle Ecole")
   - Better track core comparison

3. **Random Playlist Generator** (LOW)
   - Command: `spfm spotify random-playlist <size>`
   - Config: `random_exclude_playlists`, `random_history_runs`
   - Tracks selection without replacement
   - Implementation effort: ~1-2 hours

4. **CHANGELOG Automation** (LOW)
   - Auto-generate release notes from commits
   - Maintain CHANGELOG.md format

---

## References

- **User Documentation**: [README.md](README.md)
- **FAQ**: [FAQ.md](FAQ.md)
- **Contributing Guide**: [CONTRIBUTING.md](CONTRIBUTING.md)
- **Agent Guidance**: [AGENTS.md](AGENTS.md)
- **Roadmap**: [TODO.md](TODO.md)
- **Release Notes**: [CHANGELOG.md](CHANGELOG.md)

---

**Last Updated**: 2026-03-08
**Maintainer**: @jmlrt
