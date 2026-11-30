# Release 1.4.1 — VD-RADIO-CORRECTIVE-06 delivery evidence

Compact record. Mandate: `plans/owner_inputs/corrective-06-2026-12-01.md`
(SHA-256 `54b4b003a2601f041bc91a857d46f78bfb5cf0819afff197af0f8d155f205a21`) plus amendment
`plans/owner_inputs/corrective-06-ui04-2026-12-01.md`
(SHA-256 `7c82ef327f0bf99f1e0fd452c6bcdd05027e903eebe2c8021b422a678cddcb15`).

## Candidate and production identity

| Item | Value |
|---|---|
| Audit baseline | `a9ecb49` |
| Deployed commit | `7d9f2d8ad50815d5821a10e821fb6859f6ab5a92` |
| Version | 1.4.1 |
| Release dir | `/opt/vanilla-dream-radio/releases/7d9f2d8ad50815d5821a10e821fb6859f6ab5a92` |
| venv | `venvs/7d9f2d8ad50815d5821a10e821fb6859f6ab5a92` |
| DB schema | `user_version=6` (unchanged; 1.4.0 is schema-compatible for rollback) |
| Public bundle | `assets/index-CaoTEaMo.js` sha256 `2ae103756fd9c2aa4ed3cdd84b9a5a0b4617fd5da8d46e7a2d5c7d01b9c64965` (480 194 B), `assets/index-BNhxBvKx.css` (92 587 B) |

Approved lane candidates, all merged as ancestors of the deployed commit:
QRNG `0f5f80d7`, Frontend `1dc1bd2`, Queue/sync `e5aeaba`, Media `07104eb`,
Deploy `e0b47fc7`, UI-04 `ab97e19` (after one NEEDS_FIXES round on `1d5410b`).

## Review

- Per-lane independent reviewers: APPROVED for all six lanes (media and UI-04 each after one
  NEEDS_FIXES round, repaired and re-reviewed on the exact new commit).
- Integrated review on `3b954fc`: APPROVED — merge integrity per lane (`git diff <lane-tip>..HEAD`
  empty), 20 acceptance scenarios with evidence, metadata consistent, CHANGELOG verified against
  the diff, `dist` reproduced with identical asset hashes.
- Delta integrated review on `7d9f2d8`: APPROVED — 3-commit delta, `api_admin.py` prefetch change
  does not conflict with the queue lane and is skipped only for `already_active`, test artifacts are
  test-only and not importable by production code, metadata/CHANGELOG consistent.
- Non-blocking findings were recorded per lane and were not material to delivery.

## Tests on the integrated tree

Backend `674 passed, 3 skipped` (serial, no failures). Frontend `tsc` clean, `build` clean,
unit `83 passed`, mock e2e `77 passed`, real-backend Playwright stand `4 passed`
(UI-04 states), `bash -n` on both deploy scripts clean, `git diff --check` clean.

## Confirmed defects and fixes

| ID | Confirmed | Fix |
|---|---|---|
| QRNG-01 | saved-key check kept the same bytes in `_PENDING_CHECK` and the working buffer; identical re-save re-added them | one owner per portion, atomic pop-and-clear transfer, idempotent identical re-save |
| QRNG-02 | single monthly counter per file; a new valid key was blocked by another key's usage | per-connection quota bucket keyed by SHA-256 of the key, legacy migration, no plaintext key on disk |
| QRNG-03 | background refill with an old settings snapshot reset the buffer to the previous key; stale errors poisoned the new connection | configuration changes only through the authorized path, generation guards, stale results discarded |
| UI-01 | connected ANU showed an empty input with "Введите новый ключ" | masked non-input representation, explicit replace mode with cancel, old key never removed before confirmation |
| UI-02 | card state only on page open or manual refresh | silent local-status poll with stale-response guard, draft/focus/selection preserved |
| UI-04 | playlist primary button never consumed air state; later the selector treated `starting`/`reconnecting`/`error` as live | single selector drives button and badge; green only for confirmed air/technical silence; error keeps a working recovery |
| QUEUE-01 | a stale ACK dropped the correlation records of positions the engine actually accepted | correlations written from the pre-I/O window snapshot for accepted ids only |
| QUEUE-02 | unchanged-window fast path left `applied_revision` stale | revision confirmed without resending the window; no confirmation without a matching signature |
| QUEUE-03 | `in_current_cycle` derived from source activity in two upload paths | derived from the actual pass composition with per-track items and an all-or-nothing aggregate |
| QUEUE-04 | the playing track id was always excluded from the remainder; a manual insert emptied it | remainder key ignores `manual:*`; current track excluded only when it belongs to that pass |
| QUEUE-05 | correlation cleanup evicted live records by fixed size/age | live records protected, dead ones bounded |
| MEDIA-01 | no shared disk accounting; the library copy ran without a claim and `ensure(0)` checked nothing | single ledger per filesystem, library copy claimed, `ensure(0)` really validates the floor, ENOSPC → 507 |
| MEDIA-02 | holds were reaped by TTL under a live consumer | lease registry plus heartbeat renewal; TTL only reaps ownerless holds |
| DEPLOY-01 | rollback restored the previous app without checking the DB schema | fail-closed schema gate before any destructive step, documented manual order, no automatic DB restore |

Not reproduced (proved by code plus a targeted check): quota exhaustion stopping Shuffle or the
broadcast, HTTP under the music-queue lock, mixed sources inside one shuffle, quantum bytes as a
PRNG seed, `_engine_sync_error` bypass of the fast path, forged ids being recorded.

## Production verification

Only the API restarted (`2026-11-30 20:31:34Z`). Liquidsoap and Icecast kept their start times
(`2026-11-30 13:47:20Z`, `2026-11-24 19:00:29Z`); `_engine_instance` unchanged, audio probe passed.
`now-playing` 200 `on_air`, `/radio.mp3` 200 `audio/mpeg` locally and through Caddy, mount present.
`systemctl --failed` empty, backup timer active. Adminbot `active`, `/healthz` 200 locally and publicly.

ANU key preserved: `configured=true`, `len=40`, fingerprint `ccc30b640bbc2abc` identical before and
after; `_qrng_anu_key_ui='1'`. The legacy quota file migrated to `version:2` with one bucket equal to
the current key digest and the accumulated `used=1` retained; no plaintext key on disk; permissions
`0600 vdradio:vdradio`.

UI-04 in production: the served bundle hash equals the local build, and on the active playlist page
the primary button is `btn--success … is-live` disabled with the «Сейчас в эфире» marker; no action
was triggered, `state_revision` and the quota stayed unchanged.

Pre-deploy backup: `/var/backups/vanilla-dream-radio/pre-deploy/app-20261130T203128Z.db`
(1 142 784 B, `0600 vdradio:vdradio`, integrity checked by the deploy gate).

Rollback target `1ec03cb8` remains schema-compatible (6 == 6) and the gate would allow it without
restoring the database.

## Remaining limitations

- UI-04 state `playback_stalled` (unit still active) was not reproduced end to end; the button is
  available there but the backend returns `already_active`, so real recovery is an engine restart.
- `starting` → `reconnecting` does not bump `state_revision`, so a page badge can lag the bottom bar
  up to the 15 s poll (both states are honest waiting states).
- For `no_music` (`playlist_empty`/`playlist_exhausted`) the page shows green while `StatusPill`
  shows grey; this follows the owner rule that no track is not a stopped station.
- Disk accounting and file holds are in-process and rely on `--workers 1`.
- `/opt/vanilla-dream-radio` and `frontend-dist` are still mode `777` (inherited, not changed here).
- Long-term observation of shuffle naturalness, external provider availability and 24/7 stability was
  not a DONE criterion.
