# Release 2.1.2 — управление эфиром, достоверное удаление и согласованные контракты

- **Кандидат (интеграционный commit):** `d8efea9` (ветка
  `feat/usability14-integration`; база 2.1.1 `034f01d`/production `95c53a6`).
  Финальный release commit добавляет версию `2.1.2`, `CHANGELOG.md`, docs и
  этот evidence; независимое ревью, независимая rendered-проверка и hosted CI
  на нём ещё предстоят.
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
  playlist mutations возвращают фактические `engine_synced`/`application`/
  `state_revision` и 409 `stale_state`; настройки/дефолты/ANU/primary отдают
  `runtime_apply`/`apply_results`; удаление/отзыв станции останавливает звук и
  контролы, rotation refresh/conflict, backup `cancelling`/restore truth и sync
  notices показаны в UI. R13-04: тесты/E2E используют переносимые temp-пути без
  `/tmp/opencode`. Контракты: [PLATFORM](../../docs/PLATFORM.md#backups-and-resources).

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

Итоговый интеграционный прогон на `d8efea9` (до добавления версии/docs/evidence):

| Проверка | Результат | Лог |
| --- | --- | --- |
| Backend full | **1070 passed, 20 skipped** | [`integration-backend-tests.log`](usability-14/integration-backend-tests.log) |
| Frontend typecheck / unit | clean; **236 passed / 22 files** | [`integration-frontend-tests.log`](usability-14/integration-frontend-tests.log) |
| Frontend build | clean (только существующее Vite chunk-size предупреждение) | тот же лог |
| Full Playwright | **211 passed** | тот же лог |

Отдельные проверки веток (до интеграции): A — backend **1038 passed, 20
skipped**, UI unit **216**, full Playwright **184**; B — backend **1042/20**,
UI unit **222**, full Playwright **186**; C — backend **1036/20**, UI unit
**212**, Playwright **189**; C-CI — backend **1026/20**. Интеграционный прогон
является итоговым для локального дерева.

Release-prep быстрые проверки после обновления версии/docs/evidence: `git
diff --check` clean; backend `from app import __version__` = `2.1.2`; frontend
`npm run typecheck` clean и `npm run test:unit` — **236 passed / 22 files** на
версии `2.1.2`.

## Evidence artifacts

Каталог [`tests/evidence/usability-14/`](usability-14/):

- Отчёты и логи: `b-production-diagnosis.md`, `c-action-audit.md`,
  `c-r13-02-repro.py`, `integration-backend-tests.log`,
  `integration-frontend-tests.log`, `a-ui-full-playwright.log`.
- A UI screenshots (`a-ui-shots/`): `overview-owner-on-air-{1920,1366,390,320}.png`,
  `overview-owner-stopped-empty-1366.png`, `overview-admin-{1366,390,320}.png`,
  `playlist-pending-{1366,390}.png`, `owner-stop-services-dialog-1366.png`,
  `platform-restart-dialog-{1366,320}.png`.
- B UI screenshots (`b-ui-shots/`): `station-preview-{1920,1366,390,320}.png`,
  `track-pending-{1920,1366,390,320}.png`.

Покрытые ключевые сценарии (Playwright против mock-сервера/реального UI
рендера; не live-аудио):

- **A:** контекстная кнопка Обзора по состояниям stopped/starting/on-air/
  stopping/error/unknown/access-closed; запуск именно выбранного плейлиста,
  остановка станции, system/auto/empty контракты; pending switch cancel с
  revision и stale 409; обычный admin без owner-блока в DOM и без owner-
  запросов; owner services/global restart с durable operation, 409/ошибками и
  нулём станций; сетки 1920/1366/390/320, touch target, focus, contrast,
  отсутствие overflow.
- **B:** физическое удаление трека обновляет library/playlists/overview/
  storage/stations/preview; pending-удаление честно отражается, preview
  разделяет active/pending; unknown вместо 0 и восстановление после ошибки
  чтения; отбрасывание позднего stale-ответа; incomplete/forbidden/tombstone/
  409/404; ошибка unlink и retry; bulk delete без двойного счёта; инвалидация
  `trackCounts`; stale library не воскрешает удалённый трек; отсутствие
  overflow на desktop/mobile.
- **C:** C-1 удаление станции и отзыв доступа останавливают локальный звук,
  скрывают контролы и не посылают мутации (admin и public); C-2 ошибки
  `runtime_apply`, `restart_required`, partial `apply_results`, минимум диска и
  серверные значения; C-3 rotation refresh/unsaved/409; C-5 backup cancelling и
  restore runtime failure; C-4 source/override/schedule pending и stale 409;
  узкие экраны без overflow и console errors.

## Ограничения и что ещё предстоит

- **Не выполнено (не PASS):** независимое ревью финального diff; независимая
  rendered-проверка (Playwright + Browser Use, desktop 1920/1366, mobile
  390/320 и zoom, включая проверку отсутствия owner-блока в DOM обычного
  admin); hosted CI на финальном push; production deploy и live-приёмка.
  Production сейчас остаётся на 2.1.1.
- **Systemd:** контейнер без systemd (PID1 `docker-init`), поэтому полный live
  global restart через root oneshot в нём не исполнялся; требуется
  production-подобная/изолированная systemd-проверка либо явное отражение как
  ограничения. В production/isolated необходимо проверить реальные systemd/
  Liquidsoap/Icecast, owner services, wiring global recovery, ограничения и
  возвращение durable результата.
- **Production live:** секция production-приёмки намеренно не заполнена до
  deploy/verify; никакие секреты в evidence не включались.
