# Release 2.0.1 — provisioning, domain roles and streaming hardening

## Confirmed root causes (production evidence)

- FIX-01: gateway unit has `ProtectSystem=strict`, `ProtectHome=yes`,
  `PrivateTmp=yes` and no `/etc` in `ReadWritePaths`; the sudo helper runs in the
  inherited mount namespace and gets `EROFS`: reproduced with
  `systemd-run --unit=vdr-provision-probe` as `vdradio`:
  `[Errno 30] Read-only file system: '/etc/vanilla-dream-radio/stations/st_...'`.
  The invite admin request reached `vd-stationctl provision st_fcf... testovoe 8202 Тестовое`
  and failed there; rollback deprovisioned only the new station.
- FIX-02: production env had `VD_PUBLIC_BASE_URL=https://vanilladream.duckdns.org`
  while migrated station DB had `settings.public_base_url=https://vanilla-dream.cc.cd`;
  platform had no persisted primary preference and `/origins.json` returned DuckDNS
  as primary. Resolver now backfills validated station effective primary to
  `platform_settings.public_primary_url`; production `/origins.json` returns
  `https://vanilla-dream.cc.cd` primary and `https://vanilladream.duckdns.org` reserve.
- FIX-03.2: shared Icecast config was rewritten root:root 0640, so Icecast
  (vdradio) could not reload on SIGHUP and kept rejecting per-mount station
  credentials with 401. Config rendering now chowns `root:vdradio 0640`, update
  always sends SIGHUP, and station env/mounts use unique `vd-st_<id>` credentials
  verified against real Icecast 2.4.4 (own mount 200, other mount/global 401).
- FIX-03.3: streaming proxy sanitized non-latin1 ICY headers by dropping bytes;
  it now preserves UTF-8 bytes via latin-1 framing, strips CR/LF/NUL, forwards
  `Icy-MetaData` only when requested and handles HEAD/disconnect without buffering.
- Supporting fixes: station runtime config writes use writable station etc-dir
  (0770) and ReadWritePaths; gateway reads legacy station DB with `immutable=1`
  to avoid creating vdradio-owned WAL/SHM sidecars in station dirs; empty
  description/genre no longer breaks Liquidsoap rendering.

## Delivered changes

- Root provisioning worker `deploy/provision_worker.py` + systemd unit outside
  gateway namespace, UNIX socket `/run/vanilla-dream-radio/provision.sock`
  (root:vdradio 0750/socket 0660, HMAC token from platform secret, strict action
  allowlist, SO_PEERCRED); gateway `RuntimeRunner` uses worker IPC; gateway keeps
  ProtectSystem=strict and NoNewPrivileges.
- Durable/idempotent station create lifecycle outside SQLite write lock:
  pending fence/reservation, start_backend+health+effective settings, publish,
  compensation with repairable error state, startup recovery, short admin error
  with `error_id`/`correlation_id`.
- Single domain-role resolver (allowlist + persisted `public_primary_url`,
  non-destructive backfill, owner-only atomic primary endpoint, unified DTO for
  public API/links/M3U/PLS/SSR/invites/reset/platform domains, `/origins.json`).
- Global origin pool bootstrap/fallback in frontend across A→B station switch.
- Per-mount Icecast source credentials with rotation of legacy shared creds.
- Version 2.0.1 in VERSION/backend/frontend package metadata and CHANGELOG.

## Verification performed

- Backend targeted platform/runtime/deploy: 114 passed, 1 skipped; platform
  experience12 + network08 deploy: 31 passed, 1 skipped after final fixes;
  pre-fix full backend on hotfix branch: 937 passed, 19 skipped (plus later
  targeted suites).
- Frontend typecheck/unit/build: 167 unit tests passed; Playwright targeted
  63 + 12 passed (isolated port 4299 due parallel builder on 4199).
- Production: release `9d7e4e115448754c6b6e02310926b9ab5d7657d0`, VERSION 2.0.1,
  gateway/provision worker/Icecast/station backend/Liquidsoap/Adminbot active,
  `origins.json` primary cc.cd / reserve DuckDNS, `/vanilla-dream/radio.mp3`
  decodes both domains, legacy root routes 404.
- Real invited admin test: invitation created via platform account API (not using
  owner password, no token logged); invited admin `can_create=true`, zero
  stations; `POST /api/admin/stations` returned **201** for station
  `st_6f1d78bf3a52` / `exp-probe-03fa` / «Тест Проверка»; admin list contained
  it; station state 200; M3U 200. Test station, test accounts and invitations
  removed afterwards; owner station `st_105239ab2e39` and 140 tracks preserved.
- Known limitation: production station backend/liquidsoap was manually restarted
  once after the first 2.0.1 config reload race; final deploy uses worker/update
  paths and service health verified. Full multi-station live two-stream plus
  final independent review are tracked under VD-RADIO-EXPERIENCE-12 delivery
  acceptance; no full media backup was created.
