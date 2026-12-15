# Release 2.1.1 — независимая rendered UI проверка (VD-RADIO-RUNTIME-13-RENDER-VERIFY)

- Кандидат: `3adb9fa1d8c4adfe21e96a4a6a2b8404d1e26a6d` (код `d4fa702`, версия `2.1.1`), `/workspace/vanilla-dream`.
- Исполнитель: non-authoring независимый исполнитель. Tracked-исходники/тесты не изменялись; коммитов/пушей, production/VPS/Adminbot изменений не было.
- Стенд: локальный `frontend/dist` (собран из кандидата) + `frontend/tests/mock-server.mjs` на `127.0.0.1:4201`; временная копия mock-сервера `/tmp/opencode/vd-runtime13/mock-server-vd13.mjs` на `127.0.0.1:4202` для переключения состояний monitoring, 502 сбоя управления движком и silent MPEG для audio-персистентности (приложение и dist не менялись). Это local mock/Chromium, не production.
- Viewports: 1920×1080, 1366×768, 390×844, 320×568.
- Итог: **PASS** — материальных визуальных/функциональных дефектов по проверенным поверхностям не найдено.

## Проверенные сценарии и фактические наблюдения

### 1. UploadDialog / preflight / 507 / unavailable

- Индикатор диска над прогрессбаром (1366×768): `Занято 16,0 ГБ`, `Доступно для загрузки 14,0 ГБ`, `Системный резерв 6,00 ГБ`, `Резервируется операциями 4,00 ГБ`, `Всего 40,0 ГБ`; сегменты `40% / 35% / 15% / 10%` (used/available/reserve/reserved), aria-label содержит все значения, порядок meter→progress верный. На 1920×1080 диалог в bounds `x=570..1350, y=265..815`; overflow 0 на 1366/1920/390/320; на 390 диалог `x=12..378`, на 320 `x=12..308`.
- Preflight warning до XHR: при `available=1000 Б` и файле 2,00 КБ показано предупреждение `Выбрано 2,00 КБ · доступно для загрузки 1000 Б. Сервер проверит место при загрузке.`, строка `Ожидает подтверждения`, кнопка «Всё равно загрузить»; `/api/mock/upload-attempts` пуст, upload requests 0, строк ошибок 0. На 390/320 warning и кнопка целиком в viewport, overflow 0.
- Подтверждение «Всё равно загрузить» запускает XHR: ровно 1 строка ошибки `too-big.mp3 · Недостаточно свободного места на диске для загрузки файла. Доступно для загрузки: 1000 Б.`, без raw JSON; attempt записан (`batch_id=null`), warning исчез.
- Пересчёт при добавлении файлов до подтверждения: `2,00 КБ → 3,50 КБ`, 2 строки `Ожидает подтверждения`, upload requests 0; после подтверждения `Добавлено: 2`, attempts `first-large.mp3` (batch null) и `second-large.mp3` (batch `b1`).
- Ready queued файл учитывается: при `upload_delay_ms=5000` и available 2048→1536 файл `b-ready.mp3` остался `Ожидает` (не отправлен), добавление `c-new.mp3` дало warning `Выбрано 2,00 КБ · доступно для загрузки 1,50 КБ`, attempts ровно 1 (`a-uploading.mp3`). Live warning не срабатывает на uploading: `slow.mp3` загружается, available обновлён до 500 Б — warning отсутствует, файл остаётся `uploading`.
- 507 server-recorded: ровно 1 строка ошибки с причиной и доступным объёмом, через 500 мс дублей нет; 507 middleware на существующем batch (`b1`): 1 локальная строка `second-middleware.mp3` с `Доступно для загрузки: 1000 Б`, warning исчез, серверный batch содержит только `first-ok.mp3` (`added`), attempts 2 (второй с `batch_id=b1`). Одиночный middleware 507: 1 локальная строка, `localStorage` batch id `null`, attempts 1 (`batch_id=null`), warning 0. Multi-file подтверждение: `Добавлено: 2`, `Ошибки: 0`.
- Unavailable disk: компактное `Не удалось получить данные о месте на диске` + «Повторить», `.upload-disk__bar` отсутствует, фиктивных `Всего`/`0 Б` нет; после retry возвращаются реальные значения. При fail диск не блокирует preflight: файл авто-стартует и `Добавлено: 1`, warning 0.
- 390/320: warning/кнопка/ошибки помещаются, `scrollWidth - innerWidth = 0`, main overflow 0; page errors 0.

### 2. Публичный плеер и админские ошибки

- `/` и `/vanilla-dream/` при `status=error`, `reason=engine_sync_failed` (1920/1366/390): `.public-hero__title = Эфир временно недоступен`, подзаголовок `Станция временно не вещает. Попробуйте послушать позже.`, pill `Эфир временно недоступен`; строки «Очередь не передана движку» в body нет; сохранены `Vanilla Dream Radio`, логотип `Orbit`, цвет `#B9A5E8`, play-fab, скрыт прогресс трека; overflow 0.
- `engine_unavailable`: заголовок остаётся «Эфир временно недоступен», «Движок недоступен» не показан. Остановленная станция: «Не в эфире» (pill и заголовок), 390/320 overflow 0.
- Админка (1366): Overview при ошибке движка — pill с `is-error` (не `is-live`), eyebrow `ОШИБКА ЭФИРА`, заголовок `Очередь не передана движку`, `Ошибка: Не удалось запустить движок. Проверьте службу и журнал.`, `ID ошибки: err_sync_1234 / req_corr_5678`; «Трек в эфире» отсутствует, PlayerBar `СБОЙ ОЧЕРЕДИ`; overflow 0.
- SettingsPage services: Liquidsoap — `Ошибка`, ошибка и `ID ошибки: err_sync_1234 / req_corr_5678`; нет `Запускается`/`Запуск ещё не зафиксирован`; overflow 0.
- Toast ошибки управления (502): `Не удалось запустить движок. Проверьте службу и журнал. (ID: err_start_1, req_start_2)`; pill `Эфир остановлен`.

### 3. Monitoring UI (DomainsCard)

- Healthy: `Доступен`, DNS `OK`, HTTPS `OK`, сертификат `Действителен`, страница `200`, API `200`, эфир `В эфире`.
- API error 500: `Ошибка API`, HTTPS `OK`, сертификат `Действителен`, страница `200`, API `Ошибка (500)`, эфир `В эфире`; «Ошибка HTTPS»/«Недействителен» отсутствуют.
- Page error 503: `Ошибка страницы`, HTTPS `OK`, сертификат `Действителен`, страница `Ошибка (503)`, API `200`, эфир `В эфире`.
- Certificate invalid/expired: `Ошибка HTTPS`, HTTPS `Ошибка сертификата`, сертификат `Недействителен`/`Истёк`, страница `Недоступна`, API `Недоступен`, эфир `В эфире`.
- Broadcast no_stations/stopped/on_air/unavailable: общий статус остаётся `Доступен`; эфир `Станций нет` / `Остановлено намеренно` / `В эфире` / `Вещание не идёт`.
- Кнопки повышения primary в UI нет во всех состояниях (primary задаётся конфигурацией сервера); eligibility-логика `primaryEligible` отдельно проверена unit-тестами (50 passed). Desktop 1366 и mobile 390/320: overflow 0, page/console errors 0.

### 4. Навигация админки, настройки, переключатель станций

- Сайдбар desktop 1366: ровно `Обзор/Медиатека/Плейлисты/Расписание/Настройки`; блока «Управление» нет; ссылок «Все станции» 0; плейлисты (4) и аккаунт `owner / Владелец` на месте. Mobile 390: те же 5 пунктов в mobile nav, desktop nav отсутствует, виден `.mobile-bar` trigger; на 320 и 1920 overflow 0 на overview/settings/platform/admins.
- Owner settings: вкладки `Станция / Администраторы / Платформа`; Платформа содержит 7 карточек, включая `Системный резерв диска`, `Настройки по умолчанию`, «Домены и доступность», «Ресурсы сервера», «Резервные копии», «Общие службы»; заголовок «Настройки» один; выбранная станция сохраняется. Admins: `Учётные записи`, строка owner, внутренние вкладки `Администраторы / Приглашения`.
- Unsaved guard: черновик «Название станции» → `Есть изменения`; переход на Платформу открывает диалог «Есть несохранённые изменения»; «Остаться» сохраняет URL/черновик, «Не сохранять и перейти» переводит на `/admin/settings/platform`.
- Прямые ссылки/редиректы/история: `/admin/settings/admins`→Администраторы; `/admin/settings/platform`→Платформа; `/admin/settings/station`→`/admin/stations/vanilla-dream/settings` (Станция); `/admin/admins`→`/admin/settings/admins`; `/admin/platform`→`/admin/settings/platform`. Back/forward: Platform↔Admins↔Station корректны (Playwright admin13-nav и Browser Use).
- Выбранная станция и PlayerBar/audio: выбрана `second-radio` через переключатель, `sessionStorage=second-radio`, локальный `<audio>` создан; при переходах Платформа→Администраторы→Станция триггер остаётся `Текущая станция: Второе радио`, PlayerBar видим, `<audio>` (1 шт.) и его `src` не сбрасываются; в `admin13-nav.spec.ts` с реальными silent MPEG-кадрами также подтверждены метка «Локально» и неизменность src/потока.
- Обычный приглашённый админ (`invited`, `can_create=0`): только вкладка `Станция`; owner-контента/«Опасных действий»/резерва нет; прямые `/admin/settings/platform` и `/admin/settings/admins` показывают «Раздел доступен только владельцу платформы.», вкладок/контента нет, запросов `/api/platform/*` за навигацию 0.
- Owner без станций: `/admin/settings`→`/admin/settings/platform` (3 вкладки, резерв виден), `/admin/settings/admins` доступен (`Станции не назначены`), `/admin/settings/station` показывает «Нет доступных радиостанций» + «Создать радио»; пустой селектор: «Нет доступных станций», «Все станции», «Создать радио», Escape закрывает.
- StationSelector: 12 станций (10 extra + длинное имя + текущая) — 12 опций, searchbox, список скроллится (`scrollHeight 644 > clientHeight 483`, `overflowY:auto`), bounds desktop `x=12..316, y=137..760` (в 1366×768), mobile 390 `x=78..382, y=64..836`; длинное имя обрезается ellipsis и имеет полный `title`; пустой поиск даёт «Ничего не найдено»; Escape и outside-click закрывают. Owner видит «Все станции» и «Создать радио»; admin `can_create=0` — только «Все станции».

## Автоматические проверки (фактические числа)

- `cd frontend && npm run build`: exit 0 (только существующее Vite-предупреждение о размере chunk).
- Targeted unit: `npx vitest run tests/unit/registration-status.test.ts tests/unit/normalize.test.ts` — **2 files, 50 passed** (14 + 36).
- Targeted Playwright на финальном dist (порт 4199): `storage13` + `admin13-nav` + `origins` + `public04` + `network08` + `experience12-player` + `experience12-motion` — **92 passed (4.4m), exit 0**:
  - network08 23, experience12-player 16, origins 15, storage13 15, public04 13, admin13-nav 8, experience12-motion 2.
  - Включает `storage13` тесты preflight recalc/auto-start/server-recorded 507/middleware existing batch/single middleware/ready queued/live warning/unavailable/no-fake-zeros/polling/reserve/390-320 fit; `admin13-nav` — sidebar/tabs/ACL/unsaved/history/station+audio/selector; `origins` — monitoring distinct statuses; `public04`/`network08` — публичные и админские ошибки/ID/toast.
- Custom rendered-evidence script (Playwright, `/tmp/opencode/vd-runtime13/verify-evidence.cjs`): exit 0; 6 trace-сессий, 6 видео, 29 Playwright-скриншотов + Browser Use скриншоты.
- Console/page errors: page errors 0 во всех поверхностях; app console errors 0, кроме ожидаемых браузерных network-записей для намеренно смоделированных HTTP-ошибок: 507 upload (3), 503 storage/disk unavailable (8), 502 station/start toast (1).

## Evidence

- Структурированные наблюдения/метрики/console/overflow/viewports/screenshot paths: [`rendered-evidence.json`](rendered-evidence.json).
- Независимый Browser Use отчёт: [`browser-use-independent.md`](browser-use-independent.md).
- Скриншоты (PNG, этот каталог): Browser Use `bu-*.png` (upload indicator/warning/507/unavailable/confirmed/ready-queued/live-no-false-warning; public error/stopped; admin overview/services/toast; monitoring states; nav/settings/admin/empty/selector) и Playwright `pw-*.png` (upload 1366/1920/390/320, warning 1366/390/320, 507 server/single/middleware, preflight recalc, confirmed, unavailable; public error 1366/1920/390, stopped 390; admin overview/services/toast/platform; monitoring healthy/api/page/cert-invalid/cert-expired/broadcast states 1366/390).
- Playwright traces: `/tmp/opencode/vd-runtime13/traces/{upload,public,monitoring,admin-toast,admin-errors,admin}.zip`.
- Playwright videos: `/tmp/opencode/vd-runtime13/videos/page@*.webm` (6 файлов; точные пути в `rendered-evidence.json`).
- Target suite log: `/tmp/opencode/vd-runtime13/targeted-playwright.log`.

## Ограничения

- Только локальный mock/Chromium; production/VPS/Icecast/Liquidsoap/домены/Adminbot не проверялись (deploy и live-раздел `release-2.1.1.md` остаются отдельными).
- Для monitoring-вариантов, 502-toast и silent MPEG в Browser Use использована временная копия mock-сервера в `/tmp/opencode/vd-runtime13/` (только тестовые контролы; исходники приложения и `dist` не менялись).
- Выбор файлов в Browser Use выполнялся через CDP `DOM.setFileInputFiles`; клики — реальными координатами. Системный file picker ОС не открывался.
- Ожидаемые браузерные network-записи 507/503/502 сохранены в JSON честно; ошибок приложения (`pageerror`/uncaught) нет.
