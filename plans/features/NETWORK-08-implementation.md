# VD-RADIO-NETWORK-08 — engineering contract for 2.0.0 implementation

Source of truth: `plans/VD-RADIO-NETWORK-08.md` (revision 4). This note fixes
shared boundaries for parallel implementation; details may be refined in code
without changing product contracts.

## Runtime topology

- Existing single-station FastAPI app remains the station runtime (`app.main:app`)
  and keeps its music core, queue, media, uploads, exports, scheduling and tests.
- New platform gateway (`backend/app/platform/`, entry `app.platform_main:app`)
  listens on 127.0.0.1:8100 and replaces the old public API service. It owns the
  platform SQLite registry (`VD_PLATFORM_DB`, production
  `/var/lib/vanilla-dream-radio/platform.db`), accounts/sessions/invitations/
  resets/ACL, station registry/defaults/overrides, logos/QRNG, lifecycle,
  routing/proxying, resources and backups.
- Each station runs its own single-worker station backend on 127.0.0.1 port
  (assigned by gateway/registry, starting 8201) with its own directories
  (`stations/<station_id>/{app.db,music,covers,runtime,...}`), systemd
  `vanilla-dream-radio-station@<id>.service` and Liquidsoap
  `vanilla-dream-radio-liquidsoap@<id>.service`. Station processes bind only
  loopback. Gateway authenticates every call with a shared internal token
  (`VD_PLATFORM_INTERNAL_TOKEN`) header `X-VD-Platform-Token`; station auth
  dependencies accept this token instead of a station-local session/CSRF
  (gateway enforces platform auth/CSRF/ACL). Internal paths are never exposed
  by Caddy.
- Station immutable `id` (e.g. `st_` + 12 lowercase hex), unique mutable `slug`
  (`^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$`, reserved names blocked). All storage,
  mounts, units, callbacks, files use `id`; public/admin URLs use canonical
  `/<slug>/`, `/api/public/stations/<slug>/...`,
  `/api/admin/stations/<slug>/...`. No legacy first-station root routes.
- Shared Icecast stays one service (verify dynamic mounts on installed 2.4;
  unique mount `/s-<station_id>.mp3`; per-station source credentials or
  equivalent isolation; no restart of other streams). Gateway streams
  `/<slug>/radio.mp3` from the exact mount; M3U/PLS point to canonical URLs on
  requested allowed origin.

## Gateway HTTP surface

- Public: `GET /api/public/stations` (visible only, stable registration order),
  `GET /api/public/stations/{slug}` (direct hidden allowed),
  `GET /api/public/stations/{slug}/now-playing|history|events|cover/...`
  (proxy to station backend `/api/public/...`), and
  `GET /{slug}/radio.mp3|radio.m3u|radio.pls`. `GET /` and `/{slug}/` are SPA
  served by Caddy (unknown slug returns SPA which fetches 404 state; API returns
  404 for unknown slug).
- Auth (platform): `POST /api/auth/login {username,password}` → user, csrf_token,
  stations; `POST /api/auth/logout`; `GET /api/auth/me`; `POST /api/auth/change-password`.
  Cookie `vd_session` HttpOnly SameSite=Lax Secure (configurable for local),
  CSRF header `X-CSRF-Token` for mutations.
- Invitations/reset: public `GET/POST /api/invitations/{token}[/accept]` and
  `GET/POST /api/password-reset/{token}`; tokens single-use, hashed at rest,
  expiry invitation default 72h (choices 24/72/168), reset 1h.
- Station admin (ACL enforced; proxies catch-all to station backend
  `/api/admin/{rest}` after stripping gateway prefix):
  - `GET /api/admin/stations` (owner all, admin assigned, includes hidden),
    `POST /api/admin/stations` (permission create; body name, slug?, description,
    genre, icon, color; creates empty stopped station atomically),
    `GET /api/admin/stations/{slug}/delete-preview`, `DELETE .../{slug}`
    (owner only; confirm_name required), `GET /api/admin/stations/{slug}/config`,
    `PUT .../config` (metadata, visibility, bitrate/timezone/transition nullable
    overrides, anu mode/key, revision optimistic concurrency),
    `POST /api/admin/stations/{slug}/logo/random`,
    `POST /api/admin/logo/random` (only account with create permission; draft
    logo), `POST .../{slug}/anu/check`, `POST .../{slug}/start|stop|restart`
    (or reuse proxied existing station lifecycle endpoints).
  - Existing station JSON endpoints (tracks, uploads, exports, playlists,
    schedule, queue, station state, history, links, storage, services) remain
    available via the proxy with their old JSON shapes; frontend `api.ts`
    prefixes them with `/api/admin/stations/{slug}`.
- Platform owner (`owner` only; 403 for admins):
  `GET/PUT /api/platform/defaults`; `GET/PUT /api/platform/anu` +
  `POST /api/platform/anu/check`; `GET /api/platform/domains` +
  `POST /api/platform/domains/check` (reuse DNS-09/CORRECTIVE-10 logic/status);
  `GET /api/platform/resources`; `GET /api/platform/services`;
  `GET/PUT /api/platform/backups/policy` (auto_backups default false);
  `GET/POST /api/platform/backups`, `GET /api/platform/backups/{id}/download`,
  `DELETE .../{id}`, `POST .../{id}/restore`;
  `GET /api/platform/admins`, `POST /api/platform/invitations`,
  `GET/DELETE /api/platform/invitations[/{id}]`,
  `PATCH/DELETE /api/platform/accounts/{id}`,
  `POST /api/platform/accounts/{id}/reset-password`.
  Invitation/reset responses include primary+reserve copyable URLs for same token.

## Data / settings

- Platform DB tables: accounts(id, username unique, password_hash/salt, role
  owner/admin, can_create, created_at, updated_at, revoked_at?),
  sessions, invitations, password_reset_tokens, stations(id, slug unique, name,
  description, genre, stream_name, icon, color, visible, order_index, port,
  data_dir, created_at, updated_at, revision, deleting?), station_admins
  (account_id, station_id), platform_settings (defaults: bitrate=None/inherit,
  schedule_timezone, default_transition; anu global key stored encrypted/secret
  never returned; backup policy; etc), backups.
- Station overrides live in platform DB station record (`bitrate_override`,
  `timezone_override`, `transition_override`, `anu_mode/anu_key_encrypted`);
  gateway computes effective values from platform defaults and calls station
  backend internal endpoint `/api/internal/station/effective-settings` to apply
  (bitrate restart warning only affected station; never active playlist/
  shuffle/repeat). Station backend settings endpoint may remain for tests but
  gateway config API is authoritative.
- QRNG: shared service in gateway uses existing ANU→LfDR→SystemRandom chain,
  unbiased rejection sampling, atomic shared quota ledger keyed by key identity
  across stations (same key = one quota), no byte reuse, no production quota in
  tests; logos use same service independently of shuffle cut/shuffle state and
  do not mutate music RNG/last source. Secrets never returned; validation
  against allowlist.
- Icons: backend allowlist of 48 Lucide icon names + palette of readable dark-theme
  colors; frontend maps same names via static lucide imports; unknown values
  render fallback without mutating stored data. Suggested allowlist names:
  Orbit, Waves, AudioLines, MoonStar, Atom, Hexagon, Infinity, Zap, Mountain,
  Sparkles, Disc3, Flame, Radio, RadioTower, Music2, Music3, Music4, Mic2,
  Headphones, Speaker, Signal, Satellite, Rocket, Star, Sun, Moon, Cloud,
  CloudMoon, Wind, Droplets, Leaf, Trees, Flower2, Snowflake, Compass, Globe2,
  Aperture, Box, CircleDot, Diamond, Hexagon, Layers, Radar, Ripple, Shell,
  Shuffle, Wand2, Binary, Cpu, Gauge, Telescope, Feather, Heart, Crown, Gem.
  Colors: `#B9A5E8`, `#9BB8F5`, `#8ED6E8`, `#7AD9C2`, `#F0A6C8`, `#F3C57A`,
  `#93D18D`, `#D7A8F0`, `#E8A59A`, `#A8C7E8`.
- Backups: default automatic off; two types settings_data (no audio) and full;
  owner-only create/download/delete/restore; disk reserve check before start and
  again before write; stream downloads; retention default keep 1 latest auto;
  cleanup incomplete/temp safely; restore single station tested on isolated copy.
- ACL: owner full; admin only assigned stations + can_create creation; all
  station endpoints/proxy, SSE, exports/assets, callbacks, QRNG, services enforce;
  revocation blocks new operations and closes SSE/private results.
- Optimistic concurrency: `revision` on station config and account ACL updates;
  conflict returns 409 with current; idempotency key for create/logo random if
  repeated within request context.

## Ops/deploy/migration

- `deploy/update.sh`/`install.sh`/systemd/templates updated to run gateway on
  8100, station units, shared Icecast, Caddy routes (`/api/*` and
  `/<slug>/radio.*` to gateway; SPA fallback; `/admin/platform` etc SPA).
- Idempotent migration from 1.5.1 station DB/env: preserve tracks/history/
  playlists/queue/cycle/rotation/schedule/desired_state/settings/ANU/quota;
  create owner account username `Henry-Case-dev` with existing hash/salt
  (no password disclosure/reset), platform defaults from old env, station id/slug
  `vanilla-dream`, record old admin sessions invalidated; trial on copy, rollback
  documented. Existing DNS/BIND/DNSHE/timers/duckdns/Adminbot untouched.
- Version 2.0.0 in VERSION/package/backend; CHANGELOG/README/docs updated;
  release evidence in tests/evidence/release-2.0.0.md.
