# Независимая проверка кандидата VD-RADIO-CORRECTIVE-10

Кандидат: `a004d0fe3ce08889e39a93f4cc2a2272ba7ead68` (main, HEAD).
База diff: `7cccfdd96b0202157addc98f7fdff4bc22c431db` (main 1.5.0).
`git status --short` до проверки: tracked-файлы чистые; после проверки
untracked только этот каталог (`tests/evidence/release-1.5.1/`). Tracked-файлы
не изменялись, коммиты/теги/деплой не выполнялись, production не изменялся.

## Проверки и результаты

| Проверка | Команда / способ | Результат |
| --- | --- | --- |
| Backend pytest | `cd backend && .venv/bin/python -m pytest -q` | **824 passed, 10 skipped**, exit 0 (5m51s), лог `/tmp/opencode/vdr-a004d0f-backend-pytest.log` |
| Синтаксис shell | `bash -n deploy/dns/*.sh deploy/caddy/site.sh deploy/install.sh deploy/update.sh` | все 6 OK |
| DNS zone local | `backend/.venv/bin/python -B tests/e2e/dns_zone_local.py` | exit 0, `PASS DNS-06..08, authorities joined and stage removed`, лог `/tmp/opencode/vdr-a004d0f-dns-zone-local.log` |
| Frontend typecheck | `cd frontend && npm run typecheck` | clean, exit 0 |
| Frontend unit | `npm run test:unit` | **133 passed (11 files)**, exit 0 |
| Frontend build | `npm run build` | clean, exit 0 (предупреждение Vite о chunk >500 kB, не ошибка) |
| Frontend e2e (первый прогон) | `npm run test:e2e` | 77 passed, 5 failed, 18 did not run, exit 1; все 5 упавших тестов прошли изолированно, причина первого сбоя не доказана (рядом в контейнере работали другие Playwright-процессы/общий порт 4199); лог `/tmp/opencode/vdr-a004d0f-fe-e2e.log` |
| Frontend e2e (повтор 5 упавших) | `npx playwright test tests/origins.spec.ts tests/media03.spec.ts tests/quantum-settings.spec.ts tests/replenish.spec.ts -g "..."` | **5 passed** (32.9s), exit 0 |
| Frontend e2e (полный повтор) | `npm run test:e2e` | **100 passed** (5.0m), exit 0, лог `/tmp/opencode/vdr-a004d0f-fe-e2e-rerun.log` |
| Failover origins стенд | `backend/.venv/bin/python tests/e2e/dns_failover_origins.py /tmp/opencode/vdr-final-a004d0f-shots` | **exit 0, 26 PASS, 63 снимка** (1920/1366/390), `UNEXPECTED` console errors 0; покрыты 503, зависание API при работающем MP3, metadata/cover/history fallback, independent history fallback, все origins молчат + backoff (visibility не запускает немедленный обход)/восстановление, stop/start, peak=1, сохранение audio/громкости/намерения; лог `/tmp/opencode/vdr-a004d0f-dns-failover.log` |
| OPS tests (BIND tools) | `PATH="/scratch/r0906-tools/bin:$PATH" backend/.venv/bin/python -m pytest -q backend/tests/test_dns_primary_ops.py` | **9 passed**, exit 0; без BIND utils в PATH было 9 skipped (окружение без `named-checkconf`/`named-checkzone`) |
| Shellcheck | `/scratch/r0906-tools/bin/shellcheck ...` | `deploy/dns/*.sh` — clean; `site.sh`, `install.sh`, `update.sh` — только info/warnings (SC2317/SC1091/SC2012/SC2034), exit 1; лог `/tmp/opencode/vdr-a004d0f-shellcheck.log` |
| Backup smoke | изолированный `--root-prefix`, реальные BIND-утилиты | archive+sha256 0600; существующий `--output` без `--force` → exit 1; symlink `--output` даже с `--force` → exit 1 «is a symlink» |
| Install primary smoke | `install_primary.sh --prefix ... --stage ... --zone ... --peer ...` (реальные `named-checkzone`/`named-checkconf`, stub `systemctl`) | exit 0; `current`, unit установлены; вызовов `systemctl` — 0; `--check-only` exit 0 и не меняет `current`/unit |
| Секреты | безопасный скан tracked-файлов и diff `7cccfdd..HEAD` (без вывода значений) | приватных ключей/токенов/реальных credentials не найдено; 4 совпадения — явные placeholder/test-строки (`change-me`, `must-not-leak`, тестовый пароль liquidsoap) |
| Версии | `VERSION`, `frontend/package.json`, `package-lock.json`, `backend/app/__init__.py`, `README.md`, `CHANGELOG.md` | все `1.5.1`; head CHANGELOG `## 1.5.1 — …` |
| Production read-only | SSH `vanilla-dream-vps`, только чтение | release `9b3c62777e252a6b5ceb390ee556b46a5e51173e`, VERSION `1.5.0`; active: `vanilla-dream-radio-api`, `-icecast`, `-liquidsoap`, `-dns-primary`, `caddy`, `admin_bot`, оба DNS-таймера; Adminbot `127.0.0.1:8000/healthz` = 200; `PRAGMA user_version=6`; tracks=140, playlists=2, playlist_tracks=140, queue_positions=7, settings=49, admin=1 (`updated_at=2026-11-25T04:41:46.132Z` не изменился); history=8097 (естественный рост живого эфира с 7919 на момент dns09-deploy); `registration.json`: `action=not_due`, `error_code=null`, поля `error`/`pending` отсутствуют, `auto_renew=true`, `never_expires=false`, `expires_at=2027-12-14T00:52:32.000Z`, `checked_at/last_success_at=2026-12-14T11:15:28.806Z` |

## Browser Use (независимый, локальный mock, headless Chromium)

Подробности и список снимков — `browser-use-independent.md`; 16 PNG на
1920/1366/390. Подтверждены секции карточки «Домены и доступность», свёрнутые
«Технические подробности» с подписью «HTTPS проверяется с сервера станции»,
отсутствие дубля регистрации в details, все состояния автопродления (включая
stale/attention при `neverExpires`, «Не проверено», «Не настроено», «Нет свежих
данных», «Продление не требуется»), скрытие «Сделать основным» для unknown/stale/error и
ConfirmDialog с отменой/подтверждением, page-level HTTPS error
(`HTTPS: Ошибка страницы (503)`, API 200, страница 503, без зелёного
`HTTPS: 200`), реальное 30-секундное фоновое обновление с сохранением
открытого details, focus/текста и `scrollTop` контейнера `.main` (500),
публичный плеер без DNS-технических сведений, с «Недавно в эфире» и прямыми
ссылками; 0 console/page errors в итоговых сценариях.

## Оценка `tests/evidence/release-1.5.1.md`

Документ **не соответствует полностью фактическому кандидату** a004d0f и
содержит устаревшие/непривязанные к коммиту утверждения:

- не указан проверяемый SHA `a004d0fe3ce08889e39a93f4cc2a2272ba7ead68` (файл
  добавлен в 827fb70 и не обновлён в a004d0f);
- backend указано `820 passed, 1 skipped`, фактически `824 passed, 10 skipped`;
- unit указано `124 passed`, фактически `133 passed`; PublicFeed указано 8
  тестов, фактически 13;
- нет ссылки на независимую Browser Use проверку/снимки; в таблице e2e указано
  `100 passed`, что подтверждено только повторным полным прогоном (первый
  прогон дал 5 fail/18 did not run);
- указан старый приватный архив `...T142859Z.tar.gz`, тогда как существует
  более новый `...T152649Z.tar.gz`, на который ссылается `docs/RUNBOOK.md`;
- `shellcheck OK` неточно без указания фильтров: `deploy/dns/*.sh` чистые, но
  `site.sh`/`install.sh`/`update.sh` дают info/warnings (exit 1);
- `Production baseline` корректен по release/tracks/admin, но history
  естественно растёт (7919→8097), это стоит отражать явно.

## Замечания/дефекты

| Severity | Ожидаемое | Фактическое | Влияние |
| --- | --- | --- | --- |
| Medium (evidence) | `release-1.5.1.md` привязан к a004d0f и содержит актуальные числа | Устаревшие counts (820/1, 124, 8 PublicFeed), нет SHA кандидата, нет Browser Use evidence | Независимый приёмщик/владелец получает неверную картину тестового покрытия кандидата; требуется обновить evidence-документ |
| Low (test oracle) | E2E-тест фонового обновления проверяет фактический scroll контейнера `.main` | В `frontend/tests/origins.spec.ts` используется `window.scrollTo/scrollY`, а на `/admin/settings` скроллится `.main` (`documentElement.scrollHeight == innerHeight`), поэтому проверка scroll вырожденная (0==0) | Сам продукт проверен отдельно через Browser Use (`.main.scrollTop=500` сохранён), но регрессионный тест может не поймать будущую потерю scroll |
| Low (docs/evidence) | Ссылка на актуальный приватный backup | В `release-1.5.1.md` указан `...T142859Z.tar.gz`, RUNBOOK ссылается на более новый `...T152649Z.tar.gz`; оба существуют | Риск восстановления из устаревшей копии, если оператор следует старому документу |
| Low (lint claim) | «shellcheck OK» воспроизводимо | `deploy/dns/*.sh` чисто, но `site.sh`/`install.sh`/`update.sh` имеют info/warnings shellcheck | Формулировка evidence неточна; функциональных замечаний не выявлено |
| Info (environment) | BIND-тесты выполняются в среде с `named-checkzone`/`named-checkconf` | В базовом PATH контейнера утилит нет → 9 тестов skipped; с найденными в `/scratch/r0906-tools/bin` утилитами 9/9 passed | Ограничение среды, не дефект кандидата |

Продуктовых функциональных дефектов в проверенных сценариях не выявлено.

## Ограничения

- Реальный POST продления DNSHE не отправлялся; production не деплоился и не
  изменялся.
- Browser Use и `dns_failover_origins.py` работали только на локальных
  mock/HTTPS-стендах, без production-трафика.
- `named-checkconf`/`named-checkzone`/`shellcheck` взяты из уже
  распакованного read-only инструментария `/scratch/r0906-tools/bin`; сам
  кандидат не содержит этих бинарников.
- Первый полный Playwright-прогон дал 5 fail/18 did not run (рядом в контейнере
  работали другие Playwright-процессы, использовался общий порт 4199); все 5
  упавших тестов прошли изолированно, полный повтор — 100/100. Причина первого
  сбоя не доказана; итоговый результат кандидата подтверждён повтором.

# Delta-проверка кандидата 498247a

Кандидат: `498247ae14df9cbb1c2c984102be521ebde3f891` (main, HEAD).
Состав дельты относительно `a004d0f`: `23024e2` (monitor), `464f55d` (DNS
restore hardening), `4288b01`/`498247a` (UI scroll test).
`git status --short`: tracked clean, untracked только
`tests/evidence/release-1.5.1/`. Tracked-файлы не редактировались, коммиты/
деплой/production не менялись.

## Результаты 498247a

| Проверка | Команда / способ | Результат |
| --- | --- | --- |
| Backend pytest | `PATH="/scratch/r0906-tools/bin:$PATH" backend/.venv/bin/python -m pytest -q` | **847 passed, 1 skipped**, exit 0 (7m12s); лог `/tmp/opencode/vdr-498247a-backend-pytest.log` |
| OPS pytest отдельно | `PATH="/scratch/r0906-tools/bin:$PATH" ... pytest -q backend/tests/test_dns_primary_ops.py` | **18 passed**, exit 0 (9.84s); лог `/tmp/opencode/vdr-498247a-ops-pytest.log` |
| Синтаксис shell | `bash -n deploy/dns/*.sh deploy/caddy/site.sh deploy/install.sh deploy/update.sh` | все 6 **OK** |
| Shellcheck DNS | `/scratch/r0906-tools/bin/shellcheck deploy/dns/*.sh` | **clean**, exit 0 |
| DNS zone local | `backend/.venv/bin/python -B tests/e2e/dns_zone_local.py` | exit 0, `PASS DNS-06..08, authorities joined and stage removed`; лог `/tmp/opencode/vdr-498247a-dns-zone-local.log` |
| Frontend typecheck | `npm run typecheck` | **clean**, exit 0 |
| Frontend unit | `npm run test:unit` | **134 passed (11 files)**, exit 0 (включая новый no_data тест) |
| Frontend build | `npm run build` | **clean**, exit 0 (предупреждение Vite о chunk >500 kB) |
| Frontend e2e | `npm run test:e2e` | **100 passed** (5.2m), exit 0, без флейков; лог `/tmp/opencode/vdr-498247a-fe-e2e.log` |
| DNS failover origins | `backend/.venv/bin/python tests/e2e/dns_failover_origins.py /tmp/opencode/vdr-final-498247a-shots` | **exit 0, 26 PASS, 63 снимка**, `UNEXPECTED` console errors 0; все сценарии A повторены на 498247a (503, hang API/MP3, metadata/cover/history fallback, independent history, total outage+backoff, stop/start, peak=1, audio/volume); лог `/tmp/opencode/vdr-498247a-dns-failover.log` |
| OPS smoke backup | `backup_primary.sh --output` (реальные BIND-утилиты, temp prefix) | first=0, дубль без `--force`=1, `--force`=0, symlink даже с `--force`=1; archive и sha256 `0600` |
| OPS smoke install | `install_primary.sh --prefix ... --stage ...` (реальные `named-checkzone`/`named-checkconf`, stub `systemctl`) | exit 0, `current`/unit установлены, вызовов `systemctl` **0** |
| OPS smoke restore | `install_primary.sh --prefix ... --restore ... --restore-state` (новый helper) | exit 0, состояние восстановлено с режимами `0600/0640/0640`, вызовов `systemctl` 0; видовой symlink state → exit 1; malicious `MANIFEST.sha256` с `../../evil.conf` → exit 1 `unsafe path in MANIFEST.sha256` |
| Секреты | безопасный скан tracked и diff `a004d0f..HEAD` | реальных ключей/токенов нет; 3 совпадения — тестовые/placeholder строки |
| Версии | `VERSION`, `package.json`, `package-lock`, `backend/app/__init__.py`, `README.md`, `CHANGELOG.md` | все **1.5.1** |
| Production read-only | SSH `vanilla-dream-vps`, только чтение | release `9b3c627`/VERSION `1.5.0`; API/Icecast/Liquidsoap/dns-primary/Caddy/`admin_bot` и оба DNS-таймера active; Adminbot `/healthz` 200; `user_version=6`, tracks=140, playlists=2, playlist_tracks=140, queue_positions=7, settings=49, admin=1 (`updated_at=2026-11-25T04:41:46.132Z` не изменился); history=8105 (естественный рост); `registration.json`: `action=not_due`, `error`/`pending` отсутствуют, `error_code=null`, `auto_renew=true`, `never_expires=false`, `expires_at=2027-12-14T00:52:32.000Z` |

## Browser Use delta 498247a

Проверено локально через MCP Browser Use (headless Chromium, mock
`127.0.0.1:4211`, production не использовался):

- `no_data` с реальным DTO `error='Нет свежих данных DNSHE.'`,
  `error_code='unavailable'`, `checked_at=null` → «Нет свежих данных»
  (`tone=neutral`), **нет alert** и нет «Требует внимания»; 1920/1366/390, без
  overflow и console/page errors.
- attention/stale/not_required (включая `neverExpires`) не регрессировали.
- `certificate_status=null`/`unknown` (и `expired`/`invalid`) → «Сделать
  основным» скрыта при статусе адреса «Доступен»; `expiring`/`valid` → кнопка
  доступна; ConfirmDialog для `valid` reserve отменяется без PUT и подтверждает
  `public_base_url=https://reserve.example`, меняя primary/reserve.
- Page-level HTTPS error: «HTTPS: Ошибка страницы (503)» (`danger`), «Ответы
  HTTPS: API 200, страница 503», сертификат `warning`, без зелёного «HTTPS:
  200».
- Details: без дубля регистрации, подпись «HTTPS проверяется с сервера
  станции.»; фоновое 30-секундное обновление сохранило open details, focus/
  текст поля и `main.main.scrollTop=500`.
- Публичный `/`: без DNS-технических сведений, есть «Недавно в эфире» и прямые
  ссылки MP3/M3U/PLS.

Новые снимки (10 файлов, не перезаписывают старые):
`admin-nodata-no-alert-{1920,1366,390}.png`,
`admin-cert-null-no-promote-1366.png`,
`admin-cert-unknown-no-promote-390.png`,
`admin-cert-valid-confirm-{1366,390}.png`,
`admin-https-page-error-498247a-1366.png`,
`admin-refresh-preserved-498247a-1366.png`,
`public-498247a-1366.png`. Подробности также в
`browser-use-independent.md` (раздел Delta-проверка 498247a).

## Замечания по 498247a

- Продуктовых дефектов в дельте и ранее проверенных сценариях A не выявлено.
- Ранее отмеченные замечания к `tests/evidence/release-1.5.1.md` (устаревшие
  числа, отсутствие SHA, старый backup path) остаются актуальными: сам
  отслеживаемый файл в дельте не обновлялся.
- `frontend/tests/origins.spec.ts` в 498247a исправлен: теперь проверяется
  реальный `main.main.scrollTop` (и `scrollTop > 0`), прежний «вырожденный»
  oracle закрыт; независимая Browser Use проверка также подтверждает
  сохранение scroll.

## Ограничения 498247a

- Production/VPS/Adminbot только read-only; реальный DNSHE POST не выполнялся.
- BIND-утилиты/shellcheck взяты из `/scratch/r0906-tools/bin`; Browser Use и
  failover стенд — локальные mock/HTTPS, без production-трафика.
- Полный backend pytest с BIND-утилитами: 1 skipped (не связано с OPS-
  тестами; OPS-модуль отдельно 18/18 passed).
