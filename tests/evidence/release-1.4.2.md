# Release 1.4.2 — VD-RADIO-HOTFIX-07 delivery evidence

Compact record. Mandate: `plans/owner_inputs/hotfix-07-2026-12-01.md`
(SHA-256 `7b8893a89d71625aa366ea0b85ba5caddc70aa5010dd0eb2fc0a7e5012788b47`).

## Candidate and production identity

| Item | Value |
|---|---|
| Base | `3a9d22c` (1.4.1 + evidence) |
| Deployed commit | `b696776743aef12c5bd68de755560cfb01ea5498` |
| Version | 1.4.2 |
| Release dir | `/opt/vanilla-dream-radio/releases/b696776743aef12c5bd68de755560cfb01ea5498` |
| venv | `venvs/b696776743aef12c5bd68de755560cfb01ea5498` |
| DB schema | `user_version=6` (unchanged; 1.4.1 rollback stays schema-compatible) |
| Public bundle | `assets/index-C9eIzRlW.js` sha256 `9cb79299d14b5726c70ab6cf53b1672310fe7ba53ce6c6b602d7d798bd628a28` (481 726 B), `assets/index-BNhxBvKx.css` (92 587 B) |

Approved lanes, all merged as ancestors: Permissions `6e9907e`, Frontend `aa03b8b`,
Station `9977930`, Frontend recovery `f23ec60`.

## Review

- Per-lane independent APPROVED; Permissions additionally re-verified in a real Debian
  container (root) because the four behavioural POSIX tests skip on Windows.
- Integrated review on `b696776`: APPROVED — merge integrity per lane
  (`git diff <lane-tip>..HEAD` empty), recovery contract matches literally between backend
  and frontend, status-revision publishing aligns with frontend freshness and the schedule
  re-arm, `ReadWritePaths` narrowing proven by tracing every service write path, metadata and
  CHANGELOG verified against the diff, `dist` rebuilt with identical asset hashes.
- Non-blocking findings recorded: a narrow recovery race without a shared mutex, no dedicated
  test for the re-arm path (covered indirectly), one imprecise CHANGELOG phrase, and truncated
  bottom-bar status text at 390 px.

## Fixed defects

| ID | Confirmed | Fix |
|---|---|---|
| PERM-01 | `/opt/vanilla-dream-radio` and `frontend-dist` were mode 777; the cause was reproduced (Windows `bsdtar` writes 0777/0666, GNU tar as root restores them verbatim, `rsync -a` carries the mode onto `frontend-dist`, and `update.sh` only chowned) | single `deploy/permissions.sh` policy (`a+rX,go-w`, no blind recursion, exec bits and secrets preserved, symlinked roots refused) applied before and after artifacts in install/update, `tar --no-same-permissions`, idempotent `--fix-permissions` for an existing install; service `ReadWritePaths` narrowed (`/opt` removed for API, `/opt` and `/etc` removed for Liquidsoap) |
| AIR-01 | with `playback_stalled` and a formally active Liquidsoap the reselect route answered `already_active` and did nothing | `recover_playback()` reuses the single existing recovery budget shared with the auto-start tick; healthy `on_air` and cold `starting` exit untouched; stale `engine_sync_failed` reconciles without restart; `mount_missing` with Icecast down does not restart; cooldown/exhausted answer honestly; cycle is never reset; the frontend now reads the additive `recovery` field instead of showing a false success |
| STATE-01 | page state lagged the bottom bar for up to 15 s on `starting`/`reconnecting`/`error` because status transitions never bumped a revision | `note_status_transition()` bumps the existing `state_revision` only on a real `(desired,state,reason)` change and re-arms armed immediate transitions; the frontend prefers the newer revision and fills live fields from the SSE snapshot, keeping admin-only fields; no second channel, polling unchanged |
| SILENCE-01 | `playlist_empty`/`playlist_exhausted` showed the playlist as successfully playing music | `stationIsBroadcasting` separated from playlist playback; a new `silent` state shows «Запустить эфир» with the existing neutral status label while the station still counts as broadcasting; no new badges, texts or colours; Repeat/schedule/source selection untouched |

## Production verification

Identity `b696776` / 1.4.2, release tree clean, `origin/main` pushed.

Permissions: `/opt/vanilla-dream-radio`, `releases`, `venvs`, `frontend-dist` = `755 root:root`;
`frontend-dist` files `644`, `assets` `755`; zero regular files or directories with group/other
write in the scanned trees (the only remaining `/022` entries are 12 root-owned venv symlinks,
which the kernel ignores); `venv/bin/python` executes; Caddy serves the assets (200, not 403);
`ReadWritePaths` for api has no `/opt`, for liquidsoap neither `/opt` nor `/etc`.

`update.sh --fix-permissions` re-run afterwards: modes, mtimes, service start times, `/etc`
configs, music (132 files / 880 290 444 B) and `app.db` (inode, size, mtime) all identical —
the repair is idempotent and touches only `/opt/vanilla-dream-radio`.

Services: API restarted (02:28:40Z); Liquidsoap restarted because its unit changed
(02:28:51Z, expected — ~11 s gap, audio probe `-0.7 dB`, listeners reconnected); Icecast not
restarted; `systemctl --failed` empty; mount present; `/radio.mp3` 200 `audio/mpeg` locally and
via Caddy; `now-playing` 200 `on_air`.

Recovery healthy path (authorized API as the owner): reselecting the active playlist returned
`already_active` with `recovery.action="none"`, Liquidsoap `NRestarts=0`, same PID, queue and
history revisions unchanged, same track, quota untouched. A stall was not provoked on the live
broadcast.

STATE-01: repeated `now-playing` reads returned the same `state_revision` (no inflation), the
public payload carries the same status and revision, and no polling interval changed.

SILENCE-01: the live playlist still shows the green disabled «В эфире» with the «Сейчас в эфире»
marker; the shipped bundle contains the empty/exhausted branches (`is-awaiting`,
«Запустить эфир», `playlist_empty`, `playlist_exhausted`). An empty playlist was not emulated on
production because it would change the owner's state.

ANU: `configured=true`, `len=40`, fingerprint `ccc30b640bbc2abc` identical before and after; the
key was never printed and «Проверить» was not pressed. Quota file stays v2, `0600
vdradio:vdradio`; December usage went 0 → 2 because the API restart runs the QRNG warm-up
(one request per fetch), not because of the deploy.

Station settings unchanged (mode, selected playlist, shuffle/repeat, schedule, timezone,
bitrate, text fields). `GET /api/admin/storage` 200 authorized, 401 anonymous.

Adminbot: `active`, `/healthz` 200 locally and publicly; config, DB, processes and directories
untouched.

Pre-deploy backup: `/var/backups/vanilla-dream-radio/pre-deploy/app-20261201T022833Z.db`
(1 171 456 B, `0600 vdradio:vdradio`, integrity checked). Rollback target `7d9f2d8` remains
schema-compatible (6 == 6) and would also restore the previous unit files.

## Remaining limitations

- The engine restart was unavoidable because the unit files changed; the stream had a ~11 s gap.
- `find -perm /022` is not literally empty: 12 venv symlinks keep `lrwxrwxrwx` (normal, root-owned,
  targets immutable). No regular file or directory carries group/other write.
- Quota `used` advanced by 2 from the restart's QRNG warm-up.
- `/etc/vanilla-dream-radio` stays `770 root:vdradio` (the API must write the two `.liq` files);
  Liquidsoap now has no write access to `/etc`.
- The narrow recovery race (explicit request vs scheduler tick without a shared mutex) is
  documented; the single-path scenario performs exactly one restart.
- The re-arm path of the schedule has no dedicated test (covered indirectly by the schedule suite).
- Long-term observation was not a DONE criterion.
