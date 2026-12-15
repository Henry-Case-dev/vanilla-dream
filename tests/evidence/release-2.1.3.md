# Release 2.1.3 — первый эфир и спокойная эргономика админки

- **Кандидат (код):** `249baa198b61b4213204be7596d4f39c1efcff5d` — FLOW
  `d29d70e54c7b4de74aafd1180f7fde5517f200a5` (`feat(frontend): guide first
  broadcast from invite to on-air`) + VISUAL `249baa1` (`feat(frontend): calm
  visual ergonomics across admin panel`).
- **База:** 2.1.2, deployed `4f43acc77dc2a76578ef9ad908e3f7139512bc48` /
  evidence `55d82d25317f5b7758b05f11438d4fa083141b7c`. Финальный
  evidence/docs/version-коммит будет поверх `249baa1`.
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
  состояния без станций различают `can_create` и отсутствие права.
- Единый сценарий первого запуска: `components/OverviewOnboarding.tsx`,
  `lib/onboarding.ts`, `lib/create-station-flow.tsx`; общий обработчик
  завершения создания подключён в `AdminLayout.tsx`, `AllStationsPage.tsx`,
  `SettingsHub.tsx`. Созданная станция выбирается по возвращённому id/slug,
  переход — в `/{slug}/library?upload=1` с однократным открытием штатного
  `UploadDialog`; replay/поздний ответ не переключают станцию, соседние
  вкладки сохраняют выбор. Шаг можно закрыть на любом этапе, существующие
  станции/администраторы не получают навязчивый курс.
- Медиатека (`LibraryPage.tsx`): отдельные состояния пустой библиотеки
  («Добавьте музыку», одна кнопка и drag-and-drop), фильтра без совпадений,
  загрузки, ошибки и неизвестного счётчика; CTA запуска появляется только
  после подтверждённого сервером активного трека (не по байтам/XHR/duplicate/
  507/pending); загрузка/дубликаты/507/отмена/повтор сохраняют штатные
  контракты.
- Старт эфира: CTA на Обзор с системным плейлистом «Вся медиатека» для новой
  станции; явный запуск через общий `useStationLifecycle()` с «Эфир
  запускается…», честной ошибкой/повтором и подтверждённым `on_air`.
  Финальный экран: публичный плеер в новой вкладке, копирование канонической
  MP3-ссылки только после успешного clipboard API и ручная альтернатива,
  «Готово»/крестик.
- UI-предпочтение skip/completed хранится в `localStorage` по аккаунту и
  устойчивому station ID (не по slug), переименование сохраняет, удаление
  станции очищает. Это только UI-состояние: не синхронизируется между
  устройствами и не является источником прав или состояния эфира.
- Тесты: `frontend/tests/onboarding15.spec.ts` (14 сценариев),
  `frontend/tests/unit/onboarding.test.ts`; расширен `frontend/tests/mock-server.mjs`
  отдельными библиотеками/состоянием/запуском не-primary станций и серверной
  идемпотентностью создания без изменения существующих mock-контролов.

### VISUAL — спокойная музыкальная рабочая панель

- Обзор (`OverviewPage.tsx`, `SourceControl.tsx`, `Cover.tsx`): обложка
  сохранена **288×288** на 1920×1080 и 1366×768; на узких экранах квадратная
  адаптация; fallback из логотипа/цвета станции сохраняет геометрию. Правая
  часть hero упорядочена, три KPI собраны в одну поверхность без
  иконок-карточек, очередь/ссылки выровнены по верху и распределены ~60/40.
  Действия очереди доступны без hover, время читаемо; ссылки — primary
  отделён, строки без дублирующих карточек.
- Настройки (`SettingsPage.tsx`, `SettingsLayout.tsx`): выровнены верхние
  кромки карточек и сбалансированы колонки («Вещание» + «Расписание» справа),
  один canonical preview адреса с копированием, наследуемые значения и
  предупреждение о перезапуске контекстны, чистое состояние — только
  недоступная «Сохранить» без «Отмена»/«Нет изменений», dirty-состояние
  показывает активные действия и «Есть изменения», видимость объяснена,
  admin не видит лишний single-tab strip.
- Library/Schedule/Playlists/PlayerBar и общие стили (`styles/*.css`,
  `SchedulePage.tsx`, `PlaylistsPage.tsx`, `AdminLayout.tsx`): bulk-панель не
  сдвигает таблицу, «Расписание выключено» и «Нет правил» — разные состояния,
  системный плейлист помечен один раз, owner-only движок не виден admin
  (`.pb-engine`/owner-блок = 0), reduced-motion/focus/touch и мобильная
  раскладка 320 без overflow.
- Тесты: `frontend/tests/visual15-ui.spec.ts` (5 сценариев), обновлённые
  существующие Playwright-спеки и mock.

## Фактические проверки (на кодовых кандидатах; не перепроверялись на docs/version-коммите)

| Проверка | Результат |
| --- | --- |
| FLOW unit (`vitest`, 23 файла) | **257 passed / 23 files** |
| FLOW Playwright | полный прогон **243 passed** на FLOW-кандидате до финальной косметической правки; `onboarding15.spec.ts` содержит **14** тестов |
| VISUAL typecheck (`tsc --noEmit`) | clean |
| VISUAL unit | **257 passed / 23 files** |
| VISUAL build (`vite build` после `tsc`) | clean |
| VISUAL Playwright | **248 passed** (`243` существующих + `5` `visual15-ui`) |
| Backend | код не менялся относительно 2.1.2 `4f43acc`; актуальны **1107 passed / 20 files** и hosted CI базы. Полный прогон/CI на итоговом дереве после push ещё не выполнялся |

### Визуальные метрики до/после

Снято локально на mock-стенде `tests/mock-server.mjs` (Chromium): baseline —
`main` `55d82d2`, `2026-12-15T22:28:51Z`; after — кандидат `249baa1`,
`2026-12-15T23:34:13Z`. Полные данные:
[`onboarding-15/baseline-metrics.json`](onboarding-15/baseline-metrics.json),
[`onboarding-15/after/after-metrics.json`](onboarding-15/after/after-metrics.json).

| Метрика | До | После |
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
| Admin tabs | 1 вкладка в полном tab-strip | **0** `.settings-tabs` у admin (strip не рендерится); owner tablist на месте (`tabsCount=1`) |

Дополнительно: `tabsOverflow` отсутствует на 320 (контент в контейнере),
«Расписание выключено» без warning-стиля, «Нет правил» отдельно, плейлисты —
4 карточки и одна метка «Системный», keyboard focus очереди с `opacity: 1`,
`prefers-reduced-motion` даёт минимальный transition, ошибок
`pageerror`/`console.error` в снятых сценариях нет.

### Скриншоты и артефакты

- [`onboarding-15/baseline-audit.md`](onboarding-15/baseline-audit.md) —
  baseline-аудит кода и mock-стенда (копия из основного worktree без
  изменений).
- [`onboarding-15/baseline-shots/`](onboarding-15/baseline-shots/) — **27 PNG**
  (в тексте `baseline-audit.md` указано «26 PNG», фактически в каталоге 27
  файлов; все перечисленные в отчёте снимки на месте).
- [`onboarding-15/after/shots/`](onboarding-15/after/shots/) — **30 PNG**;
  `after-metrics.json` и `capture.mjs` — в `onboarding-15/after/`.
- Файлы baseline/after скопированы побайтно (SHA-256 сверен при копировании),
  секретов в evidence нет: только mock-идентификаторы и локальные адреса.

## Ограничения и что ещё предстоит

- **Локальный характер проверок:** метрики и скриншоты сняты на локальном
  mock-стенде и Chromium, не на production/VPS; реальный backend, provisioning,
  ACL, сетевые ошибки, 507/дубликаты и фактическое декодирование звука здесь
  не проверялись.
- **Zoom:** 200% проверен эквивалентом layout viewport 683×384 при DPR 2, а не
  изменением пользовательского zoom в Chrome.
- **Onboarding-предпочтение:** только `localStorage` в конкретном браузере;
  синхронизации между устройствами нет, это UI-состояние, а не источник прав
  или эфирного состояния.
- **Backend/engine/ACL/DNS:** не менялись относительно 2.1.2 (`4f43acc`);
  backend-тесты и hosted CI заново на этом frontend-only кандидате не
  запускались. Финальный полный прогон/CI — на итоговом дереве после push.
- **Production live:** сценарий «приглашение → создание → загрузка → первый
  звук», проверка обоих доменов и Adminbot health на production ещё предстоит;
  PASS для непроведённых проверок не заявляется.
- Тег `v2.1.3` и production deployment не выполнялись; после независимого
  ревью/приёмки — отдельная финализация.
