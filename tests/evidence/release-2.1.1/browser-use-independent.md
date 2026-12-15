# Независимая Browser Use проверка — VD-RADIO-RUNTIME-13-RENDER-VERIFY (2.1.1)

- **Актуальный кандидат повторной проверки:** `61d153b8fe5a95d07399711f28bb301a646c2065` (код `61d153b`, база `d4fa702`/evidence `ca4768e`, версия `2.1.1`), `/workspace/vanilla-dream`.
- Предыдущий проверенный кандидат базовой UI-проверки: `3adb9fa1d8c4adfe21e96a4a6a2b8404d1e26a6d` (код `d4fa702`) — разделы 1–4 ниже сохранены как base evidence.
- Исполнитель: non-authoring, tracked-файлы не изменялись, production/VPS/Adminbot не затрагивались.
- Инструмент: реальный Chromium через MCP Browser Use (`browser_exec`, `click_at_xy`, `DOM.setFileInputFiles`, `Emulation.setDeviceMetricsOverride`, `capture_screenshot`) на локальном стенде.
- Стенд: пересобранный `frontend/dist` из `61d153b8` + `frontend/tests/mock-server.mjs` на `127.0.0.1:4201`; для сценариев мониторинга с разными состояниями и сбоя управления движком использована временная копия mock-сервера `/tmp/opencode/vd-runtime13/mock-server-vd13.mjs` на `127.0.0.1:4202` (добавлены только тестовые контролы `/api/mock/domains-scenario`, `/api/mock/fail-start` и валидные silent MPEG-кадры на `/slug/radio.mp3`; приложение и dist не менялись).
- Важно: это локальный mock/Chromium, не production Icecast/Liquidsoap/VPS.

## 0. Повторная проверка исправления 507 на 61d153b8 — PASS

На базе `d4fa702` длинный текст 507 в `.upload-item--error .upload-item__meta` обрезался многоточием на узких экранах. На `61d153b8` изменены CSS (`white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere`) и `UploadDialog.tsx` (`title` + авто-scroll к ошибке); добавлен `storage13` тест на 390/320.

Реальные действия Browser Use (Chromium, `click_at_xy`, CDP `DOM.setFileInputFiles`) и наблюдения:

- **390×844, server-recorded 507**: открыто окно «Загрузка музыки», выбран `too-big.mp3` при `available=1000 Б`, подтверждено «Всё равно загрузить». Показана 1 строка ошибки; текст `.upload-item--error .upload-item__meta` полностью: `2,00 КБ · Недостаточно свободного места на диске для загрузки файла. Доступно для загрузки: 1000 Б.`; computed style `whiteSpace=normal, overflow=visible, textOverflow=clip, overflowWrap=anywhere, lineHeight=14.7px`; `clientWidth 290 = scrollWidth 290`, `clientHeight 29 = scrollHeight 29`; rect meta `top 587.1, bottom 616.2`, строка `top 562.4, bottom 689.0` — в viewport 390×844; `title` содержит полный текст; overflow 0. Скриншот `bu-upload-507-error-390.png` обновлён; визуально текст виден целиком, без ellipsis.
- **320×568, server-recorded 507**: полный текст в 2 строки; style тот же; `clientWidth 220 = scrollWidth 220`, `clientHeight 44 = scrollHeight 44`; rect meta `top 372.0, bottom 416.0`, строка `top 347.0, bottom 489.5` — в viewport 320×568; overflow 0; `title` полный. Авто-scroll через `requestAnimationFrame` в фоновой вкладке Chromium может задерживаться: после активации/кадра `scrollIntoView` прокрутил контент (в Playwright `dialogBody.scrollTop=267`), error row оказался в viewport; визуально текст полностью виден. Скриншот `bu-upload-507-error-320.png` обновлён.
- **390×844, middleware 507 на существующем batch (multi-file)**: сначала `first-ok.mp3` добавлен (`Добавлен`, batch `b1`), затем `upload_507_middleware=1`, `available=1000`, выбран `second-middleware.mp3`, подтверждение. Итог: 1 локальная строка ошибки `second-middleware.mp3` с полным текстом `2,00 КБ · Недостаточно свободного места на диске для загрузки файла. Доступно для загрузки: 1000 Б.`; meta `290/290`, `inViewport=true`; нормальная added-строка `first-ok.mp3 / 1,18 КБ / Добавлен` сохранила `whiteSpace=nowrap, overflow=hidden, textOverflow=ellipsis` и не сломана; overflow 0. Скриншот `bu-upload-507-middleware-390.png` обновлён; визуально видны обе строки и полный текст ошибки.

## 1. UploadDialog / preflight / 507 / unavailable (base evidence 3adb9fa/d4fa702)

Действия и наблюдения (1366×768, 1920×1080, 390×844, 320×568):

- Через медиатеку (`/admin/stations/vanilla-dream/library`) реальным кликом открыто модальное окно «Загрузка музыки».
- Индикатор `.upload-disk`: `Занято 16,0 ГБ`, `Доступно для загрузки 14,0 ГБ`, `Системный резерв 6,00 ГБ`, `Резервируется операциями 4,00 ГБ`, `Всего 40,0 ГБ`; сегменты `40% / 35% / 15% / 10%` (used/available/reserve/reserved), легенда с 4 swatch; расположен над `.upload-progress`. Overflow `0` на 1366 и 1920; на 1920 диалог `x=570..1350, y=265..815`. На 390/320 также overflow `0`, диалог `x=12..378` и `x=12..308` (screenshot 1366/1920: `bu-upload-indicator-1366.png`, `bu-upload-indicator-1920.png`; Playwright дополнительно снял 390/320).
- Preflight warning: при `available=1000 Б` выбран `too-big.mp3` (2,00 КБ). До старта XHR показано `Выбрано 2,00 КБ · доступно для загрузки 1000 Б. Сервер проверит место при загрузке.` и кнопка «Всё равно загрузить»; строка файла `Ожидает подтверждения`; `/api/mock/upload-attempts` пуст; ошибок в строках нет.
- На 390/320 warning и кнопка внутри viewport, горизонтального overflow нет (`bu-upload-warning-1366.png`, `bu-upload-warning-390.png`, `bu-upload-warning-320.png`).
- Реальный клик «Всё равно загрузить» на 320 запустил XHR; показана ровно одна строка ошибки `too-big.mp3 · Недостаточно свободного места на диске для загрузки файла. Доступно для загрузки: 1000 Б.`, attempt `too-big.mp3` записан (`batch_id=null`); warning исчез; overflow 0. **Исторический дефект базы `d4fa702`, найденный Reviewer: на 390/320 `.upload-item__meta` обрезал этот текст ellipsis; исправление на `61d153b8` подтверждено в разделе 0, файлы `bu-upload-507-error-320.png` и `bu-upload-507-error-390.png` заменены актуальными.**
- Пересчёт до подтверждения: добавление второго файла изменило warning с `Выбрано 2,00 КБ` на `Выбрано 3,50 КБ`, оба файла `Ожидает подтверждения`, XHR не стартовал; после подтверждения `Добавлено: 2`, attempts: `first-large.mp3` (batch null) и `second-large.mp3` (batch `b1`) (`bu-upload-preflight-recalc-1366.png`, `bu-upload-confirmed-1366.png`).
- Ready queued + пересчёт: при загрузке `a-uploading.mp3` (`upload_delay_ms=5000`, available 2048→1536) второй файл `b-ready.mp3` остался `Ожидает` (готов, не отправлен); добавление `c-new.mp3` дало warning `Выбрано 2,00 КБ · доступно для загрузки 1,50 КБ`, attempts содержал только `a-uploading.mp3` (`bu-upload-ready-queued-1366.png`).
- Live warning не срабатывает ложно на уже uploading файле: во время загрузки `slow.mp3` (2 КБ, available уменьшен до 500 Б и обновлён кнопкой refresh) индикатор показал `Доступно для загрузки 500 Б`, строка осталась `uploading`, `.upload-disk-warning` отсутствовал (`bu-upload-live-no-false-warning-1366.png`).
- Middleware 507: при `upload_507_middleware=1` и `available=1000 Б` одиночный `single-middleware.mp3` после подтверждения дал ровно одну локальную строку ошибки с причиной и `Доступно для загрузки: 1000 Б`, warning исчез, `localStorage` batch id отсутствует, attempt записан (`batch_id=null`), overflow 0 на 390 (`bu-upload-507-middleware-390.png`).
- Disk unavailable: при `fail=1` показано компактно `Не удалось получить данные о месте на диске` + «Повторить»; `.upload-disk__bar` отсутствует, текстов `Всего` и `0 Б` нет. После `fail=0` и клика «Повторить» появились реальные значения (`Всего 90,3 ГБ`, `Доступно для загрузки 35,2 ГБ`, `Системный резерв 3,00 ГБ`) (`bu-upload-unavailable-1366.png`).

## 2. Публичный плеер и админские ошибки

- Публичный `/` и `/vanilla-dream/` при `status=error`, `reason=engine_sync_failed` (1366×768 и 390×844): крупный заголовок `Эфир временно недоступен`, подзаголовок `Станция временно не вещает. Попробуйте послушать позже.`, pill `Эфир временно недоступен`; технической строки `Очередь не передана движку` в body нет; switcher `Vanilla Dream Radio`, логотип `Orbit`, цвет `#B9A5E8`, play-fab присутствует, прогресса трека нет; overflow 0 (`bu-public-error-1366.png`, `bu-public-error-390.png`).
- При `reason=engine_unavailable` заголовок остаётся `Эфир временно недоступен`, `Движок недоступен` в body отсутствует.
- Остановленная станция (`desired=stopped`): заголовок и pill `Не в эфире`, overflow 0 на 390 (`bu-public-stopped-390.png`).
- Админка (1366×768): обзор `/admin/stations/vanilla-dream` при ошибке движка — pill `Очередь не передана движку` с классом `is-error` (не `is-live`), eyebrow `ОШИБКА ЭФИРА`, заголовок `Очередь не передана движку`, текст `Ошибка: Не удалось запустить движок. Проверьте службу и журнал.` и `ID ошибки: err_sync_1234 / req_corr_5678`; `Трек в эфире` отсутствует; PlayerBar `СБОЙ ОЧЕРЕДИ`; overflow 0 (`bu-admin-overview-error-1366.png`).
- Настройки станции, панель «Службы станции»: Liquidsoap — `Ошибка`, `Последний запуск: 25 нояб., 00:00`, текст ошибки и `ID ошибки: err_sync_1234 / req_corr_5678`; слов `Запускается` и `Запуск ещё не зафиксирован` нет; overflow 0 (`bu-admin-services-error-1366.png`).
- Сбой управления (custom mock `fail-start`, 502): реальный клик по «Запустить эфир для всех слушателей» показал toast `Не удалось запустить движок. Проверьте службу и журнал. (ID: err_start_1, req_start_2)`; pill остался `Эфир остановлен`; overflow 0 (`bu-admin-toast-error-1366.png`).

## 3. Monitoring UI (DomainsCard) на `/admin/settings/platform`

Временный mock-контрол переключал `domains-scenario`, затем реальный клик «Проверить»; замерялись `data-part` статусы и overflow:

| Сценарий | Общий статус | DNS / HTTPS / Сертификат / Страница / API / Эфир |
| --- | --- | --- |
| healthy | Доступен | OK / OK / Действителен / 200 / 200 / В эфире |
| api_error | Ошибка API | OK / OK / Действителен / 200 / Ошибка (500) / В эфире; нет «Ошибка HTTPS», «Недействителен» |
| page_error | Ошибка страницы | OK / OK / Действителен / Ошибка (503) / 200 / В эфире |
| cert_invalid | Ошибка HTTPS | OK / Ошибка сертификата / Недействителен / Недоступна / Недоступен / В эфире |
| cert_expired | Ошибка HTTPS | OK / Ошибка сертификата / Истёк / Недоступна / Недоступен / В эфире |
| broadcast_no_stations | Доступен | OK / OK / Действителен / 200 / 200 / Станций нет |
| broadcast_stopped | Доступен | OK / OK / Действителен / 200 / 200 / Остановлено намеренно |
| broadcast_on_air | Доступен | OK / OK / Действителен / 200 / 200 / В эфире |
| broadcast_unavailable | Доступен | OK / OK / Действителен / 200 / 200 / Вещание не идёт |

- Кнопки «сделать основным» на странице нет во всех сценариях; primary задаётся только конфигурацией сервера. Eligibility-логика дополнительно покрыта unit-тестами `registration-status.test.ts` и `normalize.test.ts` (50 passed).
- Desktop 1366×768 и mobile 390×844/320×568: overflow 0; screenshots `bu-monitoring-healthy-1366.png`, `bu-monitoring-api-error-1366.png`, `bu-monitoring-page-error-1366.png`, `bu-monitoring-cert-invalid-1366.png`, `bu-monitoring-cert-expired-1366.png`, `bu-monitoring-broadcast-no-stations-1366.png`, `bu-monitoring-broadcast-unavailable-1366.png`, `bu-monitoring-mobile-390.png`.

## 4. Навигация админки, единые настройки, переключатель станций

- Desktop 1366×768 `/admin/stations/vanilla-dream`: сайдбар содержит ровно `Обзор / Медиатека / Плейлисты / Расписание / Настройки`, блок «Управление» отсутствует, ссылок `Все станции` в сайдбаре/странице 0, список плейлистов и аккаунт `owner / Владелец` присутствуют; overflow 0 (`bu-admin-nav-1366.png`).
- Mobile 390×844: desktop nav отсутствует, mobile nav содержит те же 5 пунктов, виден `.mobile-bar .station-selector__trigger`, нет «Управление»/«Все станции»; overflow 0; на 320×568 overflow 0; settings и platform на 320/1920 также overflow 0 (`bu-admin-nav-mobile-390.png`).
- Единые настройки owner: на `/admin/stations/vanilla-dream/settings` вкладки `Станция / Администраторы / Платформа`. Реальный клик по «Платформа» → URL `/admin/settings/platform`, 7 карточек: `Настройки по умолчанию`, `Квантовое перемешивание`, `Домены и доступность`, `Ресурсы сервера`, `Системный резерв диска`, `Резервные копии`, `Общие службы`; selected station сохранена (`Текущая станция: Vanilla Dream Radio`), заголовок «Настройки» один (`bu-admin-settings-platform-1366.png`, `bu-admin-settings-platform-reserve-1366.png`).
- «Администраторы»: URL `/admin/settings/admins`, внутренние вкладки `Администраторы / Приглашения`, строка `owner / Владелец / Может создавать радио / Все станции (1)`; дублирующих форм нет (`bu-admin-settings-admins-1366.png`).
- Unsaved guard: ввод черновика в «Название станции» → статус `Есть изменения`; клик «Платформа» показал диалог «Есть несохранённые изменения» с кнопками «Остаться» и «Не сохранять и перейти»; «Остаться» сохранил URL и черновик, «Не сохранять и перейти» перевёл на `/admin/settings/platform` (`bu-admin-settings-guard-1366.png`).
- Прямые ссылки и история: `/admin/settings/admins` → Администраторы; `/admin/settings/platform` → Платформа; `/admin/settings/station` → `/admin/stations/vanilla-dream/settings` (Станция); `/admin/admins` → `/admin/settings/admins`; `/admin/platform` → `/admin/settings/platform`. Back/forward по вкладкам: Platform → Admins → back Platform → back Station → forward Platform → forward Admins.
- Selected station + PlayerBar/audio: добавлена станция `second-radio`; через переключатель выбрана «Второе радио» (`sessionStorage=second-radio`, URL `.../second-radio/settings`), нажата локальная кнопка прослушивания; на вкладках Платформа → Администраторы → Станция триггер остаётся «Текущая станция: Второе радио», `sessionStorage` не меняется, `.player-bar` видим, один `<audio>` с тем же `src` (не сбрасывается); screenshot `bu-admin-settings-station-audio-1366.png`. Загрузка аудио и метка «Локально» дополнительно проверены в `admin13-nav.spec.ts`.
- Обычный приглашённый админ (`invited`, role admin, `can_create=0`): вкладки настроек только `Станция`; `Опасные действия`/`Системный резерв диска` отсутствуют; прямой `/admin/settings/platform` и `/admin/settings/admins` показывают «Раздел доступен только владельцу платформы.», owner-контента нет, вкладок нет, сетевых запросов `/api/platform/*` за навигацию 0 (`bu-admin-settings-admin-1366.png`, `bu-admin-settings-admin-denied-1366.png`).
- Owner без станций (`/api/mock/empty-stations`): `/admin/settings` → `/admin/settings/platform`, вкладки все 3, резерв диска виден; `/admin/settings/admins` показывает `Станции не назначены`; `/admin/settings/station` показывает «Нет доступных радиостанций» и «Создать радио»; пустой селектор показывает `Нет доступных станций`, «Все станции», «Создать радио»; Escape закрывает (`bu-admin-settings-empty-station-1366.png`, `bu-admin-selector-empty-1366.png`).
- Station selector (12 станций + длинное имя): desktop 1366 — 12 опций, searchbox, список `scrollHeight 644 > clientHeight 483`, `overflowY: auto`, bounds `x=12..316, y=137..760` в viewport 1366×768, кнопки «Все станции» и «Создать радио»; длинное имя обрезано `ellipsis` (`overflow:hidden`, `whiteSpace:nowrap`, `clipped:true`), `title` содержит полное имя; поиск `нет-такой-станции` даёт `Ничего не найдено` (`bu-admin-selector-desktop-1366.png`).
- Mobile selector 390×844: 12 опций, bounds `x=78..382, y=64..836` внутри 390×844, overflow 0; Escape и клик вне меню закрывают (`bu-admin-selector-mobile-390.png`).
- Право создания: обычный admin `staff` (`can_create=0`) видит в меню только «Все станции», «Создать радио» отсутствует.

## Ограничения

- Локальный mock/Chromium; production Icecast/Liquidsoap/домены/VPS не проверялись.
- Для разных состояний monitoring и сбоя управления использован временный mock с тестовыми контролами (см. выше); UI и `frontend/dist` не изменялись.
- Интерактивные действия выполнялись реальными координатными кликами Browser Use; выбор файлов — через CDP `DOM.setFileInputFiles` (эквивалент выбора в системном диалоге; сам системный диалог ОС не открывался).
- Browser Use не является заменой Playwright-проверкам: систематические console/page error и геометрия дополнительно зафиксированы в `rendered-evidence.json` и `verification-summary.md`.
- Повторная проверка `61d153b8` выполнена точечно: server-recorded 507 (390/320/1366), multi-file server 507 (390), middleware 507 при существующем batch (390/320) и single middleware (320); `admin13-nav`/`public04` не перезапускались, так как их код не менялся относительно базы `d4fa702`. В фоновой вкладке Chromium `requestAnimationFrame` может задерживаться — авто-scroll к ошибке проверен после активации вкладки и отдельным active-page Playwright тестом.
