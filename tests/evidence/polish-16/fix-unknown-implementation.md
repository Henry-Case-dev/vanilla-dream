# POLISH-16 FIX-UNKNOWN: активная серверная операция unknown (2.1.4)

- Задача: `VD-RADIO-POLISH-16-FIX-UNKNOWN` (P1, целевой релиз 2.1.4).
- Worktree: `/scratch/vdr-p16-fix-unknown`, ветка `fix/polish16-unknown`,
  база `main` `dfa84e3` (VERSION 2.1.4, `frontend/node_modules` слинкован).
- Production/VPS/Adminbot/DNS/harness/секреты не затрагивались; push/merge
  не выполнялись. Backend не изменялся: `playback_operations.present_status`
  уже отдаёт `starting/recovering` для активной операции `phase=unknown` при
  `desired=playing` и `status=starting|error`; дефект был в перекрытии
  серверного снимка на frontend.

## 1. Причина и исправление

- `frontend/src/lib/station-lifecycle.tsx`:
  - `deriveBroadcastControl`: ветка `desired=playing && operationPhase=unknown`
    больше не возвращает безусловный `kind:'unknown'`/«Состояние уточняется».
    Серверная активная операция `unknown` теперь даёт неокончательное
    `kind:'starting'` (disabled, loading, вторичная остановка, без `refresh`):
    «Восстанавливается…» при `reason=recovering`/сырой терминальной ошибке под
    активной операцией и «Запускается…» при явном `engine_starting`.
    Клиентский `pendingUnknown` (потерянный ответ/таймаут) по-прежнему
    обрабатывается выше и остаётся честным `unknown`/«Состояние уточняется» с
    «Обновить», без ложного успеха/ошибки.
  - `displayReason`: для `kind:'starting'` уважает серверный
    `reason=recovering` (и `engine_starting`), а активная `unknown` без явной
    подготовки даёт `recovering`; `displayStatus` остаётся `starting` (или
    `reconnecting`/`no_music` по серверному статусу).
  - Эффект подтверждения: серверная `phase=unknown` без клиентского
    `pending.unknown` обновляет фазу ожидания, но не превращает её в
    клиентский `unknown`; `pending.unknown=true` никогда не перезаписывается.
  - `pendingStarting` подсказка для `operationPhase=unknown` показывает
    восстановление.
- `frontend/src/components/OverviewOnboarding.tsx`: при `starting` и
  `displayReason=recovering` заголовок «Эфир восстанавливается…» (без
  противоречий с ошибкой/успехом).
- `frontend/src/admin/PlaylistDetailPage.tsx`: starting-действие при
  `recovering` показывает «Восстанавливается…» и подсказку восстановления;
  маркер ожидания `.playlist-awaiting-marker` больше не скрывается
  `dataUnknown`.
- `frontend/src/admin/OverviewPage.tsx`: eyebrow/chip для starting при
  `recovering` используют «Восстановление эфира»/«Восстановление».
- `frontend/tests/mock-server.mjs`: `presentedStationStatus` приведён к
  production-семантике `present_status` (не только `status=error`, но и
  `starting`; для `recovering`/`unknown` + `starting|error` →
  `starting/recovering`, для `preparing_queue` + терминальной ошибке →
  `starting/engine_starting`) и применяется в `stationStatePayload`,
  `stationRuntimePayload`, `nowPlaying`, `stationSummaryPayload`. Сценарий
  «raw error + active operation phase=unknown» теперь воспроизводит
  production-like `status=starting`, `reason=recovering`,
  `active_operation.phase=unknown`. Существующие mock-контролы сохранены.

## 2. Регрессионные тесты

- `frontend/tests/unit/polish16-state.test.ts` (2 новых `it`, всего 9):
  - серверная активная `unknown` + `starting/recovering` → `starting` /
    «Восстанавливается…», disabled, вторичная остановка, без refresh; сырой
    `error/engine_sync_failed` под активной `unknown` также non-final;
    `engine_starting` → «Запускается…»; клиентский `pendingUnknown` → `unknown`
    с refresh; терминальная ошибка без активной операции → `fault/retry`;
  - `playlistAirState` для активной `unknown` остаётся `starting`.
- `frontend/tests/polish16-state.spec.ts` (3 новых сценария, всего 13):
  - active unknown/desired playing/status starting/reason recovering:
    API state/summary/public отдают `starting/recovering` и
    `active_operation.phase=unknown`; Overview pill/hero/kind/main,
    PlayerBar, Playlist awaiting marker/disabled action, Onboarding,
    AllStations «Восстановление», public «Эфир запускается…» согласованы;
    ошибок/toast нет, on_air не фабрикуется, snapshot остаётся non-final;
  - потерянный ответ команды при серверном active `unknown` + `starting/recovering`
    остаётся клиентским `unknown`/«Состояние уточняется» (без ошибки/toast),
    затем подтверждается по тому же `operation_id` в `on_air`;
  - терминальный failed snapshot (без активной операции) остаётся `fault` с
    безопасной ошибкой и ID ровно один раз, без «В эфире» и дублей.

## 3. Проверки

- `npm run typecheck` — успешно.
- `npm run test:unit` — **26 файлов, 280 тестов пройдено** (было 278).
- `npm run build` — успешно (только предсуществующее предупреждение chunk > 500 kB).
- Targeted Playwright (`polish16-state`, `polish16-fix-ui`,
  `polish16-playerbar`, `onboarding15`, `visual15-ui`, `usability14-a`,
  `usability14-b-ui`, `usability14-c-ui`): **95 passed** (3.6m).
- Полный `npx playwright test`: **296 passed (11.7m), 0 failed/0 skipped**
  (было 293 + 3 новых; Chromium против controlled mock API).
- Backend не изменялся; pytest в этой задаче не перезапускался (на базе
  `dfa84e3` независимая проверка фиксировала 1129 passed, 20 skipped).
- `frontend/dist`, `frontend/test-results` и временные логи удалены; tracked
  дерево чистое (кроме предсуществующего untracked `frontend/node_modules`).

## 4. Риски и границы

- Публичный плеер не раскрывает operation/error ID; для active unknown
  сохраняется `starting/recovering` → «Эфир запускается…».
- Настоящий клиентский таймаут/потеря ответа не маскируется под восстановление:
  `pending.unknown` имеет приоритет и показывает «Состояние уточняется» до
  серверного подтверждения/окончательного `failed`.
- Реальная production-приёмка 2.1.4, Deploy/VPS и реальный Liquidsoap/аудио в
  этом контейнере не выполнялись и не заявляются.
