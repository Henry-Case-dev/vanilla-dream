# DNS-09 PRIMARY — Hidden Primary BIND на VPS

**Дата:** 2026-12-14 UTC
**Сервер:** `vps159032-gqg` (Ubuntu 24.04), public IPv4 `<VPS_IPV4>`
**Зона:** `vanilla-dream.cc.cd`, serial `1`
**Итог:** `vanilla-dream-radio-dns-primary.service` — `active`, `enabled`; BIND слушает только `<VPS_IPV4>:53`; AXFR в le_dns выполнен, `last_transfer_status=success`, `serial=1`.

Секрет TSIG не печатался и не коммитился. В отчёте только имя ключа.

## 1. Пакеты и порт 53

Установлены штатные пакеты Ubuntu:

| Пакет | Версия |
|---|---|
| `bind9` | `1:9.18.39-0ubuntu0.24.04.9` |
| `bind9-dnsutils` | `1:9.18.39-0ubuntu0.24.04.9` |
| `bind9-utils` | `1:9.18.39-0ubuntu0.24.04.9` |
| `bind9-libs` | `1:9.18.39-0ubuntu0.24.04.9` |

До установки порт 53 был свободен. `apt-get install` автоматически запустил штатный `named.service` с дефолтным конфигом (слушал все интерфейсы). Он остановлен и отключён (`systemctl disable --now named`), после чего порт освобождён. Итог: `named` — `inactive`/`disabled`, наш `named` слушает только `<VPS_IPV4>:53` TCP/UDP.

AppArmor-профиль `named` загружен; `/etc/bind/**` доступен на чтение, `/var/cache/bind/**` — на запись. В журнале есть только штатные `DENIED` на `/proc/version_signature` и `capability sys_admin`, доступа к нашим файлам они не касаются.

## 2. Конфигурация

`deploy/dns/prepare.py` скопирован на VPS во временный каталог и запущен с параметрами:

```
/usr/bin/python3 prepare.py /etc/bind/vanilla-dream/v1 \
  --zone vanilla-dream.cc.cd --serial 1 \
  --primary <VPS_IPV4> --origin <VPS_IPV4> \
  --rname hostmaster.vanilla-dream.cc.cd \
  --peer ns1.ledns.eu 51.75.96.82 51.83.90.178 customer-9c1b5e87.vanilla-dream.cc.cd \
  --peer ns2.ledns.eu 51.89.95.33 51.89.103.206 customer-9c1b5e87.vanilla-dream.cc.cd \
  --check
```

`--check` прошёл: `Staged zone vanilla-dream.cc.cd, serial 1, 2 transfer source(s). Offline zone and configuration checks passed.`

### Файлы и права

| Путь | Назначение | Права |
|---|---|---|
| `/etc/bind/vanilla-dream/v1/primary.conf` | обёртка: `directory /var/cache/bind`, `dnssec-validation no`, `version none`, include options/zones | `0644 root:bind` |
| `…/primary.options.conf` | listen `<VPS_IPV4>:53`, recursion off, query closed | `0644 root:bind` |
| `…/primary.zones.conf` | primary-зона, allow-query any, allow-transfer только две пары IP+TSIG, also-notify | `0644 root:bind` |
| `…/radio.zone` | SOA serial 1, NS `ns1/ns2.ledns.eu`, apex A `<VPS_IPV4>`, `hidden-primary` A | `0644 root:bind` |
| `…/keys/customer-9c1b5e87.vanilla-dream.cc.cd.conf` | TSIG `hmac-sha256` | `0640 root:bind` |

TSIG взят из локального `plans/dns09-ledns/tsig.secret` (`0600`) и скопирован на VPS через `scp`; содержимое не выводилось. Во время `prepare.py --check` ключ был `0600` (скрипт требует отсутствия group/world-доступа), затем возвращён рабочий режим `0640 root:bind`. Временный файл секрета на VPS удалён.

Ключевые ACL:

- `allow-transfer`: `51.75.96.82` и `51.89.95.33`, каждый — с TSIG-ключом `customer-9c1b5e87.vanilla-dream.cc.cd`;
- `also-notify`: `51.83.90.178` и `51.89.103.206` с тем же ключом;
- `allow-query { any; }` только для зоны; глобально recursion/query-cache выключены.

## 3. systemd unit

Путь: `/etc/systemd/system/vanilla-dream-radio-dns-primary.service`
Копия в репозитории: `deploy/systemd/vanilla-dream-radio-dns-primary.service` (не коммитилась).

```ini
[Unit]
Description=Vanilla Dream Radio hidden DNS primary (BIND)
Documentation=file:/etc/bind/vanilla-dream/v1/primary.conf
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
ExecStartPre=/usr/bin/named-checkconf -z /etc/bind/vanilla-dream/v1/primary.conf
ExecStart=/usr/sbin/named -f -c /etc/bind/vanilla-dream/v1/primary.conf -u bind
Restart=on-failure
RestartSec=5
LimitNOFILE=1024

[Install]
WantedBy=multi-user.target
```

`systemctl enable --now` → `active`, `enabled`. Первый запуск дал `203/EXEC`: в `ExecStartPre` был указан несуществующий `/usr/sbin/named-checkconf` (в Ubuntu 24.04 бинарь находится в `/usr/bin`). Путь исправлен, после этого unit запустился. Повторный `systemctl restart` также успешен: зона загружается, NOTIFY отправляются.

## 4. UFW

Добавлены только:

```
ufw allow 53/tcp
ufw allow 53/udp
```

Правила `22/tcp`, `80/tcp`, `443/tcp` не изменялись. UFW автоматически добавил и v6-варианты 53; `named` слушает только IPv4. Полный вывод — `evidence/ufw-and-unit.txt`.

## 5. Проверки

| Проверка | Результат |
|---|---|
| `named-checkconf /etc/bind/vanilla-dream/v1/primary.conf` | OK |
| `named-checkzone vanilla-dream.cc.cd …/radio.zone` | `loaded serial 1`, OK |
| Локально на VPS, `@<VPS_IPV4>`, UDP | SOA/A/NS — `NOERROR`, `AA`; SOA serial 1; A `<VPS_IPV4>` |
| Снаружи (из этой рабочей среды) напрямую к `<VPS_IPV4>`, UDP и TCP | SOA/A — `NOERROR`, `AA`; A `<VPS_IPV4>` |
| `hidden-primary.vanilla-dream.cc.cd A` | `<VPS_IPV4>` |
| AXFR без TSIG (VPS и внешний источник) | `REFUSED`, `; Transfer failed.` |
| AXFR с валидным TSIG с неразрешённого IP (`<VPS_IPV4>`, внешний `<external-test-ip>`) | `REFUSED` |
| AXFR из le_dns (`51.75.96.82`, `51.89.95.33`) | `AXFR started/ended`, 6 records, serial 1, `06:01:00 UTC` |
| NS le_dns `51.83.90.178`, `51.89.103.206` | `NOERROR`, `AA`, SOA serial 1, A `<VPS_IPV4>` |
| le_dns API `GET /api/v1/zones/vanilla-dream.cc.cd` | HTTP 200; `last_transfer_status=success`, `serial=1`, `last_transfer_at=2026-12-14T06:02:23Z` |
| Приложение/Adminbot | API `/api/public/now-playing` — HTTP 200; `vanilla-dream-radio-api`, `icecast`, `caddy`, `admin_bot` — active |

Дополнительно на временном экземпляре BIND проверено: корректный TSIG + разрешённый IP → AXFR успешен; тот же TSIG + другой IP → отказ; без TSIG → отказ. ACL действительно требует и адрес, и ключ.

Метаданные le_dns обновились не мгновенно: сразу после NOTIFY API показывал `pending`/`serial=null`; после старта NOTIFY отправлялся автоматически, а для повторной отправки использован `rndc notify vanilla-dream.cc.cd`. После этого le_dns выполнил AXFR, и статус обновился на `success`/`serial=1`. Это задержка провайдера; ACL и TSIG корректны.

## 6. Ограничения

- Делегирование и NS в DNSHE **не менялись**; зона пока не публична через родителя. Проверки снаружи — только прямыми запросами к `<VPS_IPV4>` и NS le_dns.
- SOA RNAME временный: `hostmaster.vanilla-dream.cc.cd`; реальный контакт/ящик не подтверждён. При изменении зоны поднимать serial.
- Один hidden primary; вторичные — только le_dns. Второго независимого secondary и DNSSEC/DS нет.
- Штатный `named.service` отключён, чтобы не было wildcard-резолвера на 53. При обновлении bind9 проверить, не включил ли пакет его снова.
- `prepare.py --check` требует ключ без group/world-битов; для повторной проверки временно ставить `0600`, затем возвращать `0640 root:bind`.
- UFW открывает 53/tcp и 53/udp для всех — это требуется для публичного авторитативного DNS. Рекурсия и transfer закрыты.

## 7. Откат

1. `systemctl disable --now vanilla-dream-radio-dns-primary`
2. `ufw delete allow 53/tcp` и `ufw delete allow 53/udp`
3. Удалить `/etc/bind/vanilla-dream` (зона и TSIG) и unit-файл; при необходимости сохранить каталог с правами `0700`.
4. Штатный `named.service` включать не обязательно; для возврата к исходному состоянию (53 не слушается) оставить его отключённым.

Изменений в приложении, БД, музыке, DNSHE/делегировании и Adminbot нет.

## 8. Артефакты

- `plans/reports/dns09-primary/report.md` — этот отчёт.
- `deploy/systemd/vanilla-dream-radio-dns-primary.service` — локальная копия unit (untracked).
- `plans/dns09-primary/evidence/` — `external-probe.txt`, `local-checks.txt`, `vps-checks.txt`, `le-dns-status.txt`, `le-dns-ns.txt`, `axfr-journal.txt`, `ufw-and-unit.txt`, `service.txt`.
- Временные каталоги `/tmp/vd-dns-primary` и `/var/cache/bind/acltest` после проверок удалены.
