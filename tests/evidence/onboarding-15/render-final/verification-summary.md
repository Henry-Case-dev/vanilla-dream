# VD-RADIO-ONBOARDING-15-RENDER-VERIFY — итог независимой проверки (финальный кандидат)

**Вердикт: PASS** — кандидат `828107f8e1e4b56a083251a255d85a4e236559ea`
(`fix(frontend): raise primary link hint contrast to WCAG AA` поверх
`be259b6` review fixes, `249baa1` VISUAL, `d29d70e` FLOW; версия 2.1.3).

Проверка выполнена независимым non-authoring executor в detached worktree
`/scratch/vdr-o15-render` (HEAD `828107f8e1e4b56a083251a255d85a4e236559ea`,
tracked-дерево чистое) на локальном mock-стенде
`frontend/tests/mock-server.mjs` (порт 4201, `dist` кандидата) в Chromium
(Playwright 1.64.0) и Browser Use (реальные CDP-клики). Исходники/тесты не
редактировались, коммиты/push/деплой не выполнялись; production/VPS/Adminbot/
harness/секреты не затрагивались (`git status --short`: только
`?? frontend/node_modules`, `?? tests/evidence/onboarding15-render/`).

## 1. Исправление O15-RENDER-01 — подтверждено

`be259b6` исправил возобновление и привязку guided-пути; проверено независимо
Playwright-скриптом (`scripts/flow-verify.mjs`, 11/11 сценариев) и Browser Use
реальными кликами (`browser-use.log`):

- **Точный сценарий поручения:** приглашённый admin без станций + `can_create`
  → принять приглашение → авто-диалог «Создать радио» + блок
  «Первый эфир / Шаг 1 из 3 / Создайте своё радио» → ровно одна primary-кнопка
  «Создать радио» (header-дубля нет) → закрыть X → честное пустое состояние
  «Нет доступных станций» / «Создайте первое радио — оно появится пустым и
  остановленным.», `Первый запуск` виден, `localStorage` статус `skipped`,
  reload/новая вкладка не открывают диалог самопроизвольно → нажать
  «Первый запуск» → диалог открыт, блок «Создайте своё радио» активен,
  `localStorage` = `{"status":"active","resumed":true}` → создать станцию
  (кириллица «Сиреневый маяк», авто-slug `sirenevyy-mayak` → правка
  `mayak-radio`, «Другой значок» меняет логотип) → URL
  `/admin/stations/mayak-radio/library`, `?upload` снят, штатный `UploadDialog`
  открыт один раз, блок «Шаг 2 из 3» активен, станция `desired=stopped/status=off`,
  POST `/station/start` = 0, одна запись создания станции.
- **Однократность `?upload=1`:** reload/back/forward не открывают `UploadDialog`
  повторно; после закрытия окна пустая медиатека показывает «Добавьте музыку»,
  одну кнопку «Загрузить музыку» и dropzone, без toolbar/таблицы/поиска.
- **Повторный X и skip:** повторное закрытие блока на шаге 1 снова пишет
  `skipped`, блок скрыт и не открывается самопроизвольно; на шаге 2 (Library X)
  и шаге 3 (Overview X) skip сохраняется после reload, блок не навязывается,
  ручной запуск эфира остаётся доступным. Две вкладки синхронизируются через
  storage event; reload/новая вкладка сохраняют skip; Library «Первый запуск»
  реактивирует блок для skipped/completed станции и переживает reload.
- **Completed resume / отсутствие повторного курса:** после полного цикла
  (создание → импорт → on_air → «Готово», статус `completed`) новая станция
  через переключатель открывает `library?upload=1` с `UploadDialog`, но **без**
  блока курса; Library и пустой AllStations «Первый запуск» для completed
  аккаунта работают, создание после возобновления открывает
  `library?upload=1` + активный блок.
- **Owner / опытный admin / Settings delete:** новая станция владельца
  (`owner-empty`) открывает `library?upload=1` с `UploadDialog` и **без** блока;
  существующие станции owner и primed admin с назначенной станцией блока не
  получают; назначенный admin с `can_create=true` создаёт вторую станцию без
  повторного курса, соседняя вкладка остаётся на прежней станции. Удаление
  станции из Настроек (`SettingsPage` → «Удалить радио» → подтверждение)
  очищает scoped onboarding state (ключей с station id/slug не остаётся), после
  чего добровольный «Первый запуск» снова создаёт станцию через
  `library?upload=1` + активный блок.
- **Assign/no-right/admin boundary:** назначенная станция (can_create
  true/false) ведёт в неё без курса, `Создать радио` в chooser есть только при
  `can_create=true`; `can_create=false` без станций — честное «У вас пока нет
  доступных радиостанций» / «Доступ к радиостанциям назначает владелец
  платформы.», без кнопок создания/блока/мутаций; admin без owner-вкладок,
  опасных действий и `.pb-engine`, `/api/platform/admins` = 403.
- **Ошибки/токены:** сетевой abort + 502 после серверного создания сохраняют
  черновик/логотип/id ошибки, все 3 попытки идут с одним idempotency-key,
  создана ровно одна станция; поздний ответ после ухода со страницы не
  переключает станцию; used/revoked token — честные сообщения; username conflict
  остаётся на форме; network-сбой `/api/auth/me` даёт «Повторить проверку»
  (без ссылки входа), отсутствие сессии — отдельное сообщение и ссылка «Войти»
  на `/admin/login` без цикла retry; `/api/auth/me` после ошибки не опрашивается.
- **Отмена загрузки / batch:** при отмене после полного multipart-тела сервер
  завершает импорт, а UI не показывает оптимистичный успех («Добавлено: 0»,
  «Загрузка отменена», «Шаг 2 из 3», без «Музыка добавлена»); после reload
  виден фактический трек и «Шаг 3 из 3 / Музыка добавлена». Partial batch
  (good + bad) даёт «Добавлено: 1 / Ошибки: 1», импортирован только валидный
  файл (2 трека всего).
- **ACL revoke:** 403/отзыв убирают onboarding, показывают «Доступ к станции
  отозван» и «Доступные станции»; фактический mock ACL 403 для admin без
  станции даёт тот же честный экран (`extra-results.json`).

## 2. Исправление O15-RENDER-02 — подтверждено

Реальный браузер, композит полупрозрачного фона (`visual-results.json`):

| Элемент | Цвет текста | Композитный фон | Contrast ratio | Порог AA |
| --- | --- | --- | --- | --- |
| `.links-panel .link-row--primary .link-row__hint` 1366×768 | `rgb(170,164,181)` | `rgb(47,43,62)` | **5.65:1** | ≥4.5 ✅ |
| то же на 390×844 | `rgb(170,164,181)` | `rgb(47,43,62)` | **5.65:1** | ≥4.5 ✅ |
| non-primary `.link-row__hint` (1366/390) | `rgb(135,129,145)` | `rgb(28,27,37)` | **4.53:1** | ≥4.5 ✅ |
| primary label | `rgb(242,239,247)` | `rgb(47,43,62)` | **12.01:1** | ≥4.5 ✅ |
| primary URL | `rgb(170,164,181)` | `rgb(47,43,62)` | **5.65:1** | ≥4.5 ✅ |
| public DetailsSheet primary label / URL | — | `rgb(34,30,47)` | **14.28:1 / 6.72:1**, hint отсутствует | ≥4.5 ✅ |

До исправления (baseline/предыдущий кандидат) primary hint был 3.63:1; теперь
5.65:1 (фактически 5.65 при ожидании ~5.66). Ключевые пары AA: стоп-кнопка
5.11, старт-кнопка 5.00, metric label 4.53, metric value 14.98, page title
16.67, nav inactive 7.37, queue time/sub 7.05, sidebar role 4.73.

Обложка Обзора: **288×288** на 1920×1080 и 1366×768 (baseline 288×288, не
уменьшена), 390/320 = 224×224, landscape 844×390 = 200×200, zoom200
683×384@DPR2 = 224×224; fallback 404 = **288×288**, логотип квадратный,
overflow 0; mobile/zoom overflow 0.

## 3. Инструментальные проверки на `828107f`

| Проверка | Результат | Лог |
| --- | --- | --- |
| `npm run typecheck` | exit 0, чисто | `typecheck.log` |
| `npm run test:unit` | **260 passed / 23 files** | `unit.log` |
| `npm run build` | exit 0 (только Vite warning chunk >500 kB) | `build.log` |
| `npx playwright test --reporter=list` | **256 passed, 0 failed, 0 skipped** (10.6m), exit 0 | `playwright-full.log` |

В полном Playwright: `onboarding15.spec.ts` — **20** тестов, `visual15-ui.spec.ts`
— **7** тестов, а также `usability14-a/b/c-ui`, `admin13-nav`, `origins`,
`public04`, `public-player-source`, `experience12-*` (Premium Player) и все
остальные существующие спеки. `test.skip/only/fixme` в `onboarding15.spec.ts`,
`visual15-ui.spec.ts`, `unit/onboarding.test.ts` отсутствуют. Проверка
«не fake oracle»: onboarding-тесты проходят реальные UI-шаги приглашения/
создания/загрузки/старта через mock API, сверяют серверные счётчики
(`/api/admin/stations/.../tracks`, `upload-attempts.body_complete`,
`station-create-log`, idempotency-key), реальные scoped-ключи localStorage и
статусы; visual-тесты считают реальные `getBoundingClientRect`/computed styles
и contrast-композит, а также overflow/roles; новый contrast-тест `828107f`
измеряет фактические стили `.link-row__hint`, label и URL, а не наличие класса.

Независимые скрипты: `flow-verify` — **11/11 pass**; `extra-verify` — **3/3
pass**; `visual-verify` — pass; `onboarding-visual` — **6/6 viewports pass × 12
состояний (72 PNG), overflow 0 везде**; `public-origins-smoke` — pass. Ошибок
`pageerror`/непредусмотренных `console.error` в собственных сценариях нет
(ожидаемые сетевые abort/403/507/404 ресурсные сообщения отфильтрованы, как и
в существующих спеках).

## 4. Визуальные метрики до/после (независимое измерение)

Baseline: `main` `55d82d2`, `/workspace/vanilla-dream/tests/evidence/onboarding-15/baseline-metrics.json`
(копии 6 ключевых before-PNG в `before/`). After: `828107f`, `visual-results.json`.

| Метрика | До | После |
| --- | --- | --- |
| Обложка Обзора 1920×1080 / 1366×768 | 288×288 / 288×288 | **288×288 / 288×288** |
| Обложка 390×844 / 320×568 / landscape / zoom200 | 224 / 224 / 200 / 224 | **224 / 224 / 200 / 224** |
| Обложка fallback (cover 404, 1920 и 1366) | — | **288×288**, геометрия совпадает, overflow 0 |
| Верхние кромки «О станции»/«Вещание» (1920 и 1366) | Δ14 px | **Δ0 (156.39/156.39)** |
| Верх очереди/ссылок (1366) | Δ14 px | **Δ0** |
| Доля очереди (1366) | — | **59.1%** (60/40) |
| Primary link hint contrast | 3.63:1 | **5.65:1** (1366 и 390) |
| Library bulk сдвиг таблицы | — | **0 px** |
| Mobile/zoom overflow (390/320/landscape/683×384) | 0 | **0** (вкл. Schedule disabled with rules 390) |
| PlayerBar `.pb-engine` owner/admin | 1 / 0 | **1 / 0** (admin: 0 кнопок `.pb-air`, локальные контролы 2) |
| First launch touch target desktop / coarse | — | **96.8×24 / 104.8×44** (Library и AllStations) |

Дополнительно подтверждено: 3 KPI на одной поверхности без иконок-карточек,
«Нет данных» для неизвестных слушателей (не 0), «Расписание выключено» без
warning, остановленный эфир без устаревшего трека/прогресса/текущей строки,
действия очереди видимы без hover (36×36 touch на mobile, Tab-focus outline
2px solid), primary-ссылка первой, остальные — строки-разделители, копирование
и открытие различаются; Settings clean (одна недоступная «Сохранить», нет
«Отмена»/«Нет изменений»/draft hint, один canonical URL с копированием,
наследуемый «По умолчанию — 128 кбит/с», объяснение видимости), dirty
(«Есть изменения», активные «Сохранить»/«Отмена», slug-warning только после
изменения slug, контекстный restart warning только при смене битрейта); admin
без tab-strip/опасных действий/owner API; Library empty/tracks/bulk/preview
(реальный MP3-стрим показывает preview-chip)/storage+disk значения; Schedule
**4 различимых состояния** (enabled/disabled × no rules/rules): в каждом ровно
одна primary-кнопка («Новое правило» или «Включить расписание»); при disabled
с сохранёнными правилами таблица остаётся видимой с пояснением «не
применяются», secondary «Добавить», «Новое правило» в шапке скрыта, week/day
сетки скрыты; long Cyrillic name + no art (fallback 288×288, ellipsis с title,
overflow 0 на 1366/390); reduced-motion transition 1e-05s; mobile nav 5
непересечённых пунктов; 320 tabs fit.

Визуально просмотрены before/after PNG (Overview 1366/1920, Settings 1366/1920,
PlayerBar, mobile/zoom/fallback, Library empty/tracks/bulk, Schedule 4 state,
admin settings, long name/no art, public DetailsSheet/About, onboarding step1/
empty/upload/step3/error/starting/final 390 и др.): обложка не уменьшена,
карточки настроек выровнены, иерархия и спокойные состояния соответствуют ТЗ;
primary link hint читается на тонированной поверхности.

## 5. Полный human-like путь до первого звука (mock)

В `flow-verify` и Browser Use пройдено: приглашение → X/резюме → создание →
реальный MP3 (10075 байт, 1.2 c, 64 kbps, sha256
`7d0cd033…f82653`, `fixtures/verify-tone.mp3`) через UI с индикатором
«Загрузка…»/«Добавлено: 1» → 507/duplicate/bad smoke → CTA → Overview с
системной «Вся медиатека» и зелёной кнопкой → эфир не стартует сам; ручной
режим «Автоматически» сохраняется через reload и не перезаписывается onboarding
(затем явно возвращён «Плейлист») → ошибка старта/retry → «Эфир запускается…»
→ подтверждённый `desired=playing/status=on_air` → «Ваше радио в эфире» →
публичный плеер в новой вкладке не меняет `state_revision`/эфир → clipboard
success = `http://127.0.0.1:4201/mayak-radio/radio.mp3` и ручной fallback →
«Готово» (completed) с persistence reload/новая вкладка. Отдельно проверены
закрытие X на шагах 2/3, Library resume skipped/completed, owner/settings
delete, assigned invitations, no-right, network/provisioning/idempotent retry,
late response, actual ACL 403, token/session errors, upload cancel semantics.

## 6. Регрессии USABILITY-14 / 2.1.2

- Полный Playwright включает и успешно прошёл все `usability14-a/b/c`,
  `origins` (включая healthy primary без reserve-баннера и About reserve,
  primary recovery без перезапуска reserve-аудио), `public04`,
  `public-player-source`, `admin13-nav`, `experience12-*` (Premium Player),
  `modal-focus`, `storage13` и остальные существующие спеки.
- Независимый smoke: яркие start/stop (`rgb(196,61,73)` 5.11:1 и
  `rgb(31,127,78)` 5.00:1), owner engine stop-диалог с областью действия
  «Другие станции не затрагиваются» (без подтверждения), owner platform
  «Общие службы» + диалог «Перезапустить радиоплатформу?», admin overview без
  `.pb-engine`/кнопок эфира, публичный DetailsSheet/About с demo-origins:
  metadata origin `https://radio.example`, role `primary`, факт
  «radio.example · основной», без reserve-строки, нет reserve-надписи в шапке,
  primary link label/url 14.28/6.72; публичная страница без overflow. Track
  preview, storage/disk, playlist UI (4 карточки, 1 метка «Системный») — smoke
  пройден; deletion/preview/disk и playlist revision/rollback покрыты полным
  Playwright.

## 7. Browser Use (независимые реальные клики, 1440×813)

Принять приглашение → авто-диалог/блок шаг 1 → X → честное пустое состояние
(primary create 1, header 0, `skipped`) → reload без авто-открытия →
«Первый запуск» → диалог + активный блок, `active/resumed:true` → создать
«Живой эфир»/`live-radio` с заменой логотипа → `/admin/stations/live-radio/library`
без query + `UploadDialog` + «Шаг 2 из 3» → закрыть → пустая медиатека
«Добавьте музыку» → загрузить реальный MP3 через `upload_file` → «Добавлено: 1»
→ закрыть → CTA «Перейти к запуску эфира» → Overview «Запустите эфир» → клик →
«Эфир запускается…» → «Ваше радио в эфире» / «Остановить эфир» → копирование
(статус успеха; чтение clipboard в Browser Use запрещено, содержимое проверено
Playwright) → «Готово» (block снят, station/account `completed`). Скриншоты
`bu-828-01..06`; лог `browser-use.log`.

## 8. Ограничения

- Локальный mock-стенд и Chromium; реальный production-сценарий
  «приглашение→создание→загрузка→первый звук», реальные provisioning/systemd/
  ACL и проверка обоих production-доменов после deploy ещё предстоят.
- 200% zoom проверен эквивалентом viewport 683×384 CSS при DPR 2.
- Onboarding-предпочтение хранится только в localStorage браузера (не
  синхронизируется между устройствами) — задокументированное ограничение.
- Browser Use не имеет разрешения на чтение clipboard; фактическое содержимое
  clipboard подтверждено Playwright.
- В mock-эндпоинте запуска не-primary станции `station.mode` принудительно
  выставляется в playlist (фикстура); ручной режим проверялся до явного старта
  через reload/onboarding и не перезаписывался UI (backend `station_start`
  режим не меняет).
- Backend/engine/ACL/DNS не менялись относительно 2.1.2; полный backend-набор
  и production live в рамках этой render-проверки не запускались.

## 9. Сохранённые пути

Всё evidence — в `/scratch/vdr-o15-render/tests/evidence/onboarding15-render/`:
`rendered-evidence.json`, `verification-summary.md`, логи (`typecheck.log`,
`unit.log`, `build.log`, `playwright-full.log`, `flow-verify.log`,
`onboarding-visual.log`, `visual-verify.log`, `extra-verify.log`,
`public-origins-verify.log`, `browser-use.log`, `mock-server.log`), результаты
(`flow-results.json`, `onboarding-visual-results.json`, `visual-results.json`,
`extra-results.json`, `public-origins-results.json`), **145 PNG** в `shots/`
(72 onboarding по 6 viewport × 12 состояний, overview/settings/library/schedule/
playerbar/long-name/public/flow/browser-use), 6 before-PNG в `before/`,
`fixtures/verify-tone.mp3`, воспроизводимые скрипты в `scripts/`.
Tracked-код не изменён; временный mock-сервер и `/tmp/opencode/o15-render`
остановлены/очищены; production/VPS/Adminbot/harness не затрагивались.
