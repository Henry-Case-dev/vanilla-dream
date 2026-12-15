# Release 2.1.0 — Premium public player and public queue

- Product documentation for this candidate: [README](../../README.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [PLATFORM](../../docs/PLATFORM.md), [RUNBOOK](../../docs/RUNBOOK.md).
- Base: 2.0.1 deployed `9d7e4e115448754c6b6e02310926b9ab5d7657d0` and review fixes
  `edb2947c3ceed5cb552e9c8b3fa81158f20828cf`.
- Integrated candidate branch `feat/experience12-premium-player` merge
  `7f03d992c91f4e95199ca1030d9f7d490f131b59` (UI 2.1.0 + 2.0.1 hotfix + review
  fixes; docs/version 2.1.0 in following commit).
- Local checks on merged candidate: backend platform/runtime/deploy/public
  queue tests 151 passed, 1 skipped; frontend typecheck clean, unit 178 passed
  (15 files), build clean; targeted Playwright 80 passed including
  experience12-player/motion, network08, origins, public04, quantum-settings.
- Features: full-screen hero/artwork with crossfade background and no-cover
  StationLogo composition; swipeable whole-card station deck with 1:1 pointer
  drag, cancel/commit, flick, arrows/keyboard, interruptible transitions,
  reduced motion; continuous bottom vignette/sheet collapsed/half/full with
  handle drag, focus management, four tabs Links/Queue/History/About; read-only
  station-scoped `/api/public/stations/{slug}/queue`; single audio element,
  local intent/volume preserved, server broadcast state untouched.
- Production deployment and independent motion review/evidence are recorded
  separately in the task delivery record; limitations are the local Chromium
  mock/stand checks plus production smoke.
