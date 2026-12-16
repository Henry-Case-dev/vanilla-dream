# VD-RADIO-POLISH-16-RENDER-VERIFY — финальная независимая проверка `756ee40`

**Вердикт: PASS** — кандидат `756ee409479b01050fdfbe69def0f140cacb7baa`
(`756ee40`, `main`, VERSION 2.1.4). Последний фикс очистки
`_engine_failures`/ошибок после успешного bitrate restart подтверждён на
реальном gateway+station backend ASGI: 3 последовательных отказа
`restart_engine` с failed-операциями и сохранённым флагом, затем 4-й успешный
retry очищает failures/error IDs/flag, не оставляет ложного
`error`/`engine_unavailable`/`engine_sync_failed`, platform target
`playing/running`, вторая станция не затронута. Предыдущие contract/preapply/
bitrate/guards/surfaces проверки также PASS.

- **Worktree:** `/scratch/vdr-p16-render`, HEAD
  `755194997d7fe87274ba131a8d3b7d8755cc5020`→`756ee409479b01050fdfbe69def0f140cacb7baa`.
  Tracked-файлы/тесты не редактировались; коммитов/push/деплоя не было;
  production/VPS/Adminbot/DNS/harness/секреты не затрагивались.
- **Diff `7551949..756ee40`:** только `backend/app/station.py` (+1 строка:
  `self._clear_failures(conn)` после успешного bitrate restart) и
  `backend/tests/test_usability14_a_backend.py` (+220 строк нового теста
  `test_bitrate_restart_success_clears_failure_limit_after_three_failures`);
  frontend не изменялся.

## 1. Фактические полные сьюты на `756ee40`

| Проверка | Фактический результат | Лог |
| --- | --- | --- |
| Backend `pytest -q` (`cd backend && /workspace/vanilla-dream/.venv/bin/python -m pytest -q`) | **1143 passed, 20 skipped, 4 warnings in 446.72s** (0:07:26), exit 0 | `logs/backend-pytest.log` |
| Frontend `npm run typecheck` | exit 0, чисто | `logs/typecheck.log` |
| Frontend `npm run test:unit` | **26 files, 280 tests passed** | `logs/unit.log` |
| Frontend `npm run build` | exit 0 (Vite build; только предсуществующее предупреждение chunk >500 kB) | `logs/build.log` |
| Frontend полный `npx playwright test` | **296 passed (11.8m), 0 failed, 0 skipped**, exit 0; флейков/retry нет | `logs/playwright-full.log` |
| Целевой backend-прогон изменённых/новых файлов | **75 passed, 2 warnings in 85.43s**, exit 0 (`test_polish16_gateway_lifecycle.py`, `test_usability14_a_backend.py`, `test_usability14_b_deletion.py`, `test_polish16_state.py`) | `logs/targeted-gateway-tests.log` |

### Новый тест реально исполнен и ранее падал бы
`test_bitrate_restart_success_clears_failure_limit_after_three_failures`
входит в полный backend-прогон (1143 passed) и целевой прогон (75 passed).
Эмпирическая проверка на изолированной копии старого дерева `7551949` с
новым тестом (`git archive 7551949 backend`, temp, tracked не менялся):

- старый код `7551949` + новый тест: **1 failed in 2.21s, exit 1**
  (`AssertionError: assert 'failed' in ('preparing_queue', 'recovering',
  'confirmed')` — retry-операция оставалась failed из-за исчерпанного
  failure limit) — `logs/old-code-new-test.log`;
- новый код `756ee40` + тот же тест: **1 passed in 1.12s, exit 0** —
  `logs/new-code-new-test.log`.

Существующие тесты не ослаблялись: diff только добавляет один тест и одну
строку owning-кода; fake/probe helper не менялся в этом коммите.

## 2. Независимый gateway + real station backend probe — 5/5 PASS

Скрипт: `scripts/verify-gateway-contract.py`; JSON:
`gateway-verification.json`; stdout: `logs/gateway-probe.stdout.log`.
Метод: реальное FastAPI gateway-приложение + реальное FastAPI station
backend-приложение через `httpx.ASGITransport` (не mock/fake station для
контрактных проверок; внешние engine/icecast/systemctl — детерминированные
test doubles). **5/5 сценариев PASS, verdict PASS.**

### 2.1 Contract / replay / surfaces / guards
- Start (`POST .../station/start`, body `{operation_id}` + `Idempotency-Key` +
  `X-Operation-Id`) дошёл до реального station `/api/admin/station/start` с
  тем же body/ключами; effective settings отправлены до proxy; worker —
  `start_engine`; station DB row создана; platform row `playing/running`.
  Ответ 200: `operation_id=op_probe_start_1`, `phase=preparing_queue`,
  `active_operation`/`last_operation`, `state/status=starting`,
  `desired=playing`, **top-level `application="applied"`**,
  `engine_sync={acknowledged:true,application:"applied"}`,
  `engine_synced=true`, `state_revision=6`, `applied_revision=6`,
  `server_time`; поля внутренне согласованы.
- Replay по `operation_id`/`Idempotency-Key`: 200, полный набор полей
  (top-level application/engine_sync/engine_synced/applied_revision/
  state_revision), `phase=preparing_queue` (активная preparing_queue-фаза даёт
  `application=pending`/`engine_synced=false`), без новой station row и без
  дубля worker side effect. Stop replay: `application="applied"`,
  `engine_sync={acknowledged:true,application:"applied"}`,
  `engine_synced=true`, `phase=confirmed`, без нового `stop_engine`.
- Stop во время maintenance: 200, `operation_id=op_probe_stop_1`,
  `phase=confirmed`, `state=off`, `desired=stopped`, top-level
  `application="applied"`, `engine_sync={acknowledged:true,
  application:"applied"}`, `engine_synced=true`, `applied_revision` int,
  `last_operation` с тем же id; worker `stop_engine`; station DB
  `[op_probe_start_1, op_probe_stop_1]` (start `superseded_by` stop); platform
  `stopped/stopped`; maintenance state rewrite сохраняет operation fields.
- State/status, внутренний station `/api/internal/platform/health`, gateway
  admin health enrichment/AllStations содержат operation поля и
  `state_revision`/`applied_revision`; публичный payload/SSE-снимок
  (`_snapshot`/`_read_revisions` + `rewrite_sse_line`) дают `starting`/
  `state_revision=6` без утечки внутренних `operation_id` (публичный
  контракт безопасности).
- Guards: без CSRF — 403 `csrf_failed`, без proxy/push/operation; admin без
  ACL — 403 без side effects; maintenance start (legacy/primary) — 409
  `maintenance_active`, 0 station requests/worker/operations; canonical
  owner-only `/restart` и `/station/restart` для admin — 403, trailing slash —
  404, 0 proxy/worker; plain primary `/start|stop` без operation-полей
  сохраняют worker-путь (`start`/`stop`, без station operation endpoints);
  primary body/header-only correlation проксируется в playback operation.
- Недоступный backend: start 502 `station_unavailable` без worker/ложного
  успеха; stop fallback worker stop 200, `station_state_synced=false`,
  `station_state_sync={applied:false,error:"unreachable"}`, platform
  `stopped/stopped`, station operations 0. Достижимый backend: реальные 422
  `invalid_operation_id` (start/stop) и контролируемый 502
  `station_backend_probe_reject` relay без подмены/fallback, 0 worker.

### 2.2 Bitrate restart: 3 failures → success и обычные режимы
- Initial operation-aware start: worker `[("start_engine", target)]`, flag
  отсутствует; ordinary already-playing start без флага: снова ровно
  `[("start_engine", target)]`, без `restart_engine`.
- Config bitrate 256 у playing-станции: `runtime_apply.applied=true`,
  `restart_required=true`, station `_platform_bitrate_restart_required=1`,
  encoder file `encoder_bitrate = 256`, config apply не вызывает worker.
- Обычный успешный pending bitrate restart: ровно один `restart_engine`
  **только target**, ответ содержит operation/application/engine_sync/
  engine_synced/`state_revision=12`/`applied_revision=12`/`phase=preparing_queue`/
  `desired=playing`, flag очищен; platform target `playing/running`; вторая
  станция полностью не изменилась.
- **3 последовательных отказа**: config bitrate 320 → flag `1`; три операции
  start с `runner.fail_actions={"restart_engine"}` дают 3×502
  `engine_restart_failed`; после каждого отказа flag `1`, `_engine_failures`
  длиной 1→2→3, `engine_last_error` = «Не удалось перезапустить движок.
  Проверьте службу и журнал.», operation row `phase=failed`,
  `error_code=engine_restart_failed`; runner calls ровно 3×
  `("restart_engine", target)`; вторая станция не тронута.
- **4-й успешный retry**: 200, `operation_id=op_bt_restart_retry`,
  `phase=preparing_queue` (не failed), `desired=playing`,
  `application="applied"`, `engine_sync={acknowledged:true,
  application:"applied"}`, `engine_synced=true`; runner calls = 3 failed +
  1 successful `restart_engine` (всего 4); flag отсутствует,
  `_engine_failures` очищен, `engine_last_error` очищен,
  `_engine_last_error_id` и `_engine_last_error_correlation_id` очищены;
  platform target `playing/running`, `last_lifecycle_error=null`; failure rows
  остались `failed`, retry row `preparing_queue`; state endpoint
  `status=starting`/`reason=engine_starting`/`last_error=null`, status endpoint
  `state=starting`/`status=starting`/`reason=engine_starting`/`last_error=null`,
  сериализованные ответы не содержат `engine_unavailable`/
  `engine_sync_failed`; вторая станция не изменилась.
- Остановленная станция с оставшимся flag=1: operation-aware start делает
  обычный `start_engine` (0 `restart_engine`), flag очищен, desired playing;
  вторая станция не тронута.

### 2.3 Transient pre-apply и failed start
- Реальный backend + транспорт 503×2→200 на effective settings: start 200 с
  полным operation-контрактом (`op_flaky_start`, `phase=preparing_queue`,
  `application=applied`, `engine_sync` согласован, `engine_synced=true`,
  `state_revision=6`, `applied_revision=6`); на момент ответа ровно **3**
  effective-settings запроса (failed pre-apply + failed retry + успешный
  retry), transient failures исчерпаны; station `bitrate="256"`, encoder file
  обновлён, `_platform_bitrate_restart_required=1` (честный pending restart
  после позднего apply), worker `start_engine` однократно, operation row не
  failed. Следующий operation-aware start делает `restart_engine`, очищает
  flag, platform `playing/running`.
- Failed start (failed pre-apply 503 + реальный отказ worker `start_engine`):
  502 `engine_start_failed`; effective requests = **1** (post-retry после
  failed start не выполнялся), worker `start_engine` однократно, station
  operation `phase=failed`, `error_code=engine_start_failed`.

## 3. UI quick smoke и визуал

- Frontend diff `e021b15..756ee40` пуст; `render-final-3/` (e021b15)
  visual/Browser Use PASS применим по эквивалентности; полный Playwright на
  `756ee40`: **296 passed (11.8m), 0 failed, 0 skipped**.
- `scripts/ui-smoke.mjs` / `ui-smoke.json` / `logs/ui-smoke.log`: **PASS**,
  console/page errors 0.
  - `/station/start`: реальный клик отправляет `operation_id` и совпадающий
    `Idempotency-Key`; mock-ответ содержит operation_id/phase/active_operation/
    last_operation/state/status; UI переходит в `on_air`/«Остановить эфир»,
    ошибок/toast нет;
  - active unknown 1366/390: «Эфир восстанавливается…»/«Восстанавливается…»/
    «ВОССТАНОВЛЕНИЕ»/onboarding «Эфир восстанавливается…», overflow 0,
    ошибок 0;
  - terminal failed: `kind=fault`, один `.np-hero__error` с безопасным
    текстом и `err_ui_probe_1 / req_ui_probe_1` (по 1 вхождению), ошибок/toast
    0, `Ваше радио в эфире` нет;
  - `already_active`: `operation_id` запроса совпадает с ответом
    (`status="already_active"`, `phase="confirmed"`,
    `application="already_active"`, `engine_synced=false`, `error=null`,
    `outcome="already_active"`), info-toast «Плейлист уже является источником
    эфира», без playlist-action/toast ошибок.
- 5 PNG в `shots/` просмотрены глазами: состояния согласованы, overflow 0,
  console/page errors 0.

## 4. Наблюдения и ограничения

- `tests/evidence/release-2.1.4.md` в дереве остаётся исторической записью с
  финальным статусом `e021b15` и не перечисляет `d554bf6`/`7551949`/`756ee40`;
  tracked-файлы по условию не редактировались. Новое evidence этого прогона —
  `render-final-6/` для `756ee40`.
- Replay start на активной `preparing_queue` возвращает `application=pending`/
  `engine_synced=false`, тогда как первичный cold-start ACK был
  `applied/true`; оба ответа внутренне согласованы, поля полные, дубля side
  effect нет (candidate-тест допускает оба значения).
- Публичный SSE по контракту безопасности не раскрывает внутренние operation
  fields; передаёт non-final status/state_revision, совпадающие с state;
  operation fields доступны в state/status/internal health/AllStations.
- **Ограничения:** проверка локальная (controlled ASGI runtime с fake
  engine/icecast/systemctl + mock API для UI smoke). Production deploy/live
  2.1.4, hosted CI, реальный Liquidsoap/аудио и оба домена ещё впереди и не
  заявляются. Полный Browser Use критический путь не перезапускался, так как
  frontend не изменялся; его PASS-доказательства и PNG — в `render-final-3/`.
  Секреты/приватные production-данные не читались и не сохранялись.

## 5. Сохранённые пути

Всё новое self-contained evidence:
`/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-6/`

- `verification-summary.md`, `gateway-verification.json`,
  `rendered-evidence.json`, `ui-smoke.json`, `git-info.txt`;
- `logs/` — `backend-pytest.log`, `targeted-gateway-tests.log`,
  `typecheck.log`, `unit.log`, `build.log`, `playwright-full.log`,
  `gateway-probe.stdout.log`, `ui-smoke.log`, `mock-4399.log`,
  `old-code-new-test.log`, `new-code-new-test.log`;
- `scripts/` — `verify-gateway-contract.py`, `ui-smoke.mjs`;
- `shots/` — 5 PNG UI smoke.

Старые `render-final*` (включая tracked `render-final-3/` и untracked
`render-final-4/`, `render-final-5/`) не изменялись. Mock-сервер и Chromium
остановлены, temp `/tmp/opencode/p16-render-6/` удалён; tracked-дерево чистое
(untracked: предсуществующий `frontend/node_modules`, старые evidence-каталоги
и новый `render-final-6/`).
