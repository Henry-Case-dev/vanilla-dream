# Release evidence — Vanilla Dream Radio 1.4.0

Deployed commit: `1ec03cb87f9d14a22d048c7da88fa03be52e07cb` (VERSION 1.4.0).
Release line on top of `43e161c`: `0765f9a` (release), `a460432` (pipefail fix),
`f96a35b` (staged config permissions), `1ec03cb` (cold-start engine sync).
Deployed with the release's own `deploy/update.sh`; automatic pre-deploy SQLite
backup `app-20261130T150658Z.db` (1122304 bytes, `0600 vdradio:vdradio`).

Production identity: `current` → `releases/1ec03cb…`, working tree clean,
`venv` → `venvs/1ec03cb…`, schema `user_version=6` with `file_holds`.
The last deploy was backend-only: the engine script and unit were unchanged and
Liquidsoap kept running (start time `2026-11-30 13:47:20 UTC` unchanged); only the
API was stopped for the switch. This evidence file is a documentation-only commit
after the deployed commit and is not part of the running release.

- Independent review verdicts and their candidate identities: see
  [`release-1.4.0-review.md`](release-1.4.0-review.md).


## What this release adds

- **Queue contract.** Desired/applied/actual facts are separate; full and partial
  ACK are strict, callbacks are correlated and a versioned signature recovers
  missed acknowledgements. The queue revision changes on every semantic edit,
  including deletions and invalidations.
- **Passes, rotation and remainder.** Actual and planned passes are distinguished,
  rotation quotas are honoured, Repeat One keeps its target across rebuilds, a
  pending target keeps its membership through edits, and the pass remainder is
  shown honestly.
- **Quantum shuffle.** The existing Shuffle uses ANU → LfDR → local QRNG with
  one-shot per-source buffers, quota-aware refill, unbiased Fisher–Yates and no
  source mixing or I/O in the critical path. Settings can connect, check, replace
  and disable the provider; the key is never returned by the API and the card
  reports the last completed source.
- **Media integrity.** Imports and replacements are decoded with `ffmpeg`, so a
  file with valid tags and corrupt audio is rejected; a failed replacement keeps
  the working file. The identity and save paths verify the actual pending bytes
  and the recorded `sha256` always matches the file on disk; changed pending bytes
  return `409 pending_changed` instead of being promoted.
- **Station and exports.** The current instance keeps its duration snapshot;
  recovery distinguishes owner stop, backend restart, engine replacement and a
  hung engine. Exports count each active download separately, file versions are
  held by their real consumer, and missing items are reported instead of being
  dropped silently.
- **Deployment.** Each release stages its own tree and virtualenv, restarts
  Liquidsoap only when the engine script or unit changed and the station was
  active, and rolls back release, venv, frontend and configuration coherently.
  `deploy.ps1` runs the script of the deployed commit, `update.sh` re-execs the
  staged copy, shell scripts are pinned to LF, and the state directory, database
  and backups are private (`0750`/`0600`, `UMask=0077`).

## Verification

| Check | Result |
| --- | --- |
| backend `pytest -q` | **623 passed**, 3 skipped, 626 collected |
| frontend `vitest run` | **70 passed** (7 files) |
| frontend `playwright test` | **70 passed** (11 files, real Chromium) |
| frontend `tsc --noEmit`, `npm run build` | clean |
| isolated Liquidsoap + Icecast — cycles | **74/74 passed** |
| isolated Liquidsoap + Icecast — QRNG | **80/80 passed** (154 PASS / 0 FAIL overall) |
| isolated acceptance API codes | 452×200, 29×201, 1×202, 4×422, **0×502, 0×409** |

The isolated stand ran the real engine and a real Icecast mount: the complete
target pass appeared in the real `on_track`/history in the expected order, and
the play-now cold-start path returned 200 instead of the earlier false 502.

## Production smoke after deploy

| Check | Result |
| --- | --- |
| `current` / HEAD / VERSION / dirty | `releases/1ec03cb…` / `1ec03cb…` / `1.4.0` / 0 |
| `venv` | `venvs/1ec03cb…` (previous `f96a35b` kept) |
| database | `user_version=6`, `file_holds` present |
| permissions | state dir `750`, `app.db`/`-wal`/`-shm` `600 vdradio:vdradio`, backups `600` |
| `UMask` | API `0077`, backup `0077` |
| units | api, icecast, liquidsoap, admin_bot, caddy active; `systemctl --failed` empty |
| API | `/api/public/now-playing` 200, `on_air` |
| stream | GET `/radio.mp3` 200 `audio/mpeg` (>130 KB read in each probe) |
| Icecast | `/status-json.xsl` 200, mount `radio.mp3`, 128 kbps |
| public site | 200, new bundle `index-CDox--EU.js` |
| Adminbot | `/healthz` 200 before and after the deploy |
| backups | daily timer active and enabled |

## Rollback

`f96a35b` and `a460432` remain in `releases/` with their venvs, so a rollback to
the previous 1.4.0 build is a symlink switch. Rolling back to 1.3.0 needs the
`77b6c1b` release tree re-published, because retention keeps three releases.

## Known limitations

- A play or queue sync during engine startup waits up to 10 s for the command
  socket in the request thread; if the unit is active but the socket never
  appears, the API answers `409 engine_starting` and the scheduler confirms the
  applied source later. A unit that is active but actually hung is classified the
  same way until health recovery reports otherwise.
- The first failed sync sets a transient sync error that other readers can observe
  until the retry succeeds.
- Uploads and replacements require `ffmpeg`; without it they fail closed with 503.
- `decide(save)`/replace read the pending file up to four times (digest, decode,
  staging, staged digest); the cost is bounded by the file size and no SQLite
  write lock is held.
- `api_admin` upload decisions still derive `in_current_cycle` from the active
  library rather than the cycle plan; no current UI consumer reads that field.
- `deploy.ps1` invokes `current/deploy/update.sh`; after 1.4.0 that is the fixed
  script, but its hash should be compared with the deployed commit before the next
  release.
