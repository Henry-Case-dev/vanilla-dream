# Независимая исполнительная проверка VD-RADIO-NETWORK-08

Кандидат: `6218edf1c77b0e7162bcfcb85f2041da3afeb915` (main).
`git rev-parse HEAD` совпал; tracked clean (до проверки); создан только
untracked каталог `tests/evidence/release-2.0.0/` с evidence-файлами.
Production/VPS/Adminbot изменялись только read-only командами.

## Фактические команды и результаты

| Проверка | Команда | Результат |
| --- | --- | --- |
| Backend full | `cd /workspace/vanilla-dream/backend && .venv/bin/python -m pytest -q` | **899 passed, 19 skipped**, 2 warnings, 240.96s, exit 0 |
| Backend focused | `cd backend && .venv/bin/python -m pytest -q tests/test_network08_deploy.py tests/test_network08_runtime.py tests/test_platform_*.py` | **71 passed**, 17.73s, exit 0 |
| Frontend typecheck | `cd frontend && npm run typecheck` | `tsc --noEmit` без ошибок, exit 0 |
| Frontend unit | `cd frontend && npm run test:unit` | **150 passed**, 12 test files; `tests/unit/network08.test.ts` — 13 тестов |
| Frontend build | `cd frontend && npm run build` | `1651 modules transformed`, `index-*.js 688.02 kB`; предупреждение Vite о chunk >500 kB; exit 0 |
| Frontend e2e | `cd frontend && npm run test:e2e` | **117 passed** (5.1m), exit 0, порт 4199 |
| Migration check на temp copy | `deploy/migrate_v2.py check --prefix <tmp>` на синтетическом 1.5.1 (`backend/tests/test_network08_deploy.py::_make_legacy_installation`, temp под `/tmp/opencode`) | exit 0; `old_db` counts: history 1, playlists 1, queue_positions 1, schedule_rules 1, tracks 1; `platform_db` отсутствует |
| Migration dry-run на temp copy | `deploy/migrate_v2.py migrate --prefix <tmp> --owner-username Henry-Case-dev --liquidsoap-source ... --template ... --dry-run` | exit 0; `status=dry-run`, `slug=vanilla-dream`, `station_id=st_9f7c656547ac`, `port=8201`; `platform.db` не создан, legacy DB и музыка сохранены; temp удалён |
| Diff hygiene | `git show --check HEAD` | замечаний по whitespace нет |
| Секретный скан tracked | `git grep -lE` на приватные ключи/токены + список tracked credential-like файлов | совпадений нет; реальных секретов/credential-файлов в tracked нет (только `.env.example` с placeholders; локальные ignored credential-файлы не читались) |
| Версии | `VERSION`, `backend/app/__init__.py`, `frontend/package.json`, `frontend/package-lock.json`, README/CHANGELOG | везде `2.0.0`; в diff `package-lock.json` только 4 строки (`version` root и `packages[""].version` 1.5.1→2.0.0) |

## Production read-only baseline (SSH `vanilla-dream-vps`)

- `/opt/vanilla-dream-radio/current` → `/opt/vanilla-dream-radio/releases/1ad0735e95f0253c1575360d397b06ffff8bc3db`;
  `VERSION=1.5.1`, git `HEAD=1ad0735e95f0253c1575360d397b06ffff8bc3db`.
- `systemctl is-active`: `vanilla-dream-radio-api`, `vanilla-dream-radio-icecast`,
  `vanilla-dream-radio-liquidsoap`, `vanilla-dream-radio-dns-primary`,
  `admin_bot`, `caddy` — все `active`; Adminbot `http://127.0.0.1:8000/healthz`
  → HTTP **200**.
- `/var/lib/vanilla-dream-radio/app.db` (read-only URI): `PRAGMA user_version=6`;
  tracks **140**, history **8185**, playlists **2**, playlist_tracks **140**,
  queue_positions **7**, settings **49**, admin count **1**,
  `updated_at=2026-11-25T04:41:46.132Z` (не изменился относительно baseline
  1.5.1; history растёт живым эфиром).
- `/var/lib/vanilla-dream-dns/registration.json`: `action=not_due`,
  `error_code=null`, поле `pending` отсутствует, `auto_renew=true`,
  `never_expires=false`, `expires_at=2027-12-14T00:52:32.000Z`,
  `checked_at=last_success_at=2026-12-14T11:15:28.806Z`.
- Production не менялся; deployment кандидата 2.0.0 не выполнялся.

## Browser Use и визуальная проверка

Подробности и список 18 снимков — в
[`browser-use-independent.md`](browser-use-independent.md). Кратко: локальный
mock-стенд 127.0.0.1:4211, headless Chromium; проверены 1920×1080, 1366×768,
390×844; все заявленные публичные/админские/platform сценарии, включая
audio/volume/stopped/hidden/404, selector/draft/retry/busy, metadata/slug/
visibility/default select/ANU/logo/409 conflict, background refresh, delete
confirm, admins/invite/accept/reset/revoke, platform defaults/ANU/domains/
resources/backups/manual estimates/policy, mobile 390. Ошибок console/page в
обычных сценариях — 0; horizontal overflow — 0. Скриншоты просмотрены.

## Оценка `tests/evidence/release-2.0.0.md`

Фактических несоответствий не обнаружено:

- Версия `2.0.0` и утверждение об изменении в `package-lock.json` только
  root-полей подтверждены.
- **899 passed / 19 skipped** — совпадает с независимым полным прогоном.
- **150 passed / 12 files**, 13 тестов `network08.test.ts`, build
  **1651 modules** и предупреждение о large chunk — совпадают.
- Список новых backend-модулей и их назначение подтверждаются наличием файлов
  и зелёным focused-прогоном **71 passed**.
- Утверждения «Playwright e2e и Browser Use не выполнялись docs-проходом» и
  «production deployment pending» — честные исторические ограничения на момент
  написания; сейчас e2e **117 passed**, Browser Use evidence добавлен, а
  production действительно всё ещё `1ad0735`/`1.5.1`. Файл
  `release-2.0.0.md` не редактировался (tracked, вне разрешения); оркестратору
  следует обновить его статус/разделы после принятия этих evidence.
- Реальное multi-station audio на нативном systemd/Liquidsoap/Icecast host
  stand и production deployment по-прежнему не проверялись — это ограничение
  локального контейнера, не противоречие evidence.

## Дефекты/замечания

- **Low (косметический UI)**: в диалоге удаления радио на 1366 hint переносит
  запятую на новую строку с пробелом перед ней; смысл/доступность не нарушены.
- **Блокирующих дефектов/регрессий не выявлено.** Замечание о сложившихся
  uppercase-подписях разделов — в `browser-use-independent.md` как note, не
  дефект.
- **Ограничения**: локальный mock-стенд, синтетические данные, без production;
  реальный аудиовыход проверен в Chromium с валидными MP3-кадрами mock-ответа,
  а не через Liquidsoap/Icecast; один транзиентный таймаут инструмента Browser
  Use на mobile `/admin/platform` восстановился, повторное чтение показало
  `complete`, overflow 0, errors 0. Временный mock-скрипт и логи под
  `/tmp/opencode` удалены после проверки.

---

# Delta-проверка исправленного кандидата `cf60c74` (8027683)

Кандидат: `cf60c7479f9aeb1b9cceb3ea04f53d697357ddf4` (main, HEAD подтверждён;
tracked clean; изменений tracked-файлов не вносилось). Исправляющий коммит:
`8027683bf78070790c516d73b442393041176185` («fix(network08): address
independent review findings»).

## Фактические результаты

| Проверка | Команда | Результат |
| --- | --- | --- |
| Backend focused | `cd backend && .venv/bin/python -m pytest -q tests/test_platform_*.py tests/test_network08_runtime.py tests/test_network08_deploy.py` | **90 passed**, 2 warnings, 22.96s, exit 0 (ожидание 90 подтверждено) |
| Backend full | `cd backend && .venv/bin/python -m pytest -q` | **918 passed, 19 skipped**, 2 warnings, 281.16s, exit 0 |
| Frontend typecheck | `cd frontend && npm run typecheck` | без ошибок, exit 0 |
| Frontend unit | `cd frontend && npm run test:unit` | **151 passed**, 12 files; `network08.test.ts` — 14 тестов |
| Frontend build | `cd frontend && npm run build` | `1651 modules transformed`, `index-*.js 688.46 kB`, предупреждение Vite >500 kB; exit 0 |
| Targeted Playwright | `cd frontend && npx playwright test tests/network08.spec.ts tests/quantum-settings.spec.ts tests/origins.spec.ts` | **45 passed**, 2.9m, exit 0 |
| Diff hygiene | `git diff --check 6218edf..HEAD` | без замечаний |
| Секреты | `git grep` на приватные ключи/токены + tracked credential-like файлы | совпадений нет |
| Версии | `VERSION`, `backend/app/__init__.py`, `package.json`, `package-lock.json`, README/CHANGELOG | `2.0.0` везде |

Дополнительные независимые ad-hoc проверки (temp-скрипты под `/tmp/opencode`,
tracked-файлы не менялись):
- narrow `PUT /api/admin/stations/{slug}/schedule-enabled` пропускает только
  `{"schedule_enabled": bool}` и per-station token, отклоняет лишние поля/строку
  и запрос без CSRF; legacy `PUT .../settings` с `bitrate`/`desired_state`
  возвращает 403 `settings_managed_by_platform`;
- per-station `last_used_source`: станция A после ANU сохраняет `anu` и
  timestamp при использовании LfDR станцией B и после генерации логотипа A.

## Устранение 11 замечаний (код + тесты)

1. **Encoded path traversal публичного proxy — PASS.** `routes_public.py`
   отклоняет `raw_path` с `%`, `\`, NUL, пустыми/dot-сегментами и допускает
   только allowlist `now-playing|history|events|cover/<id>|playlist-cover/<id>`.
   `test_platform_proxy.py::test_public_proxy_rejects_encoded_traversal_and_unsafe_paths`
   проверяет `%2e%2e`, `%2f`, `%2E%2E%2F`, `..%2f`, `%5c`, `%2e` и др. →
   404/403, `station.calls == []`, admin данные не запрашиваются; валидная
   обложка 200.
2. **Создание станции через gateway runtime start_backend/health — PASS.**
   `routes_admin.create_station_endpoint` вызывает `runner("start_backend")` и
   `proxy.wait_station_ready` (per-station token), при ошибке старта/health
   откатывает создание (`rollback_created_station`: запись/дерево/slug_history/
   ACL/idempotency key, stop_backend) и возвращает 502
   `station_start_failed`/`station_health_failed`; повтор с тем же
   idempotency key успешен (`test_station_creation_rolls_back_on_start_or_health_failure`).
3. **PUT/DELETE global ANU пушит наследующим, own не затронут — PASS.**
   `routes_platform._push_global_anu_to_inheriting` выбирает `anu_mode <> 'own'`,
   пушит effective payload и инвалидирует старые буферы/поколение; ответ содержит
   `affected_stations/apply_results`. Тест проверяет PUT и DELETE: inherit
   получил push, own остался `own` с тем же ключом и не получил push.
4. **Нет глобального ANU ключа/`_qrng`/`_platform` в station DB/архивах — PASS.**
   Migration удаляет `_qrng%`/`_platform%` с `secure_delete=ON` и `VACUUM`,
   ключ остаётся только зашифрованным в platform DB; backup sanitizer удаляет
   `_qrng*`, `_platform*`, `admin_password_set`. Тесты проверяют отсутствие
   строк/байтов ключа в station DB, отсутствие `secret-*` в zip и
   `secrets_included=false`, а также новые таблицы `slug_history`/`station_anu_state`
   в schema snapshot.
5. **Разные per-station токены, без общего токена/Icecast admin pass — PASS.**
   `crypto.derive_station_token` = HMAC-SHA256(platform secret[:32], station_id);
   `station_provision.py` кладёт в env каждой станции свой токен; proxy
   использует его для internal/effective/health. Тест двух env подтверждает
   разные токены, отсутствие migrated/shared токена, отсутствие
   `VD_ICECAST_ADMIN_PASSWORD/USER` и разных Icecast source password. Internal
   auth/QRNG/disk отклоняют master/wrong/foreign/mismatched токены (401/403),
   body QRNG не содержит ключей.
6. **Disk reserve/release через gateway, floor/507 — PASS.**
   `DiskLedger` под lock считает `free - floor - reserved_total` (floor =
   `disk_reserve_bytes` или `min_free_bytes`), gateway endpoints
   `/internal/platform/disk/{reserve,release}` (и `/api/...` алиасы) требуют
   per-station token и согласованный station_id; 422 на невалидные bytes, 507 на
   нехватку/сбой ФС. Media `SpaceReservation` ходит в gateway в platform mode и
   освобождает claim при ошибке/отмене. Тесты: общий лимит двух станций, 507,
   floor fallback/override, over-release clamp, 20 конкурентных reserve — ровно 3
   успешны, лимит не превышен, upload/export release.
7. **Migration failure injection откатывает old DB/media/layout — PASS.**
   `migrate_v2.py` при исключении после move/записи platform делает
   auto-rollback по manifest, CLI возвращает rc 1 и JSON `status=failed` +
   `manifest`; тест с инъекцией после move платформы проверяет отсутствие
   platform.db/secret/station dir, целостность старой БД/строк/сессий и
   music/covers/exports, `status=rolled-back`, успешный повтор.
8. **Legacy PUT settings заблокирован, narrow endpoints работают — PASS.**
   Gateway proxy отвечает 403 `settings_managed_by_platform` на write к
   `/settings`; новые `/default-playlist` и `/schedule-enabled` валидируют
   точный состав body, CSRF/ACL и пересылают только узкое поле с per-station
   token; фронт переключён на них. Backend-тест покрывает блокировку
   put/post/patch и narrow default-playlist; narrow schedule-enabled и
   блокировка legacy проверены дополнительным ad-hoc скриптом (см. выше) и
   Browser Use. **Замечание Low (test fixture):** tracked
   `frontend/tests/mock-server.mjs` GET `/api/admin/schedule` возвращает
   захардкоженный `schedule_enabled: true`, поэтому на исходном mock UI после
   PUT визуально откатывается; автоматического теста на UI schedule toggle нет.
   Продукт проверен с временной копией mock, возвращающей реальное состояние.
9. **Restore failure перезапускает backend/engine — PASS.**
   `BackupManager` при неуспешном restore после остановки runtime вызывает
   `runner("start")` для игравшей станции или `runner("start_backend")` для
   остановленной; тесты проверяют порядок `fix_ownership` → restart, файлы/
   revision откатаны, retry успешен; удалённая станция при сбое не стартует.
10. **slug_history не автоповторяет старый slug, explicit работает — PASS.**
    Новая таблица `slug_history`, запись при create/rename/delete/restore и
    migration; auto-генерация проверяет `slug_history_exists`, явное назначение
    свободного исторического slug разрешено, конфликт с активным → 409.
11. **Per-station ANU last source + frontend polling — PASS.**
    Новая таблица `station_anu_state`; `_record_music_source` вызывается только
    в `read_bytes` (музыкальный shuffle) с `station_row` и upsert по station_id,
    логотипы его не вызывают; config/effective отдаёт per-station
    `last_used_source/last_source`; frontend нормализует только station/effective
    anu-поля и больше не сбрасывает draft/reveal/локальную ошибку при
    polling/refetch. Тесты + ad-hoc двух станций и логотипа подтверждают
    изоляцию; Browser Use подтвердил сохранение draft/reveal/error при
    обновлении страницы и карточки.

## Browser Use delta (локальный mock-стенд, headless Chromium)

Подробности и новые снимки — в `browser-use-independent.md`:
- публичный `/` 1366/390: `.eyebrow` = 0, заголовок и вёрстка в порядке,
  overflow/errors = 0, `cf60-public-no-eyebrow-1366.png`;
- schedule toggle: PUT уходит только в `/api/admin/stations/vanilla-dream/schedule-enabled`
  с `{"schedule_enabled": false/true}`, `/api/admin/settings` не вызывается;
  на временно исправленном mock UI/тосты переключаются корректно,
  `cf60-schedule-toggle-1366.png`;
- platform ANU: черновик `bad-key`, reveal и локальная ошибка «ANU отклонил
  ключ…» сохраняются после обновления страницы и карточки, статус «Недоступен»,
  `cf60-quantum-draft-1366.png`.

## Production read-only baseline (после cf60c74)

- `/opt/vanilla-dream-radio/current` → release `1ad0735e95f0253c1575360d397b06ffff8bc3db`,
  VERSION `1.5.1`; active: API, Icecast, Liquidsoap, dns-primary, `admin_bot`,
  Caddy; Adminbot `/healthz` = **200**.
- DB: `user_version=6`, tracks 140, history 8190 (естественный рост с 8185),
  playlists 2, playlist_tracks 140, queue_positions 7, settings 49, admin 1
  (`updated_at=2026-11-25T04:41:46.132Z` не изменился); `registration.json`:
  `not_due`, `pending` отсутствует, `auto_renew=true`,
  `expires_at=2027-12-14T00:52:32.000Z`. Production не изменялся.
