# Evidence

Release evidence for this project is kept twice:

- **Private, full detail** — `plans/features/vanilla-dream-radio/evidence/` in the
  maintainer's planning checkout (not published; contains host details and
  operational notes).
- **Public, reproducible** — this file: the commands used for acceptance and the
  results observed on the production host.

## Reproduce the checks

For current Linux/Docker/WSL development commands and isolated test setup see
[`README.md`](../../README.md) and [`docs/DEVELOPMENT.md`](../../docs/DEVELOPMENT.md).

```bash
# backend behaviour (no external services)
cd backend && ../.venv/bin/python -m pytest -q

# frontend build and type check
cd frontend && npm run typecheck && npm run build

# on the production host: real audio, metadata, listeners, Adminbot health
python3 tests/e2e/server_check.py

# on the production host: full product flow (login, upload, playlist,
# schedule, queue, station start, skip, history, services)
python3 tests/e2e/api_flow.py --password-file /root/vdr-password \
  --fixtures /tmp/vdr-fixtures
```

`make_fixtures.py` generates three short technical MP3s (Cyrillic tags, one with
an embedded cover) used by the flow above; they must be deleted from the library
after the checks.

## Baseline production results (1.0.x)

| Check | Result |
| --- | --- |
| `pytest -q` | 140 passed |
| `tsc --noEmit` / `npm run build` | clean, bundle built |
| `server_check.py` | stream decodes to >1 s of PCM, ICY `br=128`, two concurrent listeners, Adminbot healthy |
| `api_flow.py` | 26/26 checks passed against production |
| Backup | daily timer, restorable SQLite snapshot, retention 7 |
| Adminbot | `admin_bot.service` active, `healthz` ok, before and after every deploy |

## 1.4.0 release evidence (2026-12-01)

Released and deployed: commit `1ec03cb87f9d14a22d048c7da88fa03be52e07cb`,
`VERSION` 1.4.0, on top of `0765f9a`/`a460432`/`f96a35b`. Production runs this
commit with its own staged virtualenv; rollback builds and the exact smoke values
are in [`release-1.4.0.md`](release-1.4.0.md). The table below is the local
candidate verification that preceded the release.

| Check | Command | Local result |
| --- | --- | --- |
| Backend | `cd backend && ../.venv/bin/python -m pytest -q` | **623 passed**, 3 skipped (POSIX-only permission tests) |
| Frontend unit | `cd frontend && npx vitest run` | **70 passed** (7 files) |
| Frontend browser | `cd frontend && npx playwright test` | **70 passed** (11 files, real Chromium against the mock server) |
| Frontend types/build | `cd frontend && npx tsc --noEmit && npm run build` | clean |

The isolated Liquidsoap + Icecast stand was run against the deployed tree on the
real engine: cycles **74/74** and QRNG **80/80** (154 PASS / 0 FAIL), including the
real `on_track`/history for the QRNG pass and the play-now cold-start path.

QRNG coverage: `backend/tests/test_randomness.py` covers RNG01–RNG14 (ANU → LfDR
→ local fallback, unbiased rejection sampling, one source per operation,
quota/backoff and secret non-exposure). The ANU key is never returned by the API;
the settings card shows only status and the last completed source.

Screenshots of the real product are in `docs/screenshots/`.
