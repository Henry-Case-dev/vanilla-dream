# Release 2.1.3 — первый эфир и спокойная эргономика админки

- **Финальный код-кандидат:** `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`
  (`fix(frontend): keep station deletion dialog across tombstones and timeout`,
  база `a783658`, `VERSION=2.1.3`). История: FLOW `d29d70e` → VISUAL
  `249baa1` → RELEASE `831d7dc` (docs/release и `VERSION=2.1.3`) → FIX 8
  замечаний `be259b6` → evidence `ee26038` → CONTRAST `828107f` → render
  `8c78e6a` → production-приёмка `828107f` выявила `PROD-213-01` → FIX
  `a783658` → FIX-PROD2 `293c228`.
- **База:** 2.1.2, deployed `4f43acc77dc2a76578ef9ad908e3f7139512bc48` /
  evidence `55d82d25317f5b7758b05f11438d4fa083141b7c`.
- **Статус:** независимая rendered-проверка `293c228` — **PASS**
  (mock/Chromium, см. ниже); hosted CI run `49710327968` на точном SHA
  `293c228` — **success** (все 5 jobs, проверено через GitHub API).
  **Production сейчас:** deployed `828107f` (`VERSION=2.1.3`) с известным
  `PROD-213-01`; **повторный deploy `293c228` и production recheck ещё
  предстоят**, PASS для production `293c228` не заявляется; финальный
  delivery evidence будет добавлен после production recheck.
- **Утверждённое ТЗ:** [`plans/VD-RADIO-ONBOARDING-15.md`](../../plans/VD-RADIO-ONBOARDING-15.md)
  (в allowlist репозитория).
- **Версия:** `2.1.3` синхронно в `VERSION`, `backend/app/__init__.py`,
  `frontend/package.json` и корневых `version` в `frontend/package-lock.json`
  (зависимости `check-error`/`ms` не менялись). Текущие версии в README и
  `docs/*` обновлены; исторические записи 2.1.2 и старые evidence не тронуты.
- **Документация:** [README](../../README.md), [CHANGELOG](../../CHANGELOG.md),
  [PLATFORM](../../docs/PLATFORM.md), [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [ARCHITECTURE](../../docs/ARCHITECTURE.md), [RUNBOOK](../../docs/RUNBOOK.md),
  [DEVELOPMENT](../../docs/DEVELOPMENT.md).

## Что реализовано

### FLOW — приглашение → создание → медиатека → первый эфир

- Приглашение/сессия: `InviteAcceptPage.tsx`, `lib/auth.tsx` — после accept
  используются подтверждённая сессия и серверные назначения/права (`auth/me`),
  ошибки токена/сессии показываются честно без цикла редиректов; пустые
  состояния без станций различают `can_create` и отсутствие права. Сбой связи
  и отсутствие сессии различаются: первый даёт «Повторить проверку», второй —
  ссылку «Войти» без retry-цикла.
- Единый сценарий первого запуска: `components/OverviewOnboarding.tsx`,
  `lib/onboarding.ts`, `lib/create-station-flow.tsx`; общий обработчик
  завершения создания подключён в `AdminLayout.tsx`, `AllStationsPage.tsx`,
  `SettingsHub.tsx`. Созданная станция выбирается по возвращённому id/slug,
  переход — в `/{slug}/library?upload=1` с однократным открытием штатного
  `UploadDialog`; replay/поздний ответ не переключают станцию, соседние
  вкладки сохраняют выбор. Шаг можно закрыть на любом этапе; явный «Первый
  запуск» возобновляет путь после skip/completed, существующие станции,
  владелец и опытные администраторы не получают навязчивый курс.
- Медиатека (`LibraryPage.tsx`): отдельные состояния пустой библиотеки
  («Добавьте музыку», одна кнопка и drag-and-drop), фильтра без совпадений,
  загрузки, ошибки и неизвестного счётчика; CTA запуска появляется только
  после подтверждённого сервером активного трека (не по байтам/XHR/duplicate/
  507/pending); загрузка/дубликаты/507/отмена/повтор сохраняют штатные
  контракты, а отмена после полного тела не отменяет уже принятый серверный
  импорт и не показывает оптимистичный успех в UI.
- Старт эфира: CTA на Обзор с системным плейлистом «Вся медиатека» для новой
  станции; явный запуск через общий `useStationLifecycle()` с «Эфир
  запускается…», честной ошибкой/повтором и подтверждённым `on_air`.
  Финальный экран: публичный плеер в новой вкладке, копирование канонической
  MP3-ссылки только после успешного clipboard API и ручная альтернатива,
  «Готово»/крестик.
- UI-предпочтение skip/completed хранится в `localStorage` по аккаунту и
  устойчивому station ID (не по slug), переименование сохраняет, удаление
  станции очищает (включая удаление из Настроек). Это только UI-состояние: не
  синхронизируется между устройствами и не является источником прав или
  состояния эфира.
- Тесты: `frontend/tests/onboarding15.spec.ts` — **29** сценариев на финальном
  `293c228` (20 на `828107f`, 24 после FIX `a783658`, +5 PROD-213-01 регрессий
  в `293c228`; 14 на FLOW `d29d70e`), `frontend/tests/unit/onboarding.test.ts`,
  `frontend/tests/unit/station-deletion-state.test.ts`,
  `frontend/tests/unit/usability14-delete.test.ts`; расширен
  `frontend/tests/mock-server.mjs` отдельными библиотеками/состоянием/запуском
  не-primary станций, серверной идемпотентностью создания и production-like
  tombstone/404/timeout режимами удаления без изменения существующих
  mock-контролов.

### VISUAL — спокойная музыкальная рабочая панель

- Обзор (`OverviewPage.tsx`, `SourceControl.tsx`, `Cover.tsx`): обложка
  сохранена **288×288** на 1920×1080 и 1366×768; на узких экранах квадратная
  адаптация; fallback из логотипа/цвета станции сохраняет геометрию. Правая
  часть hero упорядочена, три KPI собраны в одну поверхность без
  иконок-карточек, очередь/ссылки выровнены по верху и распределены ~60/40.
  Действия очереди доступны без hover, время читаемо; ссылки — primary
  отделён, строки без дублирующих карточек, подсказка primary-ссылки доведена
  до WCAG AA (`828107f`, 5.65:1 на тонированной поверхности).
- Настройки (`SettingsPage.tsx`, `SettingsLayout.tsx`): выровнены верхние
  кромки карточек и сбалансированы колонки («Вещание» + «Расписание» справа),
  один canonical preview адреса с копированием, наследуемые значения и
  предупреждение о перезапуске контекстны, чистое состояние — только
  недоступная «Сохранить» без «Отмена»/«Нет изменений», dirty-состояние
  показывает активные действия и «Есть изменения», видимость объяснена,
  admin не видит лишний single-tab strip.
- Library/Schedule/Playlists/PlayerBar и общие стили (`styles/*.css`,
  `SchedulePage.tsx`, `PlaylistsPage.tsx`, `AdminLayout.tsx`): bulk-панель не
  сдвигает таблицу, 4 различимых состояния расписания (выключено/включено ×
  нет правил/есть правила), при выключенном расписании сохранённые правила
  видны с одной primary «Включить расписание» и secondary «Добавить»;
  системный плейлист помечен один раз, owner-only движок не виден admin
  (`.pb-engine`/owner-блок = 0), reduced-motion/focus/touch (включая «Первый
  запуск» 24/44 px) и мобильная раскладка 320 без overflow.
- Тесты: `frontend/tests/visual15-ui.spec.ts` — **7** сценариев на финальном
  `293c228` (5 на VISUAL `249baa1`, 6 после FIX `be259b6`, contrast-проверка
  добавлена в `828107f`), обновлённые существующие Playwright-спеки и mock.

## PROD-213-01: production-приёмка 828107f и исправления `a783658`/`293c228`

- **Дефект production-приёмки `828107f` (`VERSION 2.1.3`):** удаление станции
  из Настроек могло застрять на «Станция не найдена или удалена», а scoped
  onboarding state не очищался. Пока пользовательский `DELETE` был в полёте,
  фоновые 404 (`station_not_found`) и обновление `auth.stations`/SSE
  размонтировали Настройки/диалог до завершения операции, поэтому
  централизованное завершение (`onDeleted`, очистка, навигация и toast) не
  выполнялось.
- **FIX `a783658` (`fix(frontend): complete station deletion independent of
  in-flight 404`):** централизованный mounted provider удаления
  (`lib/station-deletion.tsx`, `station-deletion-state.ts`, подключён в
  `App.tsx`/`AdminLayout.tsx`) отслеживает deletion-in-progress и подавляет
  преждевременный terminal not-found на время пользовательского DELETE
  (включая обновление списка станций от фоновых 404). После подтверждённого
  сервером успеха очищаются scoped onboarding/session state по устойчивому
  station ID и `vd.admin.station`, обновляется `auth.stations`, показываются
  toast «Радио удалено» и replace-переход на `/admin/all-stations`. Mock
  моделирует остановку/404 во время DELETE, `delete_incomplete`/tombstone/
  error/409; добавлены Playwright Settings (с треком/пустая), AllStations,
  failure/retry и unit-тесты.
- **Замечания ревью `a783658`:** скрытый tombstone (`deleting=1`) и фоновые
  404 всё ещё могли размонтировать Настройки/error-диалог после
  `delete_incomplete`/tombstone; у зависшего DELETE не было клиентского
  таймаута/abort, что оставляло вечный busy и неопределённое состояние после
  завершения сервером или 404.
- **FIX-PROD2 `293c228` (`fix(frontend): keep station deletion dialog across
  tombstones and timeout`):** pinned deletion context (slug/station ID/имя/
  фаза/ошибка) в `station-deletion-state.ts`/`DeleteStationDialog.tsx`:
  Настройки и error/retry-диалог остаются при скрытом tombstone и фоновых 404,
  сохраняются честная ошибка/ID/hint/busy=false, preview/revision
  перечитываются на retry. DELETE ограничен 120 с
  (`STATION_DELETE_TIMEOUT_MS=120000`) и `AbortController`; `timeout` и
  `timeout_finish` дают честную ошибку и корректный повтор/404. Закрытие
  диалога при скрытом tombstone ведёт на `/admin/all-stations` без ложного
  успеха/тоста и без ложной очистки scoped keys (tombstone остаётся доступен
  повтору через `delete-preview`). Обработаны 400/422/network/409 и мобильные
  390. Mock-server приведён к production-семантике (tombstone скрыт из
  `allStations`/`accessibleStations`/`findStation`, фоновые API 404, но
  delete-preview/повторный DELETE находят tombstone; режимы incomplete/
  tombstone/server_error/timeout/timeout_finish/409). Добавлены 5
  Playwright-регрессий (`onboarding15.spec.ts` 29) и unit-тесты
  pin/timeout/cleanup (`unit` 24 файла). Backend/engine/ACL/DNS/QRNG не
  менялись.

## Финальная независимая rendered-проверка `293c228` — PASS

Независимый non-authoring executor в detached worktree `/scratch/vdr-o15-render`
(HEAD `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`, tracked-дерево чистое) на
локальном mock-стенде `frontend/tests/mock-server.mjs` (порт 4201, `dist`
кандидата, production-like tombstone/404/timeout режимы) в Chromium
(Playwright 1.64.0) и Browser Use (реальные CDP-клики, 1440×813). Исходники и
тесты не редактировались; production/VPS/Adminbot/harness/секреты не
затрагивались. **Вердикт: PASS**, открытых материальных дефектов нет;
O15-RENDER-01/02 подтверждены повторно.

### Инструментальные проверки и независимые сценарии на `293c228`

| Проверка | Результат |
| --- | --- |
| `npm run typecheck` | **clean**, exit 0 (`typecheck.log`) |
| `npm run test:unit` | **266 passed / 24 files**, 0 failed (`unit.log`) |
| `npm run build` | **clean**, exit 0 (только Vite warning chunk >500 kB; `build.log`) |
| `npx playwright test --reporter=list` | **265 passed, 0 failed, 0 skipped** (11.2m, exit 0; `playwright-full.log`, `playwright-exit.txt`) |
| Playwright scope | `onboarding15.spec.ts` — **29** (24 прежних + 5 новых), `visual15-ui.spec.ts` — **7**; USABILITY-14, 2.1.2/Premium Player (`experience12-*`), `origins`, `public04`, `public-player-source`, `admin13-nav` и все остальные существующие спеки; флейков нет (оба `experience12-motion` прошли), `skip/only/fixme` — 0 |
| Independent `delete-station-verify` | **18/18 pass** (`delete-station-results.json`, `delete-station-verify.log`): Settings success 1 трек/пустая, реальный onboarding→MP3→Settings delete, incomplete/tombstone/server_error (500/200/503), parallel 404, timeout/timeout_finish, 400/422/network/409, закрытие при скрытом tombstone, retry, two tabs/SSE, mobile 390; 37 delete PNG |
| Independent flow / extra / public-origins | **11/11 pass** / **3/3 pass** / **pass** |
| Independent visual / onboarding visual | **pass** (42 PNG; O15-RENDER-02 contrast 5.65:1) / **pass**, 6 viewports × 12 states = **72 PNG**, overflow 0 везде |
| Browser Use | **pass**, реальные CDP-клики 1440×813, **9 PNG** (`bu-final2-01..09`: Settings delete success, incomplete/retry, timeout/close, onboarding resume) |
| Ошибки консоли/страницы | 0 непредусмотренных `pageerror`/`console.error` (ожидаемые abort/403/507/404 отфильтрованы) |
| Hosted CI run `49710327968` | **success** на точном SHA `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`: все 5 jobs success — Frontend Playwright mock suite, Frontend typecheck/unit/build, Backend tests, Shell/deploy/offline DNS checks, Secret scan (tracked tree); проверено через GitHub API, <https://github.com/Henry-Case-dev/vanilla-dream/actions/runs/49710327968> |
| Artifacts | **185 PNG** в `shots/` (37 delete, 9 Browser Use, 17 flow, 72 onboarding-visual, 42 visual, 6 USAGE-14 smoke, 2 extra) + 6 `before/` PNG, 7 JSON (`rendered-evidence.json` + 6 результатов), 12 логов, `playwright-exit.txt`, 6 scripts, `fixtures/verify-tone.mp3`; 219 скопированных файлов (~19.63 MiB; исходный размер 20 578 595 байт) + README-указатель |

### PROD-213-01 — подтверждение независимыми сценариями

- **Success Settings delete (1 трек, seeded scoped keys, 1366×768):** preview
  «1 трек»; в полёте DELETE 2500 мс фоновые 404 now-playing (2), список
  станций без неё (2), `/api/auth/me` без неё; диалог/URL settings/busy
  сохраняются, terminal/success отсутствуют, scoped keys и `sessionStorage`
  целы. После `DELETE 200` (`ok:true`, `deleted_station_id`,
  `station_dir_removed:true`) — `/admin/all-stations`, toast «Радио удалено»,
  station-id ключи обоих аккаунтов удалены, `st_keep` сохранён,
  `sessionStorage` очищен, `/api/auth/me` обновлён, reload/back не
  возвращают. Пустая станция 390×844: «0 треков», overflow 0 на
  preview/in-flight/after, те же гарантии.
- **Реальный onboarding → Settings delete:** owner «Первый запуск» → создание
  `onb-delete` → реальный MP3 через UI («Добавлено: 1») → реальные scoped
  ключи → удаление; orphan-ключей нет, `sessionStorage` очищен,
  `keep-station` и его ключ сохранены.
- **AllStations / две вкладки:** выбранная станция удалена при фоновых 404,
  диалог остаётся до success, затем скрывается; toast/список консистентны,
  `keep-other` и вторая вкладка (SSE) не затронуты, scoped keys/sessionStorage
  очищены; удаление другой станции сохраняет выбранную станцию/ключ/
  `sessionStorage`.
- **Incomplete/tombstone/ошибки:** incomplete (500 `delete_incomplete`),
  tombstone (200 `{ok:false,incomplete:true,tombstone:true}`), server_error
  (503) скрывают станцию из списка/`/auth/me`, но `delete-preview` 200
  (tombstone доступен повтору); диалог/Settings/URL/busy=false/ошибка/ID/hint
  сохранены, keys/session целы, terminal/success нет; preview перечитывается,
  retry успешен → all-stations/toast/очистка. 409/network/400/422 обработаны
  честно; после retry успех.
- **Закрытие при скрытом tombstone:** «Отмена» скрывает диалог и ведёт на
  `/admin/all-stations` без ложного success/terminal и **без ложной очистки**
  scoped keys/`sessionStorage`; tombstone остаётся доступен повтору через
  `delete-preview`, обычное удаление следующей станции работает.
- **Parallel 404 / timeout (120 с):** станция удалена другой вкладкой/API во
  время открытого диалога → фоновые 404 подавлены pin, Settings/диалог
  остаются; `DELETE 404` даёт «Станция не найдена» + hint «…Закройте окно,
  чтобы вернуться к списку станций», confirm disabled, keys сохранены, затем
  «Отмена» → список без terminal. `hung DELETE` обрывается AbortController по
  120 с (тест ускоряет клиентский `setTimeout` ≥120000 мс на своей стороне;
  продуктовая константа 120000 мс не менялась): честная timeout-ошибка/hint,
  busy=false, keys/session целы, tombstone preview/retry; после retry успех и
  очистка таймера (лишних DELETE нет). `timeout_finish` → повторный DELETE
  404 «Станция не найдена…», без ложного success/очистки, закрытие → список.
  Мобильные 390 edge states: overflow 0.

### Визуальные метрики и O15-RENDER-01/02 на `293c228`

- **O15-RENDER-01 повторно подтверждён:** flow 11/11 (invite→X→честное пустое→
  «Первый запуск»→create→`library?upload=1` однократно + активный блок;
  reload/back/forward; skip/completed; owner/существующие без курса;
  Settings delete cleanup; assigned/no-right; network/502/idempotent retry;
  upload cancel/partial; start error/pending close/on_air; ACL revoke; admin
  boundary; token/session errors), onboarding-visual 6×12=72 PNG overflow 0,
  Browser Use 9 PNG.
- **O15-RENDER-02:** `.link-row--primary .link-row__hint` **3.63→5.65:1**
  (`rgb(170,164,181)` на `rgb(47,43,62)`, 1366 и 390); non-primary 4.53:1;
  primary label/URL 12.01/5.65; public DetailsSheet label/URL 14.28/6.72
  (hint отсутствует); стоп 5.11, старт 5.00, nav 7.37, metric label 4.53,
  metric value 14.98, page title 16.67, queue time 7.05, sidebar role 4.73.

| Метрика | До (baseline `55d82d2`) | После (`293c228`) |
| --- | --- | --- |
| Обложка Обзора 1920×1080 / 1366×768 | 288×288 / 288×288 | **288×288 / 288×288** |
| Обложка 390×844 / 320×568 / landscape / zoom200 | 224×224 / 224×224 / 200×200 / 224×224 | **224×224 / 224×224 / 200×200 / 224×224** |
| Обложка fallback (cover 404) | — | **288×288**, overflow 0 |
| Верхние кромки «О станции»/«Вещание» (1920 и 1366) | Δ14 px | **Δ0** |
| Верх очереди/ссылок (1366) | Δ14 px | **Δ0** |
| Доля очереди (1366) | — | **59.1%** (60/40) |
| Primary link hint contrast | 3.63:1 | **5.65:1** (1366 и 390) |
| Library bulk: сдвиг таблицы | — | **0 px** |
| Mobile/zoom overflow (390/320/landscape/683×384) | 0 | **0** |
| PlayerBar `.pb-engine` owner / admin | 1 / 0 | **1 / 0** (admin: 0 кнопок эфира, 2 локальных контрола) |
| First launch touch target desktop / coarse | — | **96.8×24 / 104.8×44** (Library и AllStations) |
| Schedule | — | **4 состояния**; ровно 1 primary; disabled с правилами сохраняет таблицу, secondary «Добавить», week/day скрыты |
| Touch/focus/motion | — | queue actions 36×36 на mobile, Tab focus outline 2px, reduced-motion 1e-05s |

### Артефакты финальной проверки `293c228`

- [`onboarding-15/render-final2/`](onboarding-15/render-final2/) — **219
  скопированных файлов** (исходный размер 20 578 595 байт / ~19.63 MiB; на
  диске ~21M) + добавленный `README.md`-указатель; SHA-256 всех 219 файлов
  сверен сразу после копирования. Внутри: `verification-summary.md`,
  `rendered-evidence.json`, 6 JSON результатов, 12 логов,
  `playwright-exit.txt`, `before/` **6 PNG**, `shots/` **185 PNG**,
  `scripts/` (6 `.mjs`), `fixtures/verify-tone.mp3`. Для чистого
  `git diff --check` удалены только 3 хвостовых пробельных байта в логах
  (`playwright-full.log:1`, лишние пустые строки EOF в
  `typecheck.log`/`unit.log`; итог по 219 файлам 20 578 592 байт плюс
  README); содержательные строки, JSON, скрипты, PNG и MP3 не изменялись.
- **Имя каталога:** оригинальный независимый каталог назывался
  `onboarding15-render-final2/` (путь
  `/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2/`); в
  репозитории он лежит как `tests/evidence/onboarding-15/render-final2/`.
  Содержимое не переписывалось по смыслу: summary/JSON/скрипты/логи могут
  ссылаться на `onboarding15-render-final2/` или `/scratch/vdr-o15-render`.
  Добавлен только короткий указатель `render-final2/README.md`.
- Секреты: явных значений паролей/токенов/cookie/authorization/api-key/secret
  не найдено; только локальные mock-константы (`mock_session=1`, фикстурный
  пароль mock-пользователя), сгенерированные mock-ID/idempotency ключи и
  тестовый MP3. PNG компактные, без пережатия/дублирования.
- Старые [`render-final/`](onboarding-15/render-final/) (828107f), `after/` и
  `baseline-shots/` сохранены как история.

## Независимое ревью 831d7dc и исправления 8 замечаний (`be259b6`)

Независимое ревью кандидата `831d7dc` выявило 8 замечаний; все исправлены в
`be259b6` (`frontend/src/lib/onboarding.ts`, `auth.tsx`,
`create-station-flow.tsx`, `admin/AllStationsPage.tsx`,
`admin/LibraryPage.tsx`, `admin/SettingsPage.tsx`, `admin/InviteAcceptPage.tsx`,
`admin/SchedulePage.tsx`, `styles/pages.css`, mock и тесты). Backend, engine,
ACL, DNS и QRNG не менялись.

1. **Добровольное возобновление после skip/completed.** Явный «Первый запуск»
   в пустой медиатеке и на пустой странице «Все станции» теперь реактивирует
   сопровождаемый путь для skipped/completed аккаунта или станции, а создание
   новой станции после возобновления открывает `library?upload=1` со штатным
   окном загрузки; обычное создание следующей станции курс повторно не
   запускает. Добавлены `resumed`, `resumeAccountOnboarding`,
   `resumeStationOnboarding` и сценарии для Library/AllStations.
2. **Удаление станции из Настроек очищает scoped onboarding state.**
   `SettingsPage` в `onDeleted` определяет `stationId` (из аргумента, списка
   станций/слога или текущего state) и вызывает `clearStationOnboardingState`,
   поэтому удаление из Настроек ведёт себя так же, как из «Все станции»;
   добавлен Playwright-сценарий повторного onboarding после такого удаления.
3. **Явная привязка курса к станции/аккаунту.** `shouldShowStationOnboarding`
   показывает блок только у станции с активной записью; аккаунт-prime сам по
   себе не навязывает курс существующим назначенным станциям. Владелец не
   получает авто-prime/авто-открытие диалога создания; новая станция владельца
   по-прежнему ведёт в `library?upload=1` без блока курса. Опытный
   администратор не получает повторный курс при создании следующей станции.
4. **Одна primary-кнопка «Создать радио» на AllStationsPage.** Header-действие
   рендерится только при `canCreate && stations.length > 0`; в пустом
   onboarding-состоянии остаётся одна основная кнопка создания (плюс
   добровольный «Первый запуск»), без дубля в шапке.
5. **Touch target «Первый запуск».** `.first-broadcast__link` получил
   минимальные 24×24 CSS px, а при `pointer: coarse` — 44×44 px; добавлена
   проверка в `visual15-ui.spec.ts` для Library и AllStations.
6. **Выключенное расписание с сохранёнными правилами.** При выключенном
   расписании панель сохранённых правил остаётся видимой с пояснением, что они
   не применяются, primary-действие — единственное «Включить расписание»,
   «Добавить» остаётся secondary; различаются 4 состояния (выключено/включено
   × нет правил/есть правила), недельная/дневная сетки показываются только при
   включённом расписании с правилами.
7. **InviteAcceptPage: сеть vs отсутствие сессии.** Ошибка проверки сессии
   разделена на `network` (честное сообщение и кнопка «Повторить проверку») и
   `unauthenticated` (`authenticated: false` — сообщение о не установленной/
   истёкшей сессии и ссылка «Войти» на `/admin/login`, без retry-цикла и без
   повторного onboarding-приглашения); transport-сбой ловится отдельно.
8. **Mock отмены загрузки соответствует синхронному backend.** `readRawComplete`
   различает полное получение тела и обрыв: при полном теле импорт завершается
   на сервере даже после закрытия клиентского ответа (как синхронный backend),
   при неполном — импорт не начинается. UI не показывает оптимистичный успех
   или следующий шаг до подтверждения сервером; обновлённые тесты проверяют,
   что после отмены и refresh виден фактический результат импорта.

## История: независимая rendered-проверка `828107f` — PASS до production-приёмки

> **История.** На момент проверки `828107f` этот прогон дал PASS; последующая
> production-приёмка `828107f` выявила `PROD-213-01`, исправленный в `a783658`
> и `293c228`. Раздел, метрики и артефакты `render-final/` сохранены как
> история; финальная проверка `293c228` — в разделе выше.

Независимый non-authoring executor в detached worktree `/scratch/vdr-o15-render`
(HEAD `828107f8e1e4b56a083251a255d85a4e236559ea`, tracked-дерево чистое) на
локальном mock-стенде `frontend/tests/mock-server.mjs` (порт 4201, `dist`
кандидата) в Chromium (Playwright 1.64.0) и Browser Use (реальные CDP-клики,
1440×813). Исходники/тесты не редактировались; production/VPS/Adminbot/
harness/секреты не затрагивались. **Вердикт: PASS**; `O15-RENDER-01` и
`O15-RENDER-02` подтверждены, открытых материальных дефектов нет.

### O15-RENDER-01 — подтверждено

- **Точный сценарий поручения (flow 11/11, Browser Use):** приглашённый admin
  без станций + `can_create` → принять приглашение → авто-диалог «Создать
  радио» + блок «Первый эфир / Шаг 1 из 3», ровно одна primary-кнопка «Создать
  радио» (header-дубля нет) → закрыть X → честное пустое состояние, «Первый
  запуск» виден, `localStorage` статус `skipped`, reload/новая вкладка не
  открывают диалог самопроизвольно → «Первый запуск» → диалог открыт, блок
  «Создайте своё радио» активен, `localStorage` = `{"status":"active","resumed":true}`
  → создание станции (кириллица + смена логотипа) → URL
  `/admin/stations/mayak-radio/library`, `?upload` снят, штатный `UploadDialog`
  открыт один раз, блок «Шаг 2 из 3» активен, станция `desired=stopped/status=off`,
  `POST /station/start` = 0, одна запись создания станции.
- **Однократность `?upload=1`:** reload/back/forward не открывают `UploadDialog`
  повторно; после закрытия окна пустая медиатека показывает «Добавьте музыку»,
  одну кнопку «Загрузить музыку» и dropzone, без toolbar/таблицы/поиска.
- **Повторный X и skip:** закрытие на шаге 1 снова пишет `skipped`, блок скрыт
  и не открывается самопроизвольно; skip на шагах 2/3 сохраняется после reload,
  ручной запуск эфира остаётся доступным. Две вкладки синхронизируются через
  storage event; reload/новая вкладка сохраняют skip; Library «Первый запуск»
  реактивирует блок для skipped/completed станции и переживает reload.
- **Completed resume / отсутствие повторного курса:** после полного цикла
  (создание → импорт → `on_air` → «Готово», статус `completed`) новая станция
  через переключатель открывает `library?upload=1` с `UploadDialog`, но **без**
  блока курса; Library и пустой AllStations «Первый запуск» работают, создание
  после возобновления открывает `library?upload=1` + активный блок.
- **Owner / опытный admin / Settings delete:** новая станция владельца
  (`owner-empty`) открывает `library?upload=1` с `UploadDialog` и без блока;
  существующие станции owner и primed admin с назначенной станцией блока не
  получают; назначенный admin с `can_create=true` создаёт вторую станцию без
  повторного курса, соседняя вкладка остаётся на прежней станции. Удаление
  станции из Настроек очищает scoped onboarding state (ключей с station
  id/slug не остаётся), после чего добровольный «Первый запуск» снова создаёт
  станцию через `library?upload=1` + активный блок; rename сохраняет состояние,
  две вкладки синхронизированы.
- **Assign/no-right/admin boundary:** назначенная станция (`can_create`
  true/false) ведёт в неё без курса, «Создать радио» в chooser есть только при
  `can_create=true`; `can_create=false` без станций — честное «У вас пока нет
  доступных радиостанций» без кнопок создания/блока/мутаций; admin без
  owner-вкладок, опасных действий и `.pb-engine`, `/api/platform/admins` = 403.
- **Ошибки/токены/отмена загрузки/ACL:** сетевой abort + 502 после серверного
  создания сохраняют черновик/логотип/id ошибки, все 3 попытки идут с одним
  idempotency-key, создана ровно одна станция; поздний ответ не переключает
  станцию; used/revoked token — честные сообщения; username conflict остаётся
  на форме; network-сбой `/api/auth/me` даёт «Повторить проверку», отсутствие
  сессии — отдельное сообщение и ссылка «Войти» на `/admin/login` без цикла
  retry; при отмене после полного multipart-тела сервер завершает импорт, а UI
  не показывает оптимистичный успех («Добавлено: 0», «Загрузка отменена», «Шаг
  2 из 3»), после reload виден фактический трек и «Шаг 3 из 3 / Музыка
  добавлена». Partial batch (good + bad) даёт «Добавлено: 1 / Ошибки: 1»;
  фактический ACL 403 даёт «Доступ к станции отозван» без блоков и мутаций.
- **Browser Use:** независимые реальные клики 1440×813 прошли путь приглашение
  → X → reload → «Первый запуск» → создание «Живой эфир»/`live-radio` с заменой
  логотипа → `/library` без query + `UploadDialog` → загрузка реального MP3
  (`fixtures/verify-tone.mp3`, 10075 байт) → «Добавлено: 1» → CTA → Overview
  «Запустите эфир» → «Эфир запускается…» → «Ваше радио в эфире» → копирование
  (успех; содержимое проверено Playwright) → «Готово»; 6 скриншотов
  `bu-828-01..06`, `browser-use.log`.

### O15-RENDER-02 — контраст исправлен

Реальный браузер, композит полупрозрачного фона (`visual-results.json`):

| Элемент | Текст | Композитный фон | Contrast | Порог AA |
| --- | --- | --- | --- | --- |
| `.links-panel .link-row--primary .link-row__hint` 1366×768 | `rgb(170,164,181)` | `rgb(47,43,62)` | **5.65:1** (было 3.63:1) | ≥4.5 ✅ |
| то же на 390×844 | `rgb(170,164,181)` | `rgb(47,43,62)` | **5.65:1** | ≥4.5 ✅ |
| non-primary `.link-row__hint` (1366/390) | `rgb(135,129,145)` | `rgb(28,27,37)` | **4.53:1** | ≥4.5 ✅ |
| primary label | `rgb(242,239,247)` | `rgb(47,43,62)` | **12.01:1** | ≥4.5 ✅ |
| primary URL | `rgb(170,164,181)` | `rgb(47,43,62)` | **5.65:1** | ≥4.5 ✅ |
| public DetailsSheet primary label / URL | — | `rgb(34,30,47)` | **14.28:1 / 6.72:1** | ≥4.5 ✅ |

Подтверждены также ключевые пары: стоп-кнопка 5.11:1, старт-кнопка 5.00:1,
metric label 4.53:1, metric value 14.98:1, page title 16.67:1, nav inactive
7.37:1, queue time/sub 7.05:1, sidebar role 4.73:1.

### Инструментальные проверки и независимые сценарии на `828107f`

| Проверка | Результат |
| --- | --- |
| `npm run typecheck` | **clean**, exit 0 (`typecheck.log`) |
| `npm run test:unit` | **260 passed / 23 files**, 0 failed (`unit.log`) |
| `npm run build` | **clean**, exit 0 (только Vite warning chunk >500 kB; `build.log`) |
| `npx playwright test --reporter=list` | **256 passed, 0 failed, 0 skipped** (10.6m, exit 0; `playwright-full.log`) |
| Playwright scope | `onboarding15.spec.ts` — **20**, `visual15-ui.spec.ts` — **7**; включены USABILITY-14 (`usability14-a/b/c-ui`), 2.1.2/Premium Player (`experience12-*`), `origins`, `public04`, `public-player-source`, `admin13-nav` и все остальные существующие спеки; `skip/only/fixme` в проверяемых файлах — 0 |
| Independent flow | **11/11 pass** (`flow-results.json`, `flow-verify.log`) |
| Independent extra | **3/3 pass** (`extra-results.json`: late create response, actual ACL 403, playlist smoke) |
| Independent visual | **pass** (`visual-results.json`), public-origins smoke — pass |
| Independent onboarding visual | **6 viewports × 12 states = 72 PNG**, overflow 0 везде (`onboarding-visual-results.json`) |
| Browser Use | **pass** (реальные CDP-клики, 1440×813; `browser-use.log`, 6 PNG) |
| Ошибки консоли/страницы | 0 непредусмотренных `pageerror`/`console.error` (ожидаемые abort/403/507/404 отфильтрованы) |
| Hosted CI run `49686796830` | **success** на точном SHA `828107f8e1e4b56a083251a255d85a4e236559ea`: все 5 jobs success — Backend tests, Frontend Playwright mock suite, Frontend typecheck/unit/build, Secret scan (tracked tree), Shell/deploy/offline DNS checks; проверено через GitHub API, <https://github.com/Henry-Case-dev/vanilla-dream/actions/runs/49686796830> |
| Artifacts | **145 PNG** в `shots/` + 6 `before/` PNG, 6 JSON (`rendered-evidence.json` + 5 результатов), 11 логов, `playwright-exit.txt`, 5 scripts, `fixtures/verify-tone.mp3`; всего 176 скопированных файлов (~15.64 MiB; исходный размер 16 397 762 байт) |

### Визуальные метрики до/после (независимое измерение `828107f`)

Baseline: `main` `55d82d2`, 6 ключевых before-PNG в `before/`; after: `828107f`,
`visual-results.json`.

| Метрика | До | После (`828107f`) |
| --- | --- | --- |
| Обложка Обзора 1920×1080 / 1366×768 | 288×288 / 288×288 | **288×288 / 288×288** |
| Обложка 390×844 / 320×568 / landscape / zoom200 | 224×224 / 224×224 / 200×200 / 224×224 | **224×224 / 224×224 / 200×200 / 224×224** |
| Обложка fallback (cover 404, 1920 и 1366) | — | **288×288**, геометрия совпадает, overflow 0 |
| Верхние кромки «О станции»/«Вещание» (1920 и 1366) | Δ14 px | **Δ0 (156.39/156.39)** |
| Верх очереди/ссылок (1366) | Δ14 px | **Δ0** |
| Доля очереди (1366) | — | **59.1%** (60/40) |
| Primary link hint contrast | 3.63:1 | **5.65:1** (1366 и 390) |
| Library bulk: сдвиг таблицы | — | **0 px** |
| Mobile/zoom overflow (390/320/landscape/683×384) | 0 | **0** (включая disabled schedule с правилами на 390) |
| PlayerBar `.pb-engine` owner / admin | 1 / 0 | **1 / 0** (у admin 0 кнопок эфира, 2 локальных контрола) |
| First launch touch target desktop / coarse | — | **96.8×24 / 104.8×44** (Library и AllStations) |
| Schedule | — | **4 состояния** (enabled/disabled × no rules/rules): ровно 1 primary; disabled с правилами сохраняет таблицу, secondary «Добавить», week/day скрыты |
| Settings clean / dirty | — | clean: одна недоступная «Сохранить», без «Отмена»/«Нет изменений»; dirty: «Есть изменения», активные Save/Cancel, slug-warning только после изменения slug, restart warning только при смене битрейта |
| Touch/focus/motion | — | queue actions 36×36 на mobile, Tab focus outline 2px, reduced-motion transition 1e-05s |

Дополнительно: 3 KPI на одной поверхности без иконок-карточек, «Нет данных»
для неизвестных слушателей, «Расписание выключено» без warning, остановленный
эфир без устаревшего трека/прогресса/текущей строки, primary-ссылка первая,
длинная кириллица/без арта без overflow, 320 tabs fit.

### Артефакты проверки `828107f` (история `render-final/`)

- Каталог в репозитории:
  [`onboarding-15/render-final/`](onboarding-15/render-final/) — **176
  скопированных файлов** (~15.64 MiB; на диске ~17M) плюс добавленный
  `README.md`-указатель, скопированы из
  `/scratch/vdr-o15-render/tests/evidence/onboarding15-render/` (SHA-256 всех
  176 файлов сверен сразу после копирования): `verification-summary.md`,
  `rendered-evidence.json`, JSON/логи, `before/` **6 PNG**, `shots/` **145 PNG**,
  `scripts/` (5 `.mjs`), `fixtures/verify-tone.mp3`. Для чистого
  `git diff --cached --check` удалены только 3 хвостовых пробельных байта в
  логах (`playwright-full.log:1` и лишние пустые строки в EOF
  `typecheck.log`/`unit.log`); содержательные строки, JSON, скрипты, PNG и MP3
  не изменялись.
- **Важно об имени каталога:** оригинальный каталог независимого evidence
  назывался `onboarding15-render/` (путь
  `/scratch/vdr-o15-render/tests/evidence/onboarding15-render/`); в этом
  репозитории он лежит как `tests/evidence/onboarding-15/render-final/`.
  Содержимое чужого evidence не переписывалось по смыслу: `verification-summary.md`,
  `rendered-evidence.json`, скрипты и основная часть логов могут ссылаться на
  старое имя `onboarding15-render/` или `/scratch/vdr-o15-render`. Добавлен
  только короткий указатель `render-final/README.md`.
- Секреты: явные значения паролей/токенов/cookie/authorization/api-key/secret
  не найдены; есть только локальные mock-константы (`mock_session=1`,
  фикстурный пароль mock-пользователя), сгенерированные mock-ID/idempotency
  ключи и тестовый MP3. PNG компактные и сохранены без пережатия/дублирования.

## История кандидатов и предыдущих проверок

Предыдущие результаты сохранены для трассировки и не являются финальными
числами `293c228`; финальные проверки — в разделах выше.

| Проверка (история) | Результат |
| --- | --- |
| FLOW `d29d70e` unit (`vitest`, 23 файла) | **257 passed / 23 files** |
| FLOW `d29d70e` Playwright | **243 passed** до финальной косметической правки; `onboarding15.spec.ts` содержал **14** тестов |
| VISUAL `249baa1` typecheck / unit / build | clean / **257 passed / 23 files** / clean |
| VISUAL `249baa1` Playwright | **248 passed** (`243` существующих + `5` `visual15-ui`) |
| FIX `be259b6` typecheck / unit / build | clean / **260 passed / 23 files** / clean |
| FIX `be259b6` Playwright | **255 passed**: `onboarding15.spec.ts` — **20**, `visual15-ui.spec.ts` — **6** |
| История `828107f` (PASS rendered; затем production-приёмка выявила `PROD-213-01`) | typecheck clean; unit **260 / 23**; build clean; Playwright **256 passed, 0 failed, 0 skipped** (`onboarding15` 20, `visual15-ui` 7); hosted CI `49686796830` success |
| Финальный `293c228` | typecheck clean; unit **266 / 24**; build clean; Playwright **265 passed, 0 failed, 0 skipped** (`onboarding15` **29**, `visual15-ui` **7**); independent `delete-station-verify` **18/18**; hosted CI `49710327968` success (все 5 jobs) |
| Backend | код не менялся относительно 2.1.2 `4f43acc`; локальный базовый результат **1107 passed / 20 files**; hosted CI `49710327968` на `293c228` содержит job Backend tests — success (исторический run `49686796830` на `828107f` также success) |

### Визуальные метрики до/после — история VISUAL `249baa1`

Снято локально на mock-стенде `tests/mock-server.mjs` (Chromium): baseline —
`main` `55d82d2`, `2026-12-15T22:28:51Z`; after — **предыдущий визуальный
кандидат `249baa1`**, `2026-12-15T23:34:13Z`. Это историческая база;
исторические независимые метрики `828107f` — в разделе истории выше,
финальные независимые метрики `293c228` — в разделе финальной проверки.
Полные данные:
[`onboarding-15/baseline-metrics.json`](onboarding-15/baseline-metrics.json),
[`onboarding-15/after/after-metrics.json`](onboarding-15/after/after-metrics.json).

| Метрика | До | После (`249baa1`, история) |
| --- | --- | --- |
| Обложка Обзора 1920×1080 / 1366×768 | 288×288 / 288×288 | **288×288 / 288×288** |
| Обложка fallback (cover 404, 1920×1080) | не снималась | **288×288**, overflow 0, ошибок 0 |
| Верхние кромки «О станции»/«Вещание» (1920 и 1366) | 154.39 / 168.39 (Δ14) | **156.39 / 156.39 (Δ0)** |
| Верхние кромки очереди/ссылок (1920 и 1366) | 628.06 / 642.06 (Δ14) | **658.69 / 658.69 (Δ0)** |
| Ширина очереди на desktop | — | **639.59/1082 = 59.1%** (1366), 895.19/1508 = 59.4% (1920) |
| Library bulk: сдвиг таблицы при выделении | — | **0 px** (`beforeBox` = `afterBox`) |
| Мобильный горизонтальный overflow (390/320, overview/settings/library) | 0 | **0** |
| PlayerBar admin: owner-движок в DOM | 0 | **0** (`ownerEngineCount=0`; owner = 1) |
| Settings clean: cancel / save-state / draft hint / bitrate chip | 1 / 1 / true / есть | **0 / 0 / 0 / 0**, save disabled |
| Settings dirty: состояние | — | «Есть изменения», cancel 1, save enabled |
| Admin tabs | 1 вкладка в полном tab-strip | **0** `.settings-tabs` у admin (strip не рендерится); owner tablist на месте |

Дополнительно (история `249baa1`): `tabsOverflow` отсутствует на 320,
«Расписание выключено» без warning-стиля, «Нет правил» отдельно, плейлисты —
4 карточки и одна метка «Системный», keyboard focus очереди с `opacity: 1`,
`prefers-reduced-motion` даёт минимальный transition, ошибок
`pageerror`/`console.error` в снятых сценариях нет.

### Старые baseline/after артефакты

- [`onboarding-15/baseline-audit.md`](onboarding-15/baseline-audit.md) —
  baseline-аудит кода и mock-стенда (копия из основного worktree).
- [`onboarding-15/baseline-shots/`](onboarding-15/baseline-shots/) — **27 PNG**
  (в тексте `baseline-audit.md` указано «26 PNG», фактически в каталоге 27
  файлов; все перечисленные в отчёте снимки на месте).
- [`onboarding-15/after/shots/`](onboarding-15/after/shots/) — **30 PNG** от
  VISUAL-кандидата `249baa1`; `after-metrics.json` и `capture.mjs` — в
  `onboarding-15/after/`. Это предыдущая визуальная база; исторические 145 PNG
  и метрики `828107f` — в `render-final/`, финальные 185 PNG и метрики
  `293c228` — в `render-final2/`.
- Файлы baseline/after скопированы побайтно (SHA-256 сверен при копировании),
  секретов в evidence нет: только mock-идентификаторы и локальные адреса.

## Ограничения и что ещё предстоит

- **Локальный характер проверок:** финальная независимая rendered-проверка
  `293c228` выполнена на локальном mock-стенде и Chromium/Browser Use, не на
  production/VPS; реальные provisioning/systemd/ACL и фактическое
  декодирование звука здесь не проверялись. Production-like tombstone/404/
  timeout семантика моделировалась mock-server; реальный backend не менялся.
- **Production live:** production сейчас работает на deployed `828107f`
  (`VERSION=2.1.3`) с известным `PROD-213-01`; **повторный deploy `293c228` и
  production recheck** (реальное удаление станции, оба production-домена,
  сценарий «приглашение → создание → загрузка → первый звук», Adminbot health)
  ещё предстоят; PASS для production `293c228` не заявляется.
- **Zoom:** 200% проверен эквивалентом layout viewport 683×384 при DPR 2, а не
  изменением пользовательского zoom в Chrome.
- **Onboarding-предпочтение:** только `localStorage` в конкретном браузере;
  синхронизации между устройствами нет, это UI-состояние, а не источник прав
  или эфирного состояния.
- **Browser Use clipboard:** чтение clipboard в Browser Use запрещено; фактические
  каноническая MP3-ссылка и ручной fallback подтверждены Playwright.
- **Backend/engine/ACL/DNS/QRNG:** не менялись относительно 2.1.2 (`4f43acc`);
  изменения frontend-only, публичные API/маршруты и контракты USABILITY-14/
  Premium Player сохранены. Локальный базовый backend-результат 1107/20 и
  hosted CI `49710327968` на `293c228` (все 5 jobs success, включая Backend
  tests) актуальны; backend-код не менялся.
- **Delivery:** тег `v2.1.3` не ставился; текущий production deployment —
  `828107f` с известным `PROD-213-01`, повторный deploy `293c228` не
  выполнялся. Финальный delivery evidence будет добавлен после production
  recheck.
