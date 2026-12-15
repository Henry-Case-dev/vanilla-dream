# Production live verification — Vanilla Dream Radio 2.1.0

- Deployed candidate: `45b255581d091f19c778ee7e0aa2a64b22be2afd`.
- Production release: `/opt/vanilla-dream-radio/releases/45b255581d091f19c778ee7e0aa2a64b22be2afd`
  (`current` symlink), `VERSION=2.1.0`.
- Verification date: 2026-12-15. All test accounts/stations/invitations were
  temporary test data and were removed afterwards; no production secrets or
  invite tokens are recorded here.
- Full pre-deploy suites: backend `962 passed, 20 skipped` (C2 product tree,
  4m27s); C3 backup/deploy delta `114 passed, 2 skipped`; frontend tree
  unchanged since the independently verified `49bf7f5` (typecheck clean, 182
  unit, full e2e 146, targeted 65). Browser/motion evidence remains in
  `tests/evidence/release-2.1.0/`.

## Live checks (candidate 45b2555)

| Check | Observed result |
|---|---|
| Service state | `vanilla-dream-radio-api`, `provision`, `icecast`, `station@st_105239ab2e39`, `liquidsoap@st_105239ab2e39`, `admin_bot.service` all active |
| Gateway version/health | `VERSION=2.1.0`, `current` -> `releases/45b2555...`; station internal health 200; Adminbot `/healthz` 200 |
| Public origins | `/origins.json`: primary `https://vanilla-dream.cc.cd`, reserve `https://vanilladream.duckdns.org`, allowlist of both |
| Legacy routes | `/radio.mp3` and `/api/public/now-playing` return 404 |
| Existing station preserved | `st_105239ab2e39` (`vanilla-dream`): 140 tracks, 2 playlists, history preserved (8359 rows); desired `playing`/status `on_air`; `public_base_url` cc.cd |
| Station runtime config | `liquidsoap.env.liq` `radio_public_url = "https://vanilla-dream.cc.cd/vanilla-dream/"`; station env `VD_PUBLIC_BASE_URL=https://vanilla-dream.cc.cd`; config dir `0750 root:vdradio-st_...`, env/liquidsoap.liq 0640, encoder/station.liq 0660 |
| Worker sandbox | Narrow `ReadWritePaths` (account files, `/etc/.pwd.lock`, station/systemd config, `/srv/vanilla-dream-radio`, `/run/vanilla-dream-radio`); `ReadOnlyPaths=/var/lib/vanilla-dream-radio` |
| Stream audio | `/vanilla-dream/radio.mp3` decodes (ffmpeg) on primary cc.cd and reserve DuckDNS; `HEAD` returns 200 `audio/mpeg` without `icy-metaint` unless requested; `GET` with `Icy-MetaData: 1` returns `icy-metaint: 16000`, UTF-8 title metadata and `icy-url: https://vanilla-dream.cc.cd/vanilla-dream/` |
| Public queue | `GET /api/public/stations/vanilla-dream/queue` 200, read-only, public item fields; stopped/started station test returns honest empty/current items |
| Invited admin creation (real HTTP) | Invitation token valid on both primary and reserve (200 pending, `can_create=true`); accept 201 (`role=admin`, `can_create=true`, zero stations); `POST /api/admin/stations` 201 for Cyrillic name with empty description/genre/create-icon, slug `exp-live-eebd`, id `st_fcf9315e83f7`; provisioned by root worker; initial state `off`/`stopped`; library 0 tracks; M3U 200 with primary URL |
| Idempotency / conflict | Replay with same `Idempotency-Key` returned 201 for the same station id (no duplicate); different key with taken slug returned 409 `slug_taken` |
| Second station stream | Uploaded a generated 8s MP3 track (201 `added`, library 1 track), started station (200, desired `playing`), public queue `stopped=false` with public fields; second mount decoded on primary and reserve; original station decoded on primary and reserve simultaneously; Icecast status contained both mounts |
| Independence | Stopping the second station (200) left the original station decoding; second public URL after cleanup 404 |
| ACL denial | Invited admin without `can_create` (invited only to the temporary station) received 403 on station creation |
| Public player | `/` returns 200 built SPA; 2.1.0 assets served; origins roles primary/reserve correct |
| Cleanup | Test station removed by deprovision (config/data/user/mount cleaned via SIGHUP); platform DB back to owner station only, owner + pre-existing test admin accounts only, only pre-existing invitation; original stream stays 200/decodes |
| Infrastructure backup | `systemctl start vanilla-dream-radio-backup.service` exit 0 (`Deactivated successfully`, `ExecMainStatus=0`) after the C3 WAL fix: `platform-20261215T071145Z.db` and `station-st_105239ab2e39-20261215T071145Z.db` created, `0600`, `PRAGMA integrity_check=ok`; station sidecar ownership/modes preserved; no root-owned sidecars created |
| DNS/ANU/other | DNSHE registration `action=not_due` (`vanilla-dream.cc.cd`); Adminbot unaffected; Caddy reload verified by update script and both HTTPS origins 200 |

## Observed limitations

- Hosted GitHub Actions run status could not be queried from this environment
  (no GitHub API token; unauthenticated API rate limit exceeded). Local full
  backend/frontend suites and deployed Git identity are verified; CI workflow
  definition remains in `.github/workflows/ci.yml`.
- Video/Playwright trace artifacts remain local under
  `/tmp/opencode/vd-exp12/` (paths referenced in `verification-summary.md`);
  committed evidence contains compact screenshots/JSON reports.
- `station_status` briefly showed `starting` while audio was already decoding;
  the engine/playback confirmed by decoded audio, queue API and Icecast mounts.
