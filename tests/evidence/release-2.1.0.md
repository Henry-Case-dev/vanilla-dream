# Release 2.1.0 — Premium public player and public queue

- Product documentation for this candidate: [README](../../README.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [PLATFORM](../../docs/PLATFORM.md), [RUNBOOK](../../docs/RUNBOOK.md).
- Release base: 2.0.1 deployed `9d7e4e115448754c6b6e02310926b9ab5d7657d0`, docs
  `4a7167ad583c0908f93b12cd242bbda94b4ff499`, review follow-ups
  `edb2947c3ceed5cb552e9c8b3fa81158f20828cf`.
- Integrated candidate lineage: 2.1.0 version/docs `5e0ccc3`, final review fixes
  `1809a28` (idempotency key, pointer/zoom cancellation, sheet axis lock,
  directional preview, single reserve status, narrow station config boundary,
  docs), D1 selector portal fix `d93943f`; docstrings synchronized to 2.1.0 and
  this evidence updated in the candidate commit. `VERSION`, backend, frontend
  package/lock and CHANGELOG are 2.1.0.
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
  `error_id`/draft/retry/idempotency, narrow station/worker sandbox.

## Independent verification on candidate code (`d93943f` + docs/docstrings)

- Summary and full evidence:
  [verification-summary.md](release-2.1.0/verification-summary.md),
  [browser-use-independent.md](release-2.1.0/browser-use-independent.md),
  [motion-evidence.json](release-2.1.0/motion-evidence.json), 32 screenshots
  (`selector-fixed*.png`, `desktop-*`, `mobile-*`, `cover-*`, `no-cover.png`,
  `reduced-motion.png`, queue/about tab captures, etc.). Video/traces were
  retained locally under `/tmp/opencode/vd-exp12/traces|videos` and are not
  committed.
- Backend full suite: `961 passed, 20 skipped` (284.30 s), including
  `tests/test_corrective_07_permissions.py` (15 passed).
- Frontend: `npm run typecheck` clean; `npm run test:unit` **16 files / 182
  passed**; `npm run build` clean; full `npm run test:e2e` **146 passed**
  (6.5 min, Chromium, port 4199); targeted
  `experience12-player/motion/network08/origins/public04` **65 passed**.
- Independent Browser Use/motion (non-authoring executor): PASS. Covers
  desktop 1920×1080, 1366×768, mobile 390×844, 320×568, landscape, 200%-like
  zoom, long RU/EN names, white/black/small/broken/404/no-cover artworks,
  reduced motion; drag 10% cancel, swipe commit/flick/arrows/keyboard, rapid
  A→B→C last-selection-wins, sheet collapsed/half/full drag 1:1/capture
  during settle/pointercancel/focus trap/Escape/inert, tabs links/queue/
  history/about with real queue API shape, 20 station-switch/open cycles with
  one audio and no leaks/errors/overflow; selector portal verified with real
  mouse clicks on desktop/mobile/320/half/full/resize with hidden station
  exclusion and Escape/outside close. Historical D1/D2/D3 defects from the
  first 5e0ccc3 run are retained in evidence and marked closed on the final
  candidate.
- Limitations: browser checks use local mock server + Chromium (not live
  broadcast); production deployment and live two-station/origins/Adminbot
  verification are recorded in the delivery evidence after deployment.
