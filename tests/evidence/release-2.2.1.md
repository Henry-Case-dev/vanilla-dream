# Release 2.2.1 — production hotfix AcoustID/ANU и живая приёмка

- **Статус:** production hotfix 2.2.1 развёрнут и прошёл живую приёмку;
  независимые ревью компонентов и storage/read-only исправлений — `READY_TO_SHIP`.
  Runtime-код: `7d0cfefd9d81eb04c115cc52cafc046bcf90b749` (2.2.1); финальный
  docs/evidence commit с тегом `v2.2.1` добавляет только этот отчёт/скриншоты
  и документацию без изменения runtime. Внешнее ограничение квоты ANU до
  2027-01-01 UTC указано ниже и не маскируется.
- **Основание:** переоткрытие `EPIC-MEDIA-ENRICHMENT` владельцем после 2.2.0:
  наследование AcoustID фактически не работало, UI показывал неэффективные
  состояния, реальное распознавание музыки через AcoustID не проверялось,
  ANU после обновления отображался недоступным, приёмка охватила не все
  сценарии. Базовый deployed 2.2.0 — `4f199874c3a8441b9be9b1cc6152979f2f81f1a2`.
- **Версия `2.2.1`:** синхронно в `VERSION`, `backend/app/__init__.py`,
  `frontend/package.json`, `frontend/package-lock.json`; обновлены README,
  CHANGELOG, PLATFORM/RUNBOOK/DEVELOPMENT/PUBLIC_INTERFACES и `.env.example`.

## Что исправлено

- **AcoustID (P0):** снята искусственная внутренняя блокировка
  `VD_ACOUSTID_INHERITANCE_CONFIRMED`/`unconfirmed`. Централизованный серверный
  сервис владельца включён по умолчанию для новых и существующих станций:
  auto/audio/inherit = true; владелец может отключить общий сервис глобально,
  станция — отказаться от наследования; собственный ключ приоритетен и не
  подменяется общим молча. Исправлен разбор реального ответа AcoustID
  (`releases[].id` placeholder + MusicBrainz detail, duration/score
  per-recording, коды 4/6/14/21 и HTTP 400 JSON, контрольные символы ключа,
  ошибки `fpcalc`); общий installation rate limiter разделён между станциями;
  epoch/credentials перепроверяются после `fpcalc`/CAA и прямо перед запросом
  AcoustID (отзыв ключа/настройки во время fingerprint не отправляет lookup);
  truthful `inherit_user_key_effective` учитывает opt-out станции во всех
  представлениях; зашифрованные ключи/настройки переживают restart/update/
  migration/backup/restore; диагностика провайдеров без секретов.
- **ANU (P0):** production-диагностика установила: ключ сохранён и успешно
  расшифровывается (`platform.secret`, digest совпадает), настройки/ledger
  сохранены; месячная квота ANU исчерпана — `quota_ledger` 100/100 за
  `2026-12`, контролируемый запрос к ANU с ранее подключённым ключом вернул
  провайдерский `HTTP 429 {"message":"Limit Exceeded"}` (последние 4 запроса
  старта после обновления перевели 96→100). Ключ и ledger не сбрасывались.
  Backend различает `quota_exhausted` (точное monthly quota-сообщение) и
  временный `rate_limited` (`Rate limit exceeded`/Too Many Requests, без
  месячного cooldown), `key_rejected` (401/403), `not_configured`,
  `temporarily_unavailable`; отдаёт `key_status` отдельно от `availability`,
  `quota` с `used/limit/remaining/fill_ratio/fill_percent/period/reset_at`
  (UTC-календарный месяц, первый день следующего месяца 00:00 UTC),
  `scope_mode`/`shared`/`per_station`, `sources` и фактический
  `last_used_source_label`. Platform-mode station diagnostics получают
  авторитетные данные шлюза и больше не показывают ложный ANU-успех при
  fallback LfDR/SystemRandom. Локально исчерпанная квота не вызывает
  повторных запросов к ANU; после смены месяца ANU автоматически возвращается
  в цепочку ANU → LfDR → SystemRandom без ручного переподключения.
- **UI настроек (P1):** карточки «Теги и обложки»/«Поиск тегов и обложек»
  показывают честные статусы «Общий ключ подключён»/«Свой ключ подключён»/
  «Не подключён» с понятной причиной, временные ограничения провайдера
  (без технических кодов) и не показывают `unconfirmed`; ошибка черновика
  своего ключа не ломает статус рабочего общего ключа; переключатели хранят
  сохранённое предпочтение при временных сбоях. ANU-карточки владельца и
  станции сохраняют существующий дизайн/переключение ключей, постоянно
  показывают квоту `used/limit` (96/100, 100/100) с доступным индикатором
  заполнения и датой следующего сброса; разделены статус ключа и доступность
  источника; исчерпанная квота — нейтральный предупреждающий статус «Квота
  исчерпана» (не красный «Недоступен»); временный rate limit, отклонённый ключ
  и отсутствие ключа различаются; показываются текущий фактический
  fallback-источник и последний источник; общий ключ использует общую квоту,
  не станционный счётчик; UI дискового резерва не изменялся.

## Независимое ревью компонентов

- **AcoustID backend:** итог `f4942f7fd69f4c66cd2ce314c6dbfd115132d96d` —
  `READY_TO_SHIP` после исправлений гонки `fpcalc`/epoch, станционного
  effective-статуса, README и валидации ключей. 86 enrichment-тестов;
  полный backend suite — 1260 passed, 20 skipped.
- **ANU backend:** `f4942f7…` — `READY_TO_SHIP` после исправлений
  классификации `Rate limit exceeded` vs `Limit Exceeded` и platform-mode
  диагностики станции (авторитетные источник/квота от шлюза).
- **UI настроек:** `989d2c1a5917a0b86949541e991e73048d7910df` —
  `READY_TO_SHIP`, visual_review passed (актуальный fallback-источник,
  изоляция ошибки черновика, пустая шкала 0/100, rate_limited/mobile
  скриншоты; 23 PNG в `tests/evidence/release-2.2.1/ui/`). Frontend
  typecheck, 302 unit, build и целевые Playwright-наборы — PASS.
- **Storage/read-only stability (найдено живой приёмкой):**
  `HOTFIX-221-STABILITY`, итог `39eeedf26b13cb878ee217d51da956c8fe7ea896`
  (runtime; test-only `7d0cfef`) — `READY_TO_SHIP` после трёх итераций
  независимого ревью. Причина: gateway `read_only_connection` при гонке с
  закрытием WAL работающей станции создавал `vdradio`-owned `app.db-wal/-shm`
  в каталоге станции, после чего station backend другого uid получал
  `unable to open database file`. Введён единый приватный snapshot-хелпер
  `backend/app/sqlite_snapshot.py` (deploy-загрузчик
  `deploy/sqlite_snapshot.py`), используемый gateway-диагностикой, backup
  sanitize, backup_v2, provision_worker, platform_recovery, station_provision,
  stationctl, migrate_v2 и update/install. Исходные БД не открываются SQLite;
  partial/symlink/journal — fail-closed; копия проверяет стабильность
  `dev/ino/size/mtime_ns`; temp-каталоги удаляются при close/ошибке.
  Покрыто тестами live/closed WAL station/platform DB, retry при изменении
  исходника, cleanup, symlink/journal, backup/provision/recovery/deploy.
  Живая проверка после фикса: 18 параллельных вызовов платформенной
  диагностики + `/now-playing` — все 200, sidecars не созданы, ошибок станции
  нет.

## Внешние ограничения

- ANU: до начала следующего UTC-месяца (`reset_at` = 2027-01-01T00:00:00Z)
  провайдер отклоняет запросы по исчерпанной месячной квоте; обойти лимит,
  сменить ключ или сбросить ledger нельзя. Автоматический возврат ANU после
  смены месяца подтверждён детерминированными тестами с controlled clock;
  fallback LfDR/SystemRandom продолжает работать. В UI отображаются
  «Квота исчерпана», расход 100/100, дата сброса и фактический LfDR.

## Локальные проверки и production-приёмка 2.2.1

### Локальные проверки

- **Backend (финальный runtime `7d0cfef`):** полный `pytest -q` — **1274 passed,
  20 skipped, 0 failed**. Предыдущий полный прогон `39eeedf` дал 1273 passed,
  20 skipped и 1 failed только из-за устаревшей проверки старой реализации в
  `test_deploy_update.py`; проверка обновлена и файл проходит целиком
  (`test_corrective_07_permissions.py` также 15 passed). Targeted-наборы
  storage/read-only, backup/deploy/recovery, enrichment/ANU — PASS (включая
  live/closed WAL snapshots, source-change retry, temp cleanup,
  symlink/journal fail-closed).
- **Frontend:** `npm run typecheck` — PASS, unit **302/302** — PASS, production
  build — PASS (UI-файлы не менялись после одобренного `989d2c1`; полный
  Playwright 328 ранее — PASS; живая браузерная приёмка ниже — 0 console
  errors).
- **Независимые ревью:** AcoustID backend, ANU backend, settings UI и
  combined-review — `READY_TO_SHIP`; storage/read-only stability — три раунда
  ревью, итог `39eeedf` `READY_TO_SHIP` (runtime), `7d0cfef` — test-only
  исправление проверки контракта.

### Деплой и runtime

- Staged release `7d0cfefd9d81eb04c115cc52cafc046bcf90b749` развёрнут штатным
  `deploy/update.sh` с frontend-артефактом 2.2.1: `adminbot` health
  `{"status":"ok","version":"2.58.365"}`, gateway healthy, platform DB
  `600 vdradio:vdradio`, публичный now-playing 200.
- Shared Icecast PID `3009603` (с 2026-12-02) и main Liquidsoap PID `1355880`
  не менялись при финальных деплоях и всей приёмке; Icecast не перезапускался.
  Честное примечание: во время ранней живой проверки кандидата `5f39853`
  (до storage-фикса) гонка read-only диагностики сломала station backend
  основной станции и привела к рестарту Liquidsoap в 05:08:22 (PID изменился
  на `1355880`); после `39eeedf`/`7d0cfef` дефект устранён и рестартов
  эфира/Adminbot при дальнейших деплоях и нагрузочной проверке не было.
- Проверка исправленной гонки: 18 параллельных вызовов
  `/api/platform/enrichment` + `/now-playing` + station enrichment status —
  все `200`, новых `-wal/-shm` в station-каталоге нет, ошибок station backend
  нет.

### Отрицательный контроль основной станции (read-only)

- Снимки до (03:39 UTC) и после приёмки/очистки (05:48 UTC): **140** треков в
  обоих, 0 missing/added; изменились только `play_count` у 30 треков
  (естественный эфир); 0 изменений audio SHA-256 и cover SHA-256/ссылок;
  остальные display/source поля, ревизии и timestamps идентичны; hash снимка
  без `play_count` совпадает; schema 9; все `enrichment_*` таблицы — **0**;
  платформенная диагностика основной станции `available=true`,
  `proposals_open=0`, `jobs_* = 0`, `last_search_at=null`.
- На основной станции не было тестовых загрузок/правок; проверки не
  затрагивали её медиатеку, плейлисты и настройки.

### Положительный контроль временной станции

- Владелец создал приглашение с `can_create`, обычный пользователь принял его
  через публичный endpoint и создал станцию `accept-221-temp`
  (`st_beafed0a7c07`, `visible=false`) штатным API — **без ключей AcoustID и
  без шагов онбординга с ключами**. Станция по умолчанию получила
  `auto/audio/inherit=true`, `key_source=inherited`, `key_status=inherited`,
  `audio_available=true`, `inheritance_status=available`.
- Реальные CC BY треки Kevin MacLeod (Wikimedia; файлы хранились только во
  внешнем temp, не в Git):
  - `real_full.mp3` (полные теги+обложка): complete skip — `complete=true`,
    `created_at=updated_at`, новых jobs/proposals нет, поля и SHA неизменны.
  - `real_tags_no_cover.ogg`: `complete=true`; существующие
    title/artist/album/genre/year и SHA сохранены, добавлена только обложка
    (`custom`); загрузка 5.17 с.
  - `real_partial_tags.mp3` (только title `Carefree`): `complete=true`;
    artist `Kevin MacLeod` (без ошибочного `Nick Sargent`), album `Calming`,
    year 2014, добавлена обложка; исходный title/SHA сохранены.
  - `real_cover_only.mp3`: после transient-повтора `complete=true`;
    title `Schmetterling`, artist `Kevin MacLeod`, существующая `file`-обложка
    и её URL не изменены, SHA сохранён.
  - `real_no_tags_no_cover.ogg` (Schmetterling): автоматически заполнены
    title/artist `Schmetterling`/`Kevin MacLeod`, создано предложение
    cover-only (2 релиза); в UI применена только обложка — теги не менялись,
    `cover_kind=custom`, SHA неизменён, предложение закрыто.
  - `real_carefree_no_tags_no_cover.ogg`: предложение tags+cover (3 кандидата,
    включая `Carefree`/`Kevin MacLeod` и `Carefree Ukelele Music`); в UI выбран
    кандидат Carefree и применены только теги — title/artist/album/year
    заполнены, обложка осталась `none` и невыбранная часть подавлена; SHA
    неизменён.
  - `live_carefree_combo.ogg` (реальные аудиоданные + отличающийся comment/SHA):
    предложение tags+cover; в UI применены теги и обложка вместе —
    `complete=true`, `cover_kind=custom`, SHA неизменён.
  - `live_carefree_reject.ogg`: предложение; в UI «Оставить как есть» — поля,
    SHA и `updated_at` не изменены, предложение закрыто/отклонено, иконка
    исчезла.
  - `real_no_match_noise.mp3`: завершение `no_match`, поля не изменены,
    предложения/иконки нет.
  - Во время приёмки MusicBrainz периодически отвечал HTTP 503
    (`rate_limited`): задания корректно уходили в transient-паузу (не горячий
    цикл), загрузки не ждали сеть (0.37–5.8 с); после восстановления провайдера
    ручной/явный повтор дал `complete`/`proposal` (cover_only 1 попытка,
    schmetterling 3, carefree 2, combo 4), диагностика провайдера показала
    `rate_limited` → `ok`. Это также подтвердило фикс `5f3985` для bounded
    retry/strong matching на живом трафике.
- **Backfill без браузера:** при выключенном в UI «Автоматический поиск»
  загрузка `live_carefree_backfill.ogg` завершилась за 4.89 с, статус
  `deferred/auto_disabled`, proposal не создан; после включения переключателя
  в UI старое задание обработано автоматически за **3.3 с** (без reload/ручного
  поиска) — предложение tags+cover, SHA не изменён.
- **Наследование станцией (UI + restart persistence):** выключение
  «Наследовать общий ключ» → «Не подключён» + причина; station backend
  перезапущен через `vd-stationctl restart station <id>` (main Liquidsoap не
  тронут); после reload чекбокс остался выключен; загрузка opt-out трека —
  4.75 с, `deferred`/`not_connected`, proposal нет; включение через UI →
  «Общий ключ подключён» (inherited); ручной поиск создал предложение.
- **Глобальное отключение владельцем (UI):** «Разрешить наследование общего
  ключа» off → статус «Не подключён»; station и main `key_source=none`,
  `inheritance_effective=false`; загрузка — 4.82 с, `deferred`, proposal нет;
  включение on → inherited; ручной поиск создал предложение.
- **Свой ключ (UI + приоритет/удаление):** синтаксически валидный, но
  отклонённый провайдером тестовый ключ → статус «Свой ключ подключён»,
  `own_key_configured=true`, `key_source=own`; загрузка 5.47 с, AcoustID
  `key_rejected/invalid_key`, задание `deferred`, состояние не менялось 4 с
  (нет hot loop), молчаливого fallback на общий ключ нет; после UI «Удалить»
  статус «Общий ключ подключён» (inherited), ручной поиск успешно создал
  предложение.
- **UI (owner + обычный пользователь, 1366/1920/390):** 0 console errors,
  0 горизонтального overflow; тексты «Общий ключ подключён»/«Свой ключ
  подключён»/«Не подключён», без `unconfirmed`; ANU-карточки показывают
  нейтральную «Квота исчерпана», `100/100`, сброс `1 января 2027`, ключ
  «Не проверено» отдельно, «Последний источник: LfDR» и «Сейчас используется:
  LfDR»; маскированные ключи без значений; скриншоты —
  `tests/evidence/release-2.2.1/prod/` (10 PNG) и `ui/` (23 PNG).
- **Searchable select:** живой выбор часового пояса на станции — combobox
  открывает поиск, запрос `Magadan` фильтрует до `Asia/Magadan` (+ default),
  Escape сохраняет выбор; 0 console errors, скриншот в `prod/`.

### Регрессия и очистка

- Публичные поверхности: `/`, `/vanilla-dream/`, `/vanilla-dream/radio.m3u`,
  `/vanilla-dream/radio.pls`, now-playing/history — 200; прямой поток
  `/vanilla-dream/radio.mp3` отдаёт аудиобайты; legacy `/radio.m3u|pls`,
  `/api/public/now-playing|history` — 404; `/api/internal/...` снаружи — 404;
  Icecast status 200; Adminbot healthy.
- Изоляция/ACL: обычный пользователь получает 403 на main admin config и
  `/api/platform/{enrichment,anu}`; владелец читает temp-станцию; скрытая
  temp-станция отсутствует в публичном списке; платформенный API не отдаёт
  сырой ключ (`global_user_key_configured` — boolean).
- Temp-функции: создание плейлиста (201), добавление трека по актуальной
  `state_revision` (200), очередь (200), настройки (200), ручное редактирование
  трека (200) — без влияния на основную станцию.
- Очистка: temp-станция удалена штатным API/worker (каталоги
  `/srv/.../st_beafed0a7c07` и `/etc/.../st_beafed0a7c07` отсутствуют, units
  удалены), temp-аккаунт удалён (200; temp-аккаунтов/станций в platform DB 0),
  временные owner/user сессии — 0, локальные session/derived файлы и
  staging-архивы удалены. Принятое приглашение остаётся исторической
  audit-записью (API запрещает отзыв accepted; активного токена/доступа нет).
  Повторный read-only снимок основной станции после очистки — без изменений
  медиатеки (см. отрицательный контроль).
