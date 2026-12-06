# ADR-0001: Listening history from Spotify recently-played instead of Last.FM

**Status**: Accepted (2026-12)

## Context

The `recent-scrobbles` workflow (find tracks scrobbled ≥ N times in the last X days) relied on the
Last.FM API: one `user.getRecentTracks` call plus one `getTrackScrobbles` call **per track**.
The Last.FM API now requires a paid subscription, so the feature had to be re-sourced or dropped.

Alternatives considered:

- **Spotify `GET /me/player/recently-played`** — free (no Premium needed), account-level (covers
  desktop/mobile/CarPlay/Connect), returns up to 50 plays **with timestamps** per call. Constraint:
  only the ~50 most recent plays are exposed, so history must be polled regularly and accumulated.
- **ListenBrainz** — free with unlimited history, but Spotify does not feed it natively; adopting it
  would require a scrobbler middleman (e.g. via Last.FM, which we are dropping). More moving parts.
- **Spotify Extended Streaming History export** — full history since account creation, but a manual
  one-time GDPR-style request (~30 days prep), not a live feed.

## Decision

Source listening history from `GET /me/player/recently-played`:

- A `plays` table (`track_id`, `played_at`, `played_at_ms`, `name`, `artists`; PK
  `(track_id, played_at_ms)`) accumulates plays. `name`/`artists` are denormalized from the API
  payload so counting plays is a pure local query.
- `sync-plays` polls incrementally (`after` = newest stored `played_at_ms`, max 50/call) and runs
  hourly as a recurring job in the web app while the container is up.
- `recent-plays` answers "played ≥ N times in the last X days" with one local GROUP BY.
- `import-history` seeds the table once from an Extended Streaming History export so the window is
  populated immediately instead of after X days of polling.
- Last.FM support (`spotfm/lastfm.py`, `pylast`, CLI subcommand, web tab, state file) is removed.

## Consequences

- **Accepted**: plays made while the poller is down are lost (the endpoint retains only ~50 recent
  plays; catch-up paging into `before` cursors is undocumented). Hourly polling leaves comfortable
  headroom at ~20–25 plays/hour (up to 150–200/day).
- Play counting becomes cheaper than the Last.FM version (no per-track scrobble API calls).
- Requires the `user-read-recently-played` OAuth scope (added to `SCOPE`).
- The web container must run continuously (24/7 host) for history to accumulate; running it
  on-demand from a laptop means gaps whenever the laptop is offline.
