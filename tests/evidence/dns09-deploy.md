# DNS-09 production deployment — 2026-12-14

Кандидат: `9b3c62777e252a6b5ceb390ee556b46a5e51173e` (версия 1.5.0).
Развёрнуто на VPS: `current -> releases/9b3c62777e252a6b5ceb390ee556b46a5e51173e`.
Предыдущий релиз: `b696776743aef12c5bd68de755560cfb01ea5498` (1.4.2).

Способ: штатный `deploy/update.sh --sha 9b3c627… --frontend <dist>` с
`VDR_REPO_URL=/tmp/vdr.git` (локальный снимок репозитория; GitHub push не
использовался). В `/etc/vanilla-dream-radio/env` добавлен
`VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org`;
`VD_PUBLIC_BASE_URL` остался DuckDNS. Копии env и прежнего сайта Caddy
сохранены в `/root/` перед изменением.

## Проверено после развёртывания

- `https://vanilla-dream.cc.cd/` — HTTP 200, TLS verify 0; `/admin/` 200; `/api/public/now-playing` 200.
- `https://vanilladream.duckdns.org/` — HTTP 200, TLS verify 0; `/radio.m3u` 200.
- M3U/PLS на каждом хосте содержат поток своего хоста.
- `/radio.mp3` на обоих хостах: `audio/mpeg`, ffmpeg декодирует 3 с, exit 0.
- `vanilla-dream-radio-api`, `vanilla-dream-radio-icecast`, `caddy` — active; Adminbot health 200.
- `vanilla-dream-radio-dns-monitor.timer` установлен и активен (первый запуск в 06:05 UTC).
- База сохранена: `user_version=6`, tracks=140, history=7915; очередь не сбрасывалась.
- Основной адрес переключён на `https://vanilla-dream.cc.cd` (now-playing `base_url` и `stream_url`); DuckDNS остаётся в `public_origins` резервом.
- A-запись `vanilla-dream.cc.cd → 192.255.209.205` (DNSHE, TTL 600) опубликована; TXT le_dns подтверждён; зона le_dns active.

## Откат

- Прежний релиз `b696776` остаётся в `releases/`; скрипт обновления умеет откат по схеме.
- Копия env и прежнего `sites/vanilla-dream.caddy` — в `/root/`.
- Удаление A/NS записей DNSHE возвращает домен к прежнему NXDOMAIN; DuckDNS не затрагивался.

## Ограничения

- Внешнее делегирование на независимых провайдеров ещё не выполнено: домен обслуживается DNSHE default; 1984 ждёт снятия часового лимита входа.
- NS-Global не подключён (нужен реальный SOA RNAME и письмо).
- DNS-03/04/09/10, AUTO-03 (реальное продление) и полная проверка после делегирования остаются открытыми.
