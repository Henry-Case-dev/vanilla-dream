# DNS-09 le_dns secondary — 2026-12-14

Зона `vanilla-dream.cc.cd` в le_dns создана и подтверждена.

- Zone id: `f2004d09-bfaa-4adf-8fd8-5c888e31a426`; primary `192.255.209.205:53`.
- Владение: `verify` → `verified` (05:42:51Z); TXT `_ledns-verify.vanilla-dream.cc.cd`
  = `ldns-YFckXaiNCKK-DiBY` (DNSHE id `185240408338106`, TTL 600), подтверждён
  Google и Cloudflare DoH.
- TSIG: `customer-9c1b5e87.vanilla-dream.cc.cd` (hmac-sha256); секрет хранится
  вне Git в `plans/dns09-ledns/tsig.secret` (0600).
- Передача: AXFR выполнен с `51.75.96.82` и `51.89.95.33` с TSIG;
  `last_transfer_status=success`, serial 1 (06:02 UTC); без ключа и с чужих IP —
  `REFUSED`.
- NS `ns1.ledns.eu` и `ns2.ledns.eu` отвечают авторитетно: SOA serial 1,
  A `192.255.209.205`.
- Родительское делегирование не менялось (пока `ns1.dnshe.com`/`ns2.dnshe.com`);
  DuckDNS не затрагивался.

## Ограничение

Публичное делегирование на le_dns — после подключения второго независимого
провайдера (1984) и проверки набора NS.
