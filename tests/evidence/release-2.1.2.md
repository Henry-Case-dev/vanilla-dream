# Release 2.1.2 — управление эфиром, достоверное удаление и согласованные контракты

- **Кандидат (code candidate):** `f6a475a` (ветка
  `feat/usability14-integration`; база 2.1.1 `034f01d`/production `95c53a6`).
  `f6a475a` = `0c743c7` (версия/docs/evidence) + merged fixes:
  `4806c18` FIX-A (F1/F6), `d6505a7` FIX-C-BACKEND (F2/F3/F5), `e2f434e`
  FIX-C-UI (F2/F3/F5), `18a51f7` (+ `f64fce1`) FIX-B (F4), `a013d48`
  PUBLIC-FALLBACK, интеграционные merge-коммиты и тест-фикс `f6a475a`.
  Финальный docs/evidence commit будет поверх; независимое повторное ревью,
  независимая rendered-проверка и hosted CI на нём ещё предстоят.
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
  Vanilla Dream (`st_105239ab2e39`) и Adminbot не затронуты. Production пока
  работает на 2.1.1 (`95c53a6`).
- **C-AUDIT:** [`usability-14/c-action-audit.md`](usability-14/c-action-audit.md) —
  матрица действий §6 и дефекты `R13-01..04`, `C-1..C-6`. Воспроизведение
  R13-02 и контролируемая ФС: [`usability-14/c-r13-02-repro.py`](usability-14/c-r13-02-repro.py).
  R13-04 подтверждён как зависимость тестов от `/tmp/opencode`; исправлен
  переносимыми временными каталогами.

## Результаты проверок (локально)

Финальный интеграционный прогон на code candidate `f6a475a` (после исправлений
F1–F6 и public fallback; логи созданы после этого коммита):

| Проверка | Результат | Лог |
| --- | --- | --- |
| Backend full | **1088 passed, 20 skipped** | [`final-backend-tests.log`](usability-14/final-backend-tests.log) |
| Frontend typecheck / unit | clean; **250 passed / 22 files** | [`final-frontend-tests.log`](usability-14/final-frontend-tests.log) |
| Frontend build | clean (только существующее Vite chunk-size предупреждение) | тот же лог |
| Full Playwright | **222 passed** | тот же лог |

Более ранние прогоны сохранены как история: на `d8efea9` backend **1070/20**,
frontend **236/22** и Playwright **211** (`integration-backend-tests.log`,
`integration-frontend-tests.log`); ветка public fallback до остальных
review-фиксов — Playwright **213 passed** (`public-fallback-playwright.log`).
Отдельные проверки веток (до интеграции): A — backend **1038/20**, UI unit
**216**, full Playwright **184**; B — backend **1042/20**, UI unit **222**,
full Playwright **186**; C — backend **1036/20**, UI unit **212**, Playwright
**189**; C-CI — backend **1026/20**. Финальный интеграционный прогон является
итоговым для локального дерева `f6a475a`.

## Evidence artifacts

Каталог [`tests/evidence/usability-14/`](usability-14/):

- Финальные логи: `final-backend-tests.log` (1088/20),
  `final-frontend-tests.log` (typecheck/unit 250/22, build, Playwright 222);
  исторические `integration-backend-tests.log`, `integration-frontend-tests.log`,
  `public-fallback-playwright.log`.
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
  `recovered-about-desktop.png` и `recovered-links-desktop.png` (метаданные
  вернулись на primary, About/Links показывают фактические metadata primary и
  audio reserve).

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
  ложного reserve в About; потеря primary → metadata по reserve и About/Links
  с фактическими ролями; восстановление primary возвращает metadata/queue/
  history на primary без перезапуска активного reserve-аудио; fallback обоих
  доменов и переключение станций сохранены.

## Ограничения и что ещё предстоит

- **Не выполнено (не PASS):** независимое повторное ревью `f6a475a`;
  независимая rendered-проверка нового кандидата (Playwright + Browser Use:
  desktop 1920/1366, mobile 390/320 и zoom; browser на обоих публичных
  доменах для public fallback — здоровый primary, потеря primary/переход на
  reserve, возврат primary без разрыва активного аудио, About/Links с
  фактическими origin, отсутствие верхней technical-надписи; отсутствие
  owner-блока в DOM обычного admin); hosted CI на финальном push; production
  deploy и live-приёмка. Production сейчас остаётся на 2.1.1.
- **Systemd:** контейнер без systemd (PID1 `docker-init`), поэтому полный live
  global restart через root oneshot в нём не исполнялся; требуется
  production-подобная/изолированная systemd-проверка либо явное отражение как
  ограничения. В production/isolated необходимо проверить реальные systemd/
  Liquidsoap/Icecast, owner services, wiring global recovery, dispatch/
  reconciliation, ограничения и возвращение durable результата. В production
  также проверить public fallback на обоих доменах (primary/reserve) с
  реальным аудио и возвратом primary.
- **Production live:** секция production-приёмки намеренно не заполнена до
  deploy/verify; никакие секреты в evidence не включались.
