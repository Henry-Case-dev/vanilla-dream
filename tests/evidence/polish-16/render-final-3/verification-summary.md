# VD-RADIO-POLISH-16-RENDER-VERIFY — финальная независимая проверка `e021b15`

**Вердикт: PASS** (локальная rendered/controlled-проверка). Кандидат:
`e021b1532c1179862453929609ddd619efdf42c9` (`e021b15`, `main`, VERSION 2.1.4).
Исправление active `unknown` подтверждено: все поверхности показывают
согласованное неокончательное состояние восстановления, клиентский потерянный
ответ/таймаут остаётся честным `unknown`, терминальный `failed` показывает одну
безопасную ошибку с ID. Production live/deploy 2.1.4, hosted CI, реальный
Liquidsoap/аудио и оба домена ещё впереди.

- **Worktree:** `/scratch/vdr-p16-render`. Tracked исходники/тесты не
  изменялись; коммитов/push/деплоя не было; production/VPS/Adminbot/DNS/harness/
  секреты не затрагивались.
- **История:** `tests/evidence/polish-16/render-final/` (`406eb5c`) и
  `render-final-2/` (`dfa84e3`, FAIL по active unknown) оставлены без
  изменений. Новое self-contained evidence —
  `/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-3/`.

## 1. Фактические полные сьюты на `e021b15`

| Проверка | Фактический результат | Лог |
| --- | --- | --- |
| Backend `pytest -q` (`cd backend && /workspace/vanilla-dream/.venv/bin/python -m pytest -q`) | **1129 passed, 20 skipped, 4 warnings in 450.43s**, exit 0 | `logs/backend-pytest.log` |
| Frontend `npm run typecheck` | exit 0, чисто | `logs/typecheck.log` |
| Frontend `npm run test:unit` | **26 files, 280 tests passed** (было 278; +2 новых unit active unknown) | `logs/unit.log` |
| Frontend `npm run build` | exit 0 (Vite production build; только предсуществующее предупреждение chunk >500 kB) | `logs/build.log` |
| Frontend полный `npx playwright test` | **296 passed (12.0m), 0 failed, 0 skipped**, exit 0; флейков/retry нет | `logs/playwright-full.log` |

- 20 backend skip — условия окружения: 18 × отсутствие BIND-утилит
  (`test_dns_primary_ops.py`), 1 × root-only тест
  (`test_deploy_update.py:351`), 1 × отсутствие `icecast2`
  (`test_network08_deploy.py:2785`). `skip/only/fixme` в `frontend/tests` — 0.
- **Новые регрессии active unknown реальны и не ослаблены:**
  - `frontend/tests/polish16-state.spec.ts` — 13 тестов (+3): active server
    `unknown` + `starting/recovering` согласован на Overview/onboarding/
    PlayerBar/Playlist/AllStations/public, snapshot остаётся non-final;
    потерянный клиентский ответ при серверном active `unknown` остаётся
    `unknown`/«Состояние уточняется» и затем подтверждается по `operation_id`
    в `on_air`; терминальный `failed` даёт один безопасный error+ID без
    дублей и без ложного «В эфире».
  - `frontend/tests/unit/polish16-state.test.ts` — 9 тестов (+2):
    `deriveBroadcastControl`/`playlistAirState` для active `unknown`
    (`starting`, «Восстанавливается…», disabled, secondary stop, no refresh)
    против клиентского `pendingUnknown` (`unknown` + refresh) и терминального
    `fault`.
  - Backend-тесты review-фиксов (уже на `dfa84e3`, backend на `e021b15` не
    менялся) — целевой прогон `tests/test_polish16_state.py`,
    `test_contract_101.py`, `test_corrective_07_station.py`,
    `test_stability_05_integrity.py`: **78 passed, 2 warnings in 28.21s**
    (`logs/review-fix-backend-tests.log`). Полный backend — 1129/20 выше.
- Полные регрессии включены: `polish16-state` 13, `polish16-accounts` 4,
  `polish16-text` 5, `polish16-playerbar` 4, `polish16-fix-ui` 5,
  `onboarding15` 29, `usability14-a` 10, `usability14-b-ui` 16,
  `usability14-c-ui` 24, `visual15-ui` 7.

## 2. Собственная независимая проверка active unknown (главное)

Скрипт `scripts/verify-active-unknown.mjs` (`logs/active-unknown.log`,
`active-unknown-verify.json`, 5 PNG). На controlled mock API установлено
`desired=playing`, raw `status=error/reason=engine_sync_failed`, активная
операция `phase=unknown` (`op_verify_unknown`). API:
- `/api/admin/station/state` и `/station/status`: **`status=starting`,
  `reason=recovering`, `active_operation.phase=unknown`**;
- `/api/admin/stations` summary и `/api/public/stations/vanilla-dream/now-playing`:
  `status=starting`, `reason=recovering`.

UI одновременно и согласованно:
- **Overview 1366:** pill/hero **«Эфир восстанавливается…»**, eyebrow
  «ВОССТАНОВЛЕНИЕ ЭФИРА», chip «Восстановление», `data-broadcast-kind=starting`,
  кнопка **«Восстанавливается…»** `disabled`, PlayerBar **«ВОССТАНОВЛЕНИЕ»**,
  sidebar «Восстановление», onboarding **«Эфир восстанавливается… · Ждём
  подтверждения эфира от сервера.»**; нет `.broadcast-action__error`,
  `.np-hero__error`, `.toast--error`; overflow 0. Скриншот
  `shots/after-unknown-overview-1366.png`.
- **Overview 390:** те же согласованные подписи, overflow 0; скриншот
  `shots/after-unknown-overview-390.png`.
- **Playlist p1:** `.playlist-awaiting-marker` «Эфир запускается», main
  **«Восстанавливается…»** `disabled`, PlayerBar «ВОССТАНОВЛЕНИЕ», нет
  `.playlist-error-marker`/`.playlist-action-error`, overflow 0; скриншот
  `shots/after-unknown-playlist-1366.png`.
- **AllStations:** строка «Восстановление» (title «Сервер подтверждает вещание
  после временного сбоя.»), не «Ошибка»/«В эфире»; overflow 0; скриншот
  `shots/after-unknown-allstations-1366.png`.
- **Public player:** pill «Эфир запускается…», не «Эфир временно недоступен»,
  без `op_verify_unknown`/`engine_sync_failed`/ID; overflow 0; скриншот
  `shots/after-unknown-public-1366.png`.
- **Snapshot остаётся non-final:** повторный `/station/state` после обхода всех
  экранов — `starting/recovering`, active `phase=unknown` (ложный `on_air` не
  сфабрикован); console/page errors 0.

**Клиентский потерянный ответ при серверном active `unknown`**
(`scenarioLostResponseServerUnknown` в `scripts/verify-ui.mjs`): ответ команды
оборван; серверный снимок `starting/recovering` + active `unknown`; UI остаётся
**`unknown`/«Состояние уточняется»** + «Обновить», onboarding «Состояние эфира
уточняется» (без успеха/ошибки/toast), 1 POST с собственным `operation_id`;
после атомарного подтверждения сервером (`on_air` + `confirmed`) переходит в
`on_air`/«Остановить эфир»/«Ваше радио в эфире» без дубля side effect.
Аналогично работают потерянный ответ с обычным `preparing_queue`
(`scenarioLostResponse`) и таймаут 20 c (`scenarioTimeoutBoundary`: `unknown` →
«Состояние уточняется», затем подтверждение).

## 3. Независимый UI-прогон (15 сценариев)

`scripts/verify-ui.mjs` (локальный controlled mock `http://127.0.0.1:4399`,
Chromium 1.64.0): **15/15 passed, 0 failed** (`logs/independent-ui.log`,
`rendered-evidence.json`):
- полный путь приглашение→регистрация→создание→загрузка 1 трека→3
  последовательных холодных старта/остановки (preparing_queue >1200 мс, без
  ложных ошибок; подтверждение только по серверу; уникальные
  `operation_id == Idempotency-Key`; Обзор/AllStations/PlayerBar/public
  согласованы; clipboard-ссылка подтверждена);
- потерянный ответ, таймаут 20 c, потерянный ответ при серверном active
  `unknown`; реальный 502 + auto recovery + сохранение чужой source-ошибки;
  две вкладки/смена станции/409;
- аккаунты UI (block/unblock/delete, collapsed blocked, last owner, 409, ACL,
  очистка локальных ключей на focus-пробе); тексты/InviteAccept/санитизация
  raw error/500, один inline-блок;
- active status: `preparing_queue` (starting/Запускается/Эфир запускается…),
  `recovering` и active `unknown` (starting/Восстанавливается…/Восстановление
  эфира/Эфир восстанавливается…/Восстановление/Эфир запускается…) — все экраны
  согласованы; терминальный `failed` — один безопасный error+ID, raw скрыт,
  Playlist «Ошибка эфира», PlayerBar/AllStations «Сбой очереди», public
  «Эфир временно недоступен» без ID;
- `already_active` после failed B (прямой API + UI): собственный confirmed
  no-op (`operation_id` запроса, `engine_synced=false`,
  `application=already_active`, `outcome=already_active`, `error=null`,
  `state_revision` без изменения), info-toast, старая ошибка B очищена,
  foreign failed-echo игнорируется;
- фазы ревизии/SSE: повтор чтения без изменения не инкрементирует;
  `preparing_queue→recovering` +1; `recovering→confirmed/on_air` растёт; две
  вкладки сходятся без reload и без ошибок/toast;
- PlayerBar-матрица **72 измерения, max |barOffset| = 0 px**
  (1920/1366/1024 × owner/admin × разделы × длинный/короткий трек ×
  on_air/stopped/error/active unknown + audio connecting/reconnecting);
  адаптив 390/320/844×390 — overflow 0, без наложений; tooltip/роли/owner-only
  tech block;
- AMEND-1: одна нейтральная кнопка «Публичный плеер» в header Обзора, canonical
  href и переключение станции, loading/error без дублей, 390/320 touch 44 px,
  focus; onboarding-финал без ссылки;
- визуал: обложка 288×288 и fallback 288; contrast 5.65/12.01/5.65/4.53;
  Settings top delta 0, один canonical URL, clean/dirty/cancel; удаление трека
  120→119 и станции через UI (PROD-213-01) с очисткой scoped-ключей и
  сохранением других станций.

## 4. Независимые backend-пробники

- **STATE** (`scripts/verify-state-backend.py`, `state-backend-probe.json`,
  `logs/state-backend-probe.log`): **4/4 passed**:
  реальный backend `already_active` после failed B (own confirmed no-op,
    `error=null`, revisions 20→20);
  `preparing/recovering` после grace — `state/status/health/proxy/public` дают
    `starting/recovering` без окончательной ошибки; после исчерпания
    recovery-бюджета — терминальный `error/engine_sync_failed` с безопасным
    сообщением, `error_id`, без `boom`; public `error/engine_sync_failed` без
    ID;
  `unknown_active` персистентная active unknown — endpoint-семантика
    `starting/recovering` на state/status/health/proxy/public, direct
    `present_status(unknown)` → `starting/recovering`;
  ревизии фаз **6 → 7 → 10** (`preparing_queue→recovering→confirmed/on_air`),
    повторные чтения не меняют, SSE `_read_revisions` и public state_revision
    совпадают.
- **ACCOUNTS** (`scripts/verify-backend.py`, `backend-probe.json`,
  `logs/backend-probe.log`): **5/5 passed**: block/unblock сохраняют
  права/назначения, старые cookie/CSRF/reset-токены мертвы; delete чистит
  credentials/sessions/reset/assignments/idempotency, сохраняет
  аудит/приглашения/станцию/музыку, освобождает логин; last owner + гонка
  owner (один успех/один `last_owner`); немедленный отзыв: тихий SSE закрыт за
  **1.01 s**, download оборван, upload 403 без вызова station backend,
  password/direct API 401, public now-playing 200; schema parity 15 таблиц,
  legacy-revoked cleanup идемпотентен, sanitizer 9/9.

## 5. Browser Use (реальные клики, критический путь + active unknown smoke)

`browser-use.log`, 9 PNG `shots/bu-*.png`: приглашение без станций
(`can_create`) → реальные клики `e02_host` → создание `E02 Эфир`/`e02-radio` →
загрузка `bu-track.mp3` → запуск с задержкой mock 1800 мс: `starting`/
«Запускается…»/«Эфир запускается…» без ошибок/toast, затем `on_air`/
«Остановить эфир»/«Ваше радио в эфире», одна ссылка «Публичный плеер»
`/e02-radio/`; копирование ссылки (UI-статус) и «Готово». Дополнительно
active unknown smoke: Overview показывает «Эфир восстанавливается…» /
«Восстанавливается…» / «ВОССТАНОВЛЕНИЕ» / sidebar «Восстановление», ошибок 0
(`shots/bu-09-active-unknown.png`). Ограничения Browser Use: clipboard read →
`NotAllowedError` (запись подтверждена UI; значение проверено Playwright);
`upload_file` импортировал 2 копии («Добавлено: 2»), Playwright `setInputFiles`
— ровно 1 трек.

## 6. Before / After и PNG

`before-after.json`: before — историческая база `05eb133` (3 PNG
`before-invite-1366.png`, `before-overview-owner-1366.png`,
`before-overview-admin-1366.png`, скопированы без изменений); after на
`e021b15` — свежие PNG/метрики: `maxAbsBarOffset=0` (72 измерения), owner/admin
центр 446 px на 1366/1920 и 357 px на 1024, обложка 288×288, contrast
5.65/12.01/5.65/4.53, Settings delta 0, active unknown 1366/390, `already_active`
info, lost response unknown confirmed, terminal failed. Всего **45 PNG** в
`shots/` (after/key, active unknown, before, Browser Use). Ключевые
active-unknown PNG (`after-unknown-overview-1366.png`,
`after-unknown-overview-390.png`, `after-unknown-playlist-1366.png`,
`after-unknown-allstations-1366.png`, `after-unknown-public-1366.png`) и
`bu-09-active-unknown.png` просмотрены глазами — согласованы, overflow 0.

## 7. Ограничения

- Локальный controlled mock + контролируемый backend (изолированные temp DB +
  детерминированный fake engine/systemctl). **Production deploy/live 2.1.4,
  hosted CI, реальный Liquidsoap/аудио и проверка обоих доменов ещё впереди** и
  не заявляются.
- Browser Use clipboard read и `upload_file`-дубль — ограничения инструмента
  (см. §5); Playwright-контроль даёт точное значение clipboard и 1 импорт трека.
- Остаточное неблокирующее наблюдение: в панели «Службы станции» один и тот же
  sanitized ID станционной ошибки отображается в строках Backend/Liquidsoap и
  футере панели (3 вхождения внутри одного блока, без toast/hero-дубля).

## 8. Сохранённые пути и чистота

Всё новое evidence — в
`/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-3/`:
- `verification-summary.md`, `rendered-evidence.json`, `backend-probe.json`,
  `state-backend-probe.json`, `active-unknown-verify.json`, `before-after.json`,
  `browser-use.log`;
- `logs/` — `typecheck.log`, `unit.log`, `build.log`, `playwright-full.log`,
  `backend-pytest.log`, `backend-probe.log`, `state-backend-probe.log`,
  `review-fix-backend-tests.log`, `active-unknown.log`, `independent-ui.log`;
- `scripts/` — `verify-ui.mjs`, `verify-active-unknown.mjs`,
  `verify-state-backend.py`, `verify-backend.py`, `mock-server-4399.diff`;
- `shots/` — 45 компактных PNG.

Старые `render-final/` (406eb5c) и `render-final-2/` (dfa84e3) не изменялись.
Tracked-дерево worktree чистое (`git status --short`: только предсуществующий
untracked `frontend/node_modules` и untracked каталоги evidence). Временные
файлы `/tmp/opencode/p16-render-3` удалены, mock-сервер и Chromium остановлены.
Секреты не печатались и не сохранялись.
