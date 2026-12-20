"""Shared HTTP 429 Retry-After backoff for Spotify API calls.

The Spotify client is configured with no auto-retry (retries=0, status_retries=0,
raise_on_status=False — see #81), so a rate-limit response surfaces immediately
as SpotifyException(http_status=429) with the response headers (including
Retry-After) attached. This module provides a single helper that honors the
Retry-After header before retrying, used across all spotify modules.

This module intentionally has no imports from other spotfm.spotify modules to
avoid import cycles (client.py imports misc.py; misc.py imports playlist/track).
"""

import logging
from time import sleep

from spotipy.exceptions import SpotifyException

# 429 backoff tuning: total attempts per API call before giving up, and extra
# seconds on top of the Retry-After header to avoid immediately re-hitting the
# rate limit.
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_BACKOFF_MARGIN = 0.5


def call_with_429_backoff(fn, *args, **kwargs):
    """Call a spotipy method, backing off on HTTP 429 per the Retry-After header.

    The client is configured with retries=0/status_retries=0, so a 429 is raised
    as SpotifyException(http_status=429, headers=<response headers>). Sleep
    Retry-After (plus a small margin) and retry, up to RATE_LIMIT_MAX_ATTEMPTS
    attempts; re-raise the last 429 (or any non-429 error) when exhausted.
    """
    for attempt in range(1, RATE_LIMIT_MAX_ATTEMPTS + 1):
        try:
            return fn(*args, **kwargs)
        except SpotifyException as e:
            if e.http_status != 429 or attempt == RATE_LIMIT_MAX_ATTEMPTS:
                raise
            retry_after = 0
            if e.headers:
                try:
                    retry_after = max(0, int(e.headers.get("Retry-After", 0)))
                except TypeError, ValueError:
                    retry_after = 0
            delay = retry_after + RATE_LIMIT_BACKOFF_MARGIN
            # Lazy fallback: getattr's default is evaluated eagerly, and repr()
            # of a partially hydrated Track can itself raise — never render it
            fn_name = getattr(fn, "__name__", None) or type(fn).__name__
            logging.warning(
                "Rate limited (429) on %s; retrying in %.1fs (attempt %d/%d)",
                fn_name,
                delay,
                attempt + 1,
                RATE_LIMIT_MAX_ATTEMPTS,
            )
            sleep(delay)
    # Unreachable: the loop always returns or raises on the final attempt.
    raise AssertionError("unreachable")
