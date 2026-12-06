"""Tests for the spotipy client wrapper configuration."""

from unittest.mock import MagicMock

import pytest

from spotfm.spotify import client as client_module


@pytest.mark.unit
class TestClientRetryConfig:
    def test_client_disables_spotipy_auto_retry(self, monkeypatch):
        """retries=0 must be paired with status_retries=0.

        urllib3's Retry treats a falsy `total` as unlimited (falsy counters are
        filtered out of the exhaustion check), so with only retries=0 spotipy
        still auto-retries 429/5xx `status_retries` (default 3) times — losing
        the Retry-After header and surfacing "Max Retries" 429 errors instead.
        """
        captured = {}

        def fake_spotify(**kwargs):
            captured.update(kwargs)
            return MagicMock()

        monkeypatch.setattr(client_module.spotipy, "Spotify", fake_spotify)
        monkeypatch.setattr(client_module, "SpotifyOAuth", MagicMock())
        monkeypatch.setattr(client_module, "CacheFileHandler", MagicMock())

        client_module.Client("client_id", "client_secret")

        assert captured["retries"] == 0
        assert captured["status_retries"] == 0
