# Выпуск 1.5.1 — корректирующая доработка DNS и отказоустойчивости

База: `7cccfdd96b0202157addc98f7fdff4bc22c431db` (main 1.5.0).
Релизный тег `v1.5.1` привязывается к фактически развёрнутому коммиту после
независимого ревью и production deployment; сведения ниже — локальная
инженерная приёмка и контракт внешнего сервиса.

## Подтверждённый контракт DNSHE (read-only production)

- Домен `vanilla-dream.cc.cd`, subdomain id `9493326020`, статус `Registered`,
  `never_expires=0`, срок `2027-12-14 00:52:32`.
- `GET subdomains/get` и `GET subdomains/list` не содержат
  `renewal_price`/`renewal_cost`; отсутствие этих полей нормально.
- Документированное окно бесплатного продления — 180 дней до истечения;
  обычное продление активного бесплатного домена бесплатно. `charged_amount`
  присутствует в ответе POST (`0.00` — без списания).
- Реальный read-only запуск нового worker на временном state-файле:
  `action=not_due`, `error_code=None`, `auto_renew=True`,
  `state=automatic`, `renewal_window_days=180`, `pending=False`. POST не
  выполнялся.
- 402/paid и ненулевая/некорректная цена в read-ответе запрещают POST;
  422 `renewal_not_yet_available` и `not_due` не считаются ошибкой.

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
- Метаданные, текущий трек, обложка, прогресс, станция, слушатели, ссылки и
  история следуют рабочему origin; резервный аудиопоток, громкость и намерение
  не прерываются; страница не перезагружается; восстановление автоматическое.
- Изолированный стенд: `tests/e2e/dns_failover_origins.py` — exit 0, 26 PASS,
  63 снимка 1920/1366/390; покрыты 503, connection hang, зависший API при
  работающем MP3, зависший API при здоровом reserve-аудио, одновременное
  молчание всех origins с восстановлением, stop/start, отсутствие параллельных
  now-playing (peak=1), сохранение громкости/audio element.
- Frontend unit: 124 passed (включая 8 тестов PublicFeed и новый тест
  player-controller); typecheck и production build — clean.

## Мониторинг и интерфейс (R09-04/05/07, UI §9)

- Доступность origin (DNS/HTTPS/сайт), сертификат, broadcast, авторитетные
  провайдеры, Hidden Primary и делегирование разделены. `broadcast` не влияет на
  доступность домена; stopped-станция не делает домен неисправным; ошибка
  движка при доступном HTTPS отражается в broadcast; отсутствие AAAA при
  IPv4-конфигурации не ошибка; неизвестное/устаревшее наблюдение не выдаётся за
  факт.
- Карточка «Домены и доступность»: «Адреса станции», «DNS-провайдеры»,
  «Регистрация домена», свёрнутые «Технические подробности» с подписью «HTTPS
  проверяется с сервера станции», именами DNS-наблюдателей, A/AAAA, HTTPS,
  сертификатом, SOA serial и Hidden Primary. Автопродление показывает
  «Автопродление включено» / «Не настроено» / «Требует внимания» / «Нет свежих
  данных» / «Продление не требуется» по фактическому состоянию, а не по
  активности таймера; окно продления — не ошибка; при неоднозначности
  показывается краткая причина.
- `VD_PUBLIC_ORIGINS` — единственный источник истины при явном списке; DuckDNS
  остаётся legacy-default без переменной. Caddy, публичный API, CORS, плеер,
  M3U/PLS, мониторинг и админка согласованы; произвольный домен из
  пользовательского ввода не добавляется. Production сохраняет оба адреса:
  `https://vanilla-dream.cc.cd` и `https://vanilladream.duckdns.org`.

## Hidden Primary и восстановление (R09-06)

- `deploy/dns/prepare.py` генерирует полный `primary.conf`; изолированная
  проверка и паритет с production `v3` подтверждены.
- `deploy/dns/install_primary.sh` — отдельная идемпотентная установка/
  обновление/откат/восстановление; `deploy/dns/backup_primary.sh` — приватный
  архив DNS-конфигурации, TSIG, radio env, renew.env и registration.json.
  Обычные `install.sh`/`update.sh` BIND не останавливают и не перезапускают.
- Приватный архив (вне Git, `0600`):
  `/home/node/.secrets/vanilla-dream-dns/vanilla-dream-dns-backup-20261214T142859Z.tar.gz`
  (и `.sha256`); проверен round-trip. Для второго носителя копию нужно
  перенести владельцу.
- Изолированный harness: 87/87 PASS; `bash -n`, shellcheck, `named-checkconf`,
  `tests/e2e/dns_zone_local.py` — OK.

## Локальные проверки

| Проверка | Результат |
| --- | --- |
| Backend `pytest -q` | 820 passed, 1 skipped |
| Frontend `npm run typecheck` | clean |
| Frontend `npm run test:unit` | 124 passed (11 files) |
| Frontend `npm run build` | clean |
| Frontend `npm run test:e2e` (Playwright) | 100 passed |
| `tests/e2e/dns_failover_origins.py` | exit 0, 26 PASS |
| DNSHE real read-only check | not_due, no error, window 180 |
| Production baseline | unchanged 1.5.0, tracks 140, admin row untouched |
| Secret scan staged diff | no private keys/tokens/credentials |

## Ограничения

- Реальный POST продления DNSHE не отправлялся (домен вне 180-дневного окна);
  сценарии продления/потери ответа/двойного POST проверены изолированным
  транспортом и crash-subprocess тестом.
- Будущее календарное продление и долгосрочный аптайм не являются блокирующими
  критериями приёмки 1.5.1.
- Production deployment, тег и финальная проверка будут выполнены после
  независимого ревью; сведения о фактическом deployed коммите будут добавлены в
  task/report без изменения опубликованного тега.
