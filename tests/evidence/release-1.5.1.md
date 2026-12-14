# Выпуск 1.5.1 — корректирующая доработка DNS и отказоустойчивости

Проверенный runtime-кандидат: `498247ae14df9cbb1c2c984102be521ebde3f891` (main).
История кандидата: `7cccfdd` (база 1.5.0) → `827fb70` (первичная
реализация) → `a004d0f` (исправления по первому независимому ревью) →
`23024e2` + `464f55d` (финальные исправления MONITOR/UI и OPS) →
`4288b01` + `498247a` (детерминированный тест прокрутки; runtime-код не менялся).
Коммит `1ad0735` развёрнут в production 2026-12-14 (см. раздел Deployment
ниже); annotated tag `v1.5.1` опубликован на этот deployed commit. Последующий
коммит только с этим evidence-файлом не меняет runtime-дерево.

Артефакты независимой исполнительной и визуальной проверки сохранены в
[`tests/evidence/release-1.5.1/`](release-1.5.1/):
`verification-summary.md`, `browser-use-independent.md` и 26 скриншотов
1920/1366/390 (локальный mock-стенд, без production-данных и секретов).

## Подтверждённый контракт DNSHE (read-only production)

- Домен `vanilla-dream.cc.cd`, subdomain id `9493326020`, статус `Registered`,
  `never_expires=0`, срок `2027-12-14 00:52:32`.
- `GET subdomains/get` и `GET subdomains/list` не содержат
  `renewal_price`/`renewal_cost`; отсутствие этих полей нормально.
- Документированное окно бесплатного продления — 180 дней до истечения;
  обычное продление активного бесплатного домена бесплатно. `charged_amount`
  присутствует в ответе POST (`0.00` — без списания).
- Реальный read-only запуск worker на временном state-файле:
  `action=not_due`, `error_code=None`, `auto_renew=True`, `state=automatic`,
  `renewal_window_days=180`, `pending=False`. POST не выполнялся.
- 402/paid и ненулевая/некорректная цена в read-ответе запрещают POST;
  422 `renewal_not_yet_available` и `not_due` не считаются ошибкой.
- Production `registration.json`: `action=not_due`, `error_code=null`,
  `pending` отсутствует, `charge_unconfirmed=null`, права `0640`.

## Неоднозначный результат продления

- `pending` с `previous`/`started_at` сохраняется и fsync до POST; lock
  исключает конкурентный запуск.
- Следующий запуск только читает: рост `expires_at` подтверждает продление и
  снимает запрет повторного POST для этого периода; неизменившийся/временно
  старый срок сохраняет маркер.
- Факт продления (`renewed_until`, `last_renewal`) и подтверждение отсутствия
  списания (`charged_amount`, `charge_confirmed`, `charge_unconfirmed`)
  разделены. При потере ответа панель показывает предупреждение, а не ложную
  бесплатность; `--resolve=renewed --charge-confirmed` закрывает предупреждение
  после проверки кабинета, в том числе после автоматического reconcile.
- Операторские решения: `--resolve=renewed [--expires=...] [--charge-confirmed]`,
  `--resolve=not-performed`, `--resolve=retry-refused`; без явного решения
  `pending` не удаляется.

## Публичный fallback (R09-03)

- Отдельный таймаут попытки 3.5 с; single-flight цикл не отменяется
  периодическим опросом/visibility/reload; запросы к origins идут
  последовательно; старые снимки отбрасываются по revision/serverTime.
- После неудачного обхода всех origins действует нарастающий backoff
  (1–30 с); периодический опрос/visibility во время паузы не запускает новый
  цикл; успешный ответ сбрасывает backoff; последний снимок/ошибка сохраняются,
  восстановление автоматическое.
- Метаданные, текущий трек, обложка, прогресс, станция, слушатели, ссылки и
  история следуют рабочему origin; история имеет собственный последовательный
  fallback по origins с тем же таймаутом 3.5 с, single-flight/abort и
  отбрасыванием устаревших ответов. `/api/public/history` формирует `cover_url`
  от фактического валидированного origin запроса (primary/reserve; неизвестный
  Host → 421).
- Резервный аудиопоток, громкость и намерение не прерываются; страница не
  перезагружается; публичные запросы идут с `credentials: 'omit'`,
  cookies/CSRF между origins не передаются.
- Изолированный стенд `tests/e2e/dns_failover_origins.py`: exit 0, 26 PASS,
  63 снимка 1920/1366/390; покрыты 503, connection hang, зависший API при
  работающем MP3, зависший API при здоровом reserve-аудио, независимый отказ
  history, одновременное молчание всех origins с backoff/восстановлением,
  stop/start, отсутствие параллельных now-playing (peak=1), сохранение
  громкости/audio element.

## Мониторинг и интерфейс (R09-04/05/07, UI §9)

- Доступность origin (DNS/HTTPS/сайт), сертификат, broadcast, авторитетные
  провайдеры, Hidden Primary и делегирование разделены. `broadcast` не влияет на
  доступность домена; stopped-станция не делает домен неисправным; ошибка
  движка при доступном HTTPS отражается в broadcast; отсутствие AAAA при
  IPv4-конфигурации не ошибка; неизвестное/устаревшее наблюдение не выдаётся за
  факт.
- `page_status`/`pageStatusCode` различает ошибку страницы и ошибку API;
  page-level `https_error` не показывает зелёный «HTTPS: 200» и не выдаёт
  сертификат за безусловно успешный.
- Карточка «Домены и доступность»: «Адреса станции», «DNS-провайдеры»,
  «Регистрация домена», свёрнутые «Технические подробности» с подписью «HTTPS
  проверяется с сервера станции», именами DNS-наблюдателей, A/AAAA, HTTPS,
  сертификатом, `SOA serial` и Hidden Primary; блок регистрации не дублируется.
  Автопродление показывает «Автопродление включено» / «Не настроено» /
  «Требует внимания» / «Нет свежих данных» / «Продление не требуется» по
  фактическому состоянию, а не по активности таймера; `no_data` с реальным DTO
  (`error='Нет свежих данных DNSHE.'`, `error_code='unavailable'`) даёт
  нейтральное «Нет свежих данных» без ложной тревоги; stale/attention при
  `never_expires` не скрываются; окно продления — не ошибка.
- «Сделать основным» доступно только для свежего проверенного online HTTPS с
  API/page 200 и сертификатом `valid`/`expiring`; `null`/`unknown`/`invalid`/
  `expired` отклоняются и в UI, и backend (`409 primary_not_verified`). Перед
  переключением показывается подтверждение: прежний адрес остаётся резервным,
  эфир не меняется. Гейт active при полном или частичном мониторе
  (`VD_DNS_IPV4` и/или `VD_DNS_DOMAIN`), отключается только при обоих пустых.
- `VD_PUBLIC_ORIGINS` — единственный источник истины при явном списке; пустое/
  пробельное значение трактуется как отсутствие переменной и в backend, и в
  Caddy (`legacy DuckDNS + seed`); DuckDNS не добавляется принудительно к
  явному списку. Caddy, публичный API, CORS, плеер, M3U/PLS, мониторинг и
  админка согласованы. Production сохраняет оба адреса:
  `https://vanilla-dream.cc.cd` и `https://vanilladream.duckdns.org`.
- Все 4 причины DNS-провайдеров (`apex_a_mismatch`,
  `apex_address_unconfigured`, `ns_rrset_missing`, `soa_owner_mismatch`)
  переведены в UI; фоновое обновление сохраняет открытые details, фокус, ввод,
  выделение и прокрутку контейнера `main.main`; горизонтального скролла нет на
  1920/1366/390; публичный плеер не содержит DNS-технических сведений.

## Hidden Primary и восстановление (R09-06)

- `deploy/dns/prepare.py` генерирует полный `primary.conf`; обычные
  `install.sh`/`update.sh` BIND не останавливают и не перезапускают.
- `deploy/dns/install_primary.sh`: идемпотентная установка/обновление/откат/
  восстановление; строгая валидация имён версий и путей; строгий разбор архива
  только regular/dirs по allowlist; обязательный `.sha256`; `MANIFEST.sha256`
  покрывает все regular-файлы архива, включая `MANIFEST.txt`, unit, state и все
  версии; `MANIFEST.sha256` валидируется по безопасным относительным путям до
  записи; `--restore-state` fail-closed для symlink/hardlink/типа/расхождения,
  TOCTOU-safe (O_NOFOLLOW/fd/атомарная staging-запись), выполняется после
  активации и не при `--check-only`; `--prefix` не вызывает systemd;
  enabled-but-inactive `named.service` отклоняется; провал `--self-test`
  откатывает; IPv6 primary поддерживается; `backup_primary.sh --output` не
  перезаписывает существующий архив без `--force` и отвергает symlink.
- Приватный архив (вне Git, `0600` + `.sha256`):
  `/home/node/.secrets/vanilla-dream-dns/vanilla-dream-dns-backup-20261214T152649Z.tar.gz`
  (42 файла, sha256 `d36737f683a0d536dad00d5524e0407baa773c718c588cffe38f416ceeeb9782`);
  предыдущие `…142859Z` и `…141403Z` сохранены; round-trip проверен. Владельцу
  следует скопировать архив в ещё одно защищённое место вне этой машины.
- Изолированный harness (авторский): 145 PASS; backend
  `test_dns_primary_ops.py`: 18 passed (включая malicious manifest paths,
  unlisted/missing файлы, hardlink/symlink state, IPv6 secondary, backup/restore).

## Локальные проверки кандидата `498247a`

| Проверка | Результат |
| --- | --- |
| Backend `pytest -q` (BIND tools в PATH) | **847 passed, 1 skipped** |
| Backend `test_dns_primary_ops.py` | **18 passed** |
| `bash -n` deploy/dns/*.sh, caddy/site.sh, install.sh, update.sh | OK |
| `shellcheck deploy/dns/*.sh` | clean |
| `tests/e2e/dns_zone_local.py` | PASS DNS-06..08 |
| Frontend `npm run typecheck` | clean |
| Frontend `npm run test:unit` | **134 passed** (11 files) |
| Frontend `npm run build` | clean (Vite chunk warning не ошибка) |
| Frontend `npm run test:e2e` (Playwright) | **100 passed** |
| `tests/e2e/dns_failover_origins.py` | exit 0, **26 PASS**, 63 снимка |
| OPS isolated smoke (`--prefix`, backup `--output`, restore manifest) | OK, systemctl 0 вызовов |
| Browser Use (local mock, 1920/1366/390) | 26 PNG, 0 console/page errors, 0 overflow |
| Secret scan HEAD/diff | реальных ключей/credentials нет |
| Production read-only baseline | release `9b3c627`/1.5.0, tracks 140, playlists 2, admin row untouched, Adminbot health 200, registration.json not_due |

Независимые ревью компонентов: DNSHE — без замечаний; WEB — APPROVED
(backoff, history fallback, cover_url, отсутствие регрессий); OPS — APPROVED
после исправлений; MONITOR/UI — APPROVED после исправлений; визуальная приёмка
подтверждена независимым Browser Use и скриншотами в `release-1.5.1/`.

## Deployment 1.5.1 (production, 2026-12-14)

- Staged release на VPS: `/opt/vanilla-dream-radio/releases/1ad0735e95f0253c1575360d397b06ffff8bc3db`,
  `git rev-parse HEAD` совпал с кандидатом, `VERSION=1.5.1`. Frontend tar
  sha256 `856ffd13973f4919b9e6f1dfe85736e754569a844a44bd292686c194e48c86f0`.
- Запущен собственный staged `deploy/update.sh --sha 1ad0735... --frontend
  /tmp/vdr-dist-1ad0735....tar.gz`; создан pre-deploy backup
  `/var/backups/vanilla-dream-radio/pre-deploy/app-20261214T165743Z.db`
  (2748416 байт, `0600 vdradio:vdradio`), API health-check пройден, rollback не
  потребовался. `current -> releases/1ad0735...`; engine script/unit unchanged —
  Liquidsoap/Icecast продолжили эфир без перезапуска; `dns-primary` не
  перезапускался (ActiveEnterTimestamp до/после совпал).
- Сервисы `vanilla-dream-radio-api/-icecast/-liquidsoap/-dns-primary`, `caddy`,
  `admin_bot` active; failed units нет. Таймеры `dns-monitor`, `dnshe-renew`,
  `backup` active. Adminbot `http://127.0.0.1:8000/healthz` = `200`
  (`{"status":"ok","version":"2.58.347"}`), настройки/БД Adminbot не менялись.
- БД: `user_version=6`, `tracks=140`, `playlists=2`, `playlist_tracks=140`,
  `queue_positions=7`, `settings=49`, `desired_state=playing`; admin row
  без изменений (`updated_at=2026-11-25T04:41:46.132Z`, hash/salt 64/32);
  `history=8114`; права `750 vdradio:vdradio` и `app.db*` `600 vdradio:vdradio`.
- Оба HTTPS origin (`https://vanilla-dream.cc.cd` и
  `https://vanilladream.duckdns.org`): `/`, `/admin/` = `200`; TLS
  сертификаты валидны (`Verify return code: 0 (ok)`, SAN совпадает, Let's
  Encrypt YE1). `/api/public/now-playing` возвращает оба `public_origins`;
  `/radio.m3u` и `/radio.pls` содержат корректный origin; `/radio.mp3`
  `ffprobe` — `mp3`, ~128 kbps, `ffmpeg -t 1` декодирует без ошибок на обоих
  адресах. Icecast mount `/radio.mp3` active (`channels=2; samplerate=44100;
  bitrate=128`).
- DNS read-only: delegated NS (`ns2.1984.is`, `ns0.1984.is`,
  `ns1.ledns.eu`, `ns2.ledns.eu`), SOA serial `3`, A `192.255.209.205`,
  DuckDNS A `192.255.209.205`; делегирование/зоны не менялись.
- `registration.json`: `action=not_due`, `error_code=null`, `pending`
  отсутствует, `charge_unconfirmed=null`, `expires_at=2027-12-14T00:52:32.000Z`;
  DNSHE POST не выполнялся.
- Опубликованный тег: `v1.5.1` (annotated tag `57fc4ced...`) →
  `1ad0735e95f0253c1575360d397b06ffff8bc3db`; `v1.5.0` не перемещался.
  GitHub Release page не создавалась: Deploy Key не имеет GitHub API
  полномочий (значения About/Topics/Release подготовлены отдельно).

## Ограничения

- Реальный POST продления DNSHE не отправлялся (домен вне 180-дневного окна);
  сценарии продления/потери ответа/двойного POST проверены изолированным
  транспортом и crash-subprocess тестом.
- Реальный production deployment выполнен на `1ad0735`; последующий коммит с
  этим evidence-файлом не развёртывался (runtime-дерево идентично deployed).
- BIND-утилиты/shellcheck в локальном контейнере брались из read-only
  `/scratch/r0906-tools/bin` (в CI устанавливаются штатно).
- Приватный DNS-архив `…20261214T152649Z.tar.gz` находится вне Git на рабочей
  машине; владельцу следует скопировать его в дополнительное защищённое место.
