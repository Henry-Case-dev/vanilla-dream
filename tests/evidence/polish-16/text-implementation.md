# POLISH-16 TEXT: реализация текстов и ошибок (2.1.4)

- Worktree: `/scratch/vdr-p16-text`, ветка `feat/polish16-text`.
- База: `main` `e4c9274` (STATE + ACCOUNTS + аудиты), `VERSION` 2.1.3.
- Секреты/production/VPS/Adminbot/DNS/harness не затрагивались; код и тесты
  только в этой ветке, без push/merge.
- Новые тесты и полный прогон: см. «Проверки» ниже.

## 1. InviteAcceptPage

Изменения в `frontend/src/admin/InviteAcceptPage.tsx`:

- Удалена строка «Доступ к существующим станциям не назначен».
- `details.stations.length > 0`: «Доступные станции: A, B»; при `canCreate`
  дополнительно «Можно создавать свои радиостанции».
- `stations.length === 0 && canCreate`: «Создайте аккаунт, чтобы запустить
  собственное радио.» (без второй дублирующей строки).
- `stations.length === 0 && !canCreate` (defensive): «Станции назначит
  владелец.».
- Короткие ошибки сессии: «Аккаунт создан. Не удалось проверить сессию —
  проверьте подключение.» / «Аккаунт создан, но сессия не открылась. Войдите с
  новым логином.».
- Убрана дублирующая ветка `invalidReason`, revoked-текст сокращён до
  «Приглашение отозвано.».
- Валидация унифицирована: «Введите логин», «Минимум 8 символов», «Пароли не
  совпадают»; ошибки `invalid_username`/`ApiError` проходят через
  `safeErrorText`.
- Логика приглашения, `auth.refresh()`/сессий, `primeAccountOnboarding`,
  ACL/network vs `authenticated:false`, ошибок и STATE не менялась; принятие
  приглашения без станций с `can_create` по-прежнему ведёт в
  `/admin/all-stations` с onboarding.

## 2. Тексты админки/onboarding (ограниченная ревизия)

Применены пункты `tests/evidence/polish-16/ui-audit.md` §2.2:

- `AdminsPage.tsx`: «Администраторы, приглашения и сброс паролей»;
  «Одноразовая ссылка для входа.»; «Сможет создавать свои радиостанции»;
  диалог смены пароля — короткие описания ссылки/старого пароля; «После смены
  пароля все сессии будут завершены.»; «ссылки сброса пароля» вместо
  «reset-токены» в удалении; подтверждения block/unblock/delete сохраняют
  смысл и фразы, проверяемые ACCOUNTS-тестами.
- `AccountPasswordDialog.tsx`, `LoginPage.tsx`, `ResetPasswordPage.tsx` —
  короткие подсказки/ошибки валидации, без пересказа хранения хеша на сервере.
- `SettingsPage.tsx`: «Службы станции», «Название для метаданных потока»,
  «История показывается в часовом поясе слушателя»; статус неприменённых
  настроек «Сохранено, но не применено на станции».
- `PlatformPage.tsx`: «Настройки платформы, службы и обслуживание»; «Общие
  службы и перезапуск платформы»; подсказки кнопки перезапуска «Перезапуск уже
  выполняется»/«Перезапустить платформу»; «Сервер: … · Движок: …» с
  человеческими подписями состояний; «Фактическое использование сервера»;
  резерв «Единый резерв для всех станций. Не допускает заполнения диска.».
- `RadioRestartDialog.tsx` и `platform-ops.tsx`: короткие фазы
  «Переподключение…», «Проверяем службы…», «Перезапуск завершён. Службы
  отвечают.»; диалог без пересказа архитектуры (gateway/provision
  worker/Adminbot/VPS), только последствия для станций и служб.
- `RadioRestartDialog.tsx`: убраны «gateway», «provision worker», «Adminbot»,
  «Caddy», «DNS/BIND», «VPS» из пользовательских фраз; сохранено
  предупреждение о коротком перерыве и сохранении остановленного эфира.
- `PlaylistDetailPage.tsx`: короткие tooltip «Остановить эфир», «Играть
  следующим», «Скачать плейлист», «Перемешать остаток», «Сменить повтор»;
  короткие maintenance-hints.
- `UploadDialog.tsx`, `ExportDialog.tsx`, `BackupsCard.tsx`,
  `AllStationsPage.tsx`: сокращены длинные пояснения/подсказки
  («Совпадения по содержимому или тегам…», «Можно закрыть диалог — экспорт
  продолжится.», «Число треков недоступно»); предупреждения о последствиях
  остаются в confirm-диалогах.
- `status.ts`: короткие `detail`: «Эфир остановлен. Запустите его, когда будете
  готовы.», «Станция на обслуживании. Эфир вернётся после восстановления
  служб.», «Движок не отвечает. Проверьте службу.», «Движок не принял
  очередь.», «Эфир не подтвердил запуск трека.», «Нет данных о слушателях.»,
  «Нет доступной музыки для эфира.».
- `station-lifecycle.tsx`/`PlaylistDetailPage.tsx`: короткие maintenance-hints,
  «Доступ к станции отозван.».
- `ApplyOutcomeNotice.tsx`: «Сохранено, но не применено на станции»,
  «Настройки применены не на всех станциях (X из Y)», «Настройки не
  применены: ни одна станция не получила изменения», короткое «Повторите
  применение.».
- `SchedulePage.tsx`: stale-сообщение «Состояние устарело. Обновлено —
  повторите действие.» без склейки с причиной.
- `OwnerEngineControls.tsx`, `PlayerBar.tsx`, `AdminLayout.tsx`,
  `OverviewPage.tsx`, `OverviewOnboarding.tsx`, `styles/*` — не редактировались
  (зона PLAYERBAR); остаточные пункты и зависимые тесты перечислены в
  `tests/evidence/polish-16/text-residual.md`.

## 3. Санитизация и единый источник ошибок

Backend (граница API/хранилища):

- Новый `backend/app/error_text.py`: `sanitize_user_error` отбрасывает
  traceback/exception/stdout/stderr/systemctl/пути/управляющие символы и
  слишком длинные технические строки; `sanitize_log_detail` — только для
  защищённого лога.
- `station.py`: `_record_lifecycle_failure` всегда сохраняет короткую
  причину по действию (`Не удалось запустить/остановить/перезапустить
  движок…`) и отдельные `_engine_last_error_id`/`correlation_id`; сырой
  `systemctl` stdout/stderr/`str(exc)` пишется только в `LOGGER.warning`.
  `_log_lifecycle_failure` больше не складывает raw output в событие.
  `status()`, `services()`, `_record_failure` санитизируют
  `engine_last_error` (в т.ч. legacy-значения из БД). `services().detail` для
  станционных служб заменён на «Состояние службы» вместо `systemctl is-active`.
- `api_admin.py`: `/api/admin/settings` (GET/PUT) отдаёт санитизированный
  `engine_last_error`.
- `queue_engine.py`: исключение `sync_report` логируется только по типу, в
  sync-ответ пишется код `engine_unavailable` вместо `str(exc)`.
- `playback_operations.py`: `safe_message` и `serialize` санитизируют
  сохранённые/переданные сообщения ошибок; неизвестный код/сырой текст даёт
  безопасный fallback, диагностические id сохраняются.

Frontend:

- `frontend/src/lib/error-text.ts`: `safeErrorText`/`unknownErrorText`.
  `api.ts::errorMessage` больше не возвращает произвольный `Error.message`:
  неизвестные исключения — «Неизвестная ошибка» (+ console.warn для
  диагностики), `PayloadError` — «Неизвестная ошибка», `ApiError` — короткое
  сообщение + `(ID: …)`.
- `api.ts::toApiError` и `upload.ts::buildUploadError` санитизируют
  `detail.message`/`detail`-строку от бэкенда (даже если сервер или mock
  прислали сырой текст).
- `api.ts::normalizeSettings/normalizeServices/normalizeStationRuntimeStatus`
  и `apply-result.ts::normalizeOperationError` санитизируют `lastError`.
- `service-diagnostics.ts`, `SettingsPage.tsx`, `station-lifecycle.tsx`
  санитизируют `last_error`/runtime error перед показом; `diagnosticIds`
  (error_id/correlation_id) остаются видимыми кратно (`ID: …`).
- `ApplyOutcomeNotice.tsx::applyErrorText`: известные коды — короткая
  русская причина; неизвестный код/сырой технический текст — «Не удалось
  применить настройки» + отдельный ID; короткое человеческое сообщение
  `ApiError` сохраняется.
- `BroadcastAction.tsx`/`SourceControl.tsx`: короткие title/aria и компактные
  `ID: …` при ошибке; `PlaylistDetailPage`/`InviteAcceptPage` —
  соответствующие короткие подсказки/ошибки.

## 4. Устранение дублей ошибок

- `SettingsPage.tsx`: persistent-причина остаётся в `ApplyOutcomeNotice`
  внутри карточки; убраны дублирующие error-toast при сохранении и
  повторном применении (`retryCardApply`/`retryAnyStationApply`). Success-toast
  сохранены.
- `PlatformPage.tsx`: ошибки/частичное применение показываются один раз в
  `ApplyOutcomeNotice`/`retryError`; убраны дублирующие error/info outcome
  toast в `DefaultsCard`. `retry`-ошибка и ошибка сохранения остаются inline.
- `PlatformAnuCard.tsx`: `actionError`/`lastError` показываются один раз;
  дублирующие outcome-toast убраны; `data.lastError` маппится через
  `failureMessage` (без сырой строки).
- `BackupsCard.tsx`: `actionError`/`actionNotice` остаются единственным
  inline-источником, дублирующие error-toast удалены (delete/restore/
  отложенное удаление/cancel); `item.error` проходит `safeErrorText`.
- `AdminsPage.tsx`: ошибки действий/приглашений/сброса показываются inline
  (`actionError`/`rowError`/`resetError`) без дублирующего toast (ACCOUNTS
  поведение и тексты действий сохранены).
- `OverviewOnboarding`/`OverviewPage`/`OwnerEngineControls` дубли ошибок
  остаются в protected-файлах и перечислены в `text-residual.md` для
  интеграции PLAYERBAR/STATE.

## 5. Тесты

Новые/обновлённые:

- Backend `backend/tests/test_polish16_text.py` (4 теста): сырой stderr
  lifecycle не попадает в `engine_last_error`/ответ, id сохраняются; legacy
  raw `engine_last_error` санитизируется в `/station/status`, `/services`,
  `/settings`; исключение `sync_report` не утекает; `safe_message`/
  `sanitize_user_error` отбрасывают traceback/path/длинные строки.
- Backend `tests/test_station.py`: оракул local lifecycle failure обновлён на
  короткую причину + отсутствие `boom` + наличие `error_id`.
- Frontend unit `tests/unit/text-errors.test.ts` (4 теста): sanitize/known
  apply codes/errorMessage/describeService.
- Frontend unit `tests/unit/status.test.ts` и `api-errors.test.ts` обновлены
  под новые короткие причины и запрет arbitrary exception message.
- Playwright `frontend/tests/polish16-text.spec.ts` (5 тестов): InviteAccept
  (назначения+can_create / только can_create / defensive без прав),
  сохранность принятия приглашения без станций, санитизация raw
  last_error/500, отсутствие raw исключений/секретов, отсутствие дубля
  alert+toast, тексты платформы/настроек/админов, onboarding не показывает
  успех при ошибке и показывает ID у действия.
- Обновлены оракулы текстов в существующих Playwright-спеках:
  `network08` (InviteAccept, пароли, revoked), `onboarding15` (сессионные
  сообщения), `usability14-a` (диалог перезапуска платформы),
  `usability14-b-ui` (raw `permission denied` теперь не выводится),
  `usability14-c-ui` (заголовки ApplyOutcomeNotice, удалённый toast,
  schedule stale-текст), `public04`/`dns09-web-fixes` (короткий `detail`
  остановленного эфира). Проверки не ослаблены: добавлены negative
  assertions на отсутствие raw/секретов и сохранность ID/поведения.

## 6. Проверки (фактические)

- Backend: `cd backend && /workspace/vanilla-dream/.venv/bin/python -m pytest -q` → **1126 passed, 20 skipped, 4 warnings in 555.26s**.
- Frontend: `npm run typecheck` → **ok** (tsc --noEmit).
- Frontend: `npm run test:unit` → **26 test files, 278 tests passed**.
- Frontend: `npm run build` → **ok** (Vite build; `dist` удалён после проверок).
- Frontend full Playwright: запуск `cd frontend && npx playwright test` →
  **282 passed (11.6m)**, exit 0 (включая новые `polish16-text.spec.ts`,
  существующие ACCOUNTS/STATE/ONBOARDING-15/USABILITY-14/visual15 и
  обновлённые оракулы текстов).
- Изолированная браузерная проверка текстов (Playwright/Chromium, mock-server
  на отдельном loopback-порту, без production): InviteAccept
  (1920×1080/1366×768/390×844) — `overflow=0` на всех размерах, запрещённой
  строки нет, console/page errors 0; страница настроек с сырым
  `last_error` (1366/390) — `overflow=0`, `RAW_SECRET` в DOM отсутствует,
  показаны «Ошибка: Неизвестная ошибка» и ID `err_visual_text /
  req_visual_text`, console/page errors 0. Скриншоты:
  `tests/evidence/polish-16/text-invite-1920.png`,
  `text-invite-1366.png`, `text-invite-390.png`,
  `text-error-1366.png`, `text-error-390.png`.

## 7. Остаточные пункты

- Protected PLAYERBAR-файлы и зависимые тесты: см.
  `tests/evidence/polish-16/text-residual.md` (PlayerBar tooltip/«Локально»,
  OwnerEngineControls tooltip/дубль dialog+toast, AdminLayout sidebar
  «Публичный плеер», OverviewPage/OverviewOnboarding дубль ошибки и CTA).
- Backend `engine_lifecycle.LocalEngineLifecycle.detail`/raw transport detail
  остаётся только для защищённого лога (в API/хранилище не попадает).
- `frontend/node_modules` — предсуществующая симлинк-ссылка worktree, не
  добавлялась в коммит.
