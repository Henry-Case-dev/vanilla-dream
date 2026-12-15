# Release 2.1.2 — управление эфиром, достоверное удаление и согласованные контракты

- **Финальный deployed/release commit:** `4f43acc77dc2a76578ef9ad908e3f7139512bc48`
  (`VERSION=2.1.2`; code base `c470679` + PROD-212-01 fix `2918704`
  permissions + `4f43acc` WAL-safe read-only connector);
  `/opt/vanilla-dream-radio/current` -> `/opt/vanilla-dream-radio/releases/4f43acc77dc2a76578ef9ad908e3f7139512bc48`.
  Code/review/rendered/CI/deploy/production live на `4f43acc` закрыты;
  тег `v2.1.2` будет установлен на deployed `4f43acc` при финализации;
  остаётся административная фиксация этого evidence-коммита и main push.
- **Кандидат (code candidate, history):** `c470679` (ветка
  `feat/usability14-integration`; база 2.1.1 `034f01d`/production `95c53a6`).
  `c470679` = `22493f1` (`715a5b2` + docs/evidence) + FIX-LIVE2 `18ef064`
  (`server_time` в `/api/admin/station/state`, admin-control-first rollback
  barrier) + test fix `c470679` (детерминированный heartbeat-тест backend).
  История предыдущих кандидатов: `715a5b2` = `6f34397` + FIX-LIVE `715a5b2`
  (`live.tsx`, тесты `core03-live.spec.ts`/`live-revision.test.ts`);
  `6f34397` — docs/evidence поверх `86ff42a`; `86ff42a` = `f28781c` +
  `400b191` FIX-CRUD (F2 playlist CRUD), `68976d0` FIX-RECOVERY2
  (F6 heartbeat/timeout), `47c9999` PUBLIC-FALLBACK-2 (удаление фразы из
  Links) и merge-коммиты `413527b`/`86ff42a`; `f28781c` = `0c743c7`
  (версия/docs/evidence) + `4806c18` FIX-A (F1/F6), `d6505a7` FIX-C-BACKEND
  (F2/F3/F5), `e2f434e` FIX-C-UI (F2/F3/F5), `18a51f7` (+ `f64fce1`) FIX-B
  (F4), `a013d48` PUBLIC-FALLBACK и merge-коммиты; `f6a475a` — тест-фикс
  поверх `0c743c7`. Code candidate прошёл независимое ревью
  (`CODE_REVIEW_CLEAN`), rendered/browser проверку **PASS** и hosted CI
  run `49621157159`; последующие PROD-212-01 fix-коммиты `2918704`/`4f43acc`,
  production приёмка/recheck и CI — ниже.
- **Утверждённое ТЗ:** [`plans/VD-RADIO-USABILITY-14.md`](../../plans/VD-RADIO-USABILITY-14.md)
  (в allowlist репозитория).
- **Документация:** [README](../../README.md),
  [CHANGELOG](../../CHANGELOG.md), [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [PLATFORM](../../docs/PLATFORM.md), [RUNBOOK](../../docs/RUNBOOK.md),
  [ARCHITECTURE](../../docs/ARCHITECTURE.md),
  [MEDIA_LIBRARY](../../docs/MEDIA_LIBRARY.md),
  [DEVELOPMENT](../../docs/DEVELOPMENT.md).
- **Версия:** `VERSION`, `backend/app/__init__.py`, `frontend/package.json` и
  корневые `version` в `frontend/package-lock.json` = `2.1.2` (зависимости не
  менялись).

## Что вошло (A/B/C)

- **A — эфир, службы и восстановление платформы.** Продуктовый эфир отделён от
  owner-only служб: обычный админ станции управляет start/stop и источником, но
  не получает системный блок в DOM и не делает owner-запросы; admin restart-
  маршруты закрыты (403). Owner-only сервисные `POST
  /api/platform/stations/{station_id}/services/{start|stop|restart}` используют
  durable `maintenance` (не on-air, автозапуск заблокирован, намерение
  сохранено) и фиксированный allowlist worker. Глобальный recovery
  `POST /api/platform/services/radio/restart` — durable `platform_operations`,
  202 до side effects, идемпотентность/`reused`, независимый root oneshot
  `vanilla-dream-radio-platform-recovery@<operation_id>.service` только для
  компонентов Vanilla Dream Radio (без Adminbot/Caddy/DNS/ОС). Продуктовый
  `stop` согласует station DB/очередь и завершает deferred purge; pending switch
  отменяется с revision/409 `stale_state`. UI: контекстная зелёная/красная
  кнопка эфира в Обзоре, единый lifecycle store, контекстные действия и отмена
  переключения в плейлистах/источнике, owner-only «Движок/Службы» в PlayerBar
  и «Службы» в Настройках. Контракты: [PLATFORM](../../docs/PLATFORM.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md), [RUNBOOK](../../docs/RUNBOOK.md).
- **B — достоверное удаление и preview.** Durable `pending_delete_reason/at/mode`;
  логически удалённый трек исключается сразу, физический purge проверяет
  current/future queue, sync, holds, exports, retained/shared-ссылки и обложки и
  завершается после stop/startup/scheduler/sync/restart/retry. Честные поля
  `deleted/pending/pending_reason/file_removed` (bulk — `pending_reasons`),
  безопасный `now`, единственный repeat, ошибки/retry/tombstone. Preview
  станции разделяет активные/pending/музыку/обложки/БД/бэкапы/объём и отдаёт
  `null` вместо 0 при ошибке; stale target и активный backup отклоняются 409.
  UI показывает реальный результат/pending/ошибки/повтор и обновляет
  медиатеку, плейлисты, очередь, Обзор, счётчики, preview и кэш. Контракты:
  [MEDIA_LIBRARY](../../docs/MEDIA_LIBRARY.md), [PLATFORM](../../docs/PLATFORM.md).
- **C — контракты, резерв, мониторинг, CI.** Минимальный системный резерв
  `min_reserve_bytes = 512 MiB` (default 3 GiB сохранён, legacy-значения
  fail-safe, удаление не блокируется); исправлена гонка multipart accounting
  (claim удерживается до записи chunk downstream, structured 507 сохранён);
  owner-сводка доменов учитывает скрытые станции и отделяет runtime от лёгкого
  stream probe (`stream_ok`/`stream_status`); mode/override/schedule/rotation/
  playlist mutations требуют `state_revision` и возвращают фактические
  `engine_synced`/`application`/`state_revision`; настройки/дефолты/ANU/primary
  отдают `runtime_apply`/`apply_results`; удаление/отзыв станции останавливает
  звук и контролы, rotation refresh/conflict, backup `cancelling`/restore truth
  и sync notices показаны в UI. R13-04: тесты/E2E используют переносимые
  temp-пути без `/tmp/opencode`. Контракты:
  [PLATFORM](../../docs/PLATFORM.md#backups-and-resources).

## Независимое ревью 0c743c7 и исправления F1–F6 + public fallback

- **F1 — maintenance и откат failed start.** Gateway блокирует все продуктовые
  пути запуска/возобновления эфира (`start`/`station/start`, playlist
  `play`/`restart` и proxied-алиасы) при `maintenance` с 409
  `maintenance_active` до проксирования и любых side effects; продукт `stop`
  остаётся доступен. Неудачный station-side запуск движка откатывает
  `desired_state` и lifecycle-флаги (`_stopping`, recovery/error/bitrate-
  restart) к прежнему намерению, сохраняя диагностику. Реализация:
  `backend/app/station.py`, `backend/app/platform/routes_admin.py`,
  регрессии `test_usability14_a_backend.py`; контракт в docs.
- **F2/F3 — обязательные ревизии и честный application.** `GET .../schedule` и
  `GET .../rotation` отдают top-level `state_revision`/`applied_revision`
  (rotation также в `rotation`); mode/override/schedule/rotation/playlist
  play/restart и playlist-мутации требуют `state_revision` (missing/null 422
  `state_revision_required`, invalid 422 `invalid_revision`, stale 409
  `stale_state` до side effects). Записанный sync-сбой возвращает
  `application:"error"` с `error:"engine_sync_failed"` и `engine_synced:false`
  вместо `pending`; UI отправляет реальные ревизии, mock отвечает реальными
  422/409, форма обновляется/разрешает конфликт явно. Реализация:
  `backend/app/api_admin.py`, `backend/app/platform/routes_admin.py`,
  `frontend/src/admin/{SchedulePage,RotationPanel,PlaylistDetailPage}.tsx`,
  `frontend/src/lib/apply-result.ts`, `station-lifecycle.tsx`.
- **F4 — bulk maps, shared files и station revision.** Bulk-delete возвращает
  согласованные per-track maps `pending_reasons`/`pending_reason_codes`/
  `file_removed`/`shared_files` и структурный pending при sync/skip-ошибке без
  потери side effects; одиночное удаление отдаёт `shared_file`; preview
  возвращает `station_id`/`revision`, а stale удаление станции отклоняется 409
  `station_changed` до side effects. UI нормализует maps, считает shared-file
  удаление успешным исключением без ложного «файл удалён с диска», передаёт
  preview `station_id`/`revision`, обновляет библиотеку/диалоги и повторяет
  безопасное действие после sync-ошибки. Реализация:
  `backend/app/api_admin.py`, `backend/app/platform/registry.py`,
  `frontend/src/lib/delete-feedback.ts`, `LibraryPage.tsx`,
  `DeleteTrackDialog.tsx`, `DeleteStationDialog.tsx`.
- **F5 — retry-apply без owner для admin.** Добавлены
  `POST /api/admin/stations/{slug}/config/apply` (session + CSRF + fresh ACL:
  повтор уже сохранённых effective settings только этой станции; при bitrate
  `restart_required` и `desired=playing` выполняется ограниченный продуктовый
  restart только этой станции, остановленная станция не стартует, maintenance
  даёт 409, ошибки `ok:false`/`error_id`) и owner `POST
  /api/platform/effective-settings/apply` (повтор defaults/overrides/ANU по
  всем ready-станциям без изменения значений и без restart эфира, возвращает
  `apply_results`/`applied_stations`/`failed`/`restart_stations`). UI получил
  честные retry-действия для config/ANU/defaults/global ANU и продуктовый
  apply/restart битрейта для назначенного admin без owner-кнопок.
  Реализация: `backend/app/platform/{routes_admin,routes_platform}.py`,
  `frontend/src/admin/{SettingsPage,QuantumSettingsCard,PlatformAnuCard,
  PlatformPage}.tsx`, `ApplyOutcomeNotice.tsx`.
- **F6 — durable recovery dispatch/reconciliation.** В `platform_operations`
  добавлены `dispatch_attempts`/`last_dispatch_at`. Queued/running global
  recovery без status-файла идемпотентно переставляется с тем же
  `operation_id` после 30 с grace (или сразу, если dispatch не начинался), не
  более 3 попыток, затем `failed` с санитизированным `error_id`; completed не
  переставляется; duplicate-запрос не создаёт параллельный recovery. Root
  executor перечитывает актуальные `desired_state`/`maintenance`/deleting и
  наличие станции из platform DB перед запуском backend и перед Liquidsoap,
  поэтому stop/maintenance/delete во время операции соблюдаются. Реализация:
  `backend/app/platform/operations.py`, `deploy/platform_recovery.py`,
  `deploy/migrate_v2.py`, `deploy/platform_schema.sql`.
- **PUBLIC-FALLBACK — разделение origin и возврат на primary.** В public
  player разделены `metadataOrigin`, подтверждённый `audioOrigin` и
  предпочтительный `lastWorkingOrigin`; роли доменов берутся только из
  серверных `public_origins`/`originRoles`/пула (`resolveOriginRole`,
  `serverPrimaryOrigin`), не из порядка списка, Host или текущего соединения.
  Верхняя техническая надпись о резерве убрана; About/Links показывают
  фактические metadata/audio origin и роли. Пока метаданные идут с резерва,
  выполняется лёгкая одиночная перепроверка primary (интервалы 5/10/20/30 с и
  событие `online`), возвращающая metadata/queue/history на primary без
  перезапуска активного аудиопотока; fallback обоих доменов и переключение
  станций сохранены. Реализация: `frontend/src/lib/{live.tsx,audio.tsx,
  origins.ts}`, `frontend/src/public/{PublicPlayerPage,DetailsSheet,
  player-utils}.tsx`, тесты `origins.spec.ts` и unit origins/player.

## Повторное ревью f28781c и исправления

- **F2-регрессия playlist CRUD (`400b191`).** UI передаёт обязательный
  `state_revision` во все операции плейлистов: Update/Rename, Delete, AddTracks,
  RemoveTrack, Reorder и ToRotation (`PlaylistDetailPage.tsx`,
  `AddTracksDialog.tsx`, `LibraryPage.tsx`, `TrackMenu.tsx`, `lib/api.ts`);
  mock строго проверяет missing/null/type/409 до side effects. Stale/reconcile
  сохраняет введённые данные и выбор, rollback ревизии принимается в
  `station-lifecycle`, `playlist-settings` и `live` (нет вечного 409);
  `normalizeRemoveTrackResult` сохраняет ревизию и sync-исход. Покрыто
  UI-тестами playlist CRUD/stale/rollback и unit normalize.
- **F6 residual — heartbeat и bounded timeout (`68976d0`).** Root executor
  пишет атомарный status с `updated_at`/`heartbeat_at` на каждом шаге и во
  время ожиданий; gateway переводит queued/running status с устаревшим
  heartbeat/mtime (>300 с, env `VD_PLATFORM_OPERATION_STALE_TIMEOUT`) в `failed`
  с `error_id`/`platform_recovery_status_timeout`, не переставляя его вслепую и
  не трогая свежие/терминальные операции. Systemd unit ограничен
  `TimeoutStartSec=240`/`TimeoutStopSec=30`, чтобы зависший oneshot был
  завершён до gateway-таймаута; новые backend-регрессии покрывают stale/fresh/
  terminal status, heartbeat на шагах/ожиданиях, killed executor и границы
  unit-таймаута. Контракт: `docs/PLATFORM.md`, `docs/RUNBOOK.md`.
- **PUBLIC-FALLBACK-2 (`47c9999`).** Фраза «Подключено через резервный адрес»
  удалена из шапки и вкладки «Ссылки» (в Links остаются группы origin/роли и
  маркеры текущего соединения); фактические metadata/audio origin и роли
  сохраняются в «О станции»; fallback обоих доменов и возврат primary без
  разрыва активного аудио сохранены. Обновлены `origins.spec.ts` и
  `public-fallback-shots/recovered-links-desktop.png`.
- Первичное/повторное ревью и rendered verification на предыдущих SHA —
  история; статус финального кандидата — ниже.

## Финальное ревью 6f34397 и исправление FIX-LIVE (`715a5b2`)

- **Находка.** `live.tsx` при принятии rollback/restore `state_revision`
  инкрементировал `generationRef`, который захвачен активным `PublicFeed`;
  после понижения ревизии публичный feed переставал принимать последующие
  HTTP-снимки, останавливая обновления polling/SSE/recheck primary.
- **Исправление (`715a5b2`).** Rollback больше не инвалидирует captured
  generation активного `PublicFeed`: публичные HTTP polling/SSE и recheck
  primary продолжаются после rollback. Инвалидация in-flight admin-control
  вынесена отдельно (`mountedControlRequest`), control сбрасывается и
  перечитывается. Старые HTTP-снимки отбрасываются через `RollbackBarrier`/
  `isStaleRollbackSnapshot` — по времени `server_time` строже barrier, включая
  ту же миллисекунду с другой (старой) ревизией; свежий снимок после rollback
  применяется.
- **Тесты.** `core03-live.spec.ts` с отключёнными SSE/polling: rollback принят,
  следующий новый снимок применён, задержанный старый HTTP-ответ отброшен,
  in-flight admin-control не перетирает новое состояние; unit-тесты
  `live-revision.test.ts` покрывают barrier/`isStaleRollbackSnapshot` и
  ту же миллисекунду `server_time`; обновлены ожидания `media.spec.ts`/
  `usability14-c-ui.spec.ts`.
- Ревью и rendered verification на `715a5b2` — история; следующая находка
  admin-control-first rollback и FIX-LIVE2 — ниже.

## Финальное ревью 22493f1 и исправление FIX-LIVE2 (`18ef064` + `c470679`)

- **Находка.** Admin-control-first rollback: `GET /api/admin/station/state` не
  возвращал `server_time`, поэтому при понижении `state_revision` через
  `reloadControl` не поднимался `RollbackBarrier`; задержанный pre-rollback
  публичный HTTP-снимок мог пройти после admin-control rollback.
- **Исправление (`18ef064`).** `GET /api/admin/station/state` теперь возвращает
  `server_time` (нормализуется в `StationState.serverTime`); `reloadControl`
  при понижении ревизии поднимает тот же `RollbackBarrier` (time barrier плюс
  fallback revision-ceiling при отсутствии `server_time`), монотонно обновляет
  `serverTimeRef` и инвалидирует старые admin-control запросы. Задержанный
  pre-rollback публичный HTTP-снимок отбрасывается в обоих порядках —
  public-first и admin-control-first, включая legacy без `server_time`; затем
  новый пост-rollback снимок принимается, публичные polling/SSE/recheck primary
  продолжаются.
- **Тесты (`18ef064`).** `core03-live.spec.ts` покрывает admin-control-first
  rollback с `server_time` и legacy без него (задержанный старый public
  snapshot отклонён, новый применён); unit-тесты `live-revision.test.ts`
  (legacy revision ceiling/временной barrier) и `core03-payloads.test.ts`
  (`server_time` в state). В `c470679` heartbeat-тест
  `test_platform_recovery_executor_writes_heartbeat_on_steps_and_waits` сделан
  детерминированным: ожидание gateway-health переведено на счётчик вызовов
  вместо `time.monotonic()`-гонки; полный backend стабилен.
- **Закрыто:** `CODE_REVIEW_CLEAN` для `ecc1140`/`c470679`, финальная
  независимая rendered/browser проверка PASS и hosted CI run `49621157159` на
  `ecc1140` (подробности ниже).

## Первопричины и диагностика

- **B-DIAG:** [`usability-14/b-production-diagnosis.md`](usability-14/b-production-diagnosis.md)
  (read-only production 2.1.1, 2026-12-15 13:28–13:33 UTC). Удалённая станция
  `st_791dca511669`/`testovoe-radio` с треком `Cvlt` не имела физического
  orphan: платформенный `stop` не синхронизировал station backend, поэтому
  `bulk-delete` оставил `pending_delete=1`; `delete-preview` считал pending
  строки как активные треки и включал файл в объём. Каталог станции, пользователь
  и mount удалены 12:55:56Z; подтверждённых orphan нет. Остались только
  pre-deploy снимки БД `/var/backups/vanilla-dream-radio/pre-deploy/station-st_791dca511669-*.db`
  (`root 0600`, retention) и имена в `/etc/vanilla-dream-radio/account-backups/`;
  Vanilla Dream (`st_105239ab2e39`) и Adminbot не затронуты; на момент
  диагностики production работал на 2.1.1 (`95c53a6`).
- **C-AUDIT:** [`usability-14/c-action-audit.md`](usability-14/c-action-audit.md) —
  матрица действий §6 и дефекты `R13-01..04`, `C-1..C-6`. Воспроизведение
  R13-02 и контролируемая ФС: [`usability-14/c-r13-02-repro.py`](usability-14/c-r13-02-repro.py).
  R13-04 подтверждён как зависимость тестов от `/tmp/opencode`; исправлен
  переносимыми временными каталогами.

## Результаты проверок (локально)

Финальный прогон на code candidate `c470679` (FIX-LIVE2 `18ef064` +
детерминированный heartbeat-тест `c470679`):

| Проверка | Результат | Лог |
| --- | --- | --- |
| Backend full | **1095 passed, 20 skipped** | [`final3-backend-tests.log`](usability-14/final3-backend-tests.log) |
| Frontend typecheck / unit | clean; **253 passed / 22 files** | [`final4-frontend-checks.log`](usability-14/final4-frontend-checks.log) (прогон на `c470679`) |
| Frontend build | clean (только существующее Vite chunk-size предупреждение) | `final4-frontend-checks.log` |
| Full Playwright | **229 passed** | [`render-final/logs/playwright-full.log`](usability-14/render-final/logs/playwright-full.log) (независимый executor на `ecc1140`/`c470679`); ранее — [`final4-frontend-playwright.log`](usability-14/final4-frontend-playwright.log) (FIX-LIVE2 на `18ef064`, порт 4519) |

Независимый non-authoring executor повторно подтвердил на `ecc1140`/`c470679`:
typecheck clean, unit **253 passed / 22 files**, build clean, full Playwright
**229 passed** (`render-final/logs/typecheck-unit-build.log`,
`render-final/logs/playwright-full.log`).

История ранних прогонов (не итог): на `715a5b2` backend **1094/20**, frontend
**252/22** и Playwright **227** (`final2-backend-tests.log`,
`final3-frontend-checks.log`); на `86ff42a` backend **1094/20**, frontend
**251/22** и Playwright **226** (`final2-backend-tests.log`,
`final2-frontend-tests.log`); на `f6a475a` backend **1088/20**, frontend
**250/22** и Playwright **222** (`final-backend-tests.log`,
`final-frontend-tests.log`); на `d8efea9` backend **1070/20**, frontend
**236/22** и Playwright **211** (`integration-backend-tests.log`,
`integration-frontend-tests.log`); обновлённый полный прогон public fallback
(full-run2) — Playwright **213 passed** (`public-fallback-playwright.log`).
Отдельные проверки веток (до интеграции): A — backend **1038/20**, UI unit
**216**, full Playwright **184**; B — backend **1042/20**, UI unit **222**,
full Playwright **186**; C — backend **1036/20**, UI unit **212**, Playwright
**189**; C-CI — backend **1026/20**. Финальный прогон является итоговым для
локального дерева `c470679` (full Playwright выполнен на `ecc1140`/`c470679`
независимым executor и ранее на точном `18ef064`; `c470679` меняет только
backend-тест, поэтому frontend-дерево эквивалентно).

## Финальное независимое ревью (code candidate)

- **`CODE_REVIEW_CLEAN`** для `ecc1140`/`c470679`: admin-control-first и
  public-first rollback barriers закрыты; все findings ревью закрыты;
  code/docs/tests clean. Финальный Reviewer APPROVED на финальный evidence
  commit ещё предстоит.

## Финальная независимая rendered/browser проверка

- **PASS** на `ecc1140`/`c470679` (независимый non-authoring executor
  DeepSeek V4.1 Flash / `deepseek-flash`): typecheck clean, unit **253 passed /
  22 files**, build clean, full Playwright **229 passed** (0 failed, 9.7m),
  собственные независимые Playwright-сценарии **13/13 PASS** (LIVE2 2, LIVE 3,
  PUBLIC 2, CRUD 2, MISC 4), Browser Use — реальные клики/видимые элементы
  (live polling rollback/play/stop, public fallback healthy/fallback/recovery
  About/Links/play/stop, playlist CRUD), **57 свежих PNG**, непредусмотренных
  console/page errors нет (ожидаемые ошибки только в намеренных негативных
  сценариях).
- Покрыто: admin-control-first rollback с `server_time` и legacy без него;
  public-first polling rollback + активное аудио (один `audio`, `src`/
  `paused`/`currentTime`), SSE rollback, primary recheck rollback; public
  fallback обоих origins (healthy/fallback/recovery, About/Links без фразы о
  резерве); F2 playlist CRUD `state_revision`/stale 409/rollback; A/B/C/
  owner/admin/maintenance/recovery timeout (heartbeat-ошибка и retry
  `op_restart_2`).
- Evidence: [`render-final/verification-summary.md`](usability-14/render-final/verification-summary.md),
  [`render-final/rendered-evidence.json`](usability-14/render-final/rendered-evidence.json),
  `render-final/shots/` (57 PNG), `render-final/logs/` (13 файлов).
- **Ограничения:** локальный mock + временные live/origin harness (остановлены),
  не production/VPS; звук — mock MPEG/браузерный `audio`-элемент, не реальный
  production-поток; zoom 200% проверен эквивалентным CSS-viewport 683×384;
  Browser Use — собственный headless Chromium на временном профиле; реальные
  production-домены (primary/reserve DNS/TLS/аудио), systemd/Liquidsoap/
  Icecast проверены отдельной production-приёмкой (см. ниже).

## Production-приёмка 2.1.2 и PROD-212-01

- **Первая production-приёмка (`5c79f99`, 2026-12-15 20:10–21:06 UTC) — FAIL по
  одному материальному дефекту `PROD-212-01`:** owner `delete-preview` отдавал
  `tracks/active_tracks/pending_delete_tracks/pending_delete_bytes = null`,
  потому что gateway `vdradio` не мог открыть `app.db` станции с режимом `0600`
  владельца `vdradio-st_<id>`. Остальные сценарии были **PASS**: deploy identity/
  health/baseline, public fallback обоих доменов (реальный MP3/ffmpeg/DNS/TLS),
  owner services/maintenance/ACL, playlist CRUD/revision, config apply/retry и
  admin bitrate restart, удаление/pending/bulk/sync-failure, disk reserve,
  DomainsCard/hidden-станция/DNS/Adminbot и cleanup baseline.
- **Исправление:** `2918704` — station dir `2770` setgid, `app.db`/WAL/SHM
  `0660` group `vdradio`, other=0, platform state `0750`/`0600`;
  normalize-existing в `deploy/update.sh` и `deploy/migrate_v2.py` без остановки
  эфира. `4f43acc` — WAL-safe read-only connector: при существующих `wal`+`shm`
  используется `mode=ro`, без sidecars — `immutable=1`, partial/symlink/journal
  — fail-closed; применён к normalize platform DB и owner delete-preview.
  Delta-ревью исправления — **APPROVED**.
- **Deploy и повторный recheck (`4f43acc`, 21:48–22:02 UTC) — PASS:**
  update log `normalized 1 station data trees`; `/opt/vanilla-dream-radio/current`
  -> release `4f43acc`, `VERSION=2.1.2`, frontend assets прежние. Проверены
  permissions (`platform.db`/secret `0600`, station dir `2770`, `app.db`/WAL/SHM
  `0660` group `vdradio`, other/nobody — `PermissionError`), owner preview
  active/pending (пример `tracks=2 / active=2 / pending=1 / 360607 B`,
  UI «2 трека / Ожидают удаления 1 трек · 352 КБ»), empty/stopped `0/0/0/0` без
  создания sidecars (WAL-safe), Vanilla PID/on_air/реальное аудио primary+reserve
  без перерыва, public fallback на обоих доменах, Adminbot `/healthz` 200, DNS
  `action=not_due`, cleanup и baseline восстановлены. **`PROD-212-01` resolved.**
  История первого FAIL + recheck PASS сохранена в
  [`usability-14/production-live-2.1.2.md`](usability-14/production-live-2.1.2.md)
  и [`usability-14/prod-2.1.2-results.json`](usability-14/prod-2.1.2-results.json).
- **Проверки после фикса:** backend full **1107 passed, 20 skipped**
  ([`usability-14/prod212-wal-backend-tests.log`](usability-14/prod212-wal-backend-tests.log));
  frontend/rendered evidence без изменений относительно предыдущего PASS
  (frontend-дерево идентично).
- **Ограничение:** полный live global restart на production намеренно **не
  исполнялся**; проверены wiring/unit (идентичен release, `TimeoutStartSec=240`/
  `TimeoutStopSec=30`), ACL/CSRF/schema/worker allowlist/status, executor покрыт
  тестами/изолированными проверками. Это остаётся явным ограничением, а не
  заявленным успешным live-restart.

## Hosted CI

- Run **`49655200144`** на финальном deployed `4f43acc`: все **5 jobs completed
  successfully** — Backend tests **7m28s**, Frontend typecheck/unit/build **24s**,
  Frontend Playwright mock suite **11m06s**, infrastructure (Shell/deploy/DNS)
  **32s**, secret-scan **8s**.
- Run **`49652542496`** (фактический `head_sha=2918704`, FIX permissions):
  публичная страница показывает все 5 jobs completed successfully
  (`in_progress/queued/failure = 0`), API run conclusion `success`: Backend
  tests **8m28s**, Frontend typecheck/unit/build **40s**, Frontend Playwright
  mock suite **12m03s**, infrastructure **46s**, secret-scan **8s**.
- **История:** run **`49621157159`** на `ecc1140` — все 5 jobs completed
  successfully (Backend 9m17s, Frontend 36s, Playwright 12m14s, infrastructure
  34s, secret-scan 5s); run **`49630235999`** на `5c79f99` — все 5 jobs
  completed successfully.
- Финальный docs/evidence commit будет проверен отдельным CI run после push;
  статус этого нового run на момент коммита ещё не известен и не выдумывается.

## Evidence artifacts

Каталог [`tests/evidence/usability-14/`](usability-14/):

- Финальные логи: `final3-backend-tests.log` (1095/20 на `c470679`),
  `final4-frontend-checks.log` (typecheck clean, unit 253/22, build clean на
  `c470679`), `final4-frontend-playwright.log` (229 passed на точном `18ef064`,
  порт 4519; frontend эквивалентен после test-only `c470679`); исторические
  `final2-backend-tests.log` (1094/20), `final3-frontend-checks.log`
  (typecheck clean, unit 252/22, build clean на `715a5b2`),
  `final2-frontend-tests.log` (251/22, Playwright 226),
  `final-backend-tests.log` (1088/20), `final-frontend-tests.log` (250/22,
  Playwright 222), `integration-backend-tests.log`,
  `integration-frontend-tests.log` и обновлённый
  `public-fallback-playwright.log` (full-run2, 213 passed).
- Финальная независимая rendered/browser проверка (`render-final/`,
  скопировано без изменений из `usability-14-render-final4/`, 72 файла 8.3M):
  `verification-summary.md`, `rendered-evidence.json`, `shots/` (57 PNG),
  `logs/` (13 файлов: `playwright-full.log`, `typecheck-unit-build.log`,
  `browser-use-observations.json`, `results-*.json`, `verify-*.log`) и
  `README.md`.
- Production-приёмка: `production-live-2.1.2.md` (первый FAIL `5c79f99` +
  recheck PASS `4f43acc`), `prod-2.1.2-results.json`, `prod-2.1.2-*.png`
  (**39 PNG**, включая 4 новых preview-скриншота active/pending и
  empty/stopped 1366/390), `prod212-wal-backend-tests.log` (1107 passed,
  20 skipped).
- Отчёты и воспроизведение: `b-production-diagnosis.md`, `c-action-audit.md`,
  `c-r13-02-repro.py`, `a-ui-full-playwright.log`.
- A UI screenshots (`a-ui-shots/`): `overview-owner-on-air-{1920,1366,390,320}.png`,
  `overview-owner-stopped-empty-1366.png`, `overview-admin-{1366,390,320}.png`,
  `playlist-pending-{1366,390}.png`, `owner-stop-services-dialog-1366.png`,
  `platform-restart-dialog-{1366,320}.png`.
- B UI screenshots (`b-ui-shots/`): `station-preview-{1920,1366,390,320}.png`,
  `track-pending-{1920,1366,390,320}.png`.
- Public fallback screenshots (`public-fallback-shots/`, 6 PNG):
  `healthy-primary-{1366,390}.png` (здоровый primary без верхней надписи о
  резерве), `healthy-primary-about-{1366,390}.png` (About показывает
  фактические metadata primary/audio отсутствует, без ложного reserve),
  `recovered-about-desktop.png` и обновлённый `recovered-links-desktop.png`
  (метаданные вернулись на primary; About показывает фактические metadata
  primary и audio reserve, Links — группы origin/роли и маркеры текущего
  соединения без фразы «Подключено через резервный адрес»).

Покрытые ключевые сценарии (Playwright против mock-сервера/реального UI
рендера; не live-аудио):

- **A:** контекстная кнопка Обзора по состояниям stopped/starting/on-air/
  stopping/error/unknown/access-closed; запуск именно выбранного плейлиста,
  остановка станции, system/auto/empty контракты; pending switch cancel с
  revision и stale 409; обычный admin без owner-блока в DOM и без owner-
  запросов; owner services/global restart с durable operation, 409/ошибками и
  нулём станций; maintenance блокирует start/playlist start до side effects;
  сетки 1920/1366/390/320, touch target, focus, contrast, отсутствие overflow.
- **B:** физическое удаление трека обновляет library/playlists/overview/
  storage/stations/preview; pending-удаление честно отражается, preview
  разделяет active/pending; unknown вместо 0 и восстановление после ошибки
  чтения; отбрасывание позднего stale-ответа; incomplete/forbidden/tombstone/
  409/404; ошибка unlink и retry; bulk delete без двойного счёта с per-track
  maps и shared-file; preview revision/station_id и stale 409; sync-failure
  reconciliation и retry/stop purge; инвалидация `trackCounts`; stale library
  не воскрешает удалённый трек; отсутствие overflow на desktop/mobile.
- **C:** C-1 удаление станции и отзыв доступа останавливают локальный звук,
  скрывают контролы и не посылают мутации (admin и public); C-2 ошибки
  `runtime_apply`, `restart_required`, partial `apply_results`, retry-apply
  для config/ANU/defaults/global ANU, продуктовый bitrate restart для admin
  только этой станции, stopped не стартует, maintenance 409; C-3 rotation
  refresh/unsaved/real 409 `stale_state`; C-5 backup cancelling и restore
  runtime failure; C-4 source/override/schedule отправляют revision, stale
  conflicts, `application=error` показывается как ошибка; узкие экраны без
  overflow и console errors.
- **Public fallback:** здоровый primary без верхней reserve-надписи и без
  фразы «Подключено через резервный адрес» в Links/шапке, без ложного reserve
  в About; потеря primary → metadata по reserve и About/Links с фактическими
  ролями; восстановление primary возвращает metadata/queue/history на primary
  без перезапуска активного reserve-аудио; fallback обоих доменов и
  переключение станций сохранены.
- **Follow-up ревью:** F2 playlist CRUD UI отправляет `state_revision` во все
  Update/Delete/AddTracks/RemoveTrack/Reorder/ToRotation, mock строго проверяет
  missing/type/409 до side effects, stale/reconcile сохраняет ввод, rollback
  ревизии принимается без вечного 409; F6 heartbeat/fresh/terminal/stale>300 с/
  `platform_recovery_status_timeout` и systemd `TimeoutStartSec=240`/
  `TimeoutStopSec=30` покрыты backend-тестами; public fallback Links/шапка без
  фразы о резерве, About сохраняет фактические origin/роли.
- **FIX-LIVE rollback:** публичный feed продолжает HTTP polling/SSE/recheck
  primary после понижения `state_revision`; старый HTTP-снимок (включая ту же
  миллисекунду `server_time`) отбрасывается `RollbackBarrier`, устаревший
  in-flight admin-control не перетирает новое состояние; следующий новый
  снимок применяется.
- **FIX-LIVE2 admin-first rollback:** `GET /api/admin/station/state` отдаёт
  `server_time`; `reloadControl` при понижении ревизии поднимает тот же
  `RollbackBarrier` (time + fallback revision-ceiling без `server_time`),
  монотонно обновляет `serverTimeRef` и инвалидирует старые admin-control
  запросы; задержанный pre-rollback public snapshot отклоняется в обоих
  порядках (public-first и admin-control-first), затем новый снимок
  применяется; heartbeat-тест recovery детерминирован (`c470679`).

## Ограничения и финальные статусы

- **Статусы:** code/review/rendered/CI/deploy/production live на финальном
  deployed `4f43acc` закрыты; `PROD-212-01` resolved; production работает на
  2.1.2. Тег `v2.1.2` будет установлен на deployed `4f43acc` при финализации;
  остаётся административная фиксация этого evidence-коммита и main push
  (отдельный CI run нового evidence-коммита после push ещё не выполнялся).
  Ревью и rendered verification на предыдущих SHA (`0c743c7`, `f6a475a`,
  `f28781c`, `86ff42a`, `6f34397`, `715a5b2`, `22493f1`, `ecc1140`, `5c79f99`)
  — история.
- **Systemd / global recovery:** контейнер без systemd (PID1 `docker-init`),
  поэтому полный live global restart через root oneshot в нём не исполнялся.
  На production проверены реальные systemd/Liquidsoap/Icecast, owner
  services/maintenance/ACL, public fallback обоих доменов, wiring/unit
  (`TimeoutStartSec=240`/`TimeoutStopSec=30`), permissions и durable status;
  сам **полный live global restart на production намеренно не исполнялся**,
  executor покрыт тестами/изолированными проверками — это явное ограничение.
- **Production live:** первая приёмка `5c79f99` (FAIL `PROD-212-01`) и recheck
  `4f43acc` (PASS, `PROD-212-01` resolved) сохранены в
  `production-live-2.1.2.md`/`prod-2.1.2-results.json`; секреты в evidence не
  включались.
