# Changelog

## 2.1.4 — согласованность запуска, управление аккаунтами и эргономика

- **Согласованность запуска (STATE).** Команды эфира коррелируются durable-записью `playback_operations` (аддитивная схема station DB v8) с `operation_id`, `kind`, фазами `accepted`/`executing`/`preparing_queue`/`recovering`/`confirmed`/`failed`/`unknown`, ревизиями `accepted_revision`/`required_applied_revision`/`result_revision`, `superseded_by` и терминальной безопасной ошибкой (`code`/`message`/`retryable`/`error_id`/`correlation_id`). Холодный старт с ещё недоступным сокетом Liquidsoap/неподтверждённой очередью остаётся `preparing_queue` (`application="pending"`, без терминальной ошибки и ложного `status=error`), восстановление — `recovering`, `confirmed` выставляется только по наблюдаемому серверному факту (`on_air` с реальным текущим треком или `desired=stopped/status=off`, для переключения — целевой источник и полный ACK), доказанный отказ lifecycle/движка — `failed`, а таймаут/сеть/потерянный ответ/Abort → `unknown` с повторной сверкой по `operation_id`, без ложной ошибки и без подмены желаемым `playing`. Ответы `/station/start|stop|restart|skip`, playlist `play|restart`, `/station/state`, `/station/status` и связанные поля содержат `operation_id`, `phase`, `active_operation`, `last_operation`, `sync`, `server_time`; повтор с тем же `operation_id`/`Idempotency-Key` возвращает существующую операцию без дубля side effects, новая lifecycle-команда помечает предыдущую `superseded_by`, а незавершённые операции после перезапуска backend переводятся в `recovering` и сверяются. Подтверждение снимает только ошибки/toast/onboarding относящейся операции (и связанные с ней `engine_last_error`/`_engine_sync_error`), не трогая несвязанные актуальные ошибки; `state_revision` само по себе больше не подтверждает операцию и не завершает её ошибкой. Обзор, onboarding, плейлисты, PlayerBar, список станций и публичный плеер используют согласованный серверный статус; публичный плеер не раскрывает внутренние ошибки/идентификаторы и показывает подготовку запуска без ложного онлайна. После ревью (`dfa84e3`, `e021b15`): повторный выбор уже активного источника возвращает собственную confirmed no-op операцию `already_active` без наследования чужой ошибки; активные `preparing_queue`/`recovering`/`unknown` отображаются как неокончательное `starting/recovering` в state/health/списке/публичном плеере, включая active server `unknown` согласованно на всех админ-поверхностях, при сохранении честного клиентского `unknown` («Состояние уточняется»/«Обновить») после потери ответа/таймаута и единственной безопасной ошибки+ID при терминальном `failed`; смена фазы операции инкрементирует `state_revision`, а `application` остаётся `pending`, пока активная операция не терминальна. После production-приёмки `e021b15` (FAIL по gateway operation contract: gateway перехватывал `/station/start|stop` в обход станционных `playback_operations` → ложный fault ~3350 мс и отсутствие автоподтверждения потерянного ответа) исправления `d554bf6`/`7551949`/`756ee40`: operation-aware gateway proxy передаёт correlation в реальные station playback operations; effective settings pre-apply с `restart_required` и ограниченным post-start retry; top-level `application`/`engine_sync`/`engine_synced`/`applied_revision`/`state_revision`; успешный bitrate restart после 3 последовательных отказов очищает `_engine_failures`/ошибки/error-ID, retry-операция не остаётся failed, статус не показывает ложный `error`/`engine_unavailable`; guards/maintenance/ACL/CSRF/owner-only/fallback/honest 502 сохранены, документация обновлена.
- **Управление аккаунтами (ACCOUNTS).** Блокировка и окончательное удаление разделены: `POST /api/platform/accounts/{id}/block` сохраняет роль, `can_create` и назначения станций, но удаляет все сессии и отзывает ожидающие reset-ссылки; `POST /api/platform/accounts/{id}/unblock` возвращает вход без восстановления старых сессий и reset-токенов; `DELETE /api/platform/accounts/{id}` освобождает логин для нового приглашения, удаляет credentials, сессии, reset-токены, назначения и idempotency-ключи, отзывает выданные этим аккаунтом ожидающие reset-ссылки и pending-приглашения, отвязывает `create_account_id` и сохраняет технический аудит/историю принятых приглашений. Удаление/блокировка не трогают станции, музыку, плейлисты и эфир; при незавершённом создании станции удаление отвечает 409 `account_busy`. Последний активный владелец защищён серверной проверкой в транзакции (409 `last_owner` для block/delete/демоции), конфликт ревизий — 409 `revision_conflict` с `detail.current`. Существующие legacy-revoked аккаунты становятся заблокированными без автоудаления и без выдуманных назначений; идемпотентная миграция/старт добивают только остатки сессий/reset-токенов. Блокировка/удаление немедленно отзывают доступ из открытых вкладок на обоих доменах (проверка сессии при focus/visibility и очистка локальных onboarding/upload/export-ключей), обрывают «тихий» SSE и потоковые ответы, прерывают загрузку в полёте до фиксации нового трека, закрывают экспорт, смену пароля и прямые API-запросы. `GET /api/platform/admins` отдаёт раздельно `admins` и `blocked_admins` с `status`, `blocked`, `blocked_at`, совместимым `revoked_at`, сохранёнными станциями, `revision`, `is_last_owner`, а также `owner_count`/`active_count`/`blocked_count`; UI показывает активных отдельно от компактного свёрнутого списка заблокированных, подтверждения последствий, действия «Заблокировать доступ»/«Разблокировать доступ»/«Удалить аккаунт» и убирает удалённую строку без ручного обновления.
- **Тексты и ошибки (TEXT).** Из приглашения убрана строка «Доступ к существующим станциям не назначен»: без назначений при `can_create` показывается краткое приглашение создать собственное радио, при назначениях — названия доступных станций (и отдельная строка о праве создавать). Проведена ограниченная ревизия текстов админки/onboarding: короткие подписи и ошибки с конкретной причиной, неизвестные — с диагностическим `ID`, без пересказа архитектуры и произвольных внутренних исключений/секретов/трассировок. Backend-санитизация на границе API/хранилища (`error_text`, `station`, `queue_engine`, `playback_operations`, настройки) и frontend-санитизация (`safeErrorText`, `errorMessage`/`ApiError`, upload, нормализация настроек/статусов) не пропускают сырой технический текст; дубли одной ошибки в inline-блоке и toast устранены (остаётся один источник), onboarding не показывает успех одновременно с ошибкой. После ревью (`406eb5c`): Overview показывает одну постоянную inline-ошибку с причиной, безопасным ID и действием (`BroadcastAction`/`SourceControl`), без дублей в hero/onboarding/toast.
- **Нижняя панель, tooltip и «Публичный плеер» (PLAYERBAR + AMEND-1).** PlayerBar использует симметричную сетку `minmax(0,1fr) auto minmax(0,1fr)`: центр блока управления (перемешивание, повтор, следующий трек, локальное прослушивание, громкость) совпадает с центром панели (0 px) независимо от роли, owner-техблока, длины названия трека, статуса станции, раздела и состояния аудиопотока; адаптив проверен на 1920/1366/1024/390/320 без наложений и горизонтального скролла, громкость доступна на всех ширинах, временные состояния вынесены в фиксированный `aria-live`-слот. Постоянная подпись «Локально» удалена; tooltip/`aria-label` сокращены до названий действий и коротких причин («Слушать эфир», «Следующий трек», «Запустить движок», «Остановить движок», «Перезапустить движок», «Управление службами»), последствия перенесены в диалоги подтверждения, технический блок остаётся только у владельца. Дублирующая кнопка «Публичный плеер» удалена из нижней части sidebar/mobile-навигации и onboarding; на «Обзоре» остаётся единственная нейтральная кнопка в правой верхней части рядом с действием эфира, ведущая на канонический `/<slug>/` текущей станции и обновляющая ссылку при переключении станции, с доступностью для owner/admin и адаптивом ПК/планшет/390/320.
- **Границы 2.1.4.** Реализация подготовлена в ветках STATE/ACCOUNTS/PLAYERBAR/TEXT и объединена в кандидате; production 2.1.4 развёрнут на `756ee40`, независимый live recheck — **PASS** (реальный gateway contract на двух полных UI-циклах и рестарте, потерянный ответ с авто-подтверждением без дубля side effect, переход битрейта 128→192 с ровно одним `restart_engine`, реальный отказ движка с автовосстановлением, block/unblock/delete и немедленный отзыв сессий, удаление станции из Настроек без reload, PlayerBar/AMEND-1/тексты/визуал, оба домена и reserve-аудио без разрыва, очистка temp-ресурсов и паритет platform DB; Adminbot/DNS и Vanilla Liquidsoap PID 535065 не тронуты). Onboarding-предпочтение остаётся браузерным `localStorage` (не синхронизируется между устройствами). Локальная независимая проверка `e021b15` (backend 1129/20, unit 280, Playwright 296, независимые сценарии 15/15, backend-пробники 4/4 и 5/5, Browser Use 9 PNG) была PASS по UI, но production-приёмка `e021b15` дала FAIL по gateway operation contract (историческое evidence — `production-final/`), исправленный в `d554bf6`/`7551949`/`756ee40`. Финальная независимая rendered/gateway проверка кандидата `756ee40` — PASS: backend 1143 passed/20 skipped, unit 280, полный Playwright 296 passed/0 failed/skipped, независимый gateway+real station probe 5/5 (operation fields/replay/idempotency; 3 failed restart_engine → 4-й успешный retry очищает flag/failures/error-ID; transient pre-apply 503×2→200 retry; failed start no retry; guards/fallback/honest 502), UI smoke PASS; frontend-diff `e021b15..756ee40` пуст, поэтому визуальные доказательства `render-final-3` применяются по эквивалентности. Hosted CI `ca7dba2` — run `49810092169` (все 5 jobs success); для `756ee40` отмечен единичный remote Playwright flake при локальных 296/296. Тег `v2.1.4` публикуется на deployed `756ee40` после этого evidence-коммита; hosted CI финального evidence-коммита подтверждается после push. Секреты и приватные production-данные в evidence не включены.
- Версия 2.1.4; фактические проверки, контракты и ограничения — в [`tests/evidence/release-2.1.4.md`](tests/evidence/release-2.1.4.md) и [`tests/evidence/polish-16/`](tests/evidence/polish-16/).

## 2.1.3 — первый эфир и спокойная эргономика админки

- **Первый эфир (FLOW).** Приглашённый администратор без станций и с правом создания проходит компактный путь в обычной панели: принятие приглашения использует проверенную сессию и серверные назначения/права (`auth/me`), честные пустые состояния при отсутствии доступа и без навязывания создания при наличии назначенной станции; диалог создания открывается один раз, шаг можно закрыть крестиком без создания станции, ручного курса для существующих станций и администраторов нет. Единый обработчик завершения создания во всех точках входа выбирает созданную станцию по возвращённому id/slug, ведёт в её медиатеку и один раз открывает штатную загрузку по `?upload=1` (идемпотентный replay и поздний ответ не переключают станцию, соседние вкладки сохраняют свой выбор). Медиатека различает пустоту («Добавьте музыку», одна кнопка и drag-and-drop), фильтр без совпадений, загрузку, ошибку и неизвестный счётчик; следующий шаг появляется только после подтверждённого сервером активного трека, а не байтов, XHR, дубликата/507 или pending. CTA ведёт на Обзор с системным плейлистом «Вся медиатека» для новой станции; эфир не запускается автоматически и не перезаписывает ручной выбор источника/режима/расписания. Явный старт идёт через общий lifecycle с «Эфир запускается…», честной ошибкой и подтверждённым `on_air`; финальный экран предлагает публичный плеер в новой вкладке, копирование канонического MP3 (только после успешного clipboard API, с ручной альтернативой) и «Готово»/крестик. Skip/completed хранится в `localStorage` по аккаунту и устойчивому station ID (не по slug): переименование сохраняет состояние, удаление очищает (включая удаление из Настроек). Явный «Первый запуск» в пустом состоянии возобновляет сопровождаемый путь для skipped/completed аккаунта или станции и штатную загрузку новой станции; владелец и опытные администраторы не получают авто-курс для новых/назначенных станций (новая станция владельца открывает медиатеку с разовой загрузкой без блока курса). На «Все станции» остаётся одна primary-кнопка «Создать радио». При принятии приглашения сбой связи показывает честный повтор проверки, а отсутствие сессии — отдельное сообщение и вход без бесконечного retry.
- **PROD-213-01.** Удаление станции из Настроек и «Все станции» завершается централизованно по подтверждённому сервером DELETE, не завися от размонтирования страницы/диалога. Пока DELETE в полёте или открыт его error/retry-диалог, контекст удаляемой станции (slug/station ID/имя/фаза/ошибка) закреплён: промежуточные 404 `station_not_found` (SSE, polling, state) и отсутствие станции в `auth.stations`/скрытый tombstone (`deleting=1`) после `delete_incomplete`/tombstone не размонтируют Настройки и диалог и не показывают «Станция не найдена или удалена». DELETE станции ограничен клиентским таймаутом/AbortController (120 с): при зависании показывается честная ошибка, busy сбрасывается, onboarding/session не очищаются; повтор после timeout/tombstone перечитывает preview/подтверждение/свежую revision и обрабатывает 404 уже удалённой станции, а закрытие диалога при скрытой/удалённой станции ведёт на `/admin/all-stations` без ложного успеха и без ложной очистки. После подтверждённого успеха очищаются scoped onboarding key по устойчивому station ID и `vd.admin.station`, обновляется список станций, показывается «Радио удалено» и выполняется replace-переход на `/admin/all-stations`. Mock-server приведён к production-семантике (tombstone скрыт из списка и обычных endpoints, но доступен для delete-preview/повторного DELETE; режимы incomplete/tombstone/error/timeout/timeout_finish/409/404), добавлены Playwright-регрессии Settings incomplete/tombstone, параллельного 404, timeout с повтором и серверным завершением после abort, 400/422/network и unit-тесты таймаута и pin.
- **Спокойная админка (VISUAL).** Calm UI поверх FLOW: обложка Обзора сохранена 288×288 на 1920/1366 (на узких экранах квадратная адаптация, fallback из логотипа/цвета без прыжков геометрии); hero упорядочен (трек/артист, альбом, прогресс и время, статус/битрейт, компактные «Далее» и подтверждённые источник/начало), три KPI собраны в одну поверхность без иконок-карточек, очередь и ссылки выровнены 60/40 с читаемым временем и доступными без hover действиями, primary-ссылка отделена от строк-разделителей (подсказка primary-ссылки читается с контрастом ≥4.5:1 по WCAG AA на тонированной поверхности). В Настройках выровнены верхние кромки и сбалансированы колонки («Вещание» + «Расписание» справа), один canonical preview адреса с копированием, «Меняется в черновике…»/битрейт/предупреждение о перезапуске показаны контекстно, чистое состояние — одна недоступная «Сохранить» без дублирующих «Отмена»/«Нет изменений», при изменении — активные «Сохранить»/«Отмена» и «Есть изменения», явный switch видимости с пояснением, admin без лишнего single-tab strip. Точечно доведены медиатека (bulk-панель не сдвигает таблицу), расписание (4 различимых состояния выключено/включено × нет правил/есть правила; сохранённые правила видны при выключенном расписании с единственной primary-кнопкой включения и secondary «Добавить»), плейлисты и нижний dock (owner-only движок не виден admin), reduced-motion/focus/touch (включая «Первый запуск» ≥24/44 px) и мобильная раскладка 320 без overflow.
- **Границы 2.1.3.** Backend, engine/lifecycle, ACL и DNS не менялись относительно 2.1.2; изменения frontend-only, публичные API/маршруты и контракты USABILITY-14/Premium Player сохранены. Onboarding-предпочтение — браузерное `localStorage` (не синхронизируется между устройствами, не источник прав и состояния эфира); отмена клиентом после полного тела запроса не отменяет уже принятый серверный импорт, а UI не показывает оптимистичный успех/следующий шаг до подтверждения сервером. Добавлены unit- и Playwright-проверки FLOW/VISUAL и расширен mock без изменения существующих контролов.
- Версия 2.1.3; фактические проверки, метрики до/после, скриншоты и ограничения — в [`tests/evidence/release-2.1.3.md`](tests/evidence/release-2.1.3.md) и [`tests/evidence/onboarding-15/`](tests/evidence/onboarding-15/).

## 2.1.2 — управление эфиром, достоверное удаление и согласованные контракты

### Эфир, службы и восстановление платформы (A)
- Продуктовый эфир отделён от owner-only служб: обычный администратор станции запускает/останавливает эфир и выбирает источник, но не видит и не вызывает системный блок «Движок/Службы» (его нет в DOM и запросах); все admin restart-маршруты (`/restart`, legacy `/station/restart`, проксируемые алиасы) закрыты для не-owner (403), engine/service/global recovery — только owner + CSRF на сервере.
- Owner-only `POST /api/platform/stations/{station_id}/services/{start|stop|restart}` с durable maintenance: техническая остановка переводит выбранную станцию в `maintenance` (публично и в админке `off`, не on-air, автоматический запуск заблокирован) с сохранением намерения; явный owner start/restart выходит из обслуживания и возвращает эфир только при `desired=playing` и непустой библиотеке.
- Глобальный перезапуск радиоплатформы (gateway, provision worker, Icecast, станции; без Adminbot/Caddy/DNS/ОС) через устойчивый root systemd oneshot `vanilla-dream-radio-platform-recovery@<operation_id>.service`: durable `platform_operations`, ответ 202 с `operation_id` до side effects, идемпотентность/`reused`, статус/шаги/reconciliation, сохранение desired state и остановленных/пустых/обслуживаемых станций.
- Продуктовый `stop` согласует состояние station DB и очереди (desired stopped, очистка current playback/queue/sync), завершает отложенный purge; pending switch можно отменить отдельным действием с revision и 409 `stale_state`, не прерывая текущий поток.
- UI: яркая контекстная кнопка «Запустить/Остановить эфир» в заголовке Обзора (зелёная/красная, состояния запуска/остановки/неисправности/неизвестности/отзыва доступа), единый lifecycle store, контекстные действия и отмена переключения в плейлистах/источнике, owner-only блок «Движок/Службы» в PlayerBar и карточке «Службы» с диалогами scope/перерыва и ожиданием durable результата.

### Удаление и учёт места (B)
- Durable `pending_delete_reason/at/mode`; удалённый логически трек сразу исключается из медиатеки/плейлистов/будущей очереди/экспорта/счётчиков; физический purge откладывается до подтверждённого освобождения движком и завершается после stop/startup/scheduler/sync/restart/retry.
- Purge проверяет текущий и будущие позиции, очередь sync, `file_holds`, экспортные снимки, retained/shared-ссылки и обложки; отвечает честными `deleted/pending/pending_reason/file_removed` (для bulk — `pending_reasons`/`file_removed`), сохраняет durable intent при ошибке unlink/cleanup для retry.
- `mode=now` безопасно переключает текущий трек или уходит в тишину; единственный трек при repeat не переигрывается бесконечно; ошибка skip повторяется один раз после успешного sync; удаление станции создаёт tombstone/retry при неполной очистке, сохраняет согласованные бэкапы/slug-history/аудит.
- Preview удаления станции разделяет активные треки, pending-файлы/байты, музыку, обложки, БД, бэкапы и реальный объём; ошибка чтения возвращает `null`/«Неизвестно», не 0; stale target/revision и активный backup отклоняются 409.
- UI удаления показывает реальный результат/pending/причину/ошибку/повтор (включая skipped и ошибки sync), обновляет медиатеку, плейлисты, очередь, Обзор, счётчики станций, preview и кэш; поздний устаревший ответ не возвращает удалённый трек.
- Production-диагностика: удалённая `testovoe-radio` (`st_791dca511669`) не имела физического orphan; причина расхождения — `pending_delete`, неточный preview (считал pending как активные) и устаревший кэш; трек `Cvlt` и каталог удалены 12:55:56Z.

### Контракты, резерв, мониторинг и CI (C)
- Минимальный системный резерв диска 512 MiB (`min_reserve_bytes`, fail-safe для старых значений), default 3 GiB сохранён; значения ниже порога отклоняются 422, операции освобождения места не блокируются, UI и станционный warning используют серверное значение.
- Исправлена гонка multipart accounting: claim удерживается до фактической передачи/записи chunk downstream, освобождается при отмене/ошибке, structured 507 сохранён.
- Owner-сводка доменов учитывает скрытые станции (`visible=0`) в общем счётчике, не раскрывая их в публичном каталоге, и отделяет заявленный runtime от лёгкого stream probe (`stream_ok`/`stream_status`); DNS/TLS/HTTPS/страница/API по-прежнему раздельны.
- Mode/override/schedule/rotation/playlist mutations требуют актуальный `state_revision` (422 `state_revision_required`/`invalid_revision`, 409 `stale_state` до side effects) и возвращают фактические `engine_synced`/`application` (`error` с `engine_sync_failed` при сбое sync)/`state_revision`/`applied_revision`; настройки/дефолты/ANU/primary возвращают `runtime_apply`/`apply_results` без ложного успеха.
- UI: удаление/отзыв станции останавливает звук и закрывает контролы; `runtime_apply`/`apply_results`/`restart_required`, конфликты и pending движка показаны честно; редактор ротации обновляет чистый draft, защищает несохранённые изменения и разрешает 409; удаление активного бэкапа показывает `cancelling`, restore — фактический runtime/push.
- R13-04: тесты/E2E используют переносимые временные пути без `/tmp/opencode`; hosted CI на финальном коммите ещё требует проверки.

### Исправления после независимого ревью и public fallback
- Maintenance блокирует все gateway-пути продуктового запуска эфира и плейлистов (`start`/`play`/`restart` и алиасы) с 409 до side effects; неудачный запуск движка откатывает `desired_state` и lifecycle-флаги к прежнему намерению.
- Durable global recovery: `dispatch_attempts`/`last_dispatch_at`, повторная постановка того же `operation_id` после 30 с grace (не более 3 попыток, затем `failed` с санитизированным `error_id`); executor пишет атомарный status с heartbeat, systemd unit ограничен `TimeoutStartSec=240`/`TimeoutStopSec=30`, gateway помечает устаревший running status (>300 с, `VD_PLATFORM_OPERATION_STALE_TIMEOUT`) как `failed` с `error_id`/`platform_recovery_status_timeout`, не трогая свежие и терминальные операции; executor перечитывает актуальные `desired_state`/`maintenance`/deleting перед запуском backend и Liquidsoap.
- F2/F3/F5: `GET .../schedule` и `GET .../rotation` отдают `state_revision`/`applied_revision`, UI отправляет обязательные ревизии во все playlist CRUD (Update/Delete/AddTracks/RemoveTrack/Reorder/ToRotation), обрабатывает 422/409 и `application=error`, сохраняет ввод при stale/reconcile и принимает rollback ревизии без вечного 409; добавлены `POST .../config/apply` (assigned admin, повтор сохранённых настроек, продуктовый restart только этой станции при bitrate `restart_required`, остановленная не стартует, maintenance 409) и owner `POST /api/platform/effective-settings/apply` (повтор без изменения значений и без restart эфира) с honest retry UI.
- F4: bulk-delete возвращает согласованные maps `pending_reasons`/`pending_reason_codes`/`file_removed`/`shared_files`, `shared_file` для одиночного удаления; preview отдаёт `station_id`/`revision`, stale удаление станции — 409 до side effects; UI сверяет maps/shared files, отправляет preview-ревизию и честно обновляет состояние при sync-ошибке.
- Public fallback: разделены `metadataOrigin`, подтверждённый `audioOrigin` и `lastWorkingOrigin`; роли origin только из серверных данных; верхняя техническая надпись о резерве и фраза «Подключено через резервный адрес» во вкладке «Ссылки» убраны, About показывает фактические metadata/audio origin и роли, Links сохраняет группы origin/роли с маркерами текущего соединения; лёгкая перепроверка primary возвращает метаданные без разрыва активного аудио; fallback на обоих доменах сохранён.
- Public live-feed: rollback/понижение `state_revision` не останавливает активный `PublicFeed` — публичные HTTP polling/SSE и recheck primary продолжаются; старые HTTP-снимки отбрасываются `RollbackBarrier` (включая ту же миллисекунду `server_time` с прежней ревизией). Barrier поднимается в обоих порядках (public-first и admin-control-first) через `server_time` из `GET /api/admin/station/state` с fallback revision-ceiling без `server_time`; устаревшие in-flight admin-control инвалидируются отдельно и не перетирают новое состояние.
- PROD-212-01: owner `delete-preview` читает active/pending счётчики через права station dir `2770` setgid и `app.db`/WAL/SHM `0660` group `vdradio` (other=0; platform DB/secret `0750`/`0600`); WAL-safe read-only connector (`mode=ro` при существующих WAL+SHM, `immutable=1` без sidecars, fail-closed для partial/symlink/journal) и normalize-existing в update/migrate без остановки эфира; preview не создаёт sidecars и отдаёт `0/0/0` для пустой/остановленной станции вместо `null`.
- Версия 2.1.2; результаты локальных проверок, production-приёмка/recheck и ограничения — в [`tests/evidence/release-2.1.2.md`](tests/evidence/release-2.1.2.md).

## 2.1.1 — единый lifecycle движка, прозрачное место на диске, мониторинг и навигация админки

### Единый привилегированный lifecycle движка
- Station backend в platform mode больше не вызывает мутирующий `systemctl`: все действия движка (`start/stop/restart`, настройки, восстановление, планировщик) идут через узкий per-station HMAC IPC `POST /api/internal/platform/engine/lifecycle` (алиас `/internal/platform/engine/lifecycle`) → root Provision Worker (`start_engine`/`stop_engine`/`restart_engine`). Allowlist действий, привязка token↔`station_id`↔row (ready, не deleting), отказ для чужой станции/мастер-токена, fail closed при недоступности IPC; локальный runner остаётся только для legacy/test-режима.
- Сериализация lifecycle/mutation lock, guard Provision Worker: `start_engine`/`restart_engine` отклоняются (`station_stopped`), если station DB не в `desired_state=playing` или выставлен `_stopping=1`; `stop_engine` разрешён всегда. `vd-stationctl` синхронизирует/очищает/восстанавливает `desired_state` и флаги recovery/error/bitrate-restart, `stop` помечает `stopped` до остановки движка.
- Platform lifecycle endpoint и station IPC синхронизируют platform/station `desired_state`/`observed_state`/`last_lifecycle_error`; после запуска учитываются готовность Liquidsoap socket, ACK очереди, mount и фактическое аудио вместо одного `systemctl start`. Ошибки возвращают санитизированные `error_id`/`correlation_id` (без raw stderr/секретов); админка показывает понятную диагностику без бесконечного «Запуск», публичный плеер при технической недоступности показывает «Эфир временно недоступен» с сохранением имени станции.

### Дисковое пространство и защитный резерв
- Общий `DiskLedger` получил status/reset: агрегатный статус для станционной админки с per-station token и без чужих станций/путей (`GET|POST /internal/platform/disk/status`, `POST /internal/platform/disk/reset`, алиасы `/api/internal/platform/...`), станционный `GET /api/admin/storage/disk`; при сбое проверки — честная ошибка, не фиктивные нули.
- Persisted owner-настройка `disk_reserve_bytes` (по умолчанию 3 GiB) читается ledger при каждой операции и действует на все станции сразу; API `GET /api/platform/disk`, `PUT /api/platform/disk/reserve` (алиас `PUT /api/platform/settings/disk`, CSRF, аудит `platform.disk.reserve.update`); настройка добавлена во вкладку «Платформа».
- Учёт реального пикового расхода: multipart-приём, staging, копирование, обложки, замены, экспорты, single downloads и backup-архивы резервируют место через общий ledger; уже записанные байты возвращаются через `note_written` без двойного учёта. Резервирования освобождаются при отмене/ошибках, а при перезапуске Station backend очищаются только собственные stale claims станции (`disk/reset`), не блокируя загрузку. Искусственные квоты не вводятся; удаление музыки и управление эфиром остаются доступны.
- В окне «Загрузка музыки» — компактный индикатор: общий объём/занято/доступно для загрузки/системный резерв (и резервируемые операции), сегменты прогрессбара, предупреждение при превышении доступного объёма, конкретная причина и доступный объём при 507, состояние ошибки без фиктивных значений, обновление по событиям/polling и мобильная компоновка.

### DNS/HTTPS мониторинг
- Периодическая служба `vanilla-dream-radio-dns-monitor.service` переведена на `python -B -m app.platform.dns_monitor` и использует тот же `app.platform.domains.collect`, что и ручная проверка `/api/platform/domains/check`.
- Раздельные состояния: DNS (`ok/mismatch/unconfigured/unknown`), TLS-сертификат и HTTPS-соединение, доступность страницы, публичного API и вещания станций (`no_stations`/`stopped`/`on_air`/`unavailable`/`degraded`). Ошибка страницы/API не маскируется под ошибку сертификата/HTTPS; остановленная или неисправная станция и отсутствие станций не делают домен неисправным. Legacy `/api/public/now-playing` и `/radio.mp3` не используются. UI `DomainsCard` показывает раздельные статусы; смена primary требует свежей подтверждённой проверки DNS/HTTPS/страницы/API.

### Навигация и настройки админки
- Убран блок «Управление» и пункт «Все станции» из бокового меню; остались основные разделы Обзор/Медиатека/Плейлисты/Расписание/Настройки, сохранены список плейлистов и блок аккаунта.
- Единая страница настроек с горизонтальными вкладками «Станция»/«Администраторы»/«Платформа» (`/admin/settings/*`, старые `/admin/platform` и `/admin/admins` перенаправляют). Владельцу доступны все вкладки, обычному администратору — только «Станция»; сохранены серверный ACL, защита несохранённых изменений, прямые ссылки, refresh и back/forward, корректный вход без станций.
- Переключатель станций показывает список с логотипами/статусами, поиск при большом числе станций, прокрутку, длинные имена и мобильную компоновку; «Все станции» и «Создать радио» доступны внутри переключателя по праву.
- Версия 2.1.1; результаты проверок — в [`tests/evidence/release-2.1.1.md`](tests/evidence/release-2.1.1.md).

## 2.1.0 — премиальный полноэкранный публичный плеер

- Новый публичный плеер (`/`, `/<slug>/`): полноэкранная атмосферная композиция с крупной обложкой/фоном, hero-карточкой и локальным управлением; один `<audio>`, громкость и намерение слушателя сохраняются, серверный эфир публичным UI не управляется.
- Station deck: перелистывание всей карточки станции свайпом/мышью/стрелками/клавиатурой с axis lock, плавным drag 1:1, отменой/commit, прерываемыми анимациями, last-selection-wins, reduced-motion; соседние лёгкие preview без дублирования/аудио.
- Непрерывная нижняя виньетка/шторка: snap collapsed/half/full, drag ручки, focus trap в full, inert collapsed, Escape, адаптация к low viewport/zoom/safe-area, 4 раздела «Ссылки», «Очередь», «История», «О станции»; primary/reserve origins и fallback без прерывания звука.
- No-cover artwork: локальная композиция StationLogo + цвет станции, artwork state по station+track+cover, crossfade фона, без broken image/бесконечных повторов; очередь/история используют тот же fallback.
- Новый публичный read-only `GET /api/public/stations/{slug}/queue` (без внутренних полей, без мутаций БД/очереди/QRNG) с gateway allowlist/CORS/cover rewrite.
- Обновлены тесты и motion evidence; версия 2.1.0.

## 2.0.1 — исправление создания станций и ролей доменов

### Provisioning и lifecycle
- **Root provisioning worker вне sandbox gateway.** Gateway остаётся непривилегированным (`vdradio`, `ProtectSystem=strict`, `NoNewPrivileges=yes`, без `/etc` и без рабочего sudo), а отдельный `vanilla-dream-radio-provision.service` (`deploy/provision_worker.py`, root, вне mount namespace gateway) обслуживает `/run/vanilla-dream-radio/provision.sock` (каталог `0750 root:vdradio`, сокет `0660 root:vdradio`). Обмен — построчный JSON с HMAC-SHA256-токеном, производным от platform secret, проверкой peer UID (`SO_PEERCRED`), фиксированным allowlist действий и валидацией `st_<hex>`/slug/port/name; worker вызывает root `vd-stationctl` только фиксированным argv без shell и произвольных путей. Gateway больше не вызывает helper через sudo; `vd-stationctl` остаётся ручным/recovery-инструментом и внутренним исполнителем worker.
- **Durable/idempotent создание станции вне SQLite write-lock.** Короткая транзакция резервирует станцию (`provision_state=pending`, fence, порт, slug/ACL/idempotency, disk claim), затем worker выполняет `provision`, запускается только management backend, проверяются health/readiness и применяются effective settings, после чего станция атомарно публикуется `ready`. Pending/failed станции скрыты из публичного и административного каталогов; повторный запрос с тем же `Idempotency-Key` ждёт результат/повторяет безопасную компенсацию, другой запрос не блокирует gateway.
- **Компенсация, cleanup и диагностика.** При сбое выполняются `stop_backend`, `deprovision` и подтверждённое удаление только новых файлов/registry/ACL/slug-history/idempotency; если очистка не подтверждена, строка остаётся `failed` (скрытая, `repairable`) и безопасно повторяется следующим запросом или startup recovery. Ответы содержат короткие `error_id`/`correlation_id`, технические детали worker stderr остаются в очищенных journal-логах и не возвращаются администратору. Startup cleanup также убирает осиротевшие gateway-claims disk ledger; `settings_data`-архивы дополнительно вычищают `_platform*`-маркеры и пересобирают SQLite (`secure_delete`/`VACUUM`).
- Пустые `description`/`genre` больше не ломают рендер Liquidsoap-конфига; platform/station токены разделены: станция получает per-station HMAC-токен, а не общий мастер-токен.

### Домены, origin roles и поток
- FIX-02: единый resolver ролей доменов: `https://vanilla-dream.cc.cd` — primary, `https://vanilladream.duckdns.org` — reserve; persisted preference из allowlist, недеструктивный backfill из effective station DB при обновлении, единые DTO для public API/ссылок/M3U/PLS/SSR/приглашений/reset/Platform Domains; `/origins.json` bootstrap. Owner может атомарно сменить primary внутри allowlist через `/api/platform/domains/primary`.
- FIX-03: сохранение общеплатформенного origin pool при смене станции и fallback A→B через reserve; per-mount Icecast source credentials (уникальные user/password на станцию, подтверждено Icecast 2.4.4; legacy shared creds ротируются при refresh/update), корректная группа/права конфига Icecast и обязательный SIGHUP после записи; UTF-8/ICY headers и условный `Icy-MetaData` в streaming proxy, безопасный HEAD/disconnect. Тесты lifecycle, origins, CORS, invite/reset, миграции и worker IPC.

### Документация
- README, `docs/RUNBOOK.md`, `docs/PLATFORM.md`, `docs/ARCHITECTURE.md` и `docs/DEVELOPMENT.md` приведены к 2.0.1: актуальная схема gateway → HMAC UNIX socket → root provisioning worker → `vd-stationctl`, unit/socket/HMAC/диагностика/update/rollback, `ProtectSystem`/`NoNewPrivileges` gateway, lifecycle pending/cleanup/`error_id`, роли доменов и `/origins.json`, HUP Icecast и per-mount credentials.

## 2.0.0 — многостанционная платформа

### Архитектура и изоляция
- Добавлен управляющий gateway (`app.platform_main:app`, сервис
  `vanilla-dream-radio-api.service` на `127.0.0.1:8100`): аккаунты, сессии и
  CSRF, ACL, приглашения и сброс паролей, реестр станций, алиасы и маршрутизация,
  defaults/overrides, общий QRNG, жизненный цикл, ресурсы, бэкапы и мониторинг
  доменов. Gateway работает и с нулём станций; первая станция не имеет
  привилегий.
- Каждая станция — отдельный экземпляр прежнего ядра (`app.main:app`, один
  worker, loopback-порт от 8201) со своей SQLite, медиатекой, обложками,
  экспортами, временными файлами, runtime/socket, пользователем
  `vdradio-<station_id>`, units `vanilla-dream-radio-station@<id>` и
  `vanilla-dream-radio-liquidsoap@<id>`. Медиатека и системный плейлист «Вся
  медиатека» принадлежат только одной станции; одинаковые файлы и хеши в разных
  станциях независимы.
- Общий Icecast 2.4 обслуживает уникальные mount `/s-<station_id>.mp3` с
  отдельными source credentials. Создание/запуск/остановка/переименование
  станции не перезапускают общий Icecast и чужие эфиры; конфигурация mount'ов
  обновляется через SIGHUP. Прямые потоки идут через gateway/Caddy без
  буферизации, статистика и health привязаны к точному mount станции.
- Внутренние API станции доступны только с loopback и требуют общий сервисный
  токен `X-VD-Platform-Token`; gateway проверяет сессию, CSRF и ACL, передаёт
  идентичность станции/аккаунта доверенными заголовками и не доверяет
  клиентским `X-VD-*`/`X-Internal-*`. Потоковые ответы (SSE, скачивания)
  прекращаются при отзыве доступа или удалении станции.
- Узкий помощник `vd-stationctl` (единственное sudo-право `vdradio`) выполняет
  только валидированные действия `start|stop|restart|status`, `provision`,
  `deprovision`, `fix-ownership` и `sync-icecast` для ID вида `st_<hex>`;
  произвольные команды systemctl и пути недоступны.

### Публичные адреса (breaking change)
- Единый канонический layout: `/` — общий публичный плеер, `/<slug>/` — плеер
  станции, `/<slug>/radio.mp3|m3u|pls` — прямые ссылки, публичные данные —
  `/api/public/stations/<slug>/...`, админка — `/admin/stations/<slug>/...`,
  платформа — `/admin/platform`, все станции — `/admin/all-stations`,
  владельцы/приглашения — `/admin/admins`.
- Старые single-station маршруты (`/radio.mp3`, `/radio.m3u`, `/radio.pls`,
  `/api/public/now-playing`, `/api/public/history`) больше не регистрируются:
  ответ 404, без редиректов на первую станцию и без HTML вместо аудио.
  Сторонние плееры нужно один раз обновить на `/<slug>/...`; миграция не
  создаёт исторических алиасов.
- Slug (1–32 символа, `a-z0-9-`, без дефиса по краям, служебные имена
  зарезервированы) уникален и меняется атомарно; внутренний `station_id`,
  mount, файлы и БД не меняются, старый slug сразу перестаёт обслуживаться.
  `stream_name` (ICY) необязателен и по умолчанию равен `name`; описание и жанр
  передаются в поддерживаемых метаданных/плеере.
- M3U/PLS формируются с потоком той же станции на запрошенном разрешённом
  origin; публичный API и SSE переписывают ссылки/обложки/идентичность под
  станцию и origin. Скрытая станция доступна по прямой ссылке, но отсутствует в
  общем списке; остановленные станции видны со статусом «не в эфире».
  Резервный origin никогда не подменяется музыкой другой станции.
- Мониторинг доменов работает без станций и без старых endpoint'ов: проверяет
  платформу (DNS, TLS, SPA, `/api/public/stations`) отдельно от состояния
  каждого эфира по его маршруту и точному mount.

### Аккаунты, ACL и приглашения
- Добавлены роли владельца и администратора станций. Владелец управляет всеми
  станциями, платформой, аккаунтами и удалением станций; администратор видит
  только назначенные станции и может создавать новые только с отдельным
  разрешением (`can_create`). Последнего активного владельца нельзя снять или
  отозвать.
- Серверные сессии (`vd_session`, HttpOnly, SameSite=Lax, Secure в production),
  CSRF-заголовок `X-CSRF-Token` для мутаций, ограничение попыток входа (5 за
  60 с), смена пароля и сброс отзывают старые сессии. Пароли — scrypt, токены
  приглашений/сброса хранятся только как SHA-256 хеши.
- Одноразовые приглашения (TTL 24/72/168 ч, по умолчанию 72 ч) с выбором
  станций и права создания; принятие атомарно создаёт аккаунт и назначает ACL,
  конфликт имени не «сжигает» приглашение. Сброс пароля — одноразовая ссылка на
  1 час. Ссылки возвращаются для обоих origin (основного и резервного) с одним
  токеном. Удаление станции и управление правами/бэкапами — только владелец.
- `revision` защищает от параллельных изменений настроек станции и аккаунтов
  (конфликт — 409 с текущим состоянием); создание станции и генерация логотипа
  поддерживают `Idempotency-Key`.

### Наследование, QRNG и векторные логотипы
- Добавлены defaults платформы: битрейт, часовой пояс расписания и переход по
  умолчанию. Станция может наследовать значение или задать независимый
  override; смена default применяется только к наследующим станциям, а
  изменение битрейта показывает необходимость перезапуска движка затронутых
  станций. Инфраструктура и глобальные секреты скрыты от обычных
  администраторов.
- Общий сервис QRNG в gateway использует цепочку ANU → LfDR → SystemRandom с
  unbiased rejection sampling, разделяемыми буферами без повторного
  использования байтов и атомарным месячным ledger квоты по SHA-256 ключа
  (один ключ — один бюджет для global/own). Сбой собственного ключа станции
  переходит на LfDR, а не на глобальный ключ. Глобальный ключ ANU хранится
  зашифрованным (`platform.secret`, 0600) и никогда не возвращается API; ключ
  станции может наследоваться или задаваться отдельно.
- Автоматические векторные логотипы станций используют локальную allowlist из
  54 символов `lucide-react` и 10 цветов для тёмной темы; генерация идёт через
  тот же сервис QRNG, не расходует музыку/shuffle и не меняет очередь. В
  интерфейсе доступны «Другой значок», черновик при создании и сохранение/
  отмена; неизвестные значения отображаются fallback без порчи данных.

### Бэкапы, медиатека и интерфейс
- Пользовательские бэкапы станций по умолчанию **выключены**. Типы:
  `settings_data` (SQLite/конфигурация без аудио) и `full` (БД, музыка,
  обложки). Оценка и проверка свободного места с резервом выполняются до старта
  и повторно перед записью (ENOSPC/нехватка — честная ошибка без потери старых
  копий); архивы потоковые, отменяемые, с безопасной очисткой staging.
  Автоматическое хранение по умолчанию — одна последняя успешная копия на
  станцию/тип; ручные копии не удаляются автоматически.
- Восстановление проверяет формат/манифест/`integrity_check`/коллизию slug/
  место, заменяет только одну станцию с откатом при ошибке, сохраняет текущий
  ключ ANU, восстанавливает удалённую станцию с тем же id/slug, чинит
  владельца (`fix-ownership`) до запуска служб и оставляет остановленную станцию
  остановленной. Остальные станции и аккаунты платформы не затрагиваются.
  Ежедневный инфраструктурный `deploy/backup_v2.py` делает компактные
  SQLite-копии `platform.db` и `app.db` всех станций (без музыки), с проверкой
  целостности, правами 0600 и хранением 7 последних.
- Добавлены реальные ресурсы сервера (CPU/RAM/диск и разбивка по станциям),
  состояние общих и станционных служб, карточка доменов и управление
  бэкапами в `/admin/platform`. В настройках станции — метаданные, видимость,
  ICY-имя, логотип, slug с предупреждением о старых ссылках, битрейт, часовой
  пояс, переход и ANU. Создание станции даёт пустую остановленную станцию без
  копирования музыки; удаление (только владелец) показывает объём/активный
  эфир и требует ввода точного названия, а прерванное удаление возобновляется
  при старте.
- Публичный плеер переработан под список станций: выбор станции, стрелки/свайп,
  поиск при большом списке, сохранение локальной громкости, один audio-элемент
  на вкладку, остановленные/скрытые/нулевые состояния и прямые ссылки.
  Админка получила выбор станции, страницы «Все станции», «Платформа» и
  «Администраторы», формы приглашения/сброса пароля и аккаунта.

### Миграция 1.5.1 → 2.0.0 и эксплуатация
- `deploy/migrate_v2.py` идемпотентно переносит единственную станцию 1.5.1 в
  изолированный каталог `stations/<station_id>` без копирования музыки:
  сохраняются треки, история, плейлисты, очередь/циклы/ротация, расписание,
  `desired_state`, настройки, origins, ANU-ключ и квота; существующий
  scrypt hash/salt становится владельцем (имя по умолчанию `Henry-Case-dev`,
  без раскрытия/сброса пароля), старые single-admin сессии инвалидируются,
  defaults/глобальный ANU переносятся в платформу, slug — `vanilla-dream`.
- Перед переносом создаётся компактная копия старой БД и манифест отката;
  миграция отказывает при неоднозначном/небезопасном состоянии. Штатный
  `install.sh`/`update.sh` выполняет миграцию, а при сбое откатывает
  выполненный этим деплоем перенос (`rollback-manifest`) с сохранением
  платформенной БД, если в ней уже есть новые данные, и проверяет
  совместимость схемы перед откатом релиза. DNS/BIND/DNSHE/таймеры, Caddy
  Adminbot и его службы не изменяются.
- `deploy/install.sh`/`update.sh`, Caddy-шаблон, systemd units, sudoers,
  `platform_env.py`, `station_provision.py`, `icecast_config.py` и
  `backup_v2.py` обновлены под gateway/станции/общий Icecast; Caddy отдаёт
  404 на старые аудио-маршруты и `/api/internal/*`. Документация, README,
  AGENTS.md, `docs/PLATFORM.md`, RUNBOOK/DEVELOPMENT/PUBLIC_INTERFACES/
  MEDIA_LIBRARY/ARCHITECTURE обновлены; версия приложения — 2.0.0.

## 1.5.1 — корректное продление DNSHE, fallback метаданных и мониторинг

- **DNSHE.** Обычное продление активного бесплатного домена выполняется в
  документированном 180-дневном окне до истечения срока; последние сутки не
  блокируются. Обязательное поле `renewal_price` больше не требуется, а
  отсутствие цены не подменяется фиктивным нулём. Ненулевая или некорректная
  цена/списание по-прежнему запрещает POST. `422 renewal_not_yet_available` и
  обычное «пока не требуется» не считаются ошибкой.
- **Восстановление после неоднозначного продления.** Маркер `pending`
  сохраняется до POST; после потерянного ответа или перезагрузки следующий
  запуск только читает состояние. Подтверждённый рост срока снимает запрет
  повторного POST и фиксирует факт продления отдельно от подтверждения
  отсутствия списания. Если срок временно старый, маркер сохраняется; для
  оператора предусмотрены явные команды `python -m app.dnshe_renew --resolve=...`.
- **Публичный fallback.** Каждая попытка публичного API ограничена отдельным
  таймаутом; циклический опрос не отменяет незавершённый fallback и не создаёт
  параллельных одинаковых запросов. Метаданные, обложка, история и ссылки
  переходят на работающий резерв без перезагрузки страницы; резервный
  аудиопоток, громкость и намерение слушателя не прерываются.
- **Мониторинг.** Доступность домена/DNS, HTTPS, сертификат, авторитетные
  провайдеры, Hidden Primary и фактическое вещание показываются раздельно.
  Отсутствие AAAA при IPv4-конфигурации не является ошибкой; успешный HTTPS не
  выдаётся за наличие звука, а намеренно остановленная станция не делает домен
  неисправным. В карточке «Домены и доступность» появились секции адресов,
  провайдеров, регистрации и свёрнутые технические подробности с подписью
  «HTTPS проверяется с сервера станции».
- **Автопродление в интерфейсе.** Состояния «Автопродление включено», «Не
  настроено», «Требует внимания», «Нет свежих данных» и «Продление не
  требуется» отражают конфигурацию и результат проверки, а не только активность
  systemd-таймера. При неоднозначном результате показывается краткая причина.
- **Hidden Primary.** Генератор `deploy/dns/prepare.py` создаёт полный
  `primary.conf`; добавлены отдельные `install_primary.sh` и
  `backup_primary.sh` для воспроизводимой установки/восстановления и приватной
  резервной копии DNS-конфигурации, TSIG, состояния продления и radio env.
  Обычный деплой приложения BIND не перезапускает.
- **Явный пул адресов.** `VD_PUBLIC_ORIGINS` больше не дописывает DuckDNS при
  явно заданном списке; DuckDNS остаётся значением по умолчанию для старых
  установок без этой переменной. Проверка согласована с Caddy, публичным API,
  CORS, плеером, M3U/PLS и мониторингом.

## 1.5.0 — резервные адреса эфира и мониторинг DNS

- Плеер поддерживает резервные адреса потока. В панели управления можно
  проверить доступность DNS и посмотреть результаты по каждому провайдеру.
- Добавлены инструменты подготовки зоны BIND и механизм продления домена
  через DNSHE с проверкой срока и стоимости перед отправкой запроса.

## 1.4.2 — остаточные эксплуатационные исправления

### Права доступа установки
- Каталог приложения и отданная статика больше не остаются доступными для записи
  непривилегированным пользователям: установка и каждый деплой приводят дерево к
  модели «владелец root, чтение и обход для остальных», не трогая права
  исполняемых файлов, virtualenv, пользовательских данных, базы, конфигураций и
  секретов. Причина унаследованных широких прав устранена в самом механизме
  публикации: права из архива сборки больше не восстанавливаются дословно, а
  распакованное дерево и каталог статики нормализуются после каждого обновления.
- Добавлено идемпотентное исправление существующей установки без пересоздания
  данных, порядок и команда описаны в `docs/RUNBOOK.md`. Службы больше не имеют
  права записи в каталог кода.

### Восстановление зависшего эфира
- Повторный выбор действующего источника больше не отвечает «уже активно»
  бездейственно, если воспроизведение фактически остановилось: при подтверждённой
  неисправности выполняется согласование состояния и, если оно не помогает,
  контролируемый перезапуск движка — тем же механизмом и с тем же бюджетом
  попыток, что и автоматическое восстановление. Музыкальный цикл при этом не
  сбрасывается, а здоровый эфир и холодный старт не трогаются вовсе.
- Когда восстановление ограничено (ожидание после недавней попытки или
  исчерпанный бюджет), ответ говорит об этом честно, и интерфейс показывает
  ограничение, а не ложный успех; выполненные шаги восстановления также
  отображаются.

### Актуальность состояния и техническая тишина
- Страница плейлиста перестала отставать от нижней панели при переходах статуса
  станции: фактические изменения состояния и причины теперь отражаются в
  существующей серверной ревизии и доходят до интерфейса тем же потоком событий,
  без второго канала синхронизации и без учащения опроса.
- Подтверждённое вещание станции и фактическое воспроизведение конкретного
  плейлиста разделены: при пустом или исчерпанном плейлисте он больше не выглядит
  как успешно играющий, хотя станция продолжает вещать техническую тишину.
  Используются существующие подписи и нейтральное оформление, новых плашек и
  пояснений нет; политика повтора, расписания и автовыбора источника не менялась.

## 1.4.1 — целостность квантовой энтропии, очереди и файловых операций

### Квантовое перемешивание (ANU / LfDR / локальный)
- Каждая полученная порция случайных байтов принадлежит ровно одному потребляемому
  хранилищу: проверка уже сохранённого ключа пишет блок только в рабочий буфер,
  проверка нового ключа — только во временное хранилище до подтверждения подключения.
  Перенос из временного хранилища в рабочий выполняется один раз и очищает источник,
  поэтому повторное сохранение того же ключа больше не может потребить те же байты.
- Повторное сохранение идентичного ключа идемпотентно: живой буфер и его энтропия
  сохраняются, конфигурация не пересоздаётся.
- Локальный счётчик запросов ANU учитывает расход по фактическому подключению
  (SHA-256 ключа), а не одной месячной цифрой на файл: новый действующий ключ больше
  не блокируется расходом предыдущего, накопленный расход не сбрасывается при
  повторном сохранении, перезапуске и обновлении. Старый формат файла квоты
  переносится без потери расхода, открытый ключ в файл не пишется.
- Убрана возможность фонового пополнения восстановить прежнюю конфигурацию:
  конфигурация источника меняется только авторизованным путём, запоздавшие ответы и
  ошибки старого поколения отбрасываются и не портят буфер, статус и cooldown нового
  подключения. Независимость буферов ANU и LfDR и цепочка ANU → LfDR → локальный
  генератор сохранены; исчерпание квоты не останавливает перемешивание и эфир.

### Единое состояние вещания в интерфейсе
- Основная кнопка на странице плейлиста больше не предлагает повторный запуск уже
  вещающего источника: она показывает «В эфире» с приглушённым зелёным и иконкой
  вещания, «Ожидает эфира», пока переключение ещё не применено, «Запустить эфир» для
  сохранённого выбранного плейлиста при остановленной станции и «В эфир» для
  остальных случаев. Плашка «Сейчас в эфире» считается тем же селектором, поэтому
  кнопка и плашка больше не расходятся.
- Зелёное состояние означает только подтверждённое вещание: во время запуска и
  переподключения показывается ожидание, при ошибке эфира — реальная ошибка с
  доступной кнопкой восстановления. Техническая тишина остаётся вещанием, ручная
  вставка не отключает программный плейлист, активность плейлиста при расписании и
  ротации отображается по фактическому источнику.
- Повторный выбор уже действующего источника с идентичными параметрами
  идемпотентен: не пересоздаёт очередь, не сбрасывает музыкальный цикл, не меняет
  историю и текущее воспроизведение и не расходует квантовую энтропию.
- Уточнены состояния соседних элементов: рестарт станции показывает выполнение,
  переход к следующему треку доступен только при подтверждённом вещании,
  перемешивание ближайшей очереди недоступно при недостатке изменяемых позиций,
  повторная команда «после текущего трека» недоступна, пока то же переключение уже
  ожидает применения.

### Карточка ANU в настройках
- Сохранённый ключ отображается маскированным значением вместо пустого поля с
  приглашением ввести новый ключ; маска — только представление, не поле ввода и
  никогда не отправляется на сервер, настоящий ключ для неё не запрашивается.
- Явные действия «Проверить», «Заменить ключ», «Отключить»: замена начинается только
  по нажатию, поле ввода пустое с подсказкой, есть «Отмена» и «Сохранить ключ».
  Неудачная проверка нового ключа оставляет старый ключ и рабочий источник в силе,
  черновик сохраняется. Отключение — только после подтверждения.
- Состояние карточки обновляется автоматически с локального статуса backend, без
  обращений к провайдеру и без расхода квоты; фоновое обновление не сбрасывает
  черновик, фокус, выделение и открытые диалоги. «Последний источник» отражает
  последнее завершённое перемешивание, а не проверку подключения.

### Очередь и синхронизация с движком
- Устаревшее подтверждение движка больше не подтверждает новую ревизию, но больше не
  теряет сведения о реально принятых движком позициях: корреляции пишутся по снимку
  переданного окна и только для принятых движком идентификаторов, поэтому старт
  композиции обрабатывается согласованно, без дублей истории и без возврата удалённых
  треков в будущую очередь.
- Если окно движка не изменилось, повторная передача не выполняется, а состояние
  применения операции согласуется: настройки больше не «применяются» бесконечно в
  интерфейсе.
- `in_current_cycle` возвращает фактическую принадлежность текущему проходу по его
  составу, а не по активности источника или результату синхронизации; для пачки
  треков возвращается поштучный результат, а общий флаг успешен только при полном
  попадании.
- Остаток прохода больше не скрывает вручную запущенную композицию, которая всё ещё
  принадлежит непройденной части автоматического цикла, и не обнуляется из-за ручной
  вставки. Очистка корреляционных записей сохраняет те, что ещё нужны для обработки
  действующих позиций.

### Медиатека и файловые операции
- Свободное место учитывается согласованно между загрузками, временными файлами
  ожидающих решений, заменой трека, подготовкой архива и подготовкой файлов с
  изменёнными тегами: занятое и зарезервированное считается без двойного счёта,
  резерв освобождается при завершении, ошибке и отмене, рост временного файла
  учитывается по ходу записи. Копия загрузки в медиатеку выполняется под резервом,
  поэтому параллельные операции больше не рассчитывают на одни и те же байты, а
  эксплуатационный резерв VPS не пробивается. Реальное исчерпание диска даёт понятную
  ошибку 507 с уборкой собственных временных файлов.
- Удержание конкретной версии файла не исчезает по истечении TTL, пока существует
  активный потребитель: передача продлевает удержание, а срок снимает только
  подтверждённо осиротевшие записи. Параллельные скачивания учитываются независимо,
  перезапуск снимает устаревшие удержания.

### Развёртывание
- Откат релиза проверяет совместимость предыдущей версии приложения с фактической
  схемой базы и не запускает заведомо несовместимую версию: проверка выполняется до
  любых деструктивных шагов, при несовместимости служба остаётся остановленной и
  печатается причина вместе с путями резервной копии и снапшота конфигурации.
  Автоматическое восстановление базы при откате не выполняется, поэтому изменения,
  сделанные после резервной копии, не теряются. Порядок ручных действий для
  несовместимой миграции описан в `docs/RUNBOOK.md`.

## 1.4.0 — устойчивость эфира, медиатеки и квантовое перемешивание

### Состояние станции и очередь
- Разделены сохранённое намерение (желаемое состояние и постоянный источник),
  рассчитанная очередь и фактически начавшийся экземпляр воспроизведения.
  Состояние «применено» подтверждается только фактическим ответом движка, а не
  HTTP 200 или ростом общей ревизии.
- Синхронизация передаёт движку только корректно разрешённые позиции и
  различает полное применение, частичное, отказ, потерянный и устаревший ответ;
  частичный успех больше не считается полным и не вызывает ложный skip.
- Неизменённое подтверждённое окно не пересобирается на каждом интервале:
  повторная отправка выполняется только при реальном изменении состава, версии
  файла, поколения движка или потере состояния.
- Callback начала трека сопоставляется с конкретной позицией и версией ресурса;
  повторные, запоздавшие и неизвестные события не создают дублей истории и
  восстанавливаются по фактическому движку, даже если сохранённое состояние не
  менялось.
- Если старая позиция фактически начала звучать во время отмены или пересборки,
  текущий трек остаётся опознанным, а очередь обновляется без прерывания звука.

### Проходы, ротация, Shuffle и Repeat
- Введена модель фактического и планируемого прохода: новые треки входят в
  незавершённый текущий проход, уже прозвучавшее не возвращается, а
  запланированный следующий проход не выдаётся за текущий.
- Повторная версия файла с тем же track ID считается той же композицией;
  сохранённые независимые копии — разными.
- Квота ротации учитывает подготовленные позиции, но расходуется только по
  подтверждённому старту; последовательная, случайная и количественная ротация
  не сдвигают курсор раньше границы.
- Shuffle и Repeat синхронизированы между страницей плейлиста и нижней панелью.
  Разовое «Перемешать» меняет только допустимый будущий остаток и не трогает
  текущий трек, ручные позиции и настройки плейлиста.
- Repeat Off во время прохода отменяет только будущий проход; Repeat One
  сохраняет цель и корректно выходит по явному skip, удалению или завершении.
- Ожидаемый переход A → B сохраняет намерение при пополнении: состав A и B
  согласуется заново, голова B при удалении заменяется следующим доступным
  треком, а отмена перехода восстанавливает актуальный A с новыми треками, а не
  устаревший снимок.
- Массовая загрузка объединяет накопленные добавления в одну операцию без N
  пересборок очереди и N запросов QRNG; каждый завершённый файл становится
  доступен сразу, не дожидаясь всего пакета.

### Квантовая случайность
- Существующий Shuffle автоматически использует цепочку ANU → LfDR → локальный
  генератор. Новых кнопок и режимов нет; сохранённый Shuffle Off остаётся Off,
  а без ключа ANU сразу используется LfDR.
- Байты квантового источника напрямую задают индексы Fisher–Yates с unbiased
  rejection sampling; они не используются как seed и не смешиваются между
  источниками. Одна операция закреплена за одним источником: при сбое
  перестановка начинается заново на следующем источнике, а не продолжается.
- Небольшие раздельные одноразовые буферы ANU и LfDR, месячная квота ANU,
  ограниченный backoff и учёт 401/403/429 и таймаутов. Внешняя сеть не
  блокирует начало трека и не удерживает блокировку базы.
- Цепочка применяется ко всем реальным перестановкам треков: новый проход,
  повтор, пополнение, включение Shuffle, разовое «Перемешать», старт Repeat One
  при Shuffle On, источники ротации и расписания. Чтение API и Shuffle Off
  энтропию не расходуют.
- Убраны принудительная подмена первой композиции и anti-repeat-фильтры на
  стыке проходов: случайное совпадение порядка — нормальный исход равномерной
  перестановки.

### Настройки ANU
- В «Настройках» появилась компактная карточка «Квантовое перемешивание»:
  подключение, проверка, замена и отключение ключа, честный статус и последний
  фактически использованный источник.
- Сохранённый ключ никогда не возвращается в API, браузер, логи или публичные
  ответы. Пустое поле при обычном сохранении не удаляет ключ; явное отключение
  очищает ключ и его буфер.
- Недоступность провайдера не меняет статус станции и не прерывает эфир;
  проверка ключа не отправляет запрос на каждый символ.

### Медиатека и файлы
- Экспорт и прямые скачивания учитывают каждую активную передачу отдельно:
  завершение одной не освобождает другую, TTL относится к неиспользуемому
  архиву, а не к длительности активного скачивания.
- Версия файла удерживается конкретным потребителем (движок, экспортный снимок,
  скачивание, предпросмотр) до подтверждённого освобождения; смена симлинка
  больше не считается освобождением старого запроса.
- Снимок экспорта фиксирует состав, версии, метаданные и обложки; при
  недоступных позициях возвращается честное число успешных и список ошибок
  вместо молчаливой потери.
- Импорт и замена проверяют реальное декодирование файла, а не только теги:
  файл с корректными заголовками и повреждённым звуком отклоняется, замена не
  вытесняет рабочий файл, остальные файлы пакета продолжают обрабатываться.
- Обещание «идентично» и сохранение копии подтверждаются фактическими байтами
  загрузки: если файл изменился после проверки, действие отклоняется с просьбой
  загрузить его снова, а записанный `sha256` всегда соответствует файлу на диске.
- Длительность текущего экземпляра берётся из снимка при старте: замена
  5-минутного файла на 2-минутный не завершает звучащий трек досрочно, а
  будущие позиции и скачивания используют новую версию.
- Схема v6 (аддитивная): `export_jobs.active_downloads`, `export_jobs.missing`,
  таблица `file_holds`; существующие задания, музыка и настройки сохраняются.

### Восстановление и интерфейс
- Восстановление станции различает остановку владельцем, рестарт только
  backend, смену процесса движка и зависание. Мягкая сверка очереди предшествует
  контролируемому рестарту, защита от циклов рестарта сохранена.
- Техническая тишина и отсутствие фактического аудио не выдаются за здоровый
  эфир; после устранения причины восстановление идёт без перезагрузки страницы.
- «Ближайшая очередь» показывает реальный незапланированный остаток прохода
  отдельной строкой с раскрытием. Раскрытие не перемешивает, не расходует QRNG
  и не меняет очередь.
- SSE и HTTP-снимки учитывают поколение данных, не откатывают более свежее
  состояние и не сбрасывают фокус, курсор, черновики и прокрутку.

### Развёртывание
- Каждый релиз получает собственный virtualenv (`venvs/<sha>`), а предыдущая
  frontend-сборка сохраняется для отката. Откат восстанавливает согласованные
  backend, frontend, venv и конфигурацию.
- Liquidsoap не перезапускается для frontend-only или backend-only релиза.
  Контролируемый рестарт выполняется только при реальном изменении скрипта или
  юнита движка и только если станция была активна. Icecast при необходимости
  перечитывает конфигурацию сигналом HUP, а не полным рестартом.
- Миграция базы идемпотентна и аддитивна; откат не восстанавливает старую базу
  автоматически и не теряет новые загрузки.
- Каталог состояния и база с настройками закрыты правами (0750/0600, `UMask=0077`
  у API и бэкапа); ключ провайдера не попадает в API, логи и публичные данные.

### Тесты
- Backend: 623 теста (3 POSIX-only проверки прав пропускаются на Windows), включая
  контракты ACK и очереди, проходов, ротации, QRNG (RNG01–RNG14), декодирование
  аудио при импорте и замене, проверку фактических байтов загрузки, файловых
  удержаний, экспорта, прав файлов и деплоя.
- Frontend: 70 unit-тестов (vitest) и 70 браузерных (Playwright) на реальном
  Chromium; `tsc --noEmit` и сборка чистые.
- Изолированный стенд Liquidsoap + Icecast прогнан на развёрнутом дереве с
  реальным движком: проходы 74/74 и QRNG 80/80 (154 PASS / 0 FAIL), включая
  реальную историю `on_track` и холодный старт «В эфир»; production-деплой
  подтверждён в `tests/evidence/release-1.4.0.md`.

## 1.3.0 — замена трека при совпадении

- При обнаружении совпадения появилось третье решение — «Заменить трек»: новый
  файл становится актуальным файлом выбранной существующей записи. ID трека,
  место и порядок в плейлистах, «Вся медиатека», история, дата добавления,
  пользовательские правки и собственная обложка сохраняются; количество треков
  не увеличивается.
- Обновляются технические характеристики и исходные теги нового файла; при
  отсутствии пользовательской обложки показывается обложка нового файла.
  «Вернуть исходную» и скачивание оригинала обращаются к новому файлу.
- Замена идёт через новый независимый файл и безопасное переключение: старый
  файл не перезаписывается и удаляется только после того, как его освободят
  движок, активное скачивание и снимки экспорта.
- Текущая композиция доигрывает старый файл с прежней длительностью; следующие
  и подготовленные позиции используют новый файл. Repeat One, циклы и
  перемешивание не сбрасываются.
- При нескольких совпадающих записях цель выбирается явно; идентичный файл не
  копируется повторно; массовое действие «Заменить оставшиеся» применяется
  только к однозначным целям и не перезаписывает уже выбранные решения.

## 1.2.1 — public page cleanup and local time

- Публичная страница стала лаконичнее: убраны пояснения о локальном
  прослушивании, дублирующая строка публичного адреса, верхний вход в панель и
  техническая подпись об автоматическом обновлении. Сохранены сам плеер,
  громкость, переподключение, все сообщения о проблемах, ссылки MP3/M3U/PLS,
  история эфира и живое обновление через SSE.
- Единственный вход в панель остался в нижней части страницы; нижняя ссылка
  работает с клавиатуры и на мобильном.
- Время истории и других фактических событий теперь показывается по часовому
  поясу устройства слушателя; расписание по-прежнему работает в выбранном для
  него часовом поясе станции.
- Раздел «Недавно в эфире» обновляется без перезагрузки при смене трека.
- Исправлено склонение числа слушателей: «1 слушатель», «2 слушателя»,
  «5 слушателей».

## 1.2.0 — station control, queue and web player

### Режим станции и источники
- Появилось явное разделение режима «Плейлист» и «Автоматически». Обычный выбор
  плейлиста больше не создаёт бессрочное ручное переопределение: выбранный
  плейлист сохраняется как постоянный источник и переживает остановку,
  перезапуск backend, движка и VPS.
- «В эфир» действительно переключает источник: очередь нового плейлиста
  готовится и подтверждается движком, затем выполняется управляемый переход без
  перезапуска служб. «После текущего трека» применяет новый источник по
  завершении композиции.
- Временное переопределение создаётся только отдельным действием, сохраняет
  основной режим и корректно отменяется или истекает; плашка показывается только
  при реальном переопределении.
- Расписание и ротация работают только в автоматическом режиме, не запускают
  остановленную станцию и не отбивают выбранный плейлист.

### Очередь и движок
- Все будущие позиции очереди редактируются: перемещение, «поставить
  следующим», удаление, перемешивание, очистка ручных добавлений — включая уже
  подготовленные движком.
- Синхронизация с Liquidsoap возвращает идентификаторы принятых и отклонённых
  позиций; неудачный запрос больше не считается подготовленным.
- Перезапуск только backend не сбрасывает подготовленную очередь; смена
  экземпляра движка определяется по его времени запуска.
- Callback начала трека различает новые, повторные, запоздавшие и неизвестные
  события и не откатывает состояние.

### Перемешивание и повтор
- Нижняя кнопка Shuffle теперь управляет постоянной настройкой перемешивания
  активного плейлиста — так же, как кнопка на его странице; разовое «Перемешать»
  в ближайшей очереди осталось отдельным действием.
- Repeat имеет три режима (`без повтора`, `повтор плейлиста`, `повтор трека`) с
  единым серверным состоянием, корректной иконкой Repeat One и недоступностью,
  когда повтором управляет ротация.
- Изменение настроек не сбрасывает пройденную часть цикла и не прерывает
  текущую композицию; при выключенном перемешивании порядок больше не меняется
  случайно, Repeat One работает и для «Всей медиатеки».

### Пополнение активного плейлиста
- Новые композиции включаются в оставшуюся часть текущего прохода: проигранное
  не возвращается, подготовленные позиции и ручные перестановки сохраняются.
- Активная «Вся медиатека» подхватывает загруженные файлы и подтверждённые
  дубликаты сама; пустой или завершённый источник возобновляет вещание с новых
  треков без перезапуска служб, остановленная станция не запускается.

### Метаданные потока
- Название, описание, жанр и адрес станции в ICY-заголовках берутся из настроек;
  жёстко заданного названия в конфигурации Icecast больше нет.

### Веб-плеер
- Локальное прослушивание хранит намерение слушать отдельно от состояния
  аудиоэлемента и само переподключается после перезапуска службы — без
  перезагрузки страницы.
- Адаптивные повторные попытки, отмена, обработка autoplay-блокировки и понятные
  состояния подключения. Исправное соединение не пересоздаётся при смене трека,
  источника, обновлениях и навигации.

### Медиатека
- Безопасное удаление: исключение из состава сразу, доигрывание по умолчанию или
  немедленный переход, завершение очистки в тишине и после рестарта; ошибка
  удаления файла сохраняет запись для повторной попытки.
- Атомарный редактор: теги и обложка сохраняются одной операцией, ошибка
  обложки не оставляет частичных изменений.
- Конкурентный импорт одинаковых файлов создаёт один трек и одно решение;
  устранены блокировки базы при типовой нагрузке.
- Экспорт фиксирует состав и вложения, активное скачивание защищено от очистки,
  действует единый резерв диска.

### Интерфейс
- Главная страница без постоянной кнопки «Обновить»: значимые изменения приходят
  автоматически, устаревшие ответы не откатывают состояние.
- Блок управления источником, метки активного и ожидающего плейлиста, честные
  тексты переключения.
- Единое контекстное меню трека, диалог удаления с выбором «после трека/сразу»,
  разделение локального и глобального управления в нижней панели, очередь с
  редактируемыми будущими позициями.

## 1.1.1 — polish after the media review

- Кнопки «Пропустить»/«Сохранить копию» в окне решений больше не обрезаются краем
  списка: прокрутка прилипает к строкам, у списка мягкий нижний край.
- Правильная форма «Обнаружено 1 совпадение / 2 совпадения / 5 совпадений».
- `deploy/update.sh` перед каждым обновлением делает резервную копию SQLite
  (`/var/backups/vanilla-dream-radio/pre-deploy`, хранятся 7 последних).
- Версия frontend-пакета приведена к 1.1.1.

## 1.1.0 — media library: import, duplicates, editor, export

### Загрузка и дубликаты
- Импорт больше не отклоняет совпадающие файлы: при совпадении содержимого
  (SHA-256) или тегов (название/артист/альбом) файл переходит в состояние
  решения и не попадает в медиатеку до подтверждения.
- Одна двухэтапная схема: файл уже передан, повторная передача не нужна;
  «Сохранить копию» создаёт независимую запись, «Пропустить» удаляет временный
  файл и ничего не меняет.
- Массовая загрузка: собственный batch, общий прогресс, сводка «добавлено /
  требуют решения / ошибки», фильтры, список файлов с действиями.
- Единое окно обработки совпадений: сравнение «в медиатеке / новый файл»,
  индивидуальные решения, массовые «Пропустить оставшиеся» и «Сохранить
  оставшиеся» только для ещё не решённых, счётчики и применение одним действием.
- Совпадения внутри одной подборки и между параллельными загрузками
  обнаруживаются; подтверждение идемпотентно.

### Независимое хранение
- Каждый файл хранится под собственным идентификатором (`music/<id><ext>`);
  совпадение хеша или тегов больше не является ограничением уникальности.
- Подтверждённые копии имеют компактную пометку «Дубль» и независимо
  редактируются, скачиваются и удаляются; оригинал не перезаписывается.
- Миграция схемы недеструктивная: идентификаторы, пути, связи и настройки
  сохраняются.

### Редактор
- Единое окно «Изменить трек»: обложка с предпросмотром, название, артист,
  альбом; «Вернуть исходную» обложку; сохранение одной формой, отмена не меняет
  запись, ошибка сохраняет введённые значения.
- Собственные обложки треков с приоритетом «своя → из файла → заглушка»;
  исходный файл и его теги не переписываются.

### Экспорт
- Скачивание одного трека в двух режимах: «с текущими тегами» (копия с
  актуальными ID3 и обложкой, без перекодирования) и «оригинал».
- Скачивание выбранных треков, плейлиста и всей медиатеки: ZIP с реальными
  файлами, `playlist.m3u8`, безопасными уникальными именами и порядком
  плейлиста, либо отдельными файлами.
- Подготовка архива идёт в фоне с фактическим прогрессом, кнопкой отмены,
  готовым архивом и компактным индикатором, переживающим навигацию.
- Ограничение памяти и диска: потоковая запись ZIP без сжатия аудио, одна
  операция одновременно, проверка свободного места, автоматическая очистка
  временных архивов.

### Прочее
- Модальные окна поддерживают стек: Escape и Tab обрабатывает только верхнее.
- Новые каталоги и параметры: `VD_PENDING_DIR`, `VD_EXPORT_DIR`,
  `VD_UPLOAD_TTL_HOURS`, `VD_EXPORT_TTL_HOURS`, `VD_EXPORT_RESERVE_BYTES`.

## 1.0.1 — corrective release

Исправления, обнаруженные при реальном использовании станции.

### Исправлено
- Состав плейлиста снова отображается: API возвращает треки внутри
  `playlist.tracks`, frontend читает этот контракт. Ранее список выглядел пустым
  при заполненном плейлисте, из-за чего блокировалась кнопка «В эфир».
- Службы в настройках показываются по полю `unit` (Backend, Liquidsoap, Icecast)
  с фактическим состоянием, временем запуска и последней ошибкой.
- Статистика хранилища читает числовые поля: количество треков, размер музыки,
  обложки, база, свободное и общее место.
- Текущая позиция очереди приведена к одному контракту (`id` и `position_id`).
- Ссылки на трансляцию универсальны: основная — прямой MP3, без дублирующей
  «Minecraft / World Radio». HTTP-вариант появляется только при настроенном
  HTTP-маршруте.
- Статусы эфира отражают фактическое воспроизведение, а не только желаемое
  состояние: «В эфире» только при реальном треке, отдельные причины тишины.
- Вход в панель после ввода пароля сразу переводит в интерфейс (ранее страница
  оставалась на форме логина).
- Ввод текста в любых формах больше не теряет фокус: модальное окно ставит
  начальный фокус один раз, предпочитает первое поле формы и возвращает фокус на
  кнопку, открывшую окно, после Escape.

### Добавлено
- Системный плейлист «Вся медиатека»: существует всегда, автоматически содержит
  все доступные треки, по умолчанию играет с перемешиванием и повтором.
- Собственные обложки плейлистов: загрузка, замена, возврат к автоматической.
- Массовый выбор треков («Выбрать все» для медиатеки и результатов поиска) без
  ограничения 50 записями, с честным результатом операции из backend.
- Запуск непустого плейлиста «В эфир» при остановленной станции и возврат
  «К автоматическому вещанию».
- Техническая тишина как штатный режим: станция запускается и с пустой
  медиатекой, музыка начинается автоматически после загрузки файлов.

### Исправлено в планировщике
- Цикл «Всей медиатеки» больше не «застревает» исчерпанным: источник использует
  сохранённые shuffle/repeat, повтор всего плейлиста запускает новый цикл.
- Явный запуск плейлиста начинает новый проход; новые треки попадают в текущий
  цикл; удалённые исчезают из очереди.
- Смена источника и перезапуск движка пересобирают очередь без ручных действий.
- Неудачная синхронизация с движком повторяется, а пустая библиотека больше не
  выглядит как ошибка синхронизации; холодный старт показывает «Запускается».

### Изменения API
- `GET /api/admin/playlists/{id}` → `{playlist: {..., tracks, tracks_total}}`.
- `POST /api/admin/playlists/{id}/tracks` → `{added, skipped, unavailable, playlist}`.
- `GET /api/admin/tracks/ids` — идентификаторы для массового выбора.
- `POST|DELETE /api/admin/playlists/{id}/cover` — собственная обложка.
- `POST /api/admin/playlists/{id}/play` — запуск плейлиста в эфир.
- `GET /api/admin/links` → `{links: [...]}`.
- `GET /api/admin/services` → `{services: [{id, unit, label, state, state_label, ...}]}`.
- `GET /api/admin/storage` → числовые `tracks`, `bytes`, `cover_bytes`, `db_bytes`,
  `free_bytes`, `total_bytes`.
- `station.status`/`station.reason`; `queue.current.id`.

### Миграция
- Неразрушающая миграция схемы (`user_version` 1 → 2): системный плейлист и
  колонка `system`, сброс устаревшего исчерпанного цикла. Музыка,
  пользовательские плейлисты, настройки, расписание, ротация и история
  сохраняются.

