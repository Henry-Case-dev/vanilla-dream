# Review evidence — Vanilla Dream Radio 1.4.0

Reviewed and released candidate: `1ec03cb87f9d14a22d048c7da88fa03be52e07cb`
(VERSION 1.4.0; release `0765f9a` plus deploy fixes `a460432`, `f96a35b`, `1ec03cb`).

## Independent verdicts

| Scope | Candidate identity | Verdict | Evidence |
| --- | --- | --- | --- |
| Integrated frontend/UX/docs | working-tree manifest `1b7f3d9b…` (76 files) | APPROVED | `tsc`, vitest 70, Playwright 70 on real Chromium, build clean; ANU card, remainder, recovery, player/live checked |
| Integrated backend release gate | working-tree manifest `5f328b34…` (76 files) | APPROVED | 608/2 at the time, migration v6 additive, security scan, engine/deploy/media/queue review |
| Media decode (M02) | `6482435a…` then save-path follow-up `4b2da895…` | APPROVED | real ffmpeg decode, corrupt payload 422 with the old file retained, no write lock during decode |
| Pending-bytes identity (VD5-01R) | `0ae67fa4…` | APPROVED | replace/save validate actual bytes; corrupt 422, changed 409 `pending_changed`, `tracks.sha256` equals the file |
| Queue revision + honest start (VD5-04/05) | `1e299952…` | APPROVED | deletion-only bumps, real ACK, `applied` only on full ACK plus current |
| Deploy path + at-rest permissions (VD5-02/03) | `e39d9e0a…`, then `2c90234d…`, `aaada0fd…` | APPROVED | staged release script, argv forwarding, 0750/0600 and `UMask=0077`, config stage readable by `vdradio` |
| Pipefail deploy fix | `ebf53575…` | APPROVED | `tar`/asset/stream probes no longer fail with SIGPIPE; guard tests |
| Cold-start sync | `84778b9d…` | APPROVED | bounded socket wait, single retry, `409 engine_starting` instead of false 502 |

Each lane was reviewed independently from its own source and tests; the final
integrated gates re-ran the full backend suite and inspected the cross-lane
callers. Approval of a lane never relied on the builder's report alone.

## Checks behind the verdicts

| Check | Result |
| --- | --- |
| backend `pytest -q` | 623 passed, 3 skipped, 626 collected |
| frontend `vitest run` | 70 passed (7 files) |
| frontend `playwright test` | 70 passed (11 files, real Chromium) |
| `tsc --noEmit`, `npm run build` | clean |
| `bash -n` deploy scripts, PowerShell parse | clean |
| secret/private-key/raw QRNG scan | none |
| `git diff --check` | clean |

## Known limitations at approval

- Browser Use namespace was unavailable; visual evidence is Playwright and
  screenshots.
- A play/sync during engine startup waits up to 10 s in the request thread; an
  active-but-hung unit is classified as `starting` until health recovery acts.
- Uploads require `ffmpeg` and fail closed with 503 without it.
- `api_admin` upload decisions derive `in_current_cycle` from the active library;
  no UI consumer reads it.
- Real isolated acceptance and production smoke were run after this approval and
  are recorded in `release-1.4.0.md`.
