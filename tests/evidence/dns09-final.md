# DNS-09 — итоговое свидетельство приёмки (2026-12-14)

Production: `9b3c62777e252a6b5ceb390ee556b46a5e51173e` (1.5.0), предыдущий
релиз `b696776743aef12c5bd68de755560cfb01ea5498` сохранён для отката.

## Публичные адреса и HTTPS (WEB-01…09, UI-01…08)

- `https://vanilla-dream.cc.cd/` — основной; `https://vanilladream.duckdns.org/` — резерв.
- Оба: HTTP 200, TLS verify 0, сертификаты Let's Encrypt до 2027-03-14 / 2027-02-22.
- Проверены `/admin/`, `/api/public/now-playing`, M3U/PLS (URL своего хоста),
  `/radio.mp3` (audio/mpeg, ffmpeg 3 c, 44.1 kHz stereo 128k), JS MIME.
- Живой браузер 1920/1366/390: на новом домене первая группа «Основной адрес»,
  на DuckDNS — «Резервный»; clipboard и href совпадают; 0 console/page errors.
- Живой браузер 1920/1366/390: на новом домене первая группа «Основной адрес»,
  на DuckDNS — «Резервный»; clipboard и href совпадают; 0 console/page errors.
- Независимое UI-ревью 9b3c627: READY_TO_SHIP (P1/A1/S2), Playwright 14,
  E2E 23 PASS/57 снимков — `b696ffb97de429b6587899458a2aaa0a48f13997:tests/evidence/dns09-web.md`.

## DNS (DNS-01…10)

- Родительский NS-набор DNSHE: `ns1.ledns.eu`, `ns2.ledns.eu`, `ns0.1984.is`,
  `ns2.1984.is` (TTL 3600). Все четыре отвечают авторитетно: одинаковый NS-набор,
  SOA serial 3, A `192.255.209.205`. DS отсутствует, `parent_consensus=true`.
- Google и Cloudflare резолвят A `192.255.209.205`.
- Hidden Primary BIND 9.18: слушает только `192.255.209.205:53`, recursion off,
  AXFR разрешён le_dns по TSIG `customer-9c1b5e87…` и 1984 с точного
  `93.95.224.6`; без разрешения — REFUSED.
- le_dns: зона active, transfer success, serial 3.
- 1984 FreeDNS: Slave zone id 410714, transfer с `93.95.224.6`, serial 3;
  `ns0.1984.is`, `ns2.1984.is` отвечают.
- DuckDNS независим (не CNAME), работает как резерв.
- NS-Global не подключён: в SOA нет доставляемого ящика; владелец указал, что
  NS-Global не обязателен. В делегирование не включён.
- Свидетельства: `cbfa9a35cb354e3c9be7931c3151368fbb4702dd:tests/evidence/dns09-1984.md`,
  `…:tests/evidence/dns09-delegation.md`, `…:tests/evidence/dns09-primary.md`,
  `…:tests/evidence/dns09-ledns.md`.

## Мониторинг и продление (AUTO-01…03)

- `vanilla-dream-radio-dns-monitor.timer` активен (каждые 5 минут): оба origin
  online, hidden_primary online, оба провайдера и их NS online.
- `vanilla-dream-radio-dnshe-renew.timer` активен; конфигурация
  `/etc/vanilla-dream-dns/renew.env` 0600 root, состояние
  `/var/lib/vanilla-dream-dns/registration.json` 0640 vdrenew:vdradio.
- Реальный read-only цикл: домен `vanilla-dream.cc.cd`, срок 2027-12-14,
  `auto_renew=true`, `action=not_due`, `error=null`; POST не выполнялся,
  списаний нет. Окно 180 дней соответствует документации DNSHE.

## Безопасность и сохранность (SAFE-01…03, DEP-01)

- Adminbot health 200, не изменялся; API/Icecast/Caddy active; эфир не прерывался.
- БД: `user_version=6`, tracks=140, history сохранена; права 0600 vdradio.
- API работает от `vdradio`; секретов в Git нет; открытой рекурсии нет.
- Обновление выполнено штатным `update.sh` дважды (идемпотентно); env и сайт
  Caddy забэкаплены, предыдущий релиз и БД — точки отката.

## Известные ограничения

- NS-Global не подключён (третий провайдер не обязателен для результата).
- SOA RNAME временный (`hostmaster.vanilla-dream.cc.cd`).
- A/NS-записи DNSHE остаются; откат делегирования — удалить NS `@`.
