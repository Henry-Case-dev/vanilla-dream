# DNS-09 public delegation — 2026-12-14

Домен `vanilla-dream.cc.cd` делегирован двум независимым провайдерам.

- Родительский NS-набор (DNSHE `@ NS`, TTL 3600):
  `ns1.ledns.eu`, `ns2.ledns.eu`, `ns0.1984.is`, `ns2.1984.is`.
- Все четыре сервера отвечают авторитетно: одинаковый NS-набор,
  SOA serial 3, A `192.255.209.205` (проверено `dig @ns` по UDP).
- DS отсутствует; `parent_consensus=true`, расхождений NS нет.
- Публичные резолверы Google и Cloudflare возвращают A `192.255.209.205`.
- HTTPS `https://vanilla-dream.cc.cd/` и `https://vanilladream.duckdns.org/`
  отвечают 200 с валидными сертификатами после делегирования.
- DNSHE сохраняет A и TXT-запись le_dns; откат делегирования — удалить четыре
  NS-записи `@`, домен вернётся к default DNSHE (A уже опубликован).

## Источник истины

Зона на Hidden Primary (`/etc/bind/vanilla-dream/current`, serial 3) — единый
источник; le_dns и 1984 получают её по AXFR (le_dns — TSIG, 1984 — IP ACL).
Монитор DNS показывает оба провайдера online и согласованное делегирование.
