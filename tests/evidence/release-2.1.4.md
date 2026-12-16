# Release 2.1.4 — согласованность запуска, управление аккаунтами и эргономика

- **Статус:** релиз подготовлен как version/docs-кандидат в ветке
  `release/polish16`; production-развёртывание 2.1.4, тег `v2.1.4` и live-приёмка
  **ещё впереди**. Финальные объединённые проверки, hosted CI, независимый
  render/review и реальные повторные прохождения на интегрированном кандидате
  **ещё не выполнены** (см. «Ограничения» и «Следующие шаги»).
- **Утверждённое ТЗ:**
  [`plans/VD-RADIO-POLISH-16.md`](../../plans/VD-RADIO-POLISH-16.md), включая
  дополнение **AMEND-1** (единственная кнопка «Публичный плеер» в заголовке
  «Обзора»). Аудиты и контракты:
  [`state-audit.md`](polish-16/state-audit.md),
  [`ui-audit.md`](polish-16/ui-audit.md).
- **Код-кандидат:** база `main` `5f69d86` (`merge: integrate POLISH-16 TEXT`),
  включающая `P1 STATE` `4e4ba9b`, `P1 ACCOUNTS` `160fb69`, `P2 PLAYERBAR`
  `e7477b6` и `P2 TEXT` `2464321`. Release-коммит с синхронной версией `2.1.4`
  и документацией будет поверх этой базы; его SHA назначается самим коммитом и
  здесь не выдумывается.
- **Версия `2.1.4`:** синхронно в `VERSION`, `backend/app/__init__.py`,
  `frontend/package.json` и корневых `version` в `frontend/package-lock.json`
  (зависимости `check-error`/`ms` не менялись). Актуальные упоминания версии
  обновлены в README/docs/backend platform README/docstrings deploy;
  исторические `tests/evidence/**` (включая `release-2.1.3.md` и
  `polish-16/**`), запись 2.1.3 в `CHANGELOG.md` и планы не изменялись.
- **Документация:** [README](../../README.md), [CHANGELOG](../../CHANGELOG.md),
  [PLATFORM](../../docs/PLATFORM.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [ARCHITECTURE](../../docs/ARCHITECTURE.md),
  [RUNBOOK](../../docs/RUNBOOK.md), [DEVELOPMENT](../../docs/DEVELOPMENT.md),
  [backend platform README](../../backend/app/platform/README.md).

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
  не к одному изменению `state_revision`; Обзор, onboarding, плейлисты,
  PlayerBar, список станций и публичный плеер согласованы, публичный плеер не
  раскрывает внутренние ошибки/ID.
- **Ключевые файлы:** `backend/app/playback_operations.py`, `app/db.py`,
  `app/schema.sql`, `app/queue_engine.py`, `app/station.py`,
  `app/api_admin.py`, `app/api_public.py`, `app/platform/proxy.py`;
  `frontend/src/lib/station-lifecycle.tsx`, `api.ts`, `apply-result.ts`,
  `types.ts`, `status.ts`, `playlist-air.ts`, `components/Toasts.tsx`,
  `components/OverviewOnboarding.tsx`, `admin/AllStationsPage.tsx`; тесты
  `backend/tests/test_polish16_state.py`,
  `frontend/tests/unit/polish16-state.test.ts`,
  `frontend/tests/polish16-state.spec.ts`, mock-server и точечные ожидания
  существующих спеков.
- **Evidence:** [`state-audit.md`](polish-16/state-audit.md),
  [`state-implementation.md`](polish-16/state-implementation.md).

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
- **Evidence:** аудит и матрица — [`ui-audit.md`](polish-16/ui-audit.md) §1.

### TEXT — тексты, ошибки и санитизация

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
- **Ключевые файлы:** `backend/app/error_text.py`, `station.py`,
  `queue_engine.py`, `playback_operations.py`, `api_admin.py`;
  `frontend/src/lib/error-text.ts`, `api.ts`, `upload.ts`, `apply-result.ts`,
  `service-diagnostics.ts`, `status.ts`; `frontend/src/admin/InviteAcceptPage.tsx`,
  `AdminsPage.tsx`, `SettingsPage.tsx`, `PlatformPage.tsx`, `PlatformAnuCard.tsx`,
  `BackupsCard.tsx`, `ApplyOutcomeNotice.tsx`, `RadioRestartDialog.tsx` и др.;
  тесты `backend/tests/test_polish16_text.py`, `test_station.py`,
  `frontend/tests/unit/text-errors.test.ts`, `status.test.ts`,
  `api-errors.test.ts`, `frontend/tests/polish16-text.spec.ts` и обновлённые
  оракулы текстов.
- **Evidence:** [`text-implementation.md`](polish-16/text-implementation.md),
  остаточные пункты в защищённых PLAYERBAR-файлах —
  [`text-residual.md`](polish-16/text-residual.md) (закрыты интеграцией
  PLAYERBAR); скриншоты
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
  1920, 1366, 390, 320).

## Фактические проверки по веткам/предыдущим кандидатам

Проверки ниже относятся к соответствующим веткам/кандидатам до финального
объединённого прогона на базе `5f69d86` + release-коммит.

| Блок | Проверки (фактические) |
| --- | --- |
| STATE (`feat/polish16-state`) | Backend `pytest -q`: **1116 passed, 20 skipped** (включая 9 сценариев STATE в `test_polish16_state.py`); frontend `typecheck` clean; `test:unit`: **273 passed** (25 файлов); Playwright: **273 passed**. |
| ACCOUNTS (`feat/polish16-accounts`) | Backend: **1113 passed, 20 skipped**; frontend unit: **267 passed**; Playwright: **269 passed**. |
| PLAYERBAR (`feat/polish16-playerbar`) | frontend unit: **274 passed**; полный Playwright: **281 passed**; геометрия центрального блока: **0 px** во всех сценариях, горизонтальный overflow **0**; скриншоты before/after. |
| TEXT (`feat/polish16-text`) | Backend: **1126 passed, 20 skipped**; frontend unit: **278 passed** (26 файлов); полный Playwright: **282 passed**; `typecheck`/`build` ok; изолированная браузерная проверка InviteAccept/ошибок (1920/1366/390, overflow 0, raw-текст отсутствует) и 5 скриншотов. |

- **Интеграция:** ветки включены в `main`/кандидат слияниями (STATE `4e4ba9b`,
  ACCOUNTS `160fb69`, PLAYERBAR `e7477b6`, TEXT `2464321`), база
  `5f69d86`; отслеживаемое дерево на базе чистое (`frontend/node_modules` —
  предсуществующий untracked симлинк, не коммитится). Этот release-коммит
  меняет только версию/документацию/evidence.
- **Финальный объединённый прогон, CI и приёмка ещё предстоят:** проверки
  выше выполнены на ветках/предыдущих кандидатах; единый прогон backend +
  typecheck/unit/build + полный Playwright на интегрированном release-
  кандидате, hosted CI, независимый render/review, production deploy/tag
  `v2.1.4` и реальные повторные прохождения пути «приглашение → регистрация →
  создание → загрузка трека → запуск эфира» (и аккаунтов/PlayerBar/текстов)
  ещё не выполнены и не заявляются пройденными.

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
    безопасная ошибка и ID) — скриншоты `text-invite-*.png`,
    `text-error-*.png`.
  - **PLAYERBAR:** реальный Chromium-рендер, offset центра 0 px и overflow 0
    на 1920/1366/1024/390/320; состояния owner/admin, трек длинный/короткий,
    on_air/stopped/error/audio connecting/reconnecting, AllStations;
    скриншоты `playerbar/before-*`/`after-*`.
  - **AMEND-1:** отсутствие дубля «Публичный плеер» в sidebar/mobile/
    onboarding, одна нейтральная кнопка в заголовке «Обзора» у owner/admin,
    канонический href при переключении станций, адаптив ПК/планшет/390/320,
    focus/touch.
- Финальная независимая визуальная проверка (включая Browser Use/Playwright
  на объединённом кандидате) ещё предстоит; здесь приведены фактические
  evidence веток и скриншоты.

## Ограничения

- **Production 2.1.4 ещё не развёрнут и не принят:** deploy, тег `v2.1.4`,
  live-проверка обоих доменов, реального звука и повторных сценариев впереди;
  проверки веток/кандидатов не являются production-приёмкой.
- **Финальные проверки не пройдены:** объединённый прогон на release-кандидате,
  hosted CI, независимый render/review и подтверждение отсутствия регрессий
  после слияния веток ещё требуют выполнения.
- **Onboarding-предпочтение:** хранится только в `localStorage` браузера
  (scope по аккаунту и неизменяемому station ID), не синхронизируется между
  устройствами и не является источником прав или состояния эфира.
- **Секреты:** в evidence/документации нет паролей, токенов, cookies,
  приватных production-логов, конфигов или ключей; production/VPS/Adminbot/DNS/
  harness не затрагивались.
- **Остаточные пункты:** `text-residual.md` перечислял пункты в защищённых
  PLAYERBAR-файлах; они закрыты интеграцией PLAYERBAR, но подлежат проверке в
  финальном объединённом прогоне. Некоторые скриншоты/текстовые отчёты веток
  ссылаются на локальные рабочие директории исполнителей и сохранены как
  исторические evidence без переписывания.

## Следующие шаги

1. Выполнить финальные объединённые проверки на интегрированном кандидате:
   backend `pytest`, frontend `typecheck`/`test:unit`/`build`, полный
   Playwright, проверить чистоту git и отсутствие секретов.
2. Провести hosted CI и независимый render/review (включая Browser Use) на
   кандидате; закрыть любые материальные замечания.
3. Выполнить production deploy 2.1.4 и live-приёмку: реальные повторные
   прохождения «приглашение → регистрация → создание станции → загрузка одного
   трека → запуск эфира» (холодные запуски, остановка/повтор, отказы/таймауты),
   block/unblock/delete и немедленный отзыв на обоих доменах, визуальные и
   текстовые проверки; затем опубликовать тег `v2.1.4` на принятом коммите.
4. Сохранить финальные candidate-bound evidence и обновить статус acceptance
   без включения секретов.
