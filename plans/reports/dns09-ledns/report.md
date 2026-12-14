# DNS-09 · le_dns zone + DNSHE ownership TXT

**Дата:** 2026-12-14 UTC
**Зона:** `vanilla-dream.cc.cd` (apex)
**Primary:** `<VPS_IPV4>:53`
**Способ:** только REST API le_dns с `Authorization: Bearer`; веб-кабинет, письма и коды входа не использовались.

## 1. Создание зоны в le_dns

| Шаг | HTTP | Результат |
|---|---|---|
| `POST https://ledns.eu/api/v1/zones` с `domain=vanilla-dream.cc.cd`, `primary_ip=<VPS_IPV4>` | `201` | `status=pending_verification`, `created_at=2026-12-14T05:40:00.081629Z` |
| `GET https://ledns.eu/api/v1/zones` | `200` | `total=1`; зона одна, дубль не создавался |
| `GET https://ledns.eu/api/v1/zones/vanilla-dream.cc.cd` | `200` | `id=f2004d09-bfaa-4adf-8fd8-5c888e31a426` |

Квота аккаунта по фактическому ответу API: `zones_limit=100`, `zones_count=1`. Публичная страница le_dns заявляет free-лимит до 5 зон; фактический лимит аккаунта — 100.

## 2. Подтверждение владения

Выданная запись:

- **Имя:** `_ledns-verify.vanilla-dream.cc.cd`
- **Тип:** `TXT`
- **Значение:** `ldns-YFckXaiNCKK-DiBY`

Публикация в DNSHE default:

- `subdomain_id`: `9493326020`
- относительное имя в API DNSHE: `_ledns-verify`
- `ttl`: `600`
- модуль `id`: `185240408338106`
- провайдерский `record_id`: `pdns_c080d8d53d0e4a31`
- статус: `active`

Перед созданием список DNSHE был пуст (0 записей). Создана ровно одна TXT; повторная проверка нашла идентичную запись и нового POST не делала. ID сохранён в `dnshe-txt-record.json` для отката.

Публичная проверка TXT (DoH, `2026-12-14T05:44:30Z`):

- Google `https://dns.google/resolve`: HTTP `200`, DNS `Status=0`, TTL `600`, значение `ldns-YFckXaiNCKK-DiBY` — совпало.
- Cloudflare `https://cloudflare-dns.com/dns-query`: HTTP `200`, DNS `Status=0`, TTL `445` (кеш), значение `"ldns-YFckXaiNCKK-DiBY"` — совпало.

## 3. Verify

`POST https://ledns.eu/api/v1/zones/vanilla-dream.cc.cd/verify` → **HTTP 200**, семантический статус **`verified`**.

- `verified_at`: `2026-12-14T05:42:51.298895Z`
- Ответ: `Domain verified! Configure your primary DNS with the TSIG key above. Zone will be active within 30 seconds.`
- `GET /api/v1/zones` после verify: `status=active`, `last_transfer_status=pending`, `serial=null`, `last_transfer_at=null`.

Передача зоны **ожидает primary**: TCP-проверка `<VPS_IPV4>:53` из этой среды завершилась таймаутом (доступность primary из этой среды не подтверждена); hidden primary и TSIG ещё не настроены. Это не ошибка подтверждения владения.

## 4. TSIG

- **Имя:** `customer-9c1b5e87.vanilla-dream.cc.cd`
- **Алгоритм:** `hmac-sha256`
- **Секрет:** сохранён только в `plans/dns09-ledns/tsig.secret` (режим `0600`, каталог `0700`); в отчёте и других файлах секрет не приводится.
- API выдал TSIG после успешного verify (до verify в ответе создания было указано, что credentials будут раскрыты после проверки).

## 5. NS и transfer

- DNSHE default NS **не менялись**: `ns1.dnshe.com`, `ns2.dnshe.com` (whois: `status=active`).
- le_dns NS для зоны: `ns1.ledns.eu`, `ns2.ledns.eu`. Делегирование на них **не выполнялось**.
- Документированные адреса le_dns (из официальной страницы Secondary; API зоны отдельных полей transfer IP не возвращает):
  - входящий AXFR: `51.75.96.82`, `51.89.95.33`;
  - NOTIFY: `51.83.90.178`, `51.89.103.206`;
  - NS: `ns1.ledns.eu` → `51.83.90.178`, `ns2.ledns.eu` → `51.89.103.206`.
- Перед настройкой primary эти адреса нужно сверить с фактическим окружением; публичные NS и источник AXFR не считать одним и тем же по умолчанию.

## 6. Состояние DNSHE на финальной проверке

На `2026-12-14T05:47:37Z` в DNSHE default две записи:

1. Наша TXT `_ledns-verify.vanilla-dream.cc.cd` → `ldns-YFckXaiNCKK-DiBY`, `ttl=600`, `id=185240408338106`.
2. A `vanilla-dream.cc.cd` → `<VPS_IPV4>`, `ttl=600`, `id=179420734213783`, `record_id=pdns_37f8b6bd1b114911`, `created_at=2026-12-14 13:43:40` (локальное время DNSHE; ≈`05:43:40Z`).

A-запись **не создавалась, не изменялась и не удалялась этим заданием**. Она появилась после создания TXT: в проверке `05:41Z` в списке была только TXT. Это внешнее/параллельное изменение, зафиксированное, но не затронутое. NS также не менялись.

## 7. Ограничения и откат

- Делегирование и NS не менялись; зона le_dns готова к приёму, но фактическая передача ещё не состоялась.
- TXT оставлен для подтверждения владения. Откат TXT: `POST dns_records&action=delete` с `id=185240408338106`; перед удалением сверить имя/тип/значение. A-запись не трогать.
- Секрет TSIG не публиковать и не коммитить; файл `tsig.secret` имеет режим `0600`.
- Возможен отрицательный кеш DNSHE с TTL 600 для прежнего NXDOMAIN; при проверках с других резолверов учитывать задержку.
- Для завершения передачи нужно поднять primary BIND, импортировать TSIG, разрешить AXFR только с адресов le_dns и настроить NOTIFY; после этого проверить `last_transfer_status` и serial.

## 8. Артефакты

- `plans/dns09-ledns/tsig.secret` — TSIG, `0600`, не в Git.
- `plans/reports/dns09-ledns/report.md` — этот отчёт.
- `plans/dns09-ledns/dnshe-txt-record.json` — ID TXT и параметры для отката.
- `plans/dns09-ledns/dnshe-records.json`, `dnshe-domain.json`, `dnshe-whois.json` — фактическое состояние DNSHE.
- `plans/dns09-ledns/evidence/dnshe-records-before.json`, `evidence/dnshe-records-after.json` — снимки до/после создания TXT (0 → 1 TXT; A появилась позже внешне).
- `plans/dns09-ledns/le-dns-account.json` — `zones_limit`/`zones_count` без персональных данных.
- `plans/dns09-ledns/le-dns-verify.json`, `le-dns-zone.json`, `le-dns-zones.json`, `zone-detail.json` — состояние le_dns без секрета.
- `plans/dns09-ledns/doh-txt-evidence.json`, `evidence/public-dns.json` — публичная проверка TXT.
- `plans/dns09-ledns/final-state.json` — финальный снимок.
