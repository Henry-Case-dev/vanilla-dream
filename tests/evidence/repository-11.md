# VD-RADIO-REPOSITORY-11 — приведение репозитория в сопровождаемое состояние

Дата: 2026-12-14 (UTC). Ветка `chore/repository-maintenance` интегрирована в
`main` merge-коммитом `46c161c`; итоговые документационные/служебные правки —
`1a7a2e7`, `61d18f2`, `1db453c`, `ad3ee3c` (и исправление CI — см. ниже).
Production при этом не разворачивался заново: продуктовый релиз 1.5.1 уже был
доставлен отдельным lane `VD-RADIO-CORRECTIVE-10` на коммит `1ad0735`
(тег `v1.5.1`); `main` отличается только документацией, планами, CI и
извлечением admin-export маршрутов (runtime-извлечение не деплоилось отдельно).

## Что обновлено

- `README.md` переписан на английском (~250 строк): актуальные возможности,
  компактная Mermaid-схема (Caddy → FastAPI/Icecast; backend владеет музыкальным
  циклом; DNSHE → le_dns/1984 + BIND Hidden Primary; DuckDNS — отдельный reserve
  origin), стек с версиями из requirements/lock, быстрый старт Linux/Docker/WSL
  с изолированной конфигурацией, тестирование, deployment/runbooks, структура
  репозитория, индекс документации, честный AI-assisted workflow, ограничения,
  CHANGELOG/Releases и неизменная лицензионная формулировка.
- Добавлены/актуализированы `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT.md`
  (Docker/WSL vs native systemd production, команды, тестовая среда, host stand),
  `docs/MEDIA_LIBRARY.md` (импорт, версии, дубли с точной классификацией
  content/tags/possible, замена, удаление, экспорт), `docs/PUBLIC_INTERFACES.md`
  (поток/плейлисты, API/SSE same-origin, origins/CORS, fallback, auth/CSRF,
  ограничения клиентов). `docs/DNS.md` и `docs/RUNBOOK.md` сохранены на прежних
  путях; существующие `docs/screenshots/*.jpg` помечены в README как иллюстрации
  более раннего релиза.
- `.env.example` дополнен только безопасными закомментированными placeholder-
  блоками; `tests/evidence/README.md` обновлён на Linux-команды;
  `frontend/tests/real/playwright.real.config.ts` использует
  `backend/.venv` Python (`.venv/bin/python` / `Scripts/python.exe` или
  `VD_REAL_PYTHON`) вместо жёсткого Windows-пути.

## `plans/` в Git и приватность

- `.gitignore` переведён с полного `plans/` на deny-by-default allowlist
  (`plans/*` + явные разрешения); жёстко исключены `workflow.db*`, `*.db*`,
  `*.sqlite*`, `*.log`, изображения/архивы, `*.tsig*`, `*.secret`, `.env*`,
  `*credentials*`, `*Zone.Identifier*`, `recovery-local-raw/`, `*transcript*`.
- В Git добавлены 18 проверенных безопасных материалов: `plans/README.md`,
  `plans/VD-RADIO-REPOSITORY-11.md` (точный оригинал), `plans/current_task.md`
  (ТЗ DNS-FAILOVER-09 с обезличенным VPS IPv4), `plans/recovery-local.md`,
  `plans/owner_inputs/README.md`, `plans/archive/recovery-local-delivery.md` и
  12 отчётов в `plans/reports/` (DNS-09 baseline/providers/1984/deploy/ledns/
  live/primary/web-fixes results, recovery-production, admin-password-recovery-
  evidence). Реальный внешний тестовый IPv4 и harness/scratch-идентификаторы в
  публичных копиях заменены placeholder-ами; значения паролей/хешей/TSIG/API-
  ключей не публиковались.
- Остались приватными/вне Git: `plans/workflow.db` и WAL/SHM (живая очередь),
  `plans/dns09-ledns/tsig.secret` и account/zone JSON, полные логи/diff/патчи,
  PNG/ZIP/raw evidence, `recovery-local-raw/`, credential-файлы, Zone.Identifier.
- Недоступные оригиналы (не реконструировались): исторические owner inputs
  `hotfix-07-2026-12-01.md`, `corrective-06-2026-12-01.md`,
  `corrective-06-ui04-2026-12-01.md`; черновик `VD-RADIO-NETWORK-08` в
  локальных материалах отсутствовал.

## Структура и извлечение кода

- Косметические перемещения tracked-файлов не выполнялись: существующие пути
  `deploy/`, `tests/e2e/`, `tests/evidence/`, `docs/` сохранены для
  совместимости ссылок и deployment. Корень приведён в порядок без временных
  tracked-файлов.
- Из `backend/app/api_admin.py` в `backend/app/api_exports.py` вынесены пять
  существующих admin-маршрутов экспорта: `POST /api/admin/exports`,
  `GET /api/admin/exports/{job_id}`, `GET /api/admin/exports/{job_id}/archive`,
  `POST /api/admin/exports/{job_id}/cancel`, `POST /api/admin/exports/{job_id}/retry`.
  Сохранены пути/методы/prefix/tags/auth/CSRF/Body/status/error-контракты и
  порядок регистрации (`router.include_router(api_exports.router)` на прежнем
  месте после `_manual_add`); бизнес-логика не копировалась, циклов нет.
  Проверено: parity 90 маршрутов/порядка/OpenAPI на базе `827fb70`, полный
  backend suite 820 passed / 1 skipped, после merge в main targeted 72 passed;
  независимый Reviewer подтвердил эквивалентность по фактическому коду.

## CI

- Создан `.github/workflows/ci.yml` (permissions `contents: read`, без секретов/
  SSH/deploy/платных сервисов, триггеры push/pull_request/workflow_dispatch):
  `backend` (Python 3.12, requirements-dev + ffmpeg, полный pytest),
  `frontend` (Node 22, npm ci, typecheck, unit, build), `frontend-e2e`
  (Playwright против mock-server), `infrastructure` (`bash -n`, `py_compile`,
  offline `dns_zone_local.py`), `secret-scan` (tracked tree, без вывода
  значений).
- Локальные прогоны конфигурации: backend 820 passed / 1 skipped (ветка) и
  847 passed / 1 skipped на финальном кандидате 1.5.1; frontend unit 124/134,
  Playwright 100/100, infrastructure/secret-scan clean.
- Hosted CI (GitHub Actions, публичный API/HTML):
  - `49330813267` на ветке `fb74ee8`: success для frontend/Playwright/
    infrastructure/secret-scan, backend job failure.
  - `49342316399` на main `1a7a2e7`: success для frontend/Playwright/
    infrastructure/secret-scan, backend job failure.
  - `49343857224` на main `ad3ee3c`: все 5 jobs completed **success**.
  - `49345293930` на `d2daf74` и `49347046941` на `4671b19`: backend job
    падал на `test_stability_05_engine_cold_start.py`; добавленные в `ad3ee3c`
    annotations показали лишний `0.001` в списке `sleeps` в трёх cold-start
    тестах. Причина — monkeypatch глобального `time.sleep` перехватывал
    посторонний короткий sleep окружения. В `d216f37` ожидание сокета в
    `station.py` переведено на тонкую обёртку `_sleep`, а тесты патчат
    `station_module._sleep`; production-поведение не изменено. Локальные
    полные прогоны: `820 passed, 1 skipped` (ветка) и `847 passed, 1 skipped`
    (1.5.1).
  - `49348561944` на main `d216f37`: все 5 jobs **success** (Backend tests,
    Frontend typecheck/unit/build, Frontend Playwright mock suite, Shell/deploy/
    DNS checks, Secret scan). После этого — только evidence-файл docs-only.
  - `49348561944`: https://github.com/Henry-Case-dev/vanilla-dream/actions/runs/49348561944

## GitHub-метаданные и релизы

- Репозиторий публичный; About/Description/Website/Topics пусты. Deploy Key не
  имеет GitHub API-полномочий (`gh` не аутентифицирован, PAT не создавался).

Готовые значения для владельца (минимальный ручной шаг в About на странице
репозитория):

- Description: `Self-hosted internet radio with a web player, playlist automation, media management and resilient streaming access.`
- Website: `https://vanilla-dream.cc.cd/`
- Topics: `internet-radio`, `self-hosted`, `icecast`, `liquidsoap`, `fastapi`,
  `react`, `typescript`, `sqlite`, `audio-streaming`, `web-player`, `systemd`,
  `dns`.
- GitHub Release page для 1.5.1 не создавалась (нет API-полномочий); git-тег
  `v1.5.1` уже опубликован на deployed commit `1ad0735`. Готовые release notes
  1.5.1 приложены в итоговом отчёте владельцу.

## Фактические результаты, ограничения и безопасность

- Ветка/коммиты и remote: `chore/repository-maintenance` → `fb74ee8` (исходные
  коммиты), merge → `46c161c`, follow-ups → `1a7a2e7`, `61d18f2`, `1db453c`,
  `ad3ee3c`, `d2daf74`, `4671b19`, `d216f37`; remote `main` синхронизирован
  после push. Финальный runtime/CI-коммит `d216f37` проверен hosted CI
  `49348561944` (все 5 jobs green); последующий evidence-коммит — docs-only.
- Независимые ревью: DOCS, PLANS, CI, CODE — `APPROVED` (для PLANS после
  обезличивания `61d18f2`, для DOCS после уточнений `1db453c`).
- Секретный скан: реальных ключей/токенов/credentials в новых и опубликованных
  материалах нет; известный VPS IPv4 уже присутствовал в ранее отслеживаемых
  файлах (например `AGENTS.md`, старые `tests/evidence/`), история не
  переписывалась; владельцу отмечено отдельно.
- Production/Adminbot не изменялись этой уборкой: deployment 1.5.1 на `1ad0735`
  был отдельным разрешённым продуктовым lane; BIND/Liquidsoap/Adminbot не
  затрагивались, `v1.5.0` не перемещался.
- Ограничения: GitHub API для About/Topics/Website/Release page недоступен
  через Deploy Key; hosted Actions логи недоступны без входа, результат
  проверяется через публичный API runs/jobs/annotations; BIND-утилиты/shellcheck
  в локальном контейнере брались из read-only `/scratch/r0906-tools/bin`;
  `VD-RADIO-NETWORK-08` не начинался.
