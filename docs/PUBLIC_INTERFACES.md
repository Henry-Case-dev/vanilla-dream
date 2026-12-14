# Public interfaces

This document describes the externally visible HTTP/stream surface, origin and
fallback behavior, authentication boundaries and client limitations. Queue
internals are in [`ARCHITECTURE.md`](ARCHITECTURE.md); DNS and provider rollout
are in [`DNS.md`](DNS.md).

## Entry points

Caddy is the only public listener and terminates HTTPS with automatic
certificates. Internal services bind to localhost only: FastAPI on
`127.0.0.1:8100` and Icecast on `127.0.0.1:8101`. Liquidsoap's command socket
is a UNIX socket readable only by the service user; it is never published.

Configured public origins come from `VD_PUBLIC_BASE_URL` (primary) and
`VD_PUBLIC_ORIGINS` (comma-separated HTTPS hostnames). An explicit
`VD_PUBLIC_ORIGINS` list is authoritative and must include the primary; when it
is omitted, the legacy DuckDNS default is kept for older installations. Every
request Host must match one of those origins (loopback dev hosts are allowed
only from local peers); unknown hosts receive 421 `untrusted_host`.

Caddy serves:

| Path | Backend | Notes |
| --- | --- | --- |
| `/` | static SPA | Public player |
| `/admin/*` | static SPA | Admin panel shell; API requires authentication |
| `/assets/*` | static files | Hashed frontend assets |
| `/radio.mp3` | Icecast `127.0.0.1:8101` | Single continuous MP3 stream, flush/no-buffer proxy |
| `/radio.m3u` | FastAPI | M3U playlist pointing to `/radio.mp3` |
| `/radio.pls` | FastAPI | PLS playlist pointing to `/radio.mp3` |
| `/api/public/*` | FastAPI | Read-only public JSON/SSE/covers |
| `/api/admin/*` | FastAPI | Session-authenticated management API |
| `/api/auth/*` | FastAPI | Login/logout/session/CSRF endpoints |
| `/api/internal/*` | FastAPI | Localhost + internal token only; not routed by Caddy |

Direct stream, M3U/PLS and public read routes are also configured on plain HTTP
for players that require it; all other HTTP paths (including the admin panel)
redirect to HTTPS. The admin panel is never served over plain HTTP. The stream
is MP3 CBR stereo 44.1 kHz with a configurable bitrate (supported values are
96, 112, 128, 160, 192, 224, 256 and 320 kbps; default 128). There is no
per-listener transcoding or HLS.

## Public read API

All responses are JSON unless noted. Public GET endpoints are cross-origin
readable only from configured origins and only without cookies, authorization
or CSRF headers; other cross-origin requests return 403 `untrusted_origin`.
`Vary: Origin` is set on cross-origin public reads. The SSE stream
`/api/public/events` is same-origin only and is not part of the cross-origin
public-read allowlist; the multi-origin fallback player uses polling across
origins instead.

### `GET /api/public/now-playing`

Returns the current public station snapshot. Principal fields:

- `station`: name, description, `status`/`status_label`/`reason`, `desired`
  (`playing` or `stopped`), `mode`, `effective_source`, `stream_url`, `m3u_url`,
  `pls_url`, `base_url`, `public_origins` (primary plus reserve entries),
  `bitrate` (when Icecast statistics are available).
- `track`: current track id/title/artist/album/genre/year/duration/cover URL,
  `started_at`, `elapsed`, `progress`; `null` when nothing is actually playing.
- `source`: effective playback source block; `next_track` preview and
  `next_schedule_change` when known.
- `listeners`: `available` and `count`; when Icecast statistics cannot be read
  `available=false` and `count=null` instead of fake zeros.
- `stats_available`, `server_time`, `data_generation`, `queue_revision`,
  `history_revision`.

Station state values and labels are localized in the UI, but stable keys are
`off`, `starting`, `on_air`, `no_music`, `reconnecting`, `error`. A stopped
station is never started by a schedule rule or API read.

### `GET /api/public/history?limit=N`

Returns recent playback history (`limit` is clamped to 1..100, default 20) with
`items` containing track id/title/artist/album, start/end timestamps, source and
cover URL, plus `data_generation` and `server_time`.

### `GET /api/public/events`

Server-Sent Events (`text/event-stream`, `Cache-Control: no-cache`,
`X-Accel-Buffering: no`). Each `data:` frame is the same snapshot shape as
`/api/public/now-playing`. Snapshots are sent initially, on change (coalesced
by a shared watcher) and periodically every 5 seconds as a polling fallback;
a comment heartbeat is sent every 15 seconds. Stale snapshots (older
`data_generation`/revisions or `server_time`) are dropped by clients. The
stream closes promptly on shutdown; browsers reconnect through `EventSource`.

### Covers

- `GET /api/public/cover/{track_id}` returns the effective track cover (custom
  cover or extracted original), `image/jpeg`, cacheable for 5 minutes with a
  versioned `?v=` query. `?source=original` returns the extracted original
  cover when a custom cover is active.
- `GET /api/public/playlist-cover/{playlist_id}` returns a custom playlist
  cover or an automatic cover derived from its tracks.

### Playlists

`GET /radio.m3u` and `GET /radio.pls` return `audio/x-mpegurl` and
`audio/x-scpls` files referencing `<trusted-origin>/radio.mp3` for the request's
Host (or the configured primary address when a generic host is used). Third-party
players receive the host they requested and do not automatically switch origins
when the primary domain fails; use `/radio.m3u`/`/radio.pls` or the direct MP3
URL on the chosen address.

## Web player fallback

The React public player tracks a working origin independently of the audio
element:

- One single-flight polling loop attempts public metadata on ordered candidates:
  the current working origin, the page origin and the remaining configured
  origins. Each attempt has its own 3.5 second timeout; sequential attempts do
  not run in parallel and a periodic poll/visibility change does not cancel an
  in-progress fallback.
- Metadata, current track, cover, progress, station state, listener count and
  history move to the working origin together; old snapshots are rejected by
  data generation, revision and `server_time`.
- Audio uses a single `<audio>` element with the preferred origin’s
  `/radio.mp3` and configured alternatives; the playback controller keeps
  volume and listening intent in localStorage. A working audio stream is not
  interrupted when metadata fails over or recovers; the page does not reload.
- The admin panel also uses the shared live snapshot; admin actions always go
  to the current page origin and require the session cookie and CSRF token.
- Fallback improves availability of names/addresses only. It cannot keep audio
  playing if the single VPS or its network fails, cannot change third-party
  player URLs, and is not an SLA or automatic DNS failover of the machine.

## Authentication and administration

- `POST /api/auth/login` (JSON password) creates a server-side session and
  sets an `HttpOnly`, `SameSite=Lax` cookie (`Secure` when configured). Login is
  rate-limited (5 failures per 60 seconds per client); passwords use scrypt
  hashes. Sessions expire after 7 days; `/api/auth/me` returns the session state
  and CSRF token, `/api/auth/logout` clears it and
  `POST /api/auth/password` changes the password (invalidating old sessions).
- Every `/api/admin/*` route requires a session; all mutations additionally
  require the `X-CSRF-Token` header returned by login/me. The API validates
  mutation content and returns structured `detail.code`/`detail.message`
  errors; the panel displays localized messages.
- The admin surface includes library/upload/duplicate/editor/export flows and
  endpoints, playlists/rotation/schedule, queue and station control, settings,
  origins/DNS monitoring, QRNG status/key updates, storage, services, history
  and links. Stored secrets (ANU key, Icecast/admin credentials) are never
  returned by admin/public responses.
- `/api/internal/engine/track-start`, `/api/internal/engine/status` and
  `/api/internal/health` accept only localhost peers and require
  `X-Internal-Token` (health is localhost-only); `X-Forwarded-For` requests are
  rejected. They are engine callbacks and diagnostics, not public endpoints.

## Compatibility and boundaries

- Compatible clients include VLC, browser players, mobile radio players and
  World Radio for Minecraft; these are generic MP3/ICY/M3U/PLS consumers, not
  separate products of this repository.
- The public API is read-only. There is no public upload, station control or
  user account API; the admin password is single-owner.
- Listener counts depend on Icecast `status-json.xsl`; if Icecast statistics are
  unavailable the API reports the unavailable state honestly. A present mount
  alone is not treated as proof of audible sound.
- No SLA or high-availability claim is made. DNS providers and reserve origins
  are external dependencies with their own availability and propagation delays.
