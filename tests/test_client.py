"""Tests for the spotipy client wrapper configuration."""

from unittest.mock import MagicMock

import pytest
from spotipy.exceptions import SpotifyException

from spotfm.spotify import client as client_module
from spotfm.spotify import ratelimit


@pytest.mark.unit
class TestClientRetryConfig:
    def test_client_session_never_auto_retries_and_preserves_headers(self, monkeypatch):
        """The injected session must make 429/5xx responses pass through untouched.

        spotipy's own Retry keeps raise_on_status=True with a 429/5xx
        status_forcelist, so even with retries=0/status_retries=0 an error
        response is "retried" once and then raised as a synthetic MaxRetryError
        — spotipy converts that to SpotifyException(429) WITHOUT the response
        headers, losing Retry-After. The injected adapter must therefore have
        an empty status_forcelist and raise_on_status=False, so spotipy's
        raise_for_status() produces the real exception with headers attached.
        """
        captured = {}

        def fake_spotify(**kwargs):
            captured.update(kwargs)
            return MagicMock()

        monkeypatch.setattr(client_module.spotipy, "Spotify", fake_spotify)
        monkeypatch.setattr(client_module, "SpotifyOAuth", MagicMock())
        monkeypatch.setattr(client_module, "CacheFileHandler", MagicMock())

        client_module.Client("client_id", "client_secret")

        session = captured["requests_session"]
        retry = session.adapters["https://"].max_retries
        assert retry.total == 0
        assert retry.raise_on_status is False
        assert not retry.status_forcelist
        assert retry.is_retry("GET", 429, has_retry_after=True) is False
        assert retry.is_retry("GET", 503) is False


@pytest.mark.unit
class TestClient429Backoff:
    """get_playlists_id wraps its API calls with 429 Retry-After backoff."""

    def _make_client(self, monkeypatch):
        """Build a Client with a mocked spotipy backend."""
        monkeypatch.setattr(client_module.spotipy, "Spotify", MagicMock())
        monkeypatch.setattr(client_module, "SpotifyOAuth", MagicMock())
        monkeypatch.setattr(client_module, "CacheFileHandler", MagicMock())
        c = client_module.Client("id", "secret")
        c.client = MagicMock()
        return c

    def test_current_user_429_then_success(self, monkeypatch):
        """A 429 on current_user is retried after Retry-After + margin."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "1"}),
            {"id": "user1"},
        ]
        c.client.current_user_playlists.return_value = {"items": [], "next": None}

        result = c.get_playlists_id()

        assert result == []
        assert c.client.current_user.call_count == 2
        assert sleeps == [1 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_current_user_playlists_429_then_success(self, monkeypatch):
        """A 429 on current_user_playlists is retried after Retry-After + margin."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.return_value = {"id": "user1"}
        c.client.current_user_playlists.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "3"}),
            {"items": [], "next": None},
        ]

        result = c.get_playlists_id()

        assert result == []
        assert c.client.current_user_playlists.call_count == 2
        assert sleeps == [3 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_next_page_429_then_success(self, monkeypatch):
        """A 429 on next() during paging is retried after Retry-After + margin."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.return_value = {"id": "user1"}
        c.client.current_user_playlists.return_value = {
            "items": [{"owner": {"id": "user1"}, "id": "pl1"}],
            "next": "page2",
        }
        c.client.next.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "2"}),
            {"items": [{"owner": {"id": "user1"}, "id": "pl2"}], "next": None},
        ]

        result = c.get_playlists_id()

        assert result == ["pl1", "pl2"]
        assert c.client.next.call_count == 2
        assert sleeps == [2 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_exhausted_reraises(self, monkeypatch):
        """After max attempts on current_user, the 429 is re-raised."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.side_effect = SpotifyException(429, -1, "rate limited", headers={"Retry-After": "1"})

        with pytest.raises(SpotifyException) as exc_info:
            c.get_playlists_id()

        assert exc_info.value.http_status == 429
        assert c.client.current_user.call_count == ratelimit.RATE_LIMIT_MAX_ATTEMPTS

    def test_current_user_playlists_429_exhausted_reraises(self, monkeypatch):
        """After max attempts on current_user_playlists, the 429 is re-raised."""
        monkeypatch.setattr(ratelimit, "sleep", lambda s: None)
        c = self._make_client(monkeypatch)
        c.client.current_user.return_value = {"id": "user1"}
        c.client.current_user_playlists.side_effect = SpotifyException(
            429, -1, "rate limited", headers={"Retry-After": "1"}
        )

        with pytest.raises(SpotifyException) as exc_info:
            c.get_playlists_id()

        assert exc_info.value.http_status == 429
        assert c.client.current_user_playlists.call_count == ratelimit.RATE_LIMIT_MAX_ATTEMPTS

    def test_next_page_429_exhausted_reraises(self, monkeypatch):
        """After max attempts on next() during paging, the 429 is re-raised."""
        monkeypatch.setattr(ratelimit, "sleep", lambda s: None)
        c = self._make_client(monkeypatch)
        c.client.current_user.return_value = {"id": "user1"}
        c.client.current_user_playlists.return_value = {
            "items": [{"owner": {"id": "user1"}, "id": "pl1"}],
            "next": "page2",
        }
        c.client.next.side_effect = SpotifyException(429, -1, "rate limited", headers={"Retry-After": "1"})

        with pytest.raises(SpotifyException) as exc_info:
            c.get_playlists_id()

        assert exc_info.value.http_status == 429
        assert c.client.next.call_count == ratelimit.RATE_LIMIT_MAX_ATTEMPTS

    def test_429_without_retry_after_uses_margin_only(self, monkeypatch):
        """A 429 without Retry-After header falls back to margin-only sleep."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.side_effect = [
            SpotifyException(429, -1, "rate limited"),
            {"id": "user1"},
        ]
        c.client.current_user_playlists.return_value = {"items": [], "next": None}

        result = c.get_playlists_id()

        assert result == []
        assert sleeps == [ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_malformed_retry_after_falls_back_to_margin(self, monkeypatch):
        """A 429 with non-integer Retry-After falls back to margin-only sleep."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "soon"}),
            {"id": "user1"},
        ]
        c.client.current_user_playlists.return_value = {"items": [], "next": None}

        result = c.get_playlists_id()

        assert result == []
        assert sleeps == [ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_negative_retry_after_clamped_to_margin(self, monkeypatch):
        """A negative Retry-After is clamped to 0, avoiding sleep() ValueError."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        c = self._make_client(monkeypatch)
        c.client.current_user.side_effect = [
            SpotifyException(429, -1, "rate limited", headers={"Retry-After": "-1"}),
            {"id": "user1"},
        ]
        c.client.current_user_playlists.return_value = {"items": [], "next": None}

        result = c.get_playlists_id()

        assert result == []
        assert sleeps == [ratelimit.RATE_LIMIT_BACKOFF_MARGIN]
