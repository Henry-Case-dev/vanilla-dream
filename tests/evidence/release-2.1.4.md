# Release 2.1.4 — согласованность запуска, управление аккаунтами и эргономика

- **Статус:** финальный код-кандидат **`e021b1532c1179862453929609ddd619efdf42c9`**
  (`main`, `VERSION` 2.1.4) прошёл финальную независимую rendered-проверку
  **PASS** (см. «Финальная независимая проверка `e021b15`» и
  [`render-final-3/verification-summary.md`](polish-16/render-final-3/verification-summary.md)).
  Production deploy/live 2.1.4, тег `v2.1.4` и реальные production-прохождения
  **ещё впереди** (будут добавлены финальным delivery evidence). Hosted CI на
  `e021b15`/финальном main evidence-коммите проверяется после push; ID запуска
  здесь не выдумывается.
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
  `406eb5c`), **FIX-STATE** `dfa84e3`, **FIX-UNKNOWN** `e021b15` (финальный
  кандидат).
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
  production-логи в evidence не включены; финальный каталог
  `render-final-3/` скопирован из независимого executor и проверен побайтно
  (67 файлов, 45 PNG, 8 024 897 байт / ~7.8 МБ; SHA-256 всех файлов совпал).
  Для чистого `git diff --cached --check` удалены только 5 хвостовых
  пробельных байт в двух текстовых артефактах (`logs/playwright-full.log:1`
  и 4 строки `scripts/mock-server-4399.diff`); итог 8 024 892 байт, JSON/PNG/
  скрипты/summary не переписывались. Скан на явные токены/пароли/cookie/
  authorization/key не нашёл production-секретов — только синтетические
  тестовые фикстуры в скриптах.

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
  [`render-final-3/verification-summary.md`](polish-16/render-final-3/verification-summary.md).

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
объединённого прогона на `e021b15`; они сохранены как история и не заменяют
финальную проверку ниже.

| Блок | Проверки на ветке/кандидате |
| --- | --- |
| STATE (`feat/polish16-state`) | Backend `pytest -q`: **1116 passed, 20 skipped** (включая 9 сценариев STATE в `test_polish16_state.py`); frontend `typecheck` clean; `test:unit`: **273 passed** (25 файлов); Playwright: **273 passed**. |
| ACCOUNTS (`feat/polish16-accounts`) | Backend: **1113 passed, 20 skipped**; frontend unit: **267 passed**; Playwright: **269 passed**. |
| PLAYERBAR (`feat/polish16-playerbar`) | frontend unit: **274 passed**; полный Playwright: **281 passed**; геометрия центрального блока: **0 px** во всех сценариях, горизонтальный overflow **0**; скриншоты before/after. |
| TEXT (`feat/polish16-text`) | Backend: **1126 passed, 20 skipped**; frontend unit: **278 passed** (26 файлов); полный Playwright: **282 passed**; `typecheck`/`build` ok; изолированная браузерная проверка InviteAccept/ошибок (1920/1366/390, overflow 0, raw-текст отсутствует) и 5 скриншотов. |
| FIX-UI (`406eb5c`) | `polish16-fix-ui.spec.ts` 5 тестов; полный Playwright **291 passed** (на тот момент); targeted-прогоны и обновлённые оракулы. |
| FIX-STATE (`dfa84e3`) | Backend-регрессии `test_polish16_state.py`/`test_contract_101.py`/`test_corrective_07_station.py`/`test_stability_05_integrity.py` на `e021b15`: **78 passed, 2 warnings**; независимая проверка на `dfa84e3` — **1129 passed, 20 skipped** (render-final-2 выявил active unknown дефект → FIX-UNKNOWN). |
| FIX-UNKNOWN (`e021b15`) | Targeted Playwright 95 passed; полный Playwright **296 passed**; unit **280**; см. финальную таблицу ниже. |

- **Интеграция:** STATE `4e4ba9b`, ACCOUNTS `160fb69`, PLAYERBAR `e7477b6`,
  TEXT `2464321`, FIX-UI `406eb5c`, FIX-STATE `dfa84e3`, FIX-UNKNOWN `e021b15`;
  отслеживаемое дерево на базе чистое (`frontend/node_modules` —
  предсуществующий untracked симлинк, не коммитится). Старые
  `render-final/` (`406eb5c`) и `render-final-2/` (`dfa84e3`, FAIL по active
  unknown) и прочие исторические каталоги сохранены без изменений.

## Финальная независимая проверка `e021b15` — PASS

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
- Финальная независимая rendered-проверка (Chromium/Playwright + Browser Use)
  на `e021b15` выполнена и **PASS**; доказательства — 45 PNG и отчёты
  [`render-final-3/`](polish-16/render-final-3/).

## Ограничения

- **Production 2.1.4 ещё не развёрнут и не принят:** deploy, тег `v2.1.4`,
  live-проверка обоих доменов, реального Liquidsoap/аудио и повторных
  production-прохождений пути «приглашение → регистрация → создание станции →
  загрузка одного трека → запуск эфира» (холодные запуски, остановка/повтор,
  отказы/таймауты, отзыв доступа) впереди; финальный PASS относится к
  локальному controlled-стенду/mock, а не к production.
- **Hosted CI ещё не подтверждён:** запуск на `e021b15`/финальном main
  evidence-коммите проверяется после push; ID запуска не выдумывается и здесь
  не указан. Реальный Liquidsoap/аудио в этом контейнере недоступен.
- **Стенд проверки:** controlled mock API + контролируемый backend
  (изолированные temp DB + детерминированный fake engine/systemctl); реальный
  Liquidsoap, Icecast и оба публичных домена не проверялись.
- **Onboarding-предпочтение:** хранится только в `localStorage` браузера
  (scope по аккаунту и неизменяемому station ID), не синхронизируется между
  устройствами и не является источником прав или состояния эфира.
- **200% zoom:** проверен эквивалентом CSS viewport 683×384 при DPR 2 (не
  отдельным браузерным zoom-профилем).
- **Неблокирующие наблюдения:** (1) в панели «Службы станции» один и тот же
  sanitized ID станционной ошибки отображается в строках Backend/Liquidsoap и
  футере панели (3 вхождения внутри одного блока, без toast/hero-дубля);
  (2) `already_active` показывает info-toast (наблюдение, не ошибка).
- **Ограничения инструментов:** Browser Use `clipboard.readText()` →
  `NotAllowedError` (запись подтверждена UI-статусом, точное значение ссылки
  проверено Playwright), а `upload_file` в mock импортировал 2 копии трека
  (Playwright `setInputFiles` — ровно 1); это ограничения инструмента, не
  дефекты продукта.
- **Секреты:** в evidence/документации нет паролей, токенов, cookies,
  приватных production-логов, конфигов, ключей и authorization-заголовков;
  production/VPS/Adminbot/DNS/harness не затрагивались. В скриптах
  `render-final-3/scripts/` присутствуют только синтетические тестовые
  фикстуры (mock-cookie/тестовые пароли), не production-секреты.
- **Исторические evidence:** старые `render-final/`, `render-final-2/`,
  веточные `state/text/playerbar/fix-*` и скриншоты сохранены без удаления и
  переписывания; `state-implementation.md` остаётся веточной записью с
  прежними числами (1116/20, unit 273, Playwright 273), финальные числа —
  в этом файле и `render-final-3/`.

## Следующие шаги

1. Опубликовать ветку/интеграцию и подтвердить hosted CI на `e021b15` и
   финальном main/evidence-коммите (указать фактический run ID после проверки).
2. Выполнить production deploy 2.1.4 по runbook и live-приёмку на реальном
   VPS/обоих доменах: реальный звук, повторные холодные запуски/остановки/
   восстановление, отказы/таймауты/потерянный ответ, block/unblock/delete и
   немедленный отзыв на обоих доменах, PlayerBar/AMEND-1/тексты/визуал.
3. Только после фактической приёмки опубликовать тег `v2.1.4` на принятом
   deployed-коммите и добавить финальное delivery evidence с реальными
   production-результатами (без секретов).
