"""Unit tests for spotfm.sqlite helpers."""

import sqlite3

import pytest

from spotfm import sqlite


@pytest.mark.unit
class TestExecuteStatements:
    """Tests for sqlite.execute_statements (parameterized multi-statement execution)."""

    def test_executes_all_statements_and_commits(self, temp_database):
        sqlite.execute_statements(
            temp_database,
            [
                ("INSERT INTO artists VALUES (?, ?, ?)", ("artist1", "Artist One", "2024-01-01")),
                ("INSERT INTO artists_genres VALUES (?, ?)", ("artist1", "rock")),
                ("INSERT OR IGNORE INTO artists_genres VALUES (?, ?)", ("artist1", "rock")),
            ],
        )

        conn = sqlite3.connect(temp_database)
        artists = conn.execute("SELECT id, name FROM artists").fetchall()
        genres = conn.execute("SELECT genre FROM artists_genres WHERE artist_id = ?", ("artist1",)).fetchall()
        conn.close()

        assert artists == [("artist1", "Artist One")]
        assert genres == [("rock",)]

    def test_empty_params_tuple(self, temp_database):
        sqlite.execute_statements(
            temp_database,
            [("INSERT INTO artists VALUES (?, ?, ?)", ("artist1", "A", "2024-01-01"))],
        )
        # Statement with no params at all
        sqlite.execute_statements(temp_database, [("DELETE FROM artists_genres", ())])

        conn = sqlite3.connect(temp_database)
        assert conn.execute("SELECT COUNT(*) FROM artists").fetchone()[0] == 1
        conn.close()

    def test_values_with_quotes_are_bound_not_interpolated(self, temp_database):
        """A value containing SQL syntax must be stored as data, not executed."""

        malicious = "x'); DROP TABLE artists; --"
        sqlite.execute_statements(
            temp_database,
            [("INSERT INTO artists VALUES (?, ?, ?)", ("artist'1", malicious, "2024-01-01"))],
        )

        conn = sqlite3.connect(temp_database)
        row = conn.execute("SELECT name FROM artists WHERE id = ?", ("artist'1",)).fetchone()
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'artists'").fetchone()
        conn.close()

        assert row[0] == malicious
        assert tables is not None  # table still exists
