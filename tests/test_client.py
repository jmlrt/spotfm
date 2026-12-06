"""Tests for the spotipy client wrapper configuration."""

from unittest.mock import MagicMock

import pytest

from spotfm.spotify import client as client_module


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
