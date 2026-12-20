"""Tests for the shared 429 Retry-After backoff helper (spotfm/spotify/ratelimit.py).

The Spotify client is configured with no auto-retry, so a 429 surfaces as
SpotifyException(http_status=429) with the response headers attached. The helper
honors Retry-After plus a margin before retrying, up to a max attempt count.
"""

from unittest.mock import MagicMock

import pytest
from spotipy.exceptions import SpotifyException

from spotfm.spotify import ratelimit


@pytest.mark.unit
class TestCallWith429Backoff:
    """Direct unit tests for the shared call_with_429_backoff helper."""

    def test_success_first_try_no_sleep(self, monkeypatch):
        """A successful call returns immediately without sleeping."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(return_value="ok")

        result = ratelimit.call_with_429_backoff(fn, "arg1", key="val")

        assert result == "ok"
        fn.assert_called_once_with("arg1", key="val")
        assert sleeps == []

    def test_429_honors_retry_after_then_succeeds(self, monkeypatch):
        """A 429 with Retry-After sleeps that long plus margin, then retries."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(
            side_effect=[
                SpotifyException(429, -1, "rate limited", headers={"Retry-After": "2"}),
                "ok",
            ]
        )

        result = ratelimit.call_with_429_backoff(fn)

        assert result == "ok"
        assert fn.call_count == 2
        assert sleeps == [2 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_without_retry_after_uses_margin_only(self, monkeypatch):
        """A 429 without Retry-After header falls back to the margin."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(
            side_effect=[
                SpotifyException(429, -1, "rate limited"),
                "ok",
            ]
        )

        result = ratelimit.call_with_429_backoff(fn)

        assert result == "ok"
        assert sleeps == [ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_malformed_retry_after_falls_back_to_margin(self, monkeypatch):
        """A non-integer Retry-After value falls back to the margin."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(
            side_effect=[
                SpotifyException(429, -1, "rate limited", headers={"Retry-After": "soon"}),
                "ok",
            ]
        )

        result = ratelimit.call_with_429_backoff(fn)

        assert result == "ok"
        assert sleeps == [ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_negative_retry_after_clamped_to_zero(self, monkeypatch):
        """A negative Retry-After is clamped to 0, avoiding sleep() ValueError."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(
            side_effect=[
                SpotifyException(429, -1, "rate limited", headers={"Retry-After": "-5"}),
                "ok",
            ]
        )

        result = ratelimit.call_with_429_backoff(fn)

        assert result == "ok"
        assert sleeps == [ratelimit.RATE_LIMIT_BACKOFF_MARGIN]

    def test_429_exhausted_reraises(self, monkeypatch):
        """After max attempts, the last 429 is re-raised."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(side_effect=SpotifyException(429, -1, "rate limited", headers={"Retry-After": "1"}))

        with pytest.raises(SpotifyException) as exc_info:
            ratelimit.call_with_429_backoff(fn)

        assert exc_info.value.http_status == 429
        assert fn.call_count == ratelimit.RATE_LIMIT_MAX_ATTEMPTS
        assert sleeps == [1 + ratelimit.RATE_LIMIT_BACKOFF_MARGIN] * (ratelimit.RATE_LIMIT_MAX_ATTEMPTS - 1)

    def test_non_429_error_propagates_without_backoff(self, monkeypatch):
        """Non-429 SpotifyException is re-raised immediately without sleeping."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(side_effect=SpotifyException(500, -1, "server error"))

        with pytest.raises(SpotifyException) as exc_info:
            ratelimit.call_with_429_backoff(fn)

        assert exc_info.value.http_status == 500
        assert fn.call_count == 1
        assert sleeps == []

    def test_non_spotify_error_propagates_without_backoff(self, monkeypatch):
        """Non-SpotifyException errors are re-raised immediately."""
        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        fn = MagicMock(side_effect=ValueError("bad value"))

        with pytest.raises(ValueError):
            ratelimit.call_with_429_backoff(fn)

        assert fn.call_count == 1
        assert sleeps == []

    def test_429_log_name_survives_unrenderable_callable(self, monkeypatch):
        """The backoff log line must not repr() a partially hydrated object.

        getattr(fn, "__name__", repr(fn)) evaluates repr(fn) eagerly; a bound
        method of a partially hydrated Track can raise in __repr__. The helper
        must fall back to the type name instead.
        """

        class Unrenderable:
            def __call__(self, *args, **kwargs):
                raise SpotifyException(429, -1, "rate limited", headers={"Retry-After": "0"})

            def __repr__(self):
                raise TypeError("partially hydrated")

        sleeps = []
        monkeypatch.setattr(ratelimit, "sleep", lambda s: sleeps.append(s))
        with pytest.raises(SpotifyException):
            ratelimit.call_with_429_backoff(Unrenderable())
        assert len(sleeps) == ratelimit.RATE_LIMIT_MAX_ATTEMPTS - 1
