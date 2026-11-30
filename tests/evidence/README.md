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

## Results recorded for the release

| Check | Result |
| --- | --- |
| `pytest -q` | 140 passed |
| `tsc --noEmit` / `npm run build` | clean, bundle built |
| `server_check.py` | stream decodes to >1 s of PCM, ICY `br=128`, two concurrent listeners, Adminbot healthy |
| `api_flow.py` | 26/26 checks passed against production |
| Backup | daily timer, restorable SQLite snapshot, retention 7 |
| Adminbot | `admin_bot.service` active, `healthz` ok, before and after every deploy |

## Stability-05 acceptance (2026-11-30)

Production stays on commit `77b6c1b72a91415108ba70b2cfcc056ca8b6a4ee`
(release 1.3.0 plus the queue/QRNG backend increment). The independent review
approved the backend candidate with 316 backend tests passing; the isolated
stand then verified the deployed behaviour.

| Check | Result |
| --- | --- |
| `core03_flow.py` (real Liquidsoap + Icecast) | 65/65: Q/R/D, modes, repeat, player recovery |
| `media_flow.py` | 32/32: upload, duplicates, metadata, covers, export |
| `media03_flow.py` | 20/20: replace, playing instance, export, identical no-op |
| `rng_runtime_flow.py` (deterministic loopback LfDR provider) | 39/39: completed snapshot, two Fisher-Yates permutations, real `on_track`/history order, deadline and upload-reconciliation probes |
| Production stream | 188416-byte capture decoded as MP3 128 kbps; skip changed the track and history recorded the real start |
| Cleanup | `/srv/vdr-e2e`, candidate overlay and test units removed; test ports free; production radio API/Icecast and Adminbot healthy |
| Test harness identity | Four files concatenated in order `harness_setup.sh`, `harness_proxy.py`, `rng_provider.py`, `rng_runtime_flow.py`: SHA-256 `09a675762f156af35f12fd2451235a9e49f3a23bdce29735dd5d3f5f27ff4540` |

The deterministic provider exercises the LfDR snapshot path; the external ANU
endpoint is not contacted by this stand. ANU/LfDR/local fallback semantics,
unbiased rejection sampling and secret non-exposure are covered by
`backend/tests/test_randomness.py` (RNG01-RNG14).

Screenshots of the real product are in `docs/screenshots/`.
