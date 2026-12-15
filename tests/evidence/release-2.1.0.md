# Release 2.1.0 — Premium public player and public queue

- Product documentation for this release: [README](../../README.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [PLATFORM](../../docs/PLATFORM.md), [RUNBOOK](../../docs/RUNBOOK.md).
- Release base: 2.0.1 deployed `9d7e4e115448754c6b6e02310926b9ab5d7657d0`, docs
  `4a7167ad583c0908f93b12cd242bbda94b4ff499`, review follow-ups
  `edb2947c3ceed5cb552e9c8b3fa81158f20828cf`.
- Final reviewed and deployed candidate: `45b255581d091f19c778ee7e0aa2a64b22be2afd`
  (`main`, `VERSION=2.1.0`). Lineage: premium player + 2.0.1 integration
  `5e0ccc3`; final review fixes `1809a28`; selector portal fix `d93943f`;
  independent verification evidence `49bf7f5`; live-found HEAD-stream and
  canonical station-origin fixes `6cdc1e6`; live-found WAL-safe infrastructure
  backup fix `45b2555`. Final production deployment is
  `/opt/vanilla-dream-radio/releases/45b2555...` with `VERSION=2.1.0`.
- Features: full-screen hero/artwork with crossfade background and no-cover
  StationLogo composition; swipeable whole-card station deck with 1:1 pointer
  drag, cancel/commit, flick, arrows/keyboard, interruptible transitions,
  reduced motion; visible/callable station selector portal over hero and sheet;
  continuous bottom vignette/sheet collapsed/half/full with handle drag, focus
  management, four tabs Links/Queue/History/About; read-only station-scoped
  `/api/public/stations/{slug}/queue`; single audio element, local
  intent/volume preserved, server broadcast state untouched. Includes 2.0.1
  fixes: root provisioning worker/socket/HMAC, durable create lifecycle and
  cleanup tombstones, canonical primary/reserve origin resolver and origin pool,
  per-mount Icecast credentials with HUP, UTF-8/ICY proxy, admin create error
  `error_id`/draft/retry/idempotency, narrow station/worker sandbox, WAL-safe
  daily backup.

## Independent verification

- Visual/motion/browser verification PASS on the unchanged frontend tree:
  [verification-summary.md](release-2.1.0/verification-summary.md),
  [browser-use-independent.md](release-2.1.0/browser-use-independent.md),
  [motion-evidence.json](release-2.1.0/motion-evidence.json), 32 screenshots.
  Covers desktop 1920×1080/1366×768, mobile 390×844/320×568, landscape,
  200%-like zoom, long RU/EN names, white/black/small/broken/404/no-cover
  artworks, reduced motion; drag cancel/commit/flick/arrows/keyboard, rapid
  A→B→C, sheet collapsed/half/full drag/settle/pointercancel/focus/Escape/inert,
  tabs links/queue/history/about, 20 switch cycles without leaks/errors, and
  the portalled station selector with real mouse clicks over hero/half/full,
  hidden station exclusion, Escape/outside close. Historical first-run
  D1/D2/D3 findings remain recorded and closed on the final tree.
- Backend: full suite `962 passed, 20 skipped` on the 2.1.0 product tree (C2);
  C3 backup/deploy delta `114 passed, 2 skipped` (including WAL snapshot,
  immutable no-sidecar, orphan-sidecar fail-closed, unit paths). Frontend
  typecheck clean, 16 files / 182 unit tests, build clean, full Playwright e2e
  `146 passed`, targeted `65 passed` (reused for identical frontend tree).
- Final independent reviews: APPROVED READY_TO_SHIP on `49bf7f5`, delta APPROVED
  on `6cdc1e6` (HEAD stream + canonical primary), delta APPROVED on `45b2555`
  (WAL-safe backup); visual quality approved for the registered public player,
  selector/deck/sheet, states, admin create dialog and domain-role surfaces on
  the immutable evidence under `tests/evidence/release-2.1.0/`.
- Live production verification on `45b2555`:
  [production-live.md](release-2.1.0/production-live.md). Confirmed both HTTPS
  origins, real invited-admin create 201 via root worker, idempotent replay,
  slug 409, empty station then uploaded MP3 and second simultaneous stream
  decoded alongside the original on both origins, public queue, HEAD 200 and
  conditional/UTF-8 ICY metadata with `icy-url` primary cc.cd, no-`can_create`
  403, full cleanup to owner-only state (owner station 140 tracks/2 playlists
  preserved), Adminbot 200, legacy 404, DNSHE `not_due`, and successful daily
  backup (`systemctl start vanilla-dream-radio-backup.service`, exit 0,
  platform + station DB copies `0600` and integrity ok).
- Limitations: browser/motion checks use local Chromium + mock stand; hosted
  GitHub Actions run status unavailable without GitHub API token (unauthenticated
  rate limit); video/traces remain local in `/tmp/opencode/vd-exp12/` and are
  not committed. No full media backup was created for UI/hotfix delivery.
