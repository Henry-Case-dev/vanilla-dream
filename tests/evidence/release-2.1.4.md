# Release 2.1.4 — согласованность запуска, управление аккаунтами и эргономика

- **Статус:** релиз 2.1.4 развёрнут в production на
  **`756ee409479b01050fdfbe69def0f140cacb7baa`** (`756ee40`, `VERSION` 2.1.4,
  `/opt/vanilla-dream-radio/current` → `releases/756ee40…`); независимый
  production live recheck **`756ee40` — PASS** (см. «Production-приёмка
  `756ee40` на VPS — PASS» и
  [`production-recheck/production-live-2.1.4-recheck.md`](polish-16/production-recheck/production-live-2.1.4-recheck.md)).
  Код-кандидат `756ee40` ранее прошёл финальную независимую rendered/gateway
  проверку **PASS** (см. «Финальная независимая rendered/gateway проверка
  `756ee40` — PASS» и
  [`render-final-6/verification-summary.md`](polish-16/render-final-6/verification-summary.md));
  frontend-diff `e021b15..756ee40` пуст, поэтому визуальные/Browser Use
  доказательства `render-final-3` применимы по эквивалентности. Тег `v2.1.4`
  публикуется на deployed `756ee40` после этого evidence-коммита; hosted CI
  подтверждён на `ca7dba2` (run `49810092169`, все 5 jobs success), а hosted
  CI финального evidence-коммита подтверждается после push (ID не
  выдумывается).
- **Утверждённое ТЗ:**
  [`plans/VD-RADIO-POLISH-16.md`](../../plans/VD-RADIO-POLISH-16.md), включая
  дополнение **AMEND-1** (единственная кнопка «Публичный плеер» в заголовке
  «Обзора»). Аудиты:
  [`state-audit.md`](polish-16/state-audit.md),
  [`ui-audit.md`](polish-16/ui-audit.md).
- **История/кандидат:** deployed baseline 2.1.3 — `293c228` (база до POLISH-16 —
  `05eb133`). Интеграция POLISH-16: **STATE** `4e4ba9b` (код `dc8fc6c`/
  `806ccda`), **ACCOUNTS** `160fb69` (код `f3e8f07`/`160fb69`), **PLAYERBAR**
  `e7477b6` (код `f9a2bc1`), **TEXT** `2464321` (код `8dbdba4`), release
  version/docs `ff44ba6`; затем **FIX-UI** `9bd200c` (код `6959fd4`, merge
  `406eb5c`), **FIX-STATE** `dfa84e3`, **FIX-UNKNOWN** `e021b15`, release
  evidence `82bee85`, затем исправления production-приёмки: **gateway fix**
  `d554bf6`, **preapply/contract fix** `7551949`, **failures fix** `756ee40`
  (финальный кандидат `756ee409479b01050fdfbe69def0f140cacb7baa`).
- **Версия `2.1.4`:** синхронно в `VERSION`, `backend/app/__init__.py`,
  `frontend/package.json` и корневых `version` в `frontend/package-lock.json`
  (зависимости `check-error`/`ms` не менялись). Актуальные упоминания версии
  обновлены в README/docs/backend platform README/docstrings deploy;
  исторические записи 2.1.3, планы и старые evidence-каталоги не удалялись и не
  переписывались.
- **Документация:** [README](../../README.md), [CHANGELOG](../../CHANGELOG.md),
  [PLATFORM](../../docs/PLATFORM.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [ARCHITECTURE](../../docs/ARCHITECTURE.md),
  [RUNBOOK](../../docs/RUNBOOK.md), [DEVELOPMENT](../../docs/DEVELOPMENT.md),
  [backend platform README](../../backend/app/platform/README.md).
- **Секреты:** приватные значения, токены, cookies, пароли, конфиги и
  production-логи в evidence не включены; каталог `render-final-3/` (baseline
  `e021b15`) скопирован из независимого executor и проверен побайтно
  (67 файлов, 45 PNG, 8 024 897 байт / ~7.8 МБ; SHA-256 всех файлов совпал).
  Для чистого `git diff --cached --check` удалены только 5 хвостовых
  пробельных байт в двух текстовых артефактах (`logs/playwright-full.log:1`
  и 4 строки `scripts/mock-server-4399.diff`); итог 8 024 892 байт, JSON/PNG/
  скрипты/summary не переписывались. Финальный каталог `render-final-6/`
  скопирован из независимого executor и проверен побайтно при копировании
  (23 файла, 5 PNG, 874 659 байт / ~920K на диске; SHA-256 всех файлов
  совпал): `verification-summary.md`, `gateway-verification.json`,
  `rendered-evidence.json`, `ui-smoke.json`, `git-info.txt`, 11 логов в
  `logs/`, 2 скрипта в `scripts/`, 5 PNG в `shots/`. Для чистого
  `git diff --cached --check` удалены только 13 хвостовых пробельных байт в
  двух логах (`logs/old-code-new-test.log` — 3 строки, 12 байт;
  `logs/playwright-full.log:1` — 1 байт); итог 874 646 байт, summary/JSON/
  PNG/скрипты не переписывались. Скан обоих каталогов на явные токены/
  пароли/cookie/authorization/key не нашёл production-секретов — только
  синтетические тестовые фикстуры в скриптах. Каталоги `production-recheck/`
  (54 файла, 5 215 957 байт) и исторический `production-final/` (37 файлов,
  6 214 484 байт) также проверены сканом: production-секретов нет, только
  синтетические имена/фикстуры (в `production-recheck/scripts/`).

## Что реализовано

### STATE — согласованность запуска и операций эфира

- **Контракт:** аддитивная таблица `playback_operations` в станционной БД
  (схема v8, идемпотентная миграция): `operation_id`, `kind`, фазы
  `accepted`/`executing`/`preparing_queue`/`recovering`/`confirmed`/`failed`/
  `unknown`, `accepted_revision`/`required_applied_revision`/`result_revision`,
  `outcome`, терминальная безопасная ошибка
  (`code`/`message`/`retryable`/`error_id`/`correlation_id`), `superseded_by`,
  метки времени и `idempotency_key`. Повтор с тем же `operation_id`/
  `Idempotency-Key` возвращает существующую операцию без дубля side effects;
  новая lifecycle-команда помечает предыдущую `superseded_by`; незавершённые
  операции после перезапуска переводятся в `recovering` и сверяются.
- **Поведение:** холодный старт с ещё не готовым Liquidsoap socket/ожиданием
  очереди и задержанный ACK остаются `preparing_queue`
  (`application="pending"`, без терминальной ошибки); восстановление —
  `recovering`; `confirmed` только по наблюдаемому факту (`on_air` с реальным
  текущим треком, `desired=stopped/status=off`, полный ACK целевого источника);
  доказанный отказ lifecycle/движка — `failed` с безопасными
  `error_id`/`correlation_id`; потерянный ответ/таймаут/сеть/Abort — `unknown`
  с последующей сверкой без ложного успеха или ошибки. Ответы мутаций,
  `/station/state`, `/station/status` и SSE отдают `operation_id`, `phase`,
  `active_operation`, `last_operation`, `sync`, `server_time`. Подтверждение
  снимает только ошибки/toast/onboarding своей операции (и связанные с ней
  `engine_last_error`/`_engine_sync_error`), не затрагивая несвязанные ошибки.
  Frontend привязывает ожидание/успех/ошибку к `operation_id` + фазе/снимку, а
  не к одному изменению `state_revision`.
- **Исправления после ревью:**
  - **FIX-STATE `dfa84e3`:** выданы 3 замечания STATE — (1) здоровый повторный
    выбор уже активного источника отвечает `status:"already_active"` с
    собственной request-scoped confirmed no-op операцией (`operation_id`
    запроса, `outcome:"already_active"`, `engine_synced:false`,
    `application:"already_active"`, `error:null`, `state_revision` не меняется),
    не наследуя фазу/ошибку прошлой операции; (2) активные
    `preparing_queue`/`recovering`/`unknown` при `desired=playing` показываются
    как non-final `starting` с `recovering`/`engine_starting` в
    state/status/health/list/public-now-playing вместо терминальной ошибки;
    (3) реальная смена фазы операции инкрементирует `state_revision` (повторное
    чтение — нет); документация приведена к различению `application`:
    `pending` при активной preparing/recovering-операции против `error` только
    для терминального/доказанного отказа.
  - **FIX-UNKNOWN `e021b15`:** frontend больше не перекрывает активную серверную
    операцию `phase=unknown` терминальным/пустым состоянием: все поверхности
    показывают согласованное неокончательное восстановление
    (`starting/recovering`, «Восстанавливается…»/«Эфир восстанавливается…»),
    без «НЕТ ДАННЫХ»/«Состояние неизвестно» и без ложного `on_air`/ошибки.
    Исключения сохранены: клиентский потерянный ответ/таймаут остаётся
    честным `unknown` («Состояние уточняется» + «Обновить») до сверки по
    `operation_id`, а терминальный `failed` показывает одну безопасную
    ошибку+ID без дублей.
- **Gateway/bitrate-исправления после production-приёмки `e021b15`:** причина
  FAIL — gateway перехватывал `/station/start|stop` в обход станционных
  `playback_operations`, что давало ложный fault ~3350 мс и не позволяло
  автоподтверждать потерянный ответ. **`d554bf6`:** operation-aware gateway
  proxy прокидывает `operation_id`/`Idempotency-Key`/`X-Operation-Id` в
  реальные station playback operations, сохраняет guards/maintenance/ACL/CSRF/
  owner-only/fallback/honest 502; effective settings отправляются до proxy.
  **`7551949`:** pre-apply `restart_required` и post-start retry; top-level
  `application`/`engine_sync`/`engine_synced`/`applied_revision`/
  `state_revision`; transient pre-apply 503 переживает ограниченный retry,
  failed start не делает post-retry. **`756ee40`:** успешный bitrate restart
  после 3 последовательных отказов очищает `_engine_failures`/ошибки и
  error-ID, retry-операция не остаётся `failed`, статус не показывает ложный
  `error`/`engine_unavailable`. Документация обновлена в этих коммитах.
- **Остальные поверхности:** Обзор, onboarding, плейлисты, PlayerBar, список
  станций и публичный плеер используют согласованный серверный статус;
  публичный плеер не раскрывает operation id/внутренние ошибки и показывает
  подготовку/восстановление без ложного онлайна.
- **Ключевые файлы:** `backend/app/playback_operations.py`, `app/db.py`,
  `app/schema.sql`, `app/queue_engine.py`, `app/station.py`,
  `app/api_admin.py`, `app/api_public.py`, `app/main.py`, `app/scheduler.py`,
  `app/platform/proxy.py`; `frontend/src/lib/station-lifecycle.tsx`, `api.ts`,
  `apply-result.ts`, `types.ts`, `status.ts`, `playlist-air.ts`,
  `components/Toasts.tsx`, `components/OverviewOnboarding.tsx`,
  `admin/OverviewPage.tsx`, `admin/PlaylistDetailPage.tsx`,
  `admin/AllStationsPage.tsx`; тесты
  `backend/tests/test_polish16_state.py`,
  `frontend/tests/unit/polish16-state.test.ts`,
  `frontend/tests/polish16-state.spec.ts`, `polish16-fix-ui.spec.ts`,
  обновлённый `mock-server.mjs` и точечные ожидания существующих спеков.
- **Evidence:** [`state-audit.md`](polish-16/state-audit.md),
  [`state-implementation.md`](polish-16/state-implementation.md) (исходная
  веточная запись; не обновлялась под `dfa84e3`/`e021b15` — их контракт
  отражён в `fix-unknown-implementation.md`, документации и
  `render-final-3/`), [`fix-unknown-implementation.md`](polish-16/fix-unknown-implementation.md),
  [`fix-ui-implementation.md`](polish-16/fix-ui-implementation.md),
  [`render-final-3/verification-summary.md`](polish-16/render-final-3/verification-summary.md),
  [`render-final-6/verification-summary.md`](polish-16/render-final-6/verification-summary.md)
  и [`render-final-6/gateway-verification.json`](polish-16/render-final-6/gateway-verification.json).

### ACCOUNTS — блокировка, разблокировка и удаление

- **Контракт:** `POST /api/platform/accounts/{id}/block` сохраняет роль,
  `can_create` и назначения `station_admins`, но удаляет все сессии и отзывает
  ожидающие reset-токены (идемпотентно для уже заблокированного);
  `POST /api/platform/accounts/{id}/unblock` возвращает вход без восстановления
  старых сессий/reset-токенов; `DELETE /api/platform/accounts/{id}` окончательно
  удаляет credentials (`password_hash`/`salt`), сессии, reset-токены,
  назначения и idempotency-ключи, отзывает выданные аккаунтом pending
  reset-ссылки/приглашения, отвязывает `stations.create_account_id`, освобождает
  логин и сохраняет технический аудит/историю принятых приглашений; станции,
  музыка, плейлисты и эфир не изменяются. При незавершённом создании станции
  удаление отвечает 409 `account_busy`. Последний активный владелец защищён
  серверной транзакционной проверкой (409 `last_owner` для block/delete/
  демоции); конфликт `revision` — 409 `revision_conflict` с `detail.current`.
  Legacy `revoked_at`-аккаунты становятся заблокированными без автоудаления и
  без выдуманных назначений; идемпотентная миграция/старт очищают только
  остаточные сессии/reset-токены.
- **Payload/UI/немедленный отзыв:** `GET /api/platform/admins` разделяет
  `admins`/`blocked_admins`, отдаёт `owner_count`/`active_count`/
  `blocked_count` и поля `status`, `active`, `blocked`, `blocked_at`,
  `revoked_at` (совместимый алиас), `can_create`, сохранённые станции,
  `revision`, `is_last_owner`. После block/delete доступ немедленно
  отзывается на обоих доменах: проверка сессии при focus/visibility и 401
  очищают локальные onboarding/upload/export-ключи; gateway обрывает «тихие»
  SSE-потоки, проверяет ACL во время тела загрузки и закрывает
  скачивание/экспорт; смена пароля и прямые API отклоняются. В
  «Администраторах» активные учётные записи отделены от компактного
  свёрнутого списка «Заблокированные», действия имеют подтверждения
  последствий (удаление — с вводом логина), последний владелец защищён в UI и
  на сервере, а удалённая строка исчезает без ручного обновления.
- **Ключевые файлы:** `backend/app/platform/accounts.py`,
  `routes_platform.py`, `db.py`, `proxy.py`, `deploy/migrate_v2.py`;
  `frontend/src/admin/AdminsPage.tsx`, `src/lib/api.ts`, `types.ts`,
  `auth.tsx`, `src/styles/network.css`; тесты
  `backend/tests/test_platform_accounts16.py`, обновления
  `test_platform_auth.py`/`proxy.py`/`support.py`,
  `frontend/tests/polish16-accounts.spec.ts`,
  `frontend/tests/unit/network08.test.ts`, mock-server и существующие ACL-спеки.
- **Evidence:** аудит и матрица — [`ui-audit.md`](polish-16/ui-audit.md) §1;
  финальные backend-пробники ACCOUNTS 5/5 — [`render-final-3/backend-probe.json`](polish-16/render-final-3/backend-probe.json).

### TEXT — тексты, ошибки и санитизация + FIX-UI

- **InviteAccept:** удалена строка «Доступ к существующим станциям не
  назначен»; без назначений при `can_create` — «Создайте аккаунт, чтобы
  запустить собственное радио.», при назначениях — «Доступные станции: …»
  (и условно «Можно создавать свои радиостанции»), defensive-вариант без прав —
  «Станции назначит владелец.». Ошибки сессии/валидации сокращены и
  унифицированы.
- **Тексты и ошибки:** сокращены подписи/подсказки админки и onboarding
  (AdminsPage, AccountPasswordDialog, Login/ResetPassword, SettingsPage,
  PlatformPage, RadioRestartDialog, PlaylistDetailPage, Upload/Export/Backups/
  AllStations, ApplyOutcomeNotice, SchedulePage, status.ts, station-lifecycle,
  PlayerBar/BroadcastAction/SourceControl в зоне STATE/TEXT); известные ошибки
  называют короткую конкретную причину, неизвестные показывают «Неизвестная
  ошибка» + `ID: …`; пересказ архитектуры и длинные технические `detail`
  убраны. Backend `error_text.py`/`station.py`/`queue_engine.py`/
  `playback_operations.py`/настройки санитизируют `engine_last_error` и
  sync-ошибки на границе API/хранилища; frontend `error-text.ts`/`api.ts`/
  `upload.ts`/`apply-result.ts`/`service-diagnostics.ts` санитизируют
  сообщения и не выводят произвольные исключения/секреты/трассировки.
  Устранены дубли одной ошибки в inline-блоке и toast (Settings, Platform,
  ANU, Backups, Admins, OwnerEngineControls), onboarding не показывает успех
  вместе с ошибкой.
- **FIX-UI `6959fd4`/`9bd200c`, merge `406eb5c`:** после ревью Overview
  показывает ровно один постоянный inline-блок ошибки с причиной, безопасным
  ID и действием (`BroadcastAction` для broadcast, `SourceControl` для source),
  скрывая дублирующий hero-блок и не повторяя lifecycle-ошибку в toast;
  onboarding показывает только следующий шаг/состояние без текста ошибки/ID;
  добавлены `ID` в `PendingSwitchPanel`/`.playlist-action-error`; новый
  `frontend/tests/polish16-fix-ui.spec.ts` (5 тестов) и обновлённые оракулы
  `polish16-state`, `network08`, `hotfix07-recovery`, `usability14-c-ui`.
- **Ключевые файлы:** `backend/app/error_text.py`, `station.py`,
  `queue_engine.py`, `playback_operations.py`, `api_admin.py`;
  `frontend/src/lib/error-text.ts`, `api.ts`, `upload.ts`, `apply-result.ts`,
  `service-diagnostics.ts`, `status.ts`, `station-lifecycle.tsx`;
  `frontend/src/components/{BroadcastAction,OverviewOnboarding,PendingSwitchPanel}.tsx`;
  `frontend/src/admin/{InviteAcceptPage,AdminsPage,SettingsPage,PlatformPage,OverviewPage,PlaylistDetailPage,PlatformAnuCard,BackupsCard}.tsx`
  и др.; тесты `backend/tests/test_polish16_text.py`, `test_station.py`,
  `frontend/tests/unit/text-errors.test.ts`, `status.test.ts`,
  `api-errors.test.ts`, `frontend/tests/polish16-text.spec.ts`,
  `polish16-fix-ui.spec.ts` и обновлённые оракулы текстов.
- **Evidence:** [`text-implementation.md`](polish-16/text-implementation.md),
  [`text-residual.md`](polish-16/text-residual.md) (остаточные пункты в
  защищённых PLAYERBAR-файлах закрыты интеграцией, отмечено обновлением),
  [`fix-ui-implementation.md`](polish-16/fix-ui-implementation.md); скриншоты
  [`text-invite-1920.png`](polish-16/text-invite-1920.png),
  [`text-invite-1366.png`](polish-16/text-invite-1366.png),
  [`text-invite-390.png`](polish-16/text-invite-390.png),
  [`text-error-1366.png`](polish-16/text-error-1366.png),
  [`text-error-390.png`](polish-16/text-error-390.png).

### PLAYERBAR + AMEND-1 — нижняя панель, tooltip и «Публичный плеер»

- **Геометрия:** `PlayerBar` переведена на симметричную сетку
  `minmax(0,1fr) auto minmax(0,1fr)`; единый блок
  shuffle/repeat/next/play-volume центрирован (offset `0 px` на
  1920/1366/1024) независимо от роли, owner-техблока, длины названия трека,
  статуса станции, раздела и состояния подключения аудио. Адаптив покрывает
  1920/1366/1024/768/390/320 без наложений и горизонтального overflow;
  громкость доступна на всех ширинах; временные состояния вынесены в
  фиксированный слот `aria-live`; постоянная подпись «Локально» удалена.
- **Tooltip/роли:** короткие подписи и `aria-label` («Слушать эфир»,
  «Следующий трек», «Запустить движок», «Остановить движок», «Перезапустить
  движок», «Управление службами») с короткими причинами недоступности;
  последствия перенесены в диалоги подтверждения; owner-only технический блок
  служб сохранён и не виден обычным администраторам; дубль ошибки в диалоге и
  toast устранён.
- **AMEND-1:** дублирующая ссылка «Публичный плеер» удалена из нижней части
  sidebar/mobile-навигации и onboarding; на «Обзоре» остаётся единственная
  нейтральная кнопка (`btn--ghost`) в правой верхней части рядом с действием
  эфира, канонический `/<slug>/` текущей станции с обновлением при
  переключении станции, доступность owner/admin, адаптив
  ПК/планшет/390/320 (touch ≥44 px), сохранение в loading/error-ветках;
  контекстное действие на «Все станции» сохранено.
- **Ключевые файлы:** `frontend/src/admin/PlayerBar.tsx`,
  `OwnerEngineControls.tsx`, `AdminLayout.tsx`, `OverviewPage.tsx`,
  `frontend/src/components/OverviewOnboarding.tsx`,
  `src/styles/layout.css`, `components.css`, `network.css`; тесты
  `frontend/tests/polish16-playerbar.spec.ts` и обновлённые
  `admin13-nav`, `core03`, `core03-live`, `network08`, `onboarding15`,
  `usability14-a`, `usability14-c-ui`, `visual15-ui`.
- **Evidence:** [`playerbar-implementation.md`](polish-16/playerbar-implementation.md)
  и скриншоты до/после в
  [`polish-16/playerbar/`](polish-16/playerbar/) (`before-*`/`after-*` для
  1920, 1366, 390, 320); финальные 72 измерения `max |barOffset| = 0 px` и
  before/after — [`render-final-3/before-after.json`](polish-16/render-final-3/before-after.json).

## Фактические проверки по веткам/предыдущим кандидатам

Проверки ниже относятся к отдельным веткам/предыдущим кандидатам до финального
объединённого прогона на `756ee40`; они сохранены как история и не заменяют
финальную проверку ниже.

| Блок | Проверки на ветке/кандидате |
| --- | --- |
| STATE (`feat/polish16-state`) | Backend `pytest -q`: **1116 passed, 20 skipped** (включая 9 сценариев STATE в `test_polish16_state.py`); frontend `typecheck` clean; `test:unit`: **273 passed** (25 файлов); Playwright: **273 passed**. |
| ACCOUNTS (`feat/polish16-accounts`) | Backend: **1113 passed, 20 skipped**; frontend unit: **267 passed**; Playwright: **269 passed**. |
| PLAYERBAR (`feat/polish16-playerbar`) | frontend unit: **274 passed**; полный Playwright: **281 passed**; геометрия центрального блока: **0 px** во всех сценариях, горизонтальный overflow **0**; скриншоты before/after. |
| TEXT (`feat/polish16-text`) | Backend: **1126 passed, 20 skipped**; frontend unit: **278 passed** (26 файлов); полный Playwright: **282 passed**; `typecheck`/`build` ok; изолированная браузерная проверка InviteAccept/ошибок (1920/1366/390, overflow 0, raw-текст отсутствует) и 5 скриншотов. |
| FIX-UI (`406eb5c`) | `polish16-fix-ui.spec.ts` 5 тестов; полный Playwright **291 passed** (на тот момент); targeted-прогоны и обновлённые оракулы. |
| FIX-STATE (`dfa84e3`) | Backend-регрессии `test_polish16_state.py`/`test_contract_101.py`/`test_corrective_07_station.py`/`test_stability_05_integrity.py` на `e021b15`: **78 passed, 2 warnings**; независимая проверка на `dfa84e3` — **1129 passed, 20 skipped** (render-final-2 выявил active unknown дефект → FIX-UNKNOWN). |
| FIX-UNKNOWN (`e021b15`) | Targeted Playwright 95 passed; полный Playwright **296 passed**; unit **280**; локальная render-проверка `e021b15` PASS; см. финальную таблицу ниже. |
| Gateway/preapply/failures (`d554bf6`, `7551949`, `756ee40`) | Production-приёмка `e021b15` FAIL по gateway operation contract; после исправлений финальный независимый gateway+real station probe **5/5**; backend **1143 passed / 20 skipped**; targeted **75 passed**; см. финальную таблицу `756ee40` ниже. |

- **Интеграция:** STATE `4e4ba9b`, ACCOUNTS `160fb69`, PLAYERBAR `e7477b6`,
  TEXT `2464321`, FIX-UI `406eb5c`, FIX-STATE `dfa84e3`, FIX-UNKNOWN `e021b15`,
  release evidence `82bee85`, gateway fix `d554bf6`, preapply/contract
  `7551949`, failures `756ee40`; отслеживаемое дерево на базе чистое
  (`frontend/node_modules` — предсуществующий untracked симлинк, не
  коммитится). Старые `render-final/` (`406eb5c`), `render-final-2/`
  (`dfa84e3`, FAIL по active unknown), `render-final-3/` (`e021b15`, local PASS,
  visual baseline), `render-final-4/5` и прочие исторические каталоги
  сохранены без изменений.

## Production-приёмка `e021b15` — FAIL и исправления `d554bf6`/`7551949`/`756ee40`

Production-приёмка кандидата `e021b15` выявила **FAIL по gateway operation
contract**: gateway перехватывал `/station/start|stop` в обход станционных
`playback_operations` (команды не получали коррелированную операцию на
станции), из-за чего возникал ложный fault примерно через **3350 мс**, а
потерянный ответ команды не автоподтверждался. Исправления:

- **`d554bf6` (`fix(gateway): proxy product station lifecycle to playback
  operations`):** operation-aware gateway proxy для продуктовых
  `/station/start|stop` передаёт `operation_id`/`Idempotency-Key`/
  `X-Operation-Id` в реальные station playback operations; effective settings
  отправляются до proxy; сохранены guards, maintenance 409, ACL/CSRF,
  owner-only `/restart`, fallback-путь и честные 502.
- **`7551949` (`fix(playback): preserve pre-apply, bitrate restart and sync
  contract`):** pre-apply `restart_required` и post-start retry effective
  settings; top-level `application`/`engine_sync`/`engine_synced`/
  `applied_revision`/`state_revision` в ответах lifecycle; transient
  pre-apply 503×2→200 переживает retry после старта, а failed start не
  выполняет post-retry.
- **`756ee40` (`fix(playback): clear lifecycle failures after bitrate restart
  success`):** успешный bitrate restart после 3 последовательных отказов
  `restart_engine` очищает `_engine_failures`, `engine_last_error` и error-ID;
  retry-операция не остаётся `failed`, status не содержит ложных
  `error`/`engine_unavailable`/`engine_sync_failed`, platform target остаётся
  `playing/running`, вторая станция не затрагивается.
- Guards/maintenance/ACL/CSRF/owner-only/fallback/honest 502 сохранены;
  документация (`PLATFORM`, `PUBLIC_INTERFACES`, `RUNBOOK`, platform README)
  обновлена в этих исправлениях. Финальная проверка `756ee40` — ниже.

## Предыдущая независимая проверка `e021b15` — local PASS (визуальный baseline)

Локальная независимая rendered-проверка `e021b15` (до production-приёмки)
дала **PASS** по UI/active unknown/аккаунтам/визуалу; последующая
production-приёмка выявила gateway-operation-contract FAIL (см. раздел выше),
исправленный в `d554bf6`/`7551949`/`756ee40`. Поскольку frontend-diff
`e021b15..756ee40` пуст, визуальные/Browser Use/геометрические доказательства
этой проверки остаются применимыми к финальному `756ee40` по эквивалентности
(полный Playwright и targeted UI-smoke дополнительно прогнаны на `756ee40`).

Независимый non-authoring executor в `/scratch/vdr-p16-render` (tracked
исходники/тесты не изменялись, коммитов/push/деплоя не было) проверил
`e021b1532c1179862453929609ddd619efdf42c9` на локальном controlled-стенде
(mock API + контролируемый backend с изолированными temp DB и детерминированным
fake engine/systemctl). **Вердикт: PASS.** Полный отчёт и артефакты —
[`render-final-3/verification-summary.md`](polish-16/render-final-3/verification-summary.md);
каталог скопирован в репозиторий и проверен побайтно при копировании
(**67 файлов**, **45 PNG**, 8 024 897 байт / ~7.8 МБ; после удаления 5
хвостовых пробельных байт для `git diff --check` — 8 024 892 байт; summary и
содержимое не переписывались); `rendered-evidence.json`, `backend-probe.json`,
`state-backend-probe.json`, `active-unknown-verify.json`, `before-after.json`,
`browser-use.log`, `logs/` (10 логов), `scripts/` (5 файлов), `shots/` 45 PNG).

### Полные сьюты на `e021b15`

| Проверка | Фактический результат |
| --- | --- |
| Backend `pytest -q` | **1129 passed, 20 skipped**, 4 warnings, exit 0 (450.43s; 20 skip — 18 отсутствие BIND-утилит, 1 root-only, 1 отсутствие `icecast2`). |
| Frontend `npm run typecheck` | exit 0, чисто. |
| Frontend `npm run test:unit` | **26 files, 280 tests passed** (+2 unit active unknown к 278). |
| Frontend `npm run build` | exit 0 (Vite production build; только предсуществующее предупреждение chunk >500 kB). |
| Frontend полный `npx playwright test` | **296 passed (12.0m), 0 failed, 0 skipped**, exit 0; флейков/retry нет; `skip/only/fixme` — 0. Включает `onboarding15` **29**, `polish16-state` **13** (+3 active unknown), `polish16-accounts` 4, `polish16-text` 5, `polish16-playerbar` 4, `polish16-fix-ui` 5, `usability14-a` 10, `usability14-b-ui` 16, `usability14-c-ui` 24, `visual15-ui` 7. |
| Независимые собственные сценарии | **15/15 passed** (`scripts/verify-ui.mjs`, Chromium 1.64.0, mock `127.0.0.1:4399`): последовательные 3 холодных запуска (`preparing_queue` >1200 мс, без ложных ошибок, уникальные `operation_id == Idempotency-Key`), потерянный ответ, таймаут 20 c, потерянный ответ при серверном active unknown, реальный 502 + auto recovery с сохранением чужой source-ошибки, две вкладки/смена станции/409, аккаунты UI (block/unblock/delete, collapsed blocked, last owner, 409, ACL, очистка ключей на focus-пробе), тексты/InviteAccept/санитизация raw error/500 с одним inline-блоком, non-final `preparing_queue`/`recovering`/active `unknown` на Overview/onboarding/PlayerBar/Playlist/AllStations/internal API, терминальный `failed` с одной безопасной ошибкой+ID, `already_active` info-toast без старой ошибки, ревизии/SSE, PlayerBar-матрица, AMEND-1, визуал/удаление трека и станции. |
| STATE backend probe | **4/4 passed** (`scripts/verify-state-backend.py`, `state-backend-probe.json`): `already_active` после failed B — собственный confirmed no-op (`operation_id` запроса, `error=null`, revisions 20→20); `preparing_queue`/`recovering` после grace дают `starting/recovering` на state/status/health/proxy/public без окончательной ошибки, после исчерпания recovery-бюджета — терминальный `error/engine_sync_failed` с безопасным сообщением/`error_id` без raw `boom`, public без ID; персистентная active `unknown` даёт `starting/recovering` на всех endpoint-ах и `present_status`; ревизии фаз `6→7→10`, повторное чтение стабильно, SSE и public `state_revision` совпадают. |
| ACCOUNTS backend probe | **5/5 passed** (`scripts/verify-backend.py`, `backend-probe.json`): block/unblock сохраняют права/назначения, старые cookie/CSRF/reset-токены мертвы; delete чистит credentials/sessions/reset/assignments/idempotency, сохраняет аудит/приглашения/станцию/музыку, освобождает логин; last owner + гонка owner (один успех/один `last_owner`); немедленный отзыв — тихий SSE закрыт за **1.01 s**, download оборван, upload 403 без вызова station backend, password/direct API 401, public now-playing 200; schema parity 15 таблиц, legacy-revoked cleanup идемпотентен, sanitizer 9/9. |
| Browser Use | **9 PNG** `shots/bu-*.png`, реальные CDP-клики 1440×813: приглашение без станций (`can_create`) → регистрация → создание `E02 Эфир`/`e02-radio` → загрузка трека → запуск с задержкой 1800 мс (`starting`/«Запускается…»/«Эфир запускается…» без ошибок/toast) → `on_air`/«Остановить эфир»/«Ваше радио в эфире», одна ссылка «Публичный плеер» `/e02-radio/`, копирование и «Готово»; active unknown smoke — Overview «Эфир восстанавливается…»/«Восстанавливается…»/«ВОССТАНОВЛЕНИЕ»/sidebar «Восстановление», ошибок 0. |
| Before/After | `before-after.json`: before — `05eb133` (3 PNG), after `e021b15` — свежие PNG/метрики; **45 PNG** всего в `shots/`. |

### Проверенные инварианты active `unknown` и исправлений

- **API:** при `desired=playing`, raw `status=error/reason=engine_sync_failed` и
  активной операции `phase=unknown` (`op_verify_unknown`) `/api/admin/station/state`
  и `/station/status` отдают `status=starting`, `reason=recovering`,
  `active_operation.phase=unknown`; summary `/api/admin/stations` и
  `/api/public/stations/vanilla-dream/now-playing` также
  `starting/recovering`.
- **UI согласован:** Overview 1366/390 — pill/hero «Эфир восстанавливается…»,
  eyebrow «ВОССТАНОВЛЕНИЕ ЭФИРА», chip «Восстановление»,
  `data-broadcast-kind=starting`, кнопка «Восстанавливается…» disabled,
  PlayerBar «ВОССТАНОВЛЕНИЕ», sidebar «Восстановление», onboarding «Эфир
  восстанавливается… · Ждём подтверждения эфира от сервера.», нет
  `.broadcast-action__error`/`.np-hero__error`/`.toast--error`, overflow 0;
  Playlist — маркер «Эфир запускается», main «Восстанавливается…» disabled,
  нет error-marker/action-error; AllStations — строка «Восстановление» (не
  «Ошибка»/«В эфире»); Public — «Эфир запускается…» без `op_verify_unknown`/
  `engine_sync_failed`/ID; повторный `/station/state` остаётся non-final
  (`starting/recovering`, active `unknown`), ложный `on_air` не сфабрикован;
  console/page errors 0.
- **Клиентский `unknown` сохранён:** потерянный ответ команды при серверном
  active `unknown` остаётся `unknown`/«Состояние уточняется» + «Обновить»,
  onboarding «Состояние эфира уточняется» (без успеха/ошибки/toast), 1 POST с
  собственным `operation_id`; после серверного подтверждения (`on_air` +
  `confirmed`) переходит в `on_air` без дубля side effect. Таймаут 20 c даёт
  `unknown` → затем подтверждение.
- **Терминальный `failed`:** один безопасный error+ID без дублей и без
  ложного «В эфире»; raw исключения/секреты скрыты; Playlist «Ошибка эфира»,
  PlayerBar/AllStations «Сбой очереди», public «Эфир временно недоступен» без
  ID.
- **`already_active` после failed B:** прямой API + UI — собственная confirmed
  no-op (`operation_id` запроса, `engine_synced=false`,
  `application=already_active`, `outcome=already_active`, `error=null`,
  `state_revision` без изменения), info-toast, старая ошибка B очищена,
  foreign failed-echo игнорируется.

### Визуал, геометрия и регрессии на `e021b15`

- **PlayerBar:** 72 измерения, `max |barOffset| = 0 px` (1920/1366/1024 ×
  owner/admin × разделы × длинный/короткий трек × on_air/stopped/error/active
  unknown + audio connecting/reconnecting); центр 446 px на 1366/1920 и 357 px
  на 1024; адаптив 390/320/landscape 844×390 — overflow 0, без наложений;
  tooltip/роли/owner-only tech block проверены.
- **AMEND-1:** одна нейтральная кнопка «Публичный плеер» в header «Обзора»,
  canonical href и переключение станции, loading/error без дублей, 390/320
  touch 44 px, focus; onboarding-финал без ссылки; в sidebar/nav/mobile 0.
- **Визуальные метрики:** обложка 288×288 и fallback 288×288; contrast
  5.65/12.01/5.65/4.53; Settings top delta 0, один canonical URL,
  clean/dirty/cancel; удаление трека 120→119 и удаление станции через UI
  (PROD-213-01) с очисткой scoped-ключей и сохранением других станций.
- **Fallback/Premium Player:** сценарии 15/15 включают публичный плеер,
  fallback/reserve и состояние active unknown; полный Playwright 296 включает
  существующие `experience12-*`, `origins`, `public04`, `public-player-source`.

## Финальная независимая rendered/gateway проверка `756ee40` — PASS

Независимый non-authoring executor проверил финальный кандидат
**`756ee409479b01050fdfbe69def0f140cacb7baa`** (`main`, VERSION 2.1.4) на
локальном controlled-стенде. **Вердикт: PASS.** Полный отчёт и self-contained
evidence — [`render-final-6/verification-summary.md`](polish-16/render-final-6/verification-summary.md);
каталог скопирован в репозиторий и проверен побайтно при копировании
(**23 файла**, **5 PNG**, 874 659 байт / ~920K на диске, SHA-256 всех файлов
совпал; после удаления 13 хвостовых пробельных байт в двух логах для
`git diff --check` — 874 646 байт, summary/JSON/PNG/скрипты не
переписывались): `gateway-verification.json`, `rendered-evidence.json`,
`ui-smoke.json`, `git-info.txt`, 11 логов в `logs/`, 2 скрипта в `scripts/`,
5 PNG UI smoke в `shots/`.

### Полные сьюты и регрессионное доказательство на `756ee40`

| Проверка | Фактический результат |
| --- | --- |
| Backend `pytest -q` | **1143 passed, 20 skipped**, 4 warnings, exit 0 (446.72s / 7m26s). 20 skip — условия окружения: 18 BIND-утилит, 1 root-only, 1 `icecast2`. |
| Frontend `npm run typecheck` | exit 0, чисто. |
| Frontend `npm run test:unit` | **26 files, 280 tests passed**. |
| Frontend `npm run build` | exit 0 (Vite production build; только предсуществующее предупреждение chunk >500 kB). |
| Frontend полный `npx playwright test` | **296 passed (11.8m), 0 failed, 0 skipped**, exit 0; флейков/retry нет. |
| Целевой backend-прогон изменённых/новых файлов | **75 passed, 2 warnings** in 85.43s, exit 0 (`test_polish16_gateway_lifecycle.py`, `test_usability14_a_backend.py`, `test_usability14_b_deletion.py`, `test_polish16_state.py`). |
| Старый код + новый тест (эмпирически) | `7551949` + новый тест: **1 failed** in 2.21s (retry-операция оставалась failed из-за исчерпанного failure limit); `756ee40` + тот же тест: **1 passed** in 1.12s. Тест входит в полный (1143) и целевой (75) прогоны; существующие тесты не ослаблены. |
| UI smoke | **PASS** (`scripts/ui-smoke.mjs`, `ui-smoke.json`, `logs/ui-smoke.log`), console/page errors 0; 5 PNG просмотрены глазами. |

### Независимый gateway + real station backend probe — 5/5 PASS

Скрипт `scripts/verify-gateway-contract.py`, JSON
[`gateway-verification.json`](polish-16/render-final-6/gateway-verification.json),
stdout `logs/gateway-probe.stdout.log`. Метод: реальное FastAPI
gateway-приложение + реальное FastAPI station backend-приложение через
`httpx.ASGITransport` (не mock/fake station для контрактных проверок; внешние
engine/icecast/systemctl — детерминированные test doubles). **5/5 сценариев
PASS, verdict PASS.**

- **Contract / replay / surfaces / guards:** `POST .../station/start` с телом
  `{operation_id}` + `Idempotency-Key` + `X-Operation-Id` дошёл до реального
  station `/api/admin/station/start` с теми же body/ключами; effective settings
  отправлены до proxy; worker `start_engine`; station DB row создана; platform
  row `playing/running`. Ответ 200: `operation_id=op_probe_start_1`,
  `phase=preparing_queue`, `active_operation`/`last_operation`,
  `state/status=starting`, `desired=playing`, **top-level
  `application="applied"`**, `engine_sync={acknowledged:true,
  application:"applied"}`, `engine_synced=true`, `state_revision=6`,
  `applied_revision=6`, `server_time` — поля внутренне согласованы.
  Replay по `operation_id`/`Idempotency-Key`: 200 с полным набором полей,
  `phase=preparing_queue` (активная preparing_queue-фаза даёт
  `application=pending`/`engine_synced=false`), без новой station row и без
  дубля worker side effect; stop replay — `application="applied"`,
  `engine_synced=true`, `phase=confirmed`, без нового `stop_engine`. Stop во
  время maintenance: 200, `operation_id=op_probe_stop_1`, `phase=confirmed`,
  `state=off`, `desired=stopped`, top-level `application="applied"`,
  `engine_synced=true`, `applied_revision` int, `last_operation` с тем же id,
  worker `stop_engine`, station DB `[op_probe_start_1, op_probe_stop_1]`
  (start `superseded_by` stop), platform `stopped/stopped`, maintenance state
  rewrite сохраняет operation fields. State/status, внутренний station
  `/api/internal/platform/health`, gateway admin health enrichment/AllStations
  содержат operation поля и `state_revision`/`applied_revision`; публичный
  payload/SSE-снимок дают `starting`/`state_revision=6` без утечки внутренних
  `operation_id`. Guards: без CSRF — 403 `csrf_failed` без proxy/push/
  operation; admin без ACL — 403 без side effects; maintenance start
  (legacy/primary) — 409 `maintenance_active`, 0 station requests/worker/
  operations; canonical owner-only `/restart` и `/station/restart` для admin —
  403, trailing slash — 404, 0 proxy/worker; plain primary `/start|stop` без
  operation-полей сохраняют worker-путь; primary body/header-only correlation
  проксируется в playback operation. Недоступный backend: start 502
  `station_unavailable` без worker/ложного успеха; stop fallback worker stop
  200, `station_state_synced=false`,
  `station_state_sync={applied:false,error:"unreachable"}`, platform
  `stopped/stopped`, station operations 0. Достижимый backend: реальные 422
  `invalid_operation_id` (start/stop) и контролируемый 502
  `station_backend_probe_reject` relay без подмены/fallback, 0 worker.
- **Bitrate restart: 3 failures → success и обычные режимы:** initial
  operation-aware start — worker `[("start_engine", target)]`, flag
  отсутствует; ordinary already-playing start без флага — снова ровно
  `start_engine`, без `restart_engine`. Config bitrate 256 у playing-станции:
  `runtime_apply.applied=true`, `restart_required=true`, station
  `_platform_bitrate_restart_required=1`, encoder file `encoder_bitrate = 256`,
  config apply не вызывает worker. Обычный успешный pending bitrate restart:
  ровно один `restart_engine` **только target**, ответ содержит
  operation/application/engine_sync/engine_synced/`state_revision=12`/
  `applied_revision=12`/`phase=preparing_queue`/`desired=playing`, flag
  очищен, platform target `playing/running`, вторая станция не изменилась.
  **3 последовательных отказа:** config bitrate 320 → flag `1`; три операции
  start с `runner.fail_actions={"restart_engine"}` дают 3×502
  `engine_restart_failed`; после каждого отказа flag `1`, `_engine_failures`
  длиной 1→2→3, `engine_last_error` — безопасная фраза «Не удалось
  перезапустить движок. Проверьте службу и журнал.», operation row
  `phase=failed`, `error_code=engine_restart_failed`; runner calls ровно 3×
  `("restart_engine", target)`, вторая станция не тронута. **4-й успешный
  retry:** 200, `operation_id=op_bt_restart_retry`,
  `phase=preparing_queue` (не failed), `desired=playing`,
  `application="applied"`, `engine_sync={acknowledged:true,
  application:"applied"}`, `engine_synced=true`; runner calls = 3 failed +
  1 success; flag отсутствует, `_engine_failures`/`engine_last_error`/
  `_engine_last_error_id`/`_engine_last_error_correlation_id` очищены,
  platform target `playing/running`, `last_lifecycle_error=null`; state
  endpoint `status=starting`/`reason=engine_starting`/`last_error=null`,
  status endpoint `state=starting`/`status=starting`/`reason=engine_starting`/
  `last_error=null`, сериализованные ответы не содержат
  `engine_unavailable`/`engine_sync_failed`; вторая станция не изменилась.
  Остановленная станция с оставшимся flag=1: operation-aware start делает
  обычный `start_engine` (0 `restart_engine`), flag очищен, desired playing,
  вторая станция не тронута.
- **Transient pre-apply и failed start:** реальный backend + транспорт
  503×2→200 на effective settings: start 200 с полным operation-контрактом
  (`op_flaky_start`, `phase=preparing_queue`, `application=applied`,
  `engine_sync` согласован, `engine_synced=true`, `state_revision=6`,
  `applied_revision=6`); на момент ответа ровно **3** effective-settings
  запроса (failed pre-apply + failed retry + успешный retry), station
  `bitrate="256"`, encoder file обновлён,
  `_platform_bitrate_restart_required=1` (честный pending restart после
  позднего apply), worker `start_engine` однократно, operation row не failed;
  следующий operation-aware start делает `restart_engine`, очищает flag,
  platform `playing/running`. Failed start (pre-apply 503 + реальный отказ
  worker `start_engine`): 502 `engine_start_failed`; effective requests = **1**
  (post-retry после failed start не выполнялся), worker `start_engine`
  однократно, station operation `phase=failed`,
  `error_code=engine_start_failed`.

### UI smoke и эквивалентность визуала на `756ee40`

- **Frontend-diff `e021b15..756ee40` пуст.** Поэтому визуальные/Browser Use/
  геометрические доказательства `render-final-3/` применимы к `756ee40` по
  эквивалентности; полный Playwright на `756ee40` также перепрогнан и дал
  **296 passed (11.8m), 0 failed, 0 skipped**. Diff `7551949..756ee40`
  затрагивает только `backend/app/station.py` (+1 строка очистки failures
  после успешного bitrate restart) и backend-тест.
- `scripts/ui-smoke.mjs` / `ui-smoke.json` / `logs/ui-smoke.log`: **PASS**,
  console/page errors 0. `/station/start`: реальный клик отправляет
  `operation_id` и совпадающий `Idempotency-Key`; ответ содержит
  operation_id/phase/active_operation/last_operation/state/status; UI
  переходит в `on_air`/«Остановить эфир», ошибок/toast нет. Active unknown
  1366/390: «Эфир восстанавливается…»/«Восстанавливается…»/
  «ВОССТАНОВЛЕНИЕ»/onboarding «Эфир восстанавливается…», overflow 0, ошибок 0.
  Terminal failed: `kind=fault`, один `.np-hero__error` с безопасным текстом
  и `err_ui_probe_1 / req_ui_probe_1` (по 1 вхождению), ошибок/toast 0,
  «Ваше радио в эфире» нет. `already_active`: `operation_id` запроса
  совпадает с ответом (`status="already_active"`, `phase="confirmed"`,
  `application="already_active"`, `engine_synced=false`, `error=null`,
  `outcome="already_active"`), info-toast «Плейлист уже является источником
  эфира», без playlist-action/toast ошибок. 5 PNG в `shots/` просмотрены
  глазами: состояния согласованы, overflow 0, console/page errors 0.
- **Наблюдения:** replay start на активной `preparing_queue` возвращает
  `application=pending`/`engine_synced=false`, тогда как первичный cold-start
  ACK был `applied/true`; оба ответа внутренне согласованы, поля полные,
  дубля side effect нет. Публичный SSE по контракту безопасности не раскрывает
  внутренние operation fields; передаёт non-final status/state_revision,
  совпадающие с state; operation fields доступны в state/status/internal
  health/AllStations.

## Production-приёмка `756ee40` на VPS — PASS

Независимый non-authoring recheck на реальном production VPS подтвердил
deployed **`756ee409479b01050fdfbe69def0f140cacb7baa`** (`VERSION` 2.1.4):
**вердикт PASS**. Полный отчёт —
[`production-recheck/production-live-2.1.4-recheck.md`](polish-16/production-recheck/production-live-2.1.4-recheck.md)
и [`production-recheck/prod-2.1.4-recheck-results.json`](polish-16/production-recheck/prod-2.1.4-recheck-results.json),
28 PNG, 14 скриптов в `scripts/` и 10 санитизированных логов `logs/` (54
файла, 5 215 957 байт). Историческая production-приёмка `e021b15` (FAIL по
gateway operation contract) сохранена без изменений в
[`production-final/production-live-2.1.4.md`](polish-16/production-final/production-live-2.1.4.md)
(37 файлов, 6 214 484 байт: отчёт, `prod-2.1.4-results.json`, 35 PNG).

- **Deployed identity/assets:** `/opt/vanilla-dream-radio/current` →
  `releases/756ee409479b01050fdfbe69def0f140cacb7baa`, Git HEAD релиза
  совпадает, `VERSION` 2.1.4. На обоих доменах совпадают ассеты: HTML sha256
  `2b406bd496cca5aa0752c5f3601be2d8e8ec0a67e4aa9d786ace3720b8f656c6`,
  CSS `index-BglHV_ro.css` sha256
  `3a9f874f3b9033dc838771ee9c62e5bec4083a4d7dd812d606f2ffd136d88ed7`,
  JS `index-CwULI3Sm.js` sha256
  `c75183818ce60a61b85402b7792c46526f8b6e08a3b77e1bd88924e9ff7b4644`.
  sha256 `routes_admin.py`/`proxy.py`/`station.py` (также `api_admin.py`/
  `playback_operations.py`) совпали с release `756ee40`. Все сервисы
  `active`; Adminbot `/healthz` 200; DNS-регистрация `not_due`; legacy- и
  internal-маршруты на обоих доменах возвращают 404. Adminbot и
  Caddy/DNS/сертификаты не изменялись. Vanilla Dream: 140
  треков, 2 плейлиста, schema 8, history 8900 → 8907; PIDs API
  `599164`/backend `599156`/Liquidsoap `535065`/Icecast `3009603` за recheck
  не менялись (Liquidsoap Vanilla не перезапускался).
- **Реальный gateway contract (2 полных UI-цикла):**
  `p16r-s1-4ca5b8` (`st_2452ee2ab4f6`) и `p16r-s2-4ca5b8`
  (`st_93152ed49b29`): приглашение → регистрация → станция → загрузка MP3 →
  холодный старт → `ffmpeg` PCM. `POST /station/start|stop` отвечает HTTP 200
  с top-level `operation_id` (совпадает с `Idempotency-Key`), `phase`,
  `active_operation`/`last_operation`, `application`, `engine_sync`,
  `engine_synced`, `applied_revision`, `state_revision`, `state/status`,
  `desired`; `GET /station/state` в ходе старта возвращает `operation_id` и
  non-final фазы; в station DB `playback_operations` — строки
  `start/confirmed/on_air` и `stop/confirmed/stopped`, рестарт получает новый
  `operation_id`; `ffmpeg` primary/reserve по **352800/352800 байт** в обоих
  циклах; UI показывает «Запускается…» без ложного fault/error, 0
  console/page errors; stop подтверждён как `off`.
- **Потерянный ответ:** abort start `op_85a885ec37e94ab8ae3c09b3`, 1 попадание
  маршрута; UI `starting` → `unknown`/«Состояние уточняется» → автоматически
  `on_air`; 1 строка операции `start/confirmed/on_air`; 1 worker side effect
  (`start_engine`, journal count 1, PID `0 → 607877`); звук 352800/352800; без
  дубля и ошибок.
- **Bitrate 128→192:** `PUT /config` с `runtime_apply.restart_required=true`,
  flag=1; operation-aware start HTTP 200 с operation-полями; ровно один
  `restart_engine` temp-станции (PID `611568 → 612055`); флаг очищен; temp
  Icecast `bitrate=192`, `ffprobe` 192000, `ffmpeg` 352800; Vanilla (PID
  `535065`, звук 128) и вторая temp-станция не затронуты.
- **Реальный отказ temp-движка:** остановлен Liquidsoap только
  `st_2452ee2ab4f6` → state `error/engine_unavailable` через 285 мс, UI
  `fault → starting → on_air`, автовосстановление через 8899 мс, ошибки/toast
  очищены, звук 352800/352800; Vanilla/temp2/backend PIDs не изменились.
- **Аккаунты:** «Активных: 5 · Заблокировано: 1» → «4 · 2», свёрнутый список
  заблокированных; отзыв старых сессий (`me` `authenticated=false`, прямые API
  401), вход заблокированного 401, unblock без восстановления старой сессии,
  delete без reload, логин освобождён, станция/музыка/эфир сохранены,
  повторное приглашение тем же логином принято; last-owner UI disabled и API
  409 `last_owner`, 409 `revision_conflict`, 422 `revision_required`, 403 ACL.
- **Удаление станции из Настроек:** `p16r-s2-4ca5b8` — preview, подтверждение
  именем, переход `/admin/all-stations`, toast, без terminal-экрана и reload;
  scoped-ключи очищены; state/public/MP3 → 404; `/srv`, `/etc`, units,
  пользователь/группа, mount удалены; другие станции продолжают звучать.
- **Тексты/визуал:** `InviteAccept` и ошибки корректны, без raw-текста и
  дублей. PlayerBar: смещение `.pb-center` **0 px**, overflow **0** на
  1920/1366/1024/390/320/844×390, `.pb-engine` 1 у owner / 0 у admin, подписи
  «Локально» нет; обложка 288×288/fallback; контраст label 12.01 / URL 5.65;
  Settings Δ0; AMEND-1 — ровно одна нейтральная `btn--ghost` «Публичный
  плеер» в header справа от кнопки эфира, canonical href переключается, 0 в
  sidebar/mobile/station-selector/onboarding, mobile 44 px/focus 2 px/overflow
  0.
- **Оба домена и публичный плеер:** player/`/origins.json` 200; M3U/PLS
  содержат origin-специфичный MP3; `ffmpeg` 352800/`ffprobe` 128000; healthy
  primary без reserve-banner; primary metadata 503 → metadata на reserve и
  реальное reserve-аудио (`currentTime` 0.258 → 6.761 с и далее 9.043 с при
  возврате primary, тот же src, `paused=false`, 1 `<audio>`) без разрыва.
- **Очистка и паритет:** temp-станции/аккаунты, 5 temp-приглашений, 3
  `slug_history` и лишние сессии удалены; platform DB паритетна baseline
  (accounts 4, stations 1 `vanilla-dream` rev 4, station_admins 1, invitations
  6, sessions 2, slug_history 3, idempotency_keys 4, disk_reservations 0,
  platform_operations 0, platform_settings 17); audit сохранён и вырос 155 →
  189 (max id 174 → 208); backup platform DB `quick_check ok` (создан и
  удалён); temp-ресурсы отсутствуют; PIDs/данные Vanilla без изменений;
  `/tmp/opencode/p16-prod-recheck/` удалена; секреты в evidence не сохранены.
- **Ограничения:** transient pre-apply retry на production не инжектировался
  (покрыт backend/controlled-тестами); перед чистым замером станция возвращена
  с 192 на 128 kb/s; в журнале `admin_bot` отмечены внешние stop/start
  события (не команды recheck), Adminbot оставался active/healthy, его PID
  изменился вне действий recheck; матрица PlayerBar для
  stopped/error/audio на production исчерпывающе не переснималась (покрыта
  `render-final-3`). Hosted CI `ca7dba2` — run `49810092169` (все 5 jobs
  success); для `756ee40` отмечен единичный remote Playwright flake при
  локальных 296/296. Hosted CI финального evidence-коммита подтверждается
  после push; тег `v2.1.4` публикуется на deployed `756ee40` после этого
  evidence-коммита.

## Visual-quality и visual_scope

- Для пользовательских поверхностей 2.1.4 применены обязательные правила
  `unslop-ui` и `visual-quality`; зарегистрированный визуальный объём
  (`visual_scope`):
  - **ACCOUNTS:** `AdminsPage` — активные/компактный свёрнутый список
    заблокированных, действия block/unblock/delete и confirm-диалоги,
    мобильный 390/overflow; ошибки показываются один раз.
  - **TEXT:** `InviteAcceptPage` на 1920×1080/1366×768/390×844 (overflow 0,
    запрещённой строки нет, console/page errors 0); страница настроек с сырым
    `last_error` на 1366/390 (overflow 0, сырой секрет отсутствует, показаны
    безопасная ошибка и ID); Overview single inline error блок — скриншоты
    `text-invite-*.png`, `text-error-*.png`, `render-final-3/shots/after-*`.
  - **PLAYERBAR:** реальный Chromium-рендер, offset центра 0 px (72 измерения)
    и overflow 0 на 1920/1366/1024/390/320; состояния owner/admin, трек
    длинный/короткий, on_air/stopped/error/active unknown/audio
    connecting/reconnecting, AllStations; скриншоты `playerbar/before-*`,
    `playerbar/after-*`, `render-final-3/shots/after-playerbar-*`.
  - **AMEND-1:** отсутствие дубля «Публичный плеер» в sidebar/mobile/
    onboarding, одна нейтральная кнопка в заголовке «Обзора» у owner/admin,
    канонический href при переключении станций, адаптив ПК/планшет/390/320,
    focus/touch; скриншоты `after-overview-public-link-*`,
    `after-overview-*`.
  - **Active unknown / loading/error/empty:** Overview 1366/390, Playlist,
    AllStations, public, Browser Use smoke; `after-unknown-*`,
    `after-nonfinal-*`, `after-terminal-failed-1366`,
    `bu-09-active-unknown.png`; состояния loading/empty/error в
    `render-final-3/shots/` и полном Playwright.
- Финальная независимая rendered/gateway-проверка на `756ee40` выполнена и
  **PASS**: frontend-diff `e021b15..756ee40` пуст, поэтому визуальные/
  Browser Use/геометрические доказательства `render-final-3/` (45 PNG)
  применимы по эквивалентности; дополнительный UI smoke на `756ee40` — 5 PNG
  и `ui-smoke.json` в [`render-final-6/`](polish-16/render-final-6/), полный
  Playwright 296 passed. Отчёты —
  [`render-final-6/verification-summary.md`](polish-16/render-final-6/verification-summary.md)
  и [`render-final-3/verification-summary.md`](polish-16/render-final-3/verification-summary.md).

## Ограничения

- **Production 2.1.4 (`756ee40`) развёрнут и принят с PASS** (см. «Production-приёмка
  `756ee40` на VPS — PASS»); production-приёмка `e021b15` ранее дала FAIL по
  gateway operation contract (исправлено в `d554bf6`/`7551949`/`756ee40`,
  историческое evidence сохранено в `production-final/`). На production
  transient pre-apply retry не инжектировался (покрыт backend/controlled-
  тестами), а матрица PlayerBar для stopped/error/audio не переснималась
  исчерпывающе (покрыта `render-final-3`).
- **Hosted CI:** подтверждён run `49810092169` на `ca7dba2` (все 5 jobs
  success); для `756ee40` отмечен единичный remote Playwright flake при
  локальных 296/296. Hosted CI финального evidence-коммита подтверждается
  после push; ID запуска не выдумывается.
- **Стенд проверки:** независимая rendered/gateway проверка `756ee40`
  выполнена на локальном controlled ASGI runtime (реальные FastAPI gateway +
  station apps, изолированные temp DB, детерминированные fake
  engine/icecast/systemctl) и mock API для UI smoke; production-путь реально
  подтверждён отдельным live recheck на VPS с настоящим Liquidsoap/аудио и
  обоими доменами (см. раздел production-приёмки выше).
- **Onboarding-предпочтение:** хранится только в `localStorage` браузера
  (scope по аккаунту и неизменяемому station ID), не синхронизируется между
  устройствами и не является источником прав или состояния эфира.
- **200% zoom:** проверен эквивалентом CSS viewport 683×384 при DPR 2 (не
  отдельным браузерным zoom-профилем).
- **Frontend UI evidence reused by equivalence:** frontend-diff
  `e021b15..756ee40` пуст, поэтому визуальные/Browser Use/геометрические
  PASS-доказательства `render-final-3/` применяются к `756ee40` по
  эквивалентности; полный Browser Use критический путь на `756ee40` не
  перезапускался (frontend/тесты/mock не менялись), но полный Playwright
  (296) и 5-скриншотный UI smoke на `756ee40` выполнены.
- **Неблокирующие наблюдения:** (1) в панели «Службы станции» один и тот же
  sanitized ID станционной ошибки отображается в строках Backend/Liquidsoap и
  футере панели (3 вхождения внутри одного блока, без toast/hero-дубля);
  (2) `already_active` показывает info-toast (не ошибка); (3) replay start на
  активной `preparing_queue` возвращает `application=pending`/
  `engine_synced=false`, тогда как первичный cold-start ACK был `applied/true`
  — оба ответа внутренне согласованы, полные и без дубля side effect;
  (4) публичный SSE по контракту безопасности не раскрывает operation fields,
  передавая non-final `starting`/`state_revision`.
- **Ограничения инструментов:** Browser Use `clipboard.readText()` →
  `NotAllowedError` (запись подтверждена UI-статусом, точное значение ссылки
  проверено Playwright), а `upload_file` в mock импортировал 2 копии трека
  (Playwright `setInputFiles` — ровно 1); это ограничения инструмента, не
  дефекты продукта.
- **Секреты:** в evidence/документации нет паролей, токенов, cookies,
  приватных production-логов, конфигов, ключей и authorization-заголовков;
  production/VPS/Adminbot/DNS/harness не затрагивались. В скриптах
  `render-final-3/scripts/` и `render-final-6/scripts/` присутствуют только
  синтетические тестовые фикстуры (mock-cookie/тестовые пароли/fake tokens),
  не production-секреты.
- **Исторические evidence:** старые `render-final/`, `render-final-2/`,
  `render-final-3/` (визуальный baseline `e021b15`), `render-final-4/`,
  `render-final-5/`, веточные `state/text/playerbar/fix-*` сохранены без
  удаления и переписывания; `render-final-6/` — финальное локальное evidence
  `756ee40`, `production-recheck/` — production PASS-evidence `756ee40`,
  `production-final/` — историческое production FAIL-evidence `e021b15`.
  `state-implementation.md` остаётся веточной записью с прежними числами
  (1116/20, unit 273, Playwright 273), финальные числа (`756ee40`) — в этом
  файле, `render-final-6/` и `production-recheck/`.

## Следующие шаги

1. Опубликовать/смержить этот evidence-коммит и подтвердить hosted CI
   финального evidence-коммита после push (ID указать после проверки).
2. Опубликовать тег `v2.1.4` на deployed `756ee40` (после публикации
   evidence-коммита).
3. Production deploy/live recheck 2.1.4 (`756ee40`) и очистка временных
   ресурсов выполнены — см. «Production-приёмка `756ee40` на VPS — PASS».
