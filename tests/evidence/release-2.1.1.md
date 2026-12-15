# Release 2.1.1 — lifecycle движка, дисковый резерв, мониторинг и навигация админки

- Код-кандидат: `61d153b8fe5a95d07399711f28bb301a646c2065` (`main`; базовый
  2.1.1 `c955e65`, доработки по замечаниям независимого ревью `72b10c1`,
  `d4fa702` и визуальное исправление мобильного 507 `61d153b`; включает
  `c58dacf` с runtime lifecycle, storage, monitoring и admin navigation).
  Production-деплой/тег выполняются после независимого одобрения; live-раздел
  ниже заполняется по факту.
- Документация релиза: [README](../../README.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [PLATFORM](../../docs/PLATFORM.md), [RUNBOOK](../../docs/RUNBOOK.md),
  [ARCHITECTURE](../../docs/ARCHITECTURE.md),
  [DEVELOPMENT](../../docs/DEVELOPMENT.md).

## Root causes

- **Runtime/lifecycle.** В platform mode station backend вызывал мутирующий
  `systemctl` из непривилегированного sandbox (`VD_STATION_SUDO=0`,
  `NoNewPrivileges`): запуск плейлиста из админки падал 502, platform DB
  оставалась `desired_state=stopped`, а station DB — `playing`; станция не
  вещала, UI показывал технический заголовок/бесконечный «Запуск».
- **Storage.** Не было общего видимого состояния места на диске и owner-настройки
  защитного резерва; station runtime учитывал не всё пиковое потребление
  (multipart/staging/copy/export/backup) и мог оставлять stale claims после
  перезапуска.
- **Monitoring.** Периодический `vanilla-dream-radio-dns-monitor.service`
  запускал старый `app.dns_status`, который использовал `dns_probes.website()`
  с удалёнными `/api/public/now-playing` и `/radio.mp3`; ошибки страницы/API
  смешивались с ошибкой HTTPS/сертификата, а статус станций влиял на состояние
  домена.
- **Admin navigation.** Отдельный блок «Управление» и пункт «Все станции»
  дублировали навигацию, настройки были разнесены по разным страницам, а
  переключатель станций не покрывал список/поиск/создание для больших и
  мобильных сценариев.

## Delivered changes

- **Единый привилегированный lifecycle движка.**
  - Station backend в platform mode использует `RemoteEngineLifecycle` →
    `POST /api/internal/platform/engine/lifecycle` (алиас
    `/internal/platform/engine/lifecycle`) с per-station HMAC token и
    `station_id`; действия `start_engine`/`stop_engine`/`restart_engine`.
    Gateway проверяет token↔`station_id`↔row (`ready`, не deleting), вызывает
    root Provision Worker, синхронизирует platform DB
    `desired_state/observed_state/last_lifecycle_error/revision` и возвращает
    санитизированные `error_id`/`correlation_id`. Мутирующий `systemctl` в
    platform mode недоступен (fail closed); read-only `is-active/show`
    остаются локальными; legacy runner — только вне platform mode.
  - Provision Worker guard: `start_engine`/`restart_engine` требуют
    `desired_state=playing` и `_stopping != 1` в station DB (read-only SQLite,
    без создания sidecar), иначе `station_stopped`; mutation lock сериализует
    операции. `vd-stationctl` синхронизирует `desired_state` и очищает/восстанавливает
    флаги ошибок/recovery/bitrate-restart; `stop` помечает `stopped` до
    остановки движка.
  - Готовность запуска проверяется по Liquidsoap socket, ACK очереди, mount и
    фактическому аудио; ошибка запуска переводит статус в error без вечного
    «Запуск». Публичный плеер показывает «Эфир временно недоступен» вместо
    технического заголовка; админка показывает компактные диагностические ID.
- **Дисковое пространство.**
  - `DiskLedger` status/reset (`GET|POST /internal/platform/disk/status`,
    `POST /internal/platform/disk/reset`, алиасы `/api/internal/platform/...`,
    per-station token, только агрегаты); станционный
    `GET /api/admin/storage/disk`; ошибка проверки — 503 без фиктивных нулей.
  - Persisted owner-настройка `disk_reserve_bytes` (default 3 GiB, `0`
    разрешён), API `GET /api/platform/disk`,
    `PUT /api/platform/disk/reserve` (алиас `PUT /api/platform/settings/disk`,
    CSRF, аудит `platform.disk.reserve.update`), ledger читает её на каждой
    операции для всех станций; UI во вкладке «Платформа».
  - Резервирование пикового расхода для multipart/staging/копирования/обложек/
    замен/экспортов/single downloads/backup-архивов с `note_written` без
    двойного учёта; освобождение при отмене/ошибках; очистка stale claims
    станции при старте backend (`disk/reset`) без затрагивания gateway claims и
    других станций. Без искусственных квот; удаление и эфир доступны.
  - Индикатор в окне «Загрузка музыки»: total/used/available/reserve (и
    reserved), сегменты, предупреждение о превышении выбора, конкретная причина
    и доступный объём при 507, unavailable/ошибка без фиктивных значений,
    обновление при событиях и polling, мобильная компоновка.
- **DNS/HTTPS мониторинг.**
  - `vanilla-dream-radio-dns-monitor.service` переведён на
    `python -B -m app.platform.dns_monitor`; ручной и периодический мониторинг
    используют общий `domains.collect` и `platform.domains` без legacy
    `/api/public/now-playing` и `/radio.mp3`.
  - Раздельные состояния: DNS (`ok|mismatch|unconfigured|unknown`), HTTPS
    connection/certificate (`ok|error|timeout`; `valid|expiring|expired|invalid|unknown`),
    page/API (`ok|http_error|invalid|unavailable|unknown`) и broadcast
    (`no_stations|stopped|on_air|unavailable|degraded|unknown`). Ошибка page/API
    не является HTTPS/certificate error; zero/stopped/faulty stations не делают
    домен неисправным; смена primary допускается только при свежей
    подтверждённой проверке. `DomainsCard` показывает раздельные статусы.
- **Навигация и настройки админки.**
  - Из сайдбара удалены блок «Управление» и отдельный пункт «Все станции»;
    основные разделы — Обзор/Медиатека/Плейлисты/Расписание/Настройки; список
    плейлистов и блок аккаунта сохранены.
  - Единая страница настроек с вкладками «Станция»/«Администраторы»/«Платформа»
    (`/admin/settings`, `/admin/settings/station` → станционная вкладка,
    `/admin/settings/admins`, `/admin/settings/platform`; старые
    `/admin/platform/*` и `/admin/admins` перенаправляют). Owner видит все
    вкладки, обычный admin — только «Станция»; серверный ACL, unsaved guard,
    прямые ссылки, refresh/back-forward и вход без станций сохранены.
  - Переключатель станций: список с логотипами/статусами, поиск при >5
    станциях, прокрутка, длинные имена, мобильная компоновка; действия «Все
    станции» и «Создать радио» (по праву `can_create`) внутри переключателя.
- **Версия.** `VERSION`, `backend/app/__init__.py`, `frontend/package.json` и
  `frontend/package-lock.json` = `2.1.1`; зависимости не менялись.

## Verification (local, reported results)

- Backend full suite after final backend review fixes: **1022 passed, 20 skipped**
  (`cd backend && ../.venv/bin/python -m pytest -q`, ~5m). Earlier full runs:
  runtime 977/20, storage 979/20, monitoring 981/20, integrated pre-fix 993/20,
  review-fix candidate 1021/20.
- Backend targeted after final delta fixes: **121 passed** (lifecycle, domains
  monitor, DNS failover, platform stations, runtime storage); review-fix
  targeted 214 passed / 2 skipped.
- Frontend: `npm run typecheck` clean; `npm run test:unit` **19 files / 207
  passed**; `npm run build` clean (only existing Vite chunk-size warning).
- Frontend Playwright: targeted after final UI fixes `storage13` + `network08` +
  `media` **41 passed**; final full suite on `d4fa702` **173 passed** (7.3m,
  including `admin13-nav`, `experience12-*`, `public04`, `origins`,
  `dns09-web-fixes`, `quantum-settings`, `storage13`, `media*`); earlier full
  suite on `c955e65` passed 165 and on `72b10c1` 169.
- Independent review history: first review `c955e65` NEEDS_FIXES (8 findings);
  fixes `72b10c1` closed 6/8 and raised 5 residual findings; fixes `d4fa702`
  closed all residual code findings; independent rendered review found mobile
  507 error metadata clipped at 390/320 (`ca4768e` evidence); fix `61d153b`
  wraps error metadata, scrolls the error row into view, adds regression test
  and was independently re-verified (storage13 **16 passed** on 390×844 and
  320×568, screenshots/reports updated).

## Independent rendered UI verification (non-authoring executor)

- Candidate: `3adb9fa1d8c4adfe21e96a4a6a2b8404d1e26a6d` (code `d4fa702`), local
  Chromium + mock stand, PASS. Artifacts:
  [`verification-summary.md`](release-2.1.1/verification-summary.md),
  [`browser-use-independent.md`](release-2.1.1/browser-use-independent.md),
  [`rendered-evidence.json`](release-2.1.1/rendered-evidence.json), 69 PNG
  screenshots (`bu-*` Browser Use, `pw-*` Playwright). Playwright traces and
  videos retained locally in `/tmp/opencode/vd-runtime13/` (paths in summary).
- Verified: UploadDialog segmented disk indicator over progress bar with
  total/used/available/reserve/reserved on 1366/1920/390/320; pre-upload
  warning before XHR with confirmation button and recalculation/ready-queued
  accounting; no false live warning while uploading; server-recorded and
  middleware 507 (existing batch and single) keep exactly one error row with
  concrete reason/available volume; unavailable disk shows no fake zeros and
  retry; public player shows «Эфир временно недоступен» without technical
  title preserving identity; admin services/overview show clear error and
  `ID ошибки: err_… / req_…` without endless starting/false on-air; DomainsCard
  separates DNS/TLS certificate/page/API/broadcast states; sidebar has only
  five sections + playlist list + account, settings tabs ACL/unsaved guard/
  legacy redirects/refresh/back-forward preserve station/audio, station
  selector search/scroll/long names/empty/mobile/all/create permissions; no
  overflow/page errors (expected network console entries only for intentionally
  simulated 4xx/5xx).
- Independent targeted Playwright on final dist: `storage13`, `admin13-nav`,
  `origins`, `public04`, `network08`, `experience12-player`,
  `experience12-motion` — **92 passed** (4.4m); unit targeted 50 passed.
  After mobile 507 fix (`61d153b`) independent recheck confirmed full visible
  error text and available volume at 390×844 and 320×568 (no clipping, no
  horizontal overflow, error row in viewport; `storage13` **16 passed**); 507
  screenshots and `rendered-evidence.json`/`browser-use-independent.md` updated.

These are local/mock-stand checks; they do not replace deployment/live
acceptance below.

## Deployment and live acceptance (to be filled after deployment)

> Not performed during release documentation preparation. No production/VPS/
> Adminbot changes were made; do not claim these checks until executed on the
> deployed release.

- [ ] Release commit/tag and `/opt/vanilla-dream-radio/current` identity:
- [ ] `VERSION=2.1.1` served by gateway/station health and frontend build:
- [ ] Gateway, provision worker, shared Icecast, Adminbot health after deploy:
- [ ] Real station lifecycle: start/stop/restart/settings/bitrate/scheduler,
      desired_state sync, readiness/ACK/mount/audio, playlists from browser:
- [ ] Existing `Тестовое радио` retains track/account/settings and goes on air
      without recreation; second station broadcasts simultaneously on both
      origins:
- [ ] Storage: shared ledger across stations, owner reserve change applies
      immediately, reserve reached (507 with reason/available), cancel/error/
      restart release, upload dialog desktop/mobile:
- [ ] Monitoring: two periodic monitor runs (`vanilla-dream-radio-dns-monitor`)
      and manual check; separated DNS/TLS/page/API/broadcast statuses with zero/
      stopped/faulty station:
- [ ] Admin UI (owner and invited admin): navigation, settings tabs/ACL/
      unsaved guard/direct links/history, station switcher/search/mobile,
      `Все станции`/`Создать радио` permissions:
- [ ] Rollback/recovery check (if applicable) and evidence paths:
