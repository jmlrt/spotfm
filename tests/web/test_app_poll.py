"""Tests for the web app's recurring plays poll loop and its config validation."""

import asyncio
import threading
import time
import unittest.mock as mock

import pytest
from fastapi.testclient import TestClient


@pytest.mark.unit
def test_nonpositive_poll_interval_rejected(tmp_path):
    from spotfm.web.app import create_app

    config_file = tmp_path / "spotfm.toml"
    config_file.write_text(
        '[web]\napi_key = "x"\n[spotify]\nclient_id = "a"\nclient_secret = "b"\n[plays]\npoll_interval_seconds = 0\n'
    )
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        create_app(config_file=config_file)


@pytest.mark.unit
def test_poll_loop_repeats_and_skips_while_sync_running(app):
    """The recurring poll must fire again after a completed sync, and must not spawn
    a second sync-plays job while one is still pending/running."""
    lock = threading.Lock()
    sync_calls = []
    active = 0
    max_concurrent = 0
    first_sync_started = threading.Event()
    release_first_sync = threading.Event()

    def fake_sync(_client):
        nonlocal active, max_concurrent
        with lock:
            active += 1
            max_concurrent = max(max_concurrent, active)
            sync_calls.append(len(sync_calls) + 1)
            call_number = sync_calls[-1]
        if call_number == 1:
            first_sync_started.set()
            release_first_sync.wait(timeout=10)
        with lock:
            active -= 1
        return 0

    sleep_calls = []
    real_sleep = asyncio.sleep

    async def fake_sleep(_interval):
        sleep_calls.append(1)
        # Stop the loop only once the second sync has fired (never while the first
        # sync is still blocking, or the loop would be cancelled before iterating again)
        if len(sync_calls) >= 2 and len(sleep_calls) >= 3:
            raise asyncio.CancelledError
        await real_sleep(0)  # actually yield, or the poll task starves the event loop

    # Patch the asyncio reference inside spotfm.web.app only, so TestClient's own
    # event loop keeps the real asyncio.sleep
    fake_asyncio = mock.MagicMock(wraps=asyncio)
    fake_asyncio.sleep = fake_sleep

    with (
        mock.patch("spotfm.web.app.spotify_client.Client") as mock_client_cls,
        mock.patch("spotfm.web.app.asyncio", fake_asyncio),
        mock.patch("spotfm.web.app.plays_module.sync_plays", fake_sync),
    ):
        mock_client_cls.return_value = mock.MagicMock()
        with TestClient(app, raise_server_exceptions=True):
            assert first_sync_started.wait(timeout=5), "startup poll did not fire"
            # Let the loop iterate while the first sync is still running
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and len(sleep_calls) < 2:
                time.sleep(0.01)
            assert len(sync_calls) == 1, "poll must skip spawning while a sync is still running"
            release_first_sync.set()
            # After the first sync completes, the next poll must fire again.
            # Assert >= 2, not == 2: once the second sync completes instantly,
            # the loop may already have fired a third before this thread wakes —
            # on a loaded CI runner the == 2 window is a race (observed as
            # "assert 3 == 2" under coverage). The skip-while-running invariant
            # is covered deterministically by the == 1 assert above and by
            # max_concurrent == 1 below.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and len(sync_calls) < 2:
                time.sleep(0.01)
            assert len(sync_calls) >= 2, "poll loop did not fire a second sync after completion"
            assert max_concurrent == 1
