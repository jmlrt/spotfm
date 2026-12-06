"""SQLite database connection management with singleton pattern.

SINGLETON PATTERN:
==================

This module implements a global singleton database connection to avoid creating
new connections on every query. This improves performance significantly:

- Single connection reused across all modules
- Connection pooling and statement caching at SQLite level
- Automatic cleanup on program exit via atexit handler

WHY NOT CONNECTION POOLING?
- SQLite (in file-based mode) is thread-limited; concurrent writes fail
- A single persistent connection is more efficient than pools for SQLite
- Tests monkeypatch to use different databases without breaking the singleton

SCHEMA MIGRATION:
=================

migrate_database_schema() runs automatically on first connection:
- Checks current schema version
- Applies pending migrations (e.g., adding lifecycle columns)
- Idempotent - safe to run multiple times
- Tracks migrated databases to avoid redundant checks

TEST ISOLATION:
===============

__getattr__ implementation allows tests to monkeypatch utils.DATABASE and
have the singleton automatically switch to the temp database without breaking
the global connection reference.
"""

import atexit
import logging
import re
import sqlite3
import threading
from functools import lru_cache

from spotfm import utils

# Per-thread database connections — each thread (event loop + executor workers) gets its own
# connection, eliminating shared-connection races without needing a global lock.
_local = threading.local()
_migrated_databases = set()  # Track which databases have been migrated


# Dynamic attributes to always reference utils values (important for test monkeypatching)
def __getattr__(name):
    if name == "DATABASE":
        return utils.DATABASE
    elif name == "DATABASE_LOG_LEVEL":
        return utils.DATABASE_LOG_LEVEL
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def migrate_database_schema(database=None):
    """Migrate database schema to latest version.

    This function is called automatically on first connection to ensure
    the database schema is up-to-date. It's idempotent and safe to run
    multiple times.

    Args:
        database: Path to database (defaults to utils.DATABASE)
    """
    global _migrated_databases

    if database is None:
        database = utils.DATABASE

    # Convert to string for consistent comparison
    database_str = str(database)

    # Skip if already migrated this specific database
    if database_str in _migrated_databases:
        return

    logging.info("Checking database schema version...")

    try:
        conn = sqlite3.connect(str(database))
        cursor = conn.cursor()

        # Check if all expected columns exist; if any are missing, run migrations
        try:
            cursor.execute("SELECT created_at FROM tracks LIMIT 1")
            cursor.execute("SELECT snapshot_id FROM playlists LIMIT 1")
            cursor.execute("SELECT liked FROM tracks LIMIT 1")
            cursor.execute("SELECT newest_added_at FROM liked_sync_state LIMIT 1")
            cursor.execute("SELECT played_at_ms FROM plays LIMIT 1")
            logging.info("Database schema is up-to-date")
            conn.close()
            _migrated_databases.add(database_str)
            return
        except sqlite3.OperationalError:
            logging.info("Migrating database schema...")

        # Add lifecycle columns
        try:
            cursor.execute("ALTER TABLE tracks ADD COLUMN created_at TEXT")
            logging.info("Added created_at column to tracks table")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise

        try:
            cursor.execute("ALTER TABLE tracks ADD COLUMN last_seen_at TEXT")
            logging.info("Added last_seen_at column to tracks table")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise

        # Add snapshot_id column to playlists table
        try:
            cursor.execute("ALTER TABLE playlists ADD COLUMN snapshot_id TEXT")
            logging.info("Added snapshot_id column to playlists table")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise

        # Add liked songs columns to tracks table (Liked Songs / saved tracks support)
        try:
            cursor.execute("ALTER TABLE tracks ADD COLUMN liked INTEGER DEFAULT 0")
            logging.info("Added liked column to tracks table")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise

        try:
            cursor.execute("ALTER TABLE tracks ADD COLUMN liked_at TEXT")
            logging.info("Added liked_at column to tracks table")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise

        # Persisted sync state for Liked Songs: the Spotify saved-tracks total
        # and top added_at observed by update_liked_tracks at the last sync.
        # Unavailable items (track null) count in the API total and can be the
        # newest item but never get a tracks row, so the fast path must compare
        # against this stored state, not against the liked row count.
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS liked_sync_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                spotify_total INTEGER,
                newest_added_at TEXT
            )
            """
        )
        logging.info("Created liked_sync_state table")

        # Listening history polled from GET /me/player/recently-played (see spotfm.spotify.plays)
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS plays (
                track_id TEXT NOT NULL,
                played_at TEXT NOT NULL,
                played_at_ms INTEGER NOT NULL,
                name TEXT NOT NULL,
                artists TEXT NOT NULL,
                PRIMARY KEY (track_id, played_at_ms)
            )
            """
        )
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_plays_played_at ON plays(played_at_ms)")
        logging.info("Created plays table")

        # Backfill data for existing tracks
        logging.info("Backfilling lifecycle data for existing tracks...")

        # Strategy for last_seen_at:
        # - Tracks currently in playlists: set to current date (they are "seen" right now)
        # - Orphaned tracks: use their MAX(added_at) as proxy (when they were last in a playlist)
        cursor.execute("""
            UPDATE tracks
            SET last_seen_at = (
                CASE
                    WHEN EXISTS (SELECT 1 FROM playlists_tracks WHERE track_id = tracks.id)
                        THEN date('now')  -- Track is currently in a playlist
                    ELSE (
                        SELECT MAX(added_at) FROM playlists_tracks WHERE track_id = tracks.id
                    )  -- Orphaned: use last known playlist date
                END
            )
            WHERE last_seen_at IS NULL
        """)

        # Strategy for created_at:
        # - Use MIN(added_at) from playlists_tracks as best guess for first discovery
        # - For truly orphaned tracks with no history: use current date
        cursor.execute("""
            UPDATE tracks
            SET created_at = COALESCE(
                (SELECT MIN(added_at) FROM playlists_tracks WHERE track_id = tracks.id),
                last_seen_at,
                date('now')
            )
            WHERE created_at IS NULL
        """)

        rows_updated = cursor.rowcount
        logging.info(f"Backfilled lifecycle data for {rows_updated} tracks")

        conn.commit()
        conn.close()

        logging.info("Database migration completed successfully")
        _migrated_databases.add(database_str)

    except Exception as e:
        logging.error(f"Database migration failed: {e}")
        # Don't prevent application from running if migration fails
        # The code has fallbacks for missing columns
        _migrated_databases.add(database_str)  # Mark as attempted to avoid retry loops


def get_db_connection(database):
    # Run migration on first connection
    migrate_database_schema(database)
    # Convert to string for consistent comparison
    database_str = str(database)
    # If database changed or no connection exists, create new connection for this thread
    if getattr(_local, "connection", None) is None or getattr(_local, "database", None) != database_str:
        if getattr(_local, "connection", None) is not None:
            _local.connection.close()
        _local.connection = sqlite3.connect(database)
        _local.connection.create_function("REGEXP", 2, _regexp)
        _local.connection.set_trace_callback(utils.DATABASE_LOG_LEVEL)
        _local.database = database_str
    return _local.connection


def close_db_connection():
    if getattr(_local, "connection", None) is not None:
        logging.debug("Closing database connection")
        _local.connection.close()
        _local.connection = None
        _local.database = None


def _reset_migration_state_for_tests():
    """Reset migration state for test isolation.

    Internal helper for tests to clear the migration tracking set,
    allowing migrations to run on fresh test databases.
    Not part of the public API - for testing purposes only.
    """
    global _migrated_databases
    _migrated_databases.clear()


# Register the cleanup function globally
atexit.register(close_db_connection)


@lru_cache(maxsize=128)
def _compile_regex(expr):
    """Compile and cache regex patterns for SQLite REGEXP function.

    Uses LRU cache to avoid recompiling the same pattern for every row.
    Case-insensitive matching is enabled by default.
    """
    return re.compile(expr, re.IGNORECASE)


def _regexp(expr, item):
    """SQLite REGEXP function.

    Safe implementation for use as a SQLite user-defined function:
    - Returns False if expr or item is None (SQL NULL).
    - Returns False if expr is an invalid regular expression.
    - Caches compiled regex patterns for performance.
    - Uses case-insensitive matching by default.
    """
    # Treat NULL values as non-matching
    if expr is None or item is None:
        return False

    try:
        reg = _compile_regex(expr)
        return reg.search(item) is not None
    except re.error, TypeError:
        # Invalid regular expression or non-text value; log at debug level and treat as non-match
        logging.debug("Invalid regular expression or non-text value in SQLite REGEXP: expr=%r, item=%r", expr, item)
        return False


def query_db(database, queries, script=False, results=False):
    con = get_db_connection(database)
    cur = con.cursor()
    for query in queries:
        if script:
            cur.executescript(query)
        else:
            cur.execute(query)
    if results:
        query_results = cur.fetchall()
    con.commit()
    if results:
        return query_results


def execute_statements(database, statements):
    """Execute a list of (query, params) pairs in one go, then commit.

    Preferred over building query strings with interpolated values: values stay
    data, never SQL syntax.

    Args:
        database: Path to SQLite database
        statements: Iterable of (query, params) pairs; query uses ? placeholders
    """
    con = get_db_connection(database)
    cur = con.cursor()
    for query, params in statements:
        cur.execute(query, params if params else ())
    con.commit()


def execute_many(database, query, params_list):
    """Execute a parameterized statement with many parameter sets, then commit.

    Preferred over building query strings with interpolated values: values stay
    data, never SQL syntax.

    Args:
        database: Path to SQLite database
        query: SQL statement using ? placeholders
        params_list: Iterable of parameter tuples, one per execution
    """
    con = get_db_connection(database)
    cur = con.cursor()
    cur.executemany(query, params_list)
    con.commit()


def select_db(database, query, params=""):
    con = get_db_connection(database)
    cur = con.cursor()
    res = cur.execute(query, params)
    return res


def query_db_select(database, query, params=""):
    """Execute SELECT query and return results with automatic cleanup.

    Preferred method for SELECT queries - properly manages connections.

    Args:
        database: Path to SQLite database
        query: SQL SELECT query
        params: Query parameters (tuple or empty string)

    Returns:
        List of result rows
    """
    con = get_db_connection(database)
    cur = con.cursor()
    cur.execute(query, params if params else ())
    results = cur.fetchall()
    return results
