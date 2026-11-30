# Evidence

Release evidence for this project is kept twice:

- **Private, full detail** — `plans/features/vanilla-dream-radio/evidence/` in the
  maintainer's planning checkout (not published; contains host details and
  operational notes).
- **Public, reproducible** — this file: the commands used for acceptance and the
  results observed on the production host.

## Reproduce the checks

```bash
# backend behaviour (no external services)
cd backend && .venv/Scripts/python -m pytest -q

# frontend build and type check
cd frontend && npx tsc --noEmit && npm run build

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

## 1.4.0 candidate evidence (2026-11-30)

Candidate: working tree on top of commit `43e161c`, `VERSION` 1.4.0. It is **not
yet committed or deployed**; production remains on the previously deployed 1.3.0
release line. The real isolated stand run and the production deploy are pending
DevOps and are not claimed here.

| Check | Command | Local result |
| --- | --- | --- |
| Backend | `cd backend && .venv/Scripts/python -m pytest -q` | **608 passed**, 2 skipped (POSIX-only permission tests) |
| Frontend unit | `cd frontend && npx vitest run` | **70 passed** (7 files) |
| Frontend browser | `cd frontend && npx playwright test` | **70 passed** (11 files, real Chromium against the mock server) |
| Frontend types/build | `cd frontend && npx tsc --noEmit && npm run build` | clean |

The isolated Liquidsoap + Icecast harness is updated for 1.4.0
(`tests/e2e/stability05_cycles_flow.py` plus the shared `rng_runtime_flow.py`
helpers). The real stand has not been run for this candidate yet, so no e2e pass
count is recorded.

QRNG coverage: `backend/tests/test_randomness.py` covers RNG01–RNG14 (ANU → LfDR
→ local fallback, unbiased rejection sampling, one source per operation,
quota/backoff and secret non-exposure). The ANU key is never returned by the API;
the settings card shows only status and the last completed source.

No production deployment identity exists for 1.4.0. Deployment evidence will be
added only after the authorized release.

Screenshots of the real product are in `docs/screenshots/`.
