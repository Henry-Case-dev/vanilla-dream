# Plans and canonical engineering materials

This directory tracks only reviewed, safe canonical planning materials. `.gitignore`
is deny-by-default under `plans/`: runtime state, credentials, secrets, raw logs,
screenshots, dumps and raw transcripts stay private.

## Canonical requirements and owner inputs

- [`VD-RADIO-REPOSITORY-11.md`](VD-RADIO-REPOSITORY-11.md) — exact owner mandate for
  parallel repository maintenance (kept at its canonical path).
- [`VD-RADIO-NETWORK-08.md`](VD-RADIO-NETWORK-08.md) — approved revision 4 owner
  mandate for the 2.0.0 multi-station platform (stations, ACL, URLs,
  inheritance, QRNG/logos, backups, migration/rollout constraints).
- [`features/NETWORK-08-implementation.md`](features/NETWORK-08-implementation.md) —
  engineering contract fixing shared runtime/API/ops boundaries for the
  NETWORK-08 implementation; source of truth remains `VD-RADIO-NETWORK-08.md`.
- [`current_task.md`](current_task.md) — canonical VD-RADIO-DNS-FAILOVER-09 mandate.
- [`VD-RADIO-USABILITY-14.md`](VD-RADIO-USABILITY-14.md) — approved owner
  mandate for understandable broadcast controls, owner-only infrastructure
  rights and deletion/state integrity (release 2.1.2).
- [`VD-RADIO-ONBOARDING-15.md`](VD-RADIO-ONBOARDING-15.md) — approved owner
  mandate for the first-broadcast onboarding path and calm admin ergonomics
  (next patch after USABILITY-14).
  The public copy differs from the protected original only by replacing the known
  VPS IPv4 with `<VPS_IPV4>`.
- [`VD-RADIO-POLISH-16.md`](VD-RADIO-POLISH-16.md) — approved owner
  mandate for polish after USABILITY-14/ONBOARDING-15 (release 2.1.4), plus the
  state-first-launch audit contract and acceptance matrix.
- [`owner_inputs/README.md`](owner_inputs/README.md) — surviving owner inputs and a
  note about historical mandates that are unavailable and were not reconstructed.

## Reports and checkpoints

- [`recovery-local.md`](recovery-local.md) — local readiness evidence for release
  1.4.2; kept at its original path because its relative links point to the private
  `recovery-local-raw/` directory in the protected workspace.
- [`reports/dns09-baseline.md`](reports/dns09-baseline.md) — DNS-09 baseline snapshot.
- [`reports/dns09-providers.md`](reports/dns09-providers.md) — DNS-09 provider
  constraints and runbook decisions.
- [`reports/dns09-providers-delivery.md`](reports/dns09-providers-delivery.md) —
  documentation-only delivery checkpoint for the provider runbook.
- [`reports/dns09-1984/report.md`](reports/dns09-1984/report.md) — 1984 Hosting
  investigation.
- [`reports/dns09-deploy/report.md`](reports/dns09-deploy/report.md) — DNS-09
  deployment report.
- [`reports/dns09-ledns/report.md`](reports/dns09-ledns/report.md) — le_dns zone and
  DNSHE ownership record report (the TSIG secret itself is not included).
- [`reports/dns09-live/report.md`](reports/dns09-live/report.md) — live DNS-09 checks.
- [`reports/dns09-primary/report.md`](reports/dns09-primary/report.md) — hidden
  primary BIND report.
- [`reports/dns09-web-fixes/results.md`](reports/dns09-web-fixes/results.md) —
  DNS-09 web fixes results.
- [`reports/dns09-web-fixes-independent/results.md`](reports/dns09-web-fixes-independent/results.md)
  — independent verification of the web fixes.
- [`reports/admin-password-recovery-evidence.md`](reports/admin-password-recovery-evidence.md)
  — recovery verification record; it contains no password, hash or salt value.
- [`reports/recovery-production.md`](reports/recovery-production.md) — read-only
  production diagnostic record (public copy has infrastructure IPv4 and harness
  session IDs redacted).
- [`archive/recovery-local-delivery.md`](archive/recovery-local-delivery.md) —
  historical local delivery checkpoint.

Public report copies under `reports/` replace the known VPS IPv4 with
`<VPS_IPV4>` and harness session identifiers with `<session-id>`; technical
conclusions are unchanged. Links to published reports were updated for the new
paths. Links to private artifacts (`tsig.secret`, provider JSON, screenshots, raw
logs and scripts) remain references to paths intentionally excluded from Git.

## Intentionally kept private

- Live queue and runtime state: `workflow.db`, `workflow.db-shm`,
  `workflow.db-wal`, machine session state and runtime metadata.
- Credentials and keys: `dns-credentials.txt`, `deploy-credentials.txt`, `.env*`,
  private keys, `dns09-ledns/tsig.secret`, provider account/zone JSON and API data.
- Raw evidence: `recovery-local-raw/`, full `*.log` files, diffs/patches, raw
  transcripts, HAR/dumps, `*.png`/`*.jpg` screenshots and `*.zip` archives.
- Windows `*:Zone.Identifier` files and raw intermediate trees.

## Restoring requirements

A clean checkout contains the canonical requirements in this directory and the
selected reports under `reports/`. Full raw evidence and the original private
workspace copies remain in the protected workspace and its backups. The SQLite
queue in `plans/workflow.db` remains the sole live queue source outside Git.

Historical owner inputs referenced by `tests/evidence/` (`hotfix-07-2026-12-01.md`,
`corrective-06-2026-12-01.md`, `corrective-06-ui04-2026-12-01.md`) are not present
in the surviving plans and are not reconstructed.
