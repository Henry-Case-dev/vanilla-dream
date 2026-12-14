# Release 2.0.0 — multi-station platform

Status: **local candidate verification draft** (2026-12-14). The production
deployment section at the end is intentionally left for the orchestrator after
the actual reviewed candidate is deployed and live-checked. This file records
only checks and facts available locally; it does not claim production delivery,
independent review approval, browser acceptance or real multi-station audio on a
host stand unless separately recorded below.

## Version identity

Application release metadata is `2.0.0` consistently:

- `VERSION` → `2.0.0`;
- `backend/app/__init__.py` `__version__ = "2.0.0"`;
- `frontend/package.json` `"version": "2.0.0"`;
- `frontend/package-lock.json` only the root `version` and
  `packages[""].version` fields changed to `2.0.0`; dependency entries and
  resolved/integrity values are unchanged.

## Local checks

| Check | Command / scope | Observed result |
| --- | --- | --- |
| Backend pytest (candidate run) | `cd backend && ../.venv/bin/python -m pytest -q` | **899 passed, 19 skipped** (POSIX-only/host-dependent checks; recorded candidate run). Full backend suite was not re-run by the documentation change itself. |
| Frontend typecheck | `cd frontend && npm run typecheck` | Clean (`tsc --noEmit`, no errors). |
| Frontend unit | `cd frontend && npm run test:unit` | **150 passed** across 12 test files (`tests/unit/network08.test.ts` contributes 13). |
| Frontend production build | `cd frontend && npm run build` | Built successfully (`tsc --noEmit && vite build`, 1651 modules transformed); Vite emitted the existing large-chunk (>500 kB) advisory. |
| Diff hygiene | `git diff --check` | Clean (no whitespace errors) at the documentation handoff. |

The frontend unit run directly covered the new `network08` suite together with
existing format/playback/media/live-feed/registration tests. The backend count is
the recorded candidate run before this documentation-only edit; this docs builder
did not alter runtime code or rerun the full backend suite.

## New automated coverage present in the candidate

Backend new/focused test modules (isolated temporary state, fake
station/Icecast/lifecycle/provider boundaries unless noted; no production
secrets or ANU quota):

- **Platform gateway** (`backend/tests/test_platform_*.py`):
  `test_platform_auth.py` (login cookie/CSRF/me/logout/rate limit, secure-cookie
  option, password change session invalidation, accounts/ACL/revision/revocation/
  last-owner, username/password validation); `test_platform_invitations.py`
  (dual-origin links, atomic single-use accept, expiry/revocation, password
  reset); `test_platform_platform.py` (zero-station defaults/ANU, domains
  monitor with zero stations/no legacy routes, resources/disk failures,
  services with zero/multiple stations); `test_platform_stations.py`
  (create permissions/dirs/idempotency, inheritance/overrides/409/effective
  push, slug change atomic/404, visibility/public list/hidden direct, lifecycle
  delete preview/recovery); `test_platform_qrng.py` (logo fallback/allowlist/
  exclusion/idempotency, provider chain/shared quota/own-key isolation,
  concurrent quota ledger, internal token endpoint); `test_platform_backups.py`
  (default-off manual types/content/download/delete, disk reserve pre-start and
  mid-write, auto policy/retention/failed-new-keeps-old, single-station restore
  including deleted station, ownership-repair failure rollback);
  `test_platform_proxy.py` (public catalog/origin rewrites/SSE/covers/streams,
  admin proxy ACL/CSRF/header stripping/blocked global paths/streaming);
  `test_platform_permissions.py` (shared group/dir modes, runner fix-ownership
  validation, restore config/fix-ownership); `test_platform_compat.py`
  (config flat/alias fields, backup UI aliases/estimate/cancel/errors,
  resources/services/defaults/public shapes, provisioning-helper wiring);
  `test_platform_integration.py` (gateway effective settings pushed to a real
  station runtime app over ASGI).
- **Station runtime/platform mode** (`backend/tests/test_network08_runtime.py`):
  legacy vs platform station layout from env, two-station directory/unit
  isolation, platform token authentication/CSRF bypass only with valid token and
  explicit platform mode, single-admin login still works, effective-settings
  apply/inheritance/validation without touching playlist/shuffle/repeat, shared
  platform QRNG routing and local fallback/error paths, metadata/ICY/effective
  status payload, exact mount Icecast stats scoping, station units/services,
  slug-aware public links/covers/SSE, health/effective endpoint auth.
- **Deploy/provisioning/migration** (`backend/tests/test_network08_deploy.py`
  and additions to `test_deploy_update.py`): bash syntax, systemd topology/
  hardening, sudoers narrow helper, `stationctl` validation/two-arg lifecycle/
  fix-ownership without following symlinks, `platform_env.py` preserves legacy
  settings and adds platform defaults once, Caddy template routes/no legacy root
  proxy, deploy script gateway/station-template/zero-station wiring, Icecast and
  per-station unique mount/credential generation, 1.5.1 → 2.0.0 migration
  preserves rows/owner password hash/ANU/quota and is idempotent, refuses unsafe
  states, rollback manifest restores legacy layout and preserves platform DB,
  fresh init + compact `backup_v2.py` integrity checks, `0600` permissions and
  retention.

Frontend unit coverage added in `frontend/tests/unit/network08.test.ts` (13
tests) covers the new platform/station normalization and route/link helpers used
by the UI; the updated `mock-server.mjs` supports platform/auth/invitations/
backup/defaults/station-scoped flows for Playwright.

## Not yet proven by this local documentation pass

- Full backend suite was not re-run by this docs builder; the 899/19 figure is
  the recorded candidate result. New runtime/deploy/platform tests were not
  individually re-run here.
- Playwright mock e2e and independent Browser Use visual checks (desktop
  1920×1080, 1366×768, mobile 390 px; loading/empty/error/stopped/hidden/
  concurrent-tab states) were not executed by this documentation change and must
  be recorded from the authorized executor on the integrated candidate.
- Real multi-station audio on a native systemd/Liquidsoap/Icecast host stand
  (two independent stations, mount isolation, start/stop/restart without
  restarting other stations, migration/restore on a copy, measured resources and
  Adminbot health) was not executed in this container and remains a required
  live/stand acceptance check.
- Independent Reviewer approval, CI/hosted workflow result, Git publication, tag
  and production deployment are tracked outside this local evidence draft.

## Production deployment (to be completed by orchestrator)

_Pending actual deployment of the reviewed candidate identity: deployed
commit/SHA and version, migration result and preserved data before/after,
canonical URLs on both origins, service/Adminbot health, Caddy/domain checks,
backup state and any real limitations observed. Do not fill from local build or
push alone._

## Production deployment 2.0.0 (2026-12-14)

Deployed commit: `8f9a2b0988ba78d0bc676aa261cd70f165abb488` (main).
Tag: `v2.0.0` (annotated, points to the deployed commit).

- Migration 1.5.1 → 2.0.0 executed by the staged `deploy/update.sh`; station
  `st_105239ab2e39`, slug `vanilla-dream`, owner account `Henry-Case-dev`
  (existing scrypt hash/salt preserved, sessions invalidated), platform DB
  `0600 vdradio:vdradio`. Preserved: tracks 140, playlists 2, history 8204,
  queue_positions 7, desired_state `playing`; station DB has no `_qrng*`/
  `_platform*` key rows; pre-migration DB backup and rollback manifest retained
  under `/var/backups/vanilla-dream-radio/`.
- Services active: gateway API, shared Icecast, station backend, station
  Liquidsoap, DNS primary, Caddy, `admin_bot`, DNS monitor/renewal/backup timers;
  Adminbot `/healthz` = 200 and its service/config/DB were untouched.
- Both origins `https://vanilla-dream.cc.cd` and
  `https://vanilladream.duckdns.org`: `/` and `/vanilla-dream/` = 200; canonical
  `/vanilla-dream/radio.m3u` and `/vanilla-dream/radio.pls` = 200 with canonical
  same-station URL; `/vanilla-dream/radio.mp3` = 200 `audio/mpeg` and decodes
  with `ffmpeg -t 1`; `/api/public/stations` and
  `/api/public/stations/vanilla-dream/now-playing` = 200; legacy `/radio.mp3`,
  `/radio.m3u`, `/radio.pls`, `/api/public/now-playing`,
  `/api/public/history` = 404. Icecast shared mount
  `/s-st_105239ab2e39.mp3` active (channels=2, samplerate=44100, bitrate=128).
- DNS delegation/SOA/A and DuckDNS A unchanged; `registration.json` remains
  `not_due` without POST; `v1.5.0`/`v1.5.1` tags untouched.
- Notes: three early migration attempts rolled back automatically due
  root-owned platform DB permissions, Liquidsoap source-user/env variable and
  Icecast source credentials; each rollback restored the prior 1.5.1 service and
  data before the final successful deployment. Station engine was started on the
  final config; desired_state playing kept.
- Evidence from the independent pre-review executor (base candidate `6218edf`)
  and delta runs is stored under `tests/evidence/release-2.0.0/`. Local mock
  Browser Use/Playwright evidence covers UI; production verification is
  endpoint/stream/database/service-level as recorded above.
