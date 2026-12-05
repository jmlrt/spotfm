# spotfm

A Python library and CLI tool for interacting with the Spotify API. Focuses on playlist management, track discovery, and music library analytics. Data syncs to a local SQLite database for offline querying and analysis.

## Features

- **Spotify Integration**: Manage playlists, discover tracks, analyze library
- **Listening History**: Poll Spotify recently-played hourly and find tracks you replayed
- **Local Database**: SQLite backend for offline querying and analytics
- **Duplicate Detection**: Find duplicate tracks by ID and fuzzy-match similar tracks
- **Smart Caching**: Three-tier caching (pickle → SQLite → API) for performance

## Installation

### Prerequisites
- Python 3.14 or higher
- [uv](https://docs.astral.sh/uv/) (fast Python package manager)

### Setup

```bash
# Clone the repository
git clone https://github.com/jmlrt/spotfm.git
cd spotfm

# Install dependencies (creates .venv)
make install
# or directly:
uv sync --all-extras
```

## Configuration

Configuration is stored in `~/.spotfm/spotfm.toml`. Start by copying the example:

```bash
cp spotfm.example.toml ~/.spotfm/spotfm.toml
```

**Required settings:**

```toml
[spotify]
client_id = "your_spotify_client_id"
client_secret = "your_spotify_client_secret"
excluded_playlists = ["Playlist Name 1", "Playlist Name 2"]
sources_playlists = ["Source Playlist 1", "Source Playlist 2"]
discover_playlist = "Discover Weekly"

[plays]  # optional; listening-history defaults
# period = 90
# plays_minimum = 2
# period_minimum = 2
# poll_interval_seconds = 3600
```

**OAuth tokens** are automatically cached in `~/.spotfm/spotify-token-cache`.

## Quick Start

### Spotify Commands

```bash
# Update all playlists with latest tracks
spfm spotify update-playlists

# Sync Liked Songs (saved tracks) only
spfm spotify update-liked

# Update playlists AND log track counts (with optional pattern tracking)
spfm spotify update-playlists --log-counts

# Discover new tracks from source playlists (adds to discover_playlist)
spfm spotify discover-from-playlists

# Add tracks from a file (one per line, format: "artist - track")
spfm spotify add-tracks-from-file tracks.txt

# Remove tracks from a playlist (one per line, track ID or Spotify URL)
spfm spotify remove-tracks-from-playlist -p <playlist_id> -f remove.txt

# Count total tracks (in playlists or liked) and liked tracks
spfm spotify count-tracks

# List liked tracks that are in no playlist
spfm spotify find-liked-only
spfm spotify find-liked-only -o liked-only.csv  # Save to CSV

# Find duplicate track IDs (same track in multiple playlists)
spfm spotify find-duplicate-ids
spfm spotify find-duplicate-ids > output.csv  # Save to CSV

# Find similar track names (fuzzy matching)
spfm spotify find-duplicate-names
spfm spotify find-duplicate-names -t 90          # Adjust similarity threshold (0-100)
spfm spotify find-duplicate-names > output.csv  # Save to CSV

# Find relinked tracks (Spotify replaces deleted tracks)
spfm spotify find-relinked-tracks
spfm spotify find-relinked-tracks -o output.csv  # Save to CSV
```

### Parsing Duplicate Detection Output

The `find-duplicate-ids` and `find-duplicate-names` commands output clean CSV to stdout — no ANSI codes, ready for piping or saving to a file.

**Column reference**:
- `find-duplicate-ids`: `playlists,artists,track`
- `find-duplicate-names`: `playlists1,playlists2,artists1,artists2,track1,track2,score`

**Field quoting**: Fields are automatically quoted when they contain commas, quotes, or newlines. The csv.writer ensures proper escaping for safe parsing.

### Listening History Commands

Listening history comes from Spotify's recently-played endpoint (free, no Last.FM needed).
The webapp polls it hourly while running; you can also poll manually:

```bash
# Poll new plays into the local database
spfm spotify sync-plays

# List tracks played at least twice in the last 90 days (local query, no API calls)
spfm spotify recent-plays

# Custom window/thresholds, or open results in your editor
spfm spotify recent-plays --period 30 -s 3 --period-minimum 2
spfm spotify recent-plays -i

# One-time seed from a Spotify Extended Streaming History export (spotify.com account data)
spfm spotify import-history -f ~/Downloads/my_spotify_data
```

**Configuration** (optional, in `spotfm.toml`):
```toml
[plays]
period = 90          # window in days for the in-period play count
plays_minimum = 2    # minimum total plays to include
period_minimum = 2   # minimum plays within the window
```

### Track Count Logging

Track playlist statistics over time using the `--log-counts` flag with `update-playlists`:

```bash
spfm spotify update-playlists --log-counts
```

`update-liked` (CLI and web) appends a row automatically after each successful sync — no flag needed.

Appends a row to `~/.spotfm/track-counts.csv` after each run. Customize via `spotfm.toml`:

```toml
[spotify]
# Optional: custom log location (default: ~/.spotfm/track-counts.csv)
track_counts_log = "~/.spotfm/track-counts.csv"

# Optional: pattern for secondary tracking (default: none)
# Examples: "IR%", "New%", "Inbox%", "Discover%"
new_tracks_pattern = "IR%"
```

**Output without pattern:**
```csv
timestamp;total_tracks;pattern_tracks;liked_tracks
2026-03-15 09:30;14204;;11000
2026-03-15 14:45;14205;;11003
```

**Output with pattern configured:**
```csv
timestamp;total_tracks;pattern_tracks;liked_tracks
2026-03-15 09:30;14204;3637;11000
2026-03-15 14:45;14205;3640;11003
```

Pre-existing 3-column files are migrated in place on the next logged run (old rows keep an empty `liked_tracks` cell).

Use for tracking library growth, auditing new track additions, or workflow analytics. Multiple runs per day are supported—each adds a new timestamped row.

## Webapp

A FastAPI web UI for browsing playlists/tracks, running duplicate detection, updating playlists, syncing Liked Songs, and browsing listening history (recent plays). Intended for single-user access on localhost or a private network.

**Configuration** (in `spotfm.toml`):

```toml
[web]
api_key = "any random string"  # the browser asks for it once via HTTP Basic auth (username is ignored)
```

**Run with Docker:**

```bash
docker compose up --build
# then open http://localhost:8000/
```

**Or locally:**

```bash
uv sync --all-extras
uv run spfm-web
```

The browser prompts for credentials once (password is the `api_key`, username can be anything). Long-running operations (playlist updates, discovery, duplicate-name scans, play syncs) run as background jobs with live log output on their job page.

For common Docker and Spotify authentication questions (first-time auth in a container, token cache sharing, stuck jobs), see the [FAQ](FAQ.md).

## Logging & Debugging

**Audit Log**: All track add/remove operations are logged to `~/.spotfm/spotfm.log` (rotating file, 1MB max with 3 backups). The audit log captures track IDs for every operation, making it easy to debug issues and remediate tracks added/removed by mistake.

**Progress Output**: Long-running commands (`update-playlists`, `discover-from-playlists`) show real-time progress on stderr by default—no flags needed.

**Verbosity Flags**:
- Default (no flags): Progress output + ERROR/WARNING messages
- `--info`: Adds INFO-level operational details (API calls, DB syncs)
- `-v`/`--verbose`: Adds DEBUG-level details (raw SQL, per-entity logs) and enables debugging from dependencies

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for comprehensive development documentation including:
- Setup and installation
- Testing (running tests, coverage requirements)
- Code quality checks (linting, formatting, type checking)
- Pre-commit hooks
- Writing tests with proper database isolation
- Git workflow and commit message standards

**Quick reference:**

```bash
make install            # Install dependencies
make test               # Run all tests
make lint               # Check code style
make lint-fix           # Auto-fix code style
make pre-commit         # Run all pre-commit hooks
```

For other make targets, see `make help` or [Makefile](Makefile).

## Database Schema

Data is stored in SQLite at `~/.spotfm/spotify.db`. Key tables:

- `playlists` - Playlist metadata
- `tracks` - Track information with lifecycle timestamps (`created_at`, `last_seen_at`)
- `albums` - Album metadata
- `artists` - Artist metadata
- `playlists_tracks` - Many-to-many with `added_at` timestamp
- `tracks_artists`, `albums_tracks`, `albums_artists` - Relationship tables
- `artists_genres` - Genre associations

See `hacks/create-tables.sql` for full schema.

## Architecture

spotfm uses a **three-tier caching strategy** for performance:
1. Pickle cache (`~/.cache/spotfm/`) - Fastest (local file cache)
2. SQLite database (`~/.spotfm/spotify.db`) - Persistent (offline querying)
3. Spotify API - Source of truth (fallback)

**Important**: Tracks that are removed from all playlists become "orphaned" and accumulate in the database. This is intentional—they prevent the discovery feature from re-adding tracks you intentionally removed.

For comprehensive architecture details, design decisions, and entity lifecycle patterns, see [SPEC.md](SPEC.md).

## Contributing

We welcome contributions! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for detailed guidelines on:
- Development workflow and branch naming
- Code style and testing requirements
- Writing commit messages
- Running quality checks
- Common tasks (adding commands, fixing bugs, etc.)

Quick start:
```bash
make install           # Setup development environment
make test              # Run tests
make lint              # Check code style
git checkout -b feature/your-feature  # Create feature branch
```

## License

MIT

## Support

For issues, feature requests, or questions, please open an issue on [GitHub](https://github.com/jmlrt/spotfm/issues).
