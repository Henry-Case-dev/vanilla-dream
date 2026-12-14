# DNS-09 Hidden Primary (BIND) — 2026-12-14

Развёрнут на VPS отдельным экземпляром BIND 9.18 (Ubuntu 24.04), штатный
`named.service` остановлен и отключён, чтобы не слушать чужие интерфейсы.

- Unit: `vanilla-dream-radio-dns-primary.service` (active, enabled).
- Конфигурация и зона: `/etc/bind/vanilla-dream/v1/` (`primary.conf`, `radio.zone`).
- Слушает только `192.255.209.205:53` TCP/UDP; recursion off; allow-query any для зоны.
- SOA: `hidden-primary.vanilla-dream.cc.cd. hostmaster.vanilla-dream.cc.cd. 1 3600 900 1209600 300`.
- A: `vanilla-dream.cc.cd → 192.255.209.205`.
- NS в зоне: `ns1.ledns.eu`, `ns2.ledns.eu`.
- AXFR: разрешён только `51.75.96.82` и `51.89.95.33` с TSIG
  `customer-9c1b5e87.vanilla-dream.cc.cd` (hmac-sha256); без TSIG и с чужих IP — REFUSED.
- le_dns: AXFR выполнен, `last_transfer_status=success`, serial 1 (06:02 UTC);
  NS `51.83.90.178`/`51.89.103.206` отвечают авторитетно.
- UFW: добавлены только 53/tcp и 53/udp; 22/80/443 не менялись.
- `/etc/resolv.conf`, приложение, БД, DNSHE и Adminbot не изменялись.

## Ограничения

- SOA RNAME временно `hostmaster.vanilla-dream.cc.cd` (почтовый ящик не настроен);
  для NS-Global потребуется реальный контакт и повышение serial.
- Публичное делегирование пока остаётся на DNSHE default; переход на независимых
  провайдеров — после подключения второго (1984) и проверки.
