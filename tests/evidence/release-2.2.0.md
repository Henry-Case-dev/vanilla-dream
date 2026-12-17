# Release 2.2.0 — тихое обогащение медиатеки и поиск в длинных селекторах

- **Статус:** локальный кандидат 2.2.0 прошёл обязательные проверки и
  независимое ревью компонентов; production-деплой и приёмка фиксируются в
  этом документе после доставки.
- **Утверждённое ТЗ:** [`plans/EPIC-MEDIA-ENRICHMENT.md`](../../plans/EPIC-MEDIA-ENRICHMENT.md)
  (редакция, заменяющая предыдущие).
- **Версия `2.2.0`:** синхронно в `VERSION`, `backend/app/__init__.py`,
  `frontend/package.json` и корневых `version` в `frontend/package-lock.json`.
  Обновлены [README](../../README.md), [CHANGELOG](../../CHANGELOG.md),
  [MEDIA_LIBRARY](../../docs/MEDIA_LIBRARY.md),
  [PLATFORM](../../docs/PLATFORM.md),
  [ARCHITECTURE](../../docs/ARCHITECTURE.md),
  [PUBLIC_INTERFACES](../../docs/PUBLIC_INTERFACES.md),
  [RUNBOOK](../../docs/RUNBOOK.md), [DEVELOPMENT](../../docs/DEVELOPMENT.md) и
  [.env.example](../../.env.example) (только имена/placeholder’ы, без ключей).

## Что реализовано

- **Eligibility и защита данных.** Полностью заполненный трек (эффективные
  display title, artist и реальная локальная extracted/custom обложка)
  пропускается до постановки задания: без внешних запросов, fingerprint,
  `enrichment_jobs/proposals/state`, изменений полей, обложки, `updated_at`
  или ревизий. Отсутствие альбома/года/жанра не является триггером.
  Ручные/намеренно очищенные значения и повреждённая ссылка обложки
  защищаются; lazy provenance хранится только для реально обработанных
  треков, массового UPDATE старых строк нет. Явный ручной поиск из редактора
  возобновляет работу только по осознанному действию; undo авто-улучшения
  доступен, только пока значения не перезаписаны вручную.
- **Durable worker и провайдеры.** In-process worker на станцию с durable
  SQLite-очередью (`enrichment_jobs` с idempotency per
  `station_id+track_id+input_version`, стабильным bounded backfill cursor,
  lease/recovery, приоритетом manual > upload > backfill и backoff/Retry-After)
  и отдельным состоянием открытых предложений, не удерживающим worker.
  Новая загрузка ставится в очередь только после успешного сохранения и
  окончательного duplicate-решения; ответ upload не ждёт внешнюю сеть.
  Замена инвалидирует старую версию/отпечаток, удаление отменяет работу и
  чистит staging. Адаптеры: MusicBrainz (read-only, глобальный лимит ≤1/с,
  `User-Agent VanillaDreamRadio/2.2.0`), Cover Art Archive (front cover
  конкретного release MBID, release-group front только отдельный кандидат,
  HTTPS allowlist с проверкой редиректов/DNS/IP, bounded redirect/bytes/pixels,
  реальный JPEG/PNG/WebP через существующий Pillow pipeline), Chromaprint
  `fpcalc` + AcoustID (POST lookup только fingerprint+duration, без submit;
  error 21/2027 и отсутствие ключа/`fpcalc` деградируют только fingerprint).
  Общий rate limiter инсталляции, один CPU fingerprint одновременно, staging
  через существующий disk ledger, bounded cleanup с сохранением открытых
  предложений.
- **Матчинг и применение.** Отдельные доказательства записи и релиза;
  Unicode-aware нормализация с сохранением смысловых версий (Slowed, Reverb,
  Sped Up, Nightcore, Remix, Edit, Extended, Live, Acoustic, Instrumental,
  Cover, Remaster, feat., Radio Edit и др.), поддержка японских/кириллических
  названий, контекстное распознавание `Radio Edit` без ложного конфликта
  `Radio Ga Ga`/`Radioactive`, разделение одноимённых треков разных
  исполнителей. Слабый AcoustID-результат не продвигается глобальным
  максимумом другого результата; placeholder-релизы AcoustID обогащаются
  деталями MusicBrainz; release-only неоднозначность не тратит fingerprint;
  fallback-имя файла не является доказательством и не блокирует заполнение по
  fingerprint/ISRC/MBID. Явный матч тихо заполняет только недостающие поля
  (теги/обложка независимо); конфликты версии/артиста/длительности и
  неоднозначные релизы блокируют автоматику. Кандидаты (до 5) имеют короткие
  русские причины и не показывают процентов уверенности. Ручное применение
  (`tags+cover`, `cover only`, `tags only`, выбор отдельных полей) атомарно,
  идемпотентно, с optimistic version/epoch проверкой; невыбранные и
  отклонённые части подавляются для версии и не переспрашиваются; закрытие
  окна не является отказом.
- **AcoustID настройки и наследование.** Application key поставляется только
  server-side через `VD_ACOUSTID_APP_KEY`; в коде/тестах/документации/логах
  отсутствует. Глобальный owner user key и необязательные собственные ключи
  станций хранятся зашифрованными `platform.secret` вне БД/бэкапа; station
  runtime получает ключ в память по per-station HMAC endpoint и не хранит
  сырой ключ в station DB. API отдаёт masked/boolean статусы; ACL/CSRF/
  optimistic concurrency сохранены; аудит без секретов. Собственный ключ
  приоритетен; нечитаемый собственный ключ не подменяется общим и честно
  даёт `audio_available=false` (включая missed-push путь). Наследование общего
  пользовательского ключа — явная политика владельца/станции с честными
  статусами `own`/`inherited`/`not_connected` и
  `disabled`/`unconfirmed`/`no_key`/`available`; эффективное наследование
  требует `VD_ACOUSTID_INHERITANCE_CONFIRMED=1` (по умолчанию `0`).
  Глобальная политика перекрывает станционную и немедленно прекращает новые
  lookup; `config_epoch` инвалидирует leased/устаревшие результаты, ошибки
  credentials не кешируются бессрочно. Онбординг не изменён.
- **UI медиатеки и настроек.** Одна компактная tag-иконка только у трека с
  применимым предложением (14 px muted, без счётчиков/анимации/предупреждающих
  цветов, desktop ≥24×24 и mobile ≥44×44, aria-label/tooltip по реальным
  действиям), не перекрывающая checkbox/play/menu/длинный текст и не
  сдвигающая строку. Условный фильтр «С вариантами N» (число треков, не
  кандидатов) появляется при наличии предложений, сочетается с
  поиском/сортировкой/пагинацией/выделением, имеет empty state «Нет треков с
  вариантами» и сброс. Окно «Теги и обложка»: две колонки desktop и
  вертикальное сравнение narrow, квадратные превью/placeholder без скачков,
  значимые поля + read-only длительность, короткие причины, источник/ссылка на
  релиз, переключение кандидатов, уточняющий поиск по явной кнопке, доступные
  подписи «Сейчас/Найдено» для скринридера, независимые «Теги»/«Обложка» и
  отдельные поля, безопасный начальный фокус (не на «Оставить как есть»),
  локальные сообщения об ошибках/stale/cover-ошибке с сохранением выбора.
  Редактор неполного трека получил вторичное действие поиска/вариантов и undo;
  полный трек не получает новых действий. Настройки: компактные группы «Теги
  и обложки» (станция) и «Поиск тегов и обложек» (владелец платформы) с
  переключателями, masked write-only ключом, действиями заменить/удалить,
  ссылкой `https://acoustid.org/api-key` и короткой подсказкой про
  fingerprint/duration без отправки аудио. UI дискового резерва не изменялся.
- **Searchable select.** Единый переиспользуемый combobox/listbox:
  закрытый контрол как существующий `.select`, поиск только в открытом списке,
  локальная Unicode/token-фильтрация по label/value/alias без сети на символ,
  клавиатура (focus/стрелки/Enter/Escape/Tab/Home/End/IME), touch без
  неожиданной клавиатуры, 44 px строки, portal/fixed positioning с flip и
  mobile safe-area, ARIA combobox/listbox/active-descendant, disabled/loading/
  empty. Порог длинного списка `>=15`; timezone всегда. Подключены timezone
  (станция и дефолты платформы), плейлисты (настройки/расписание/ротация/
  SourceControl/TrackMenu), станции в бэкапах; `StationSelector` и
  `StationPicker` используют общий Unicode/token-матчер. Короткие селекторы
  (битрейт, переход, режим ротации, типы бэкапов и т.п.) не изменены.

## Независимое ревью компонентов

- **Backend:** итоговый кандидат `3d636f56623ac9c84a761f3c945ad126b4000f1a`
  — `READY_TO_SHIP` после трёх итераций исправлений (credentials cache/epoch,
  fallback title/fingerprint/ISRC, per-result AcoustID score, MusicBrainz
  detail enrichment, cover provenance, partial field suppression, provider
  auth isolation, valid proposal counts/filter, `can_undo`, worker recovery/
  lease/optimistic ownership, release-only fingerprint skip, staging cleanup,
  backup sanitize, contextual Radio, `has_proposal=false|0`, missed-push
  opt-out, weak MB detail skip, permanent AcoustID codes, gateway/runtime
  `audio_available` для нечитаемого own key). Reviewer читал исходники и
  тесты; исполняемые прогоны — Builder/оркестратор (см. ниже).
- **UI обогащения:** кандидат `dc0056b400deb1a0e78448fa563717d7796678ec` —
  `READY_TO_SHIP`, visual_review passed после исправлений (безопасный фокус,
  mobile ARIA-подписи, обрезка длинного artist/album до 44 px иконки,
  обновлённые доказательства).
- **Searchable select:** кандидат `e3a1ce656b309e1e6d65abd51719f79e2e121c40`
  — `READY_TO_SHIP`, visual_review passed после исправлений (фокус combobox в
  Modal, прокрутка активной опции после фильтра, mobile safe-area, tablet 768
  и расширенное покрытие).

## Локальные детерминированные проверки

- **Backend:** `cd backend && ../.venv/bin/python -m pytest -q` →
  **1213 passed, 20 skipped** (559.38 s), включая
  `tests/test_media_enrichment_{backend,matching,worker,platform,migration_deploy,review_fixes}.py`
  (**70 passed** повторно после финального исправления). Ни один тест не
  зависит от сети или реальных ключей; провайдеры проверяются через
  детерминированные transport/fpcalc/clock fixtures.
- **Frontend:** `npm run typecheck` — OK; `npm run test:unit` — **297 passed**
  (28 files); `npm run build` — OK; `npm run test:e2e` — **322 passed**
  (12.3 min) после восстановления детерминированного порядка моковой
  медиатеки для существующих сценариев (изменение только в
  `frontend/tests/mock-server.mjs`).
- **Deploy/schema:** `python3 -m compileall -q backend/app backend/tests`,
  `bash -n deploy/*.sh`, `git diff --check` — OK; установка
  `libchromaprint-tools`/`fpcalc` добавлена best-effort в install/update/
  station provisioning без перезапуска Icecast/чужих станций.
- **Секреты:** скан staged-файлов на предоставленные AcoustID-ключи — 0
  совпадений; ключи отсутствуют в репозитории, тестах, документации и
  evidence.

## Визуальные доказательства

Каталоги в репозитории (минимальный набор фактических rendered PNG из
Chromium + собранный `dist` + детерминированный mock API):

- [`tests/evidence/release-2.2.0/enrichment/`](release-2.2.0/enrichment/) — 22
  снимка: library control/mixed/resolved/mobile 320 (длинные строки),
  comparison desktop 1024/1366/1920, tablet 768, mobile 390/320, landscape
  844×390, zoom 200, cover-only, long labels, missing cover, editor и настройки
  станции/платформы desktop/mobile.
- [`tests/evidence/release-2.2.0/searchable-select/`](release-2.2.0/searchable-select/)
  — 7 снимков: desktop 1366/1920, tablet 768, mobile 390/320, zoom 200,
  длинный список плейлистов в модалке.

Проверено глазами Reviewer и оркестратором: компактная органичная иконка без
декоративного шума, фильтр не занимает пустое место при нуле, окно сравнения
спокойно вписывается в существующую дизайн-систему, нет горизонтального
переполнения/скачков строк, длинные подписи обрезаются до иконки, на mobile
подписи «Сейчас/Найдено» видимы и доступны. В контейнере отсутствуют
CJK-шрифты (в снимках длинные японские строки отображаются tofu-квадратами),
геометрия/обрезка проверены rect/scrollWidth и кириллицей; на production
используются системные шрифты браузера клиента.

## Внешние сервисы и ограничения

- Живые MusicBrainz / Cover Art Archive / AcoustID и production-приёмка
  выполняются после деплоя и фиксируются ниже. До подтверждения наследование
  общего пользовательского ключа AcoustID остаётся выключенным
  (`VD_ACOUSTID_INHERITANCE_CONFIRMED=0`, статус `unconfirmed`); собственный
  ключ станции и MusicBrainz/CAA не зависят от наследования. Провайдер не
  включается автоматически и не заявляется проверенным без реального запроса.
- Локальный контейнер не имеет `fpcalc`; production получает его через
  `libchromaprint-tools`. Отсутствие `fpcalc` или ключа деградирует только
  fingerprint-этап.
- Реальные внешние сервисы могут быть временно недоступны (на момент подготовки
  MusicBrainz из контейнера вернул 503); это не блокирует доставку остальных
  функций и фиксируется честно в результатах приёмки.

## Production-приёмка

_Раздел заполняется фактическими результатами после деплоя 2.2.0: read-only
baseline основной станции до/после, отрицательный контроль (0 изменений/задач/
запросов/предложений у полных треков, Liquidsoap/Adminbot не пострадали),
положительный контроль на временной станции с очисткой ресурсов и проверкой
живых провайдеров/настроек._
