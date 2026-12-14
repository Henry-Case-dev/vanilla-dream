# Локальные readiness-проверки

## Идентичность и безопасность

- Candidate: `main`, `HEAD = origin/main = eb9ab8ec974ce2128b8eb6a573b224258a8172f1`.
- Все команды выполнялись локально от UID 1000. Production, SSH-соединения, production env/DB/music/settings не использовались. Backend запускался с чистым `env -i`, временный каталог — в `/scratch`; frontend взят через `git archive` этого SHA в scratch и использует уже установленный `frontend/node_modules` (без установки/изменения зависимостей).
- Время проверок UTC, 2026-12-13. Новые/повторные тесты выполнялись 18:09–18:15Z.
- Ранее сформированные логи недоступны: в прежнем scratch остались исходники/dist и `frontend/test-results/.last-run.json` (`status=passed`, без числа тестов и SHA), stdout/stderr отсутствуют. `/tmp/opencode/frontend-smoke.log` отсутствует. Предыдущий import probe из корня завершился `ModuleNotFoundError: app` из-за неверного cwd; это не дефект проекта.
- Ранее данное сообщение, что credentials/SSH-файлов нет, было неверно. Проверена только метаинформация, файлы не читались: `deploy-credentials.txt` regular, `0600`, 111 B; `/home/node/.ssh/config` `0600`, 266 B; `/home/node/.ssh/vanilla_dream_recovery` `0600`, 432 B; `/home/node/.ssh/known_hosts` `0644`, 569 B. Все владельцы UID/GID 1000. Секреты не раскрывались.
- Проверки Git, повторно использованные от coordinator для того же SHA: `git status --short --branch`; `git rev-parse --verify HEAD`; `git rev-parse origin/main`; `git diff --cached --quiet` (0); `git diff --quiet` (0); `git diff --check` (0); `git fsck --full --no-dangling` (0). На старте и после evidence `main`, `HEAD==origin/main`, рабочее дерево чистое; версия `1.4.2`. В этой работе fsck не перезапускался.

## Команды и результаты

### Backend import

Время: 18:09:16–18:09:17Z; cwd `backend`; exit 0.

```sh
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/node PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 TMPDIR=/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/tmp .venv/bin/python -c 'import app; import app.main; print("backend_import=ok"); print("app_version=" + app.__version__)'
```

stdout:

```text
backend_import=ok
app_version=1.4.2
```

stderr пустой; exit code `0`.

### Backend targeted smoke

Время: 18:09:17–18:09:23Z; cwd `backend`; exit 0. Пять существующих тестов по recovery, здоровому idempotent reselect и revision transitions; полный suite не запускался.

```sh
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/node PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 TMPDIR=/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/tmp .venv/bin/python -m pytest -q \
  tests/test_corrective_07_station.py::test_stalled_engine_reselect_runs_bounded_recovery \
  tests/test_corrective_07_station.py::test_healthy_on_air_reselect_stays_idempotent \
  tests/test_corrective_07_station.py::test_inactive_unit_reselect_starts_engine_via_existing_path \
  tests/test_corrective_07_station.py::test_sync_failure_reselect_reconciles_without_restart \
  tests/test_corrective_07_station.py::test_status_transitions_bump_existing_state_revision
```

stdout итог: `5 passed, 2 warnings in 4.01s`; stderr пустой; exit code `0`. Warnings: `opentelemetry._logs` deprecated since 1.46.0; Starlette сообщает, что httpx с `starlette.testclient` deprecated и предлагает httpx2. Skipped/failed: 0.

### Frontend build

Кандидатный frontend извлечён без модификации repo: `git archive --format=tar eb9ab8ec974ce2128b8eb6a573b224258a8172f1 frontend | tar -xf - -C "$F" --strip-components=1`; `$F=/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/frontend-candidate`. `node_modules` — symlink на уже установленный `/workspace/vanilla-dream/frontend/node_modules`. Время: 18:10:52–18:11:00Z; exit 0.

```sh
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/node TMPDIR=/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/tmp npm run build
```

stdout: TypeScript check успешен; Vite `6.4.6`, 1634 modules transformed; build успешен. `dist/index.html` 0.81 kB; CSS `index-BNhxBvKx.css` 92,587 B; JS `index-C9eIzRlW.js` 481,726 B, SHA-256 `9cb79299d14b5726c70ab6cf53b1672310fe7ba53ce6c6b602d7d798bd628a28`. stderr пустой; exit code `0`.

### Frontend unit — 9 targeted tests

Время: 18:12:04–18:12:05Z; cwd кандидатной копии; `frontend/tests/unit/playlist-air.test.ts`; exit 0.

```sh
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/node TMPDIR=/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/tmp npm run test:unit -- tests/unit/playlist-air.test.ts -t 'keeps the station broadcasting but not this playlist playing during technical silence|does not call engine_starting technical silence an active program|never shows live before the engine start is confirmed|treats reconnecting as waiting, not as live|reports a requested switch as pending, never live|keeps an accepted but unconfirmed switch pending even if the source id already changed|keeps the legacy informational answer when no recovery was needed|reports a performed recovery without claiming a confirmed air|turns a failed restart into an error' --reporter=verbose
```

stdout: `Tests 9 passed | 8 skipped (17)` in this one file (the other eight tests were excluded by the name filter); stderr empty; exit code `0`. Nine selected IDs: technical silence; engine-starting silence; confirmed-start requirement; reconnecting state; pending source switch; unconfirmed changed source; legacy no-recovery message; performed recovery without false on-air; failed restart error.

### Playwright smoke — 6 scenarios

Файл `frontend/tests/core03-live.spec.ts` содержит ровно шесть сценариев. Первая попытка в 18:12:24–18:12:34Z завершилась с exit 1 до запуска browser interactions: стандартный browser cache не содержал `chromium_headless_shell-1248`; 6 launch failures, общий текст — executable missing; stderr пустой. Браузер не устанавливался. Обнаружена локальная соответствующая сборка Chromium в `/scratch/cache/xdg/ms-playwright`, поэтому тот же набор был повторён с явным путём cache.

```sh
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/node TMPDIR=/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/tmp PLAYWRIGHT_BROWSERS_PATH=/scratch/cache/xdg/ms-playwright npm run test:e2e -- tests/core03-live.spec.ts --output=test-results-cached
```

Время повторного прогона: 18:15:24–18:15:38Z; exit 0; stdout: `Running 6 tests using 1 worker`, затем `6 passed (12.8s)`; stderr пустой. Сценарии: stale HTTP vs SSE revision; polling fallback при недоступном SSE; отмена local player без изменения global station; public player reconnect/cancel; queue refetch при track start; сохранение focus/typing при смене settings в другой вкладке. Playwright webServer использовал локальный mock server. Raw result: `cached.stdout`, `cached.stderr`, `frontend-playwright-cached.status` (0), `frontend-playwright-cached.meta` в [каталоге логов](recovery-local-raw/).

## Изменения, сохранённые outputs и gaps

- Единственный изменённый путь репозитория: ignored evidence `plans/recovery-local.md`; source, tracked config/dependencies, Git refs и production не изменялись. Этот файл исключён правилом `.gitignore` для `plans/`.
- Точные временные сырые stdout/stderr/status и кандидатная сборка сохранены в `/scratch/temp/intelligence/adminbot-3c68d624037f/tmp/opencode/vdr-local-recovery-eb9ab8e-20261213T181000Z/` для воспроизводимого handoff. Предыдущий scratch оставлен без изменений; ни один артефакт не удалялся.
- Никакой независимой acceptance/review этим результатом не заявляется. Следующий этап — Reviewer. Playwright был запущен только на указанном 6-сценарном mock smoke; full suite, real backend/live UI, production/VPS и cross-size visual checks не запускались и не являются частью этого локального readiness evidence.

## Доступные raw-log evidence и актуальная метаинформация Git

- Доступные копии stdout/stderr/status/meta и SHA-256 manifest перечислены в [`plans/recovery-local-raw/README.md`](recovery-local-raw/README.md). Логи скопированы побайтно без маскирования и могут содержать локальные пути и URL. Исходная проверка файлов из разрешённого списка не выявила секретов. При ревью читайте только необходимые stdout/stderr и не используйте логи как хранилище учётных данных. Исходные логи в scratch сохранены без изменений. Manifest перечисляет точные файлы, исходные и копийные размеры/строки/хэши. Candidate tree/dist не копировались.
- На handoff: `main`, `HEAD = origin/main = eb9ab8ec974ce2128b8eb6a573b224258a8172f1`, VERSION `1.4.2`; `git status --porcelain` пуст, `git diff --check` завершился с кодом 0. `git fsck --full --no-dangling` ранее дал 0 для этого candidate и здесь не повторялся.
- Только метаданные deploy credential проверены, содержимое не открывалось: `deploy-credentials.txt` существует, mode `0600`, не tracked, и совпадает с правилом `.git/info/exclude`. SSH key/config и production credentials не читались.
- Эта проверка handoff не запускала и не повторяла тесты/build/Playwright; full suite не запускался. Независимая проверка Reviewer остаётся следующим этапом.

## Результаты команд (scrubbed stdout/stderr)

| Проверка | stdout/result | stderr | exit |
|---|---|---|---:|
| Backend import | `backend_import=ok`; `app_version=1.4.2` | пустой | 0 |
| Backend smoke | `5 passed, 2 warnings in 4.01s`; skipped/failed 0 | пустой. Warning: `opentelemetry._logs` deprecation; `starlette.testclient` сообщает про deprecated httpx integration | 0 |
| Frontend build | `vite v6.4.6`; `1634 modules transformed`; JS 481.73 kB / gzip 137.34 kB; CSS 92.59 kB / gzip 16.59 kB; `✓ built in 2.01s` | пустой | 0 |
| Frontend unit | `Tests 9 passed | 8 skipped (17)`; файл `tests/unit/playlist-air.test.ts` | пустой | 0 |
| Playwright, первый запуск | `Running 6 tests using 1 worker`; все 6 завершились на browser launch до сценариев; `6 failed`; причина: missing `chromium_headless_shell-1248` в default cache | пустой | 1 |
| Playwright, cache rerun | `Running 6 tests using 1 worker`; `6 passed (12.8s)`; 0 failed/skipped | пустой | 0 |

Подробные raw stdout/stderr, статусы и времена каждой команды сохранены в указанном scratch evidence directory; его содержимое не переносилось в Git, и оно оставлено без удаления.
