# DNS-09: независимая live-проверка production 1.5.0

**Дата:** 14 декабря 2026, 06:06–06:18 UTC.
**Режим:** только чтение. На VPS не выполнялись deploy, restart, запись в БД, DNS, Caddy, systemd или файлы. Использованы GET/curl, ffmpeg, браузер и read-only команды `systemctl`/`curl` по SSH.
**Production:** `current -> /opt/vanilla-dream-radio/releases/9b3c62777e252a6b5ceb390ee556b46a5e51173e`, `VERSION=1.5.0`. API запущен в 06:03:21 UTC, `NRestarts=0`. Symlink и VERSION не менялись до 06:16 UTC.
**Локальный контекст:** на старте HEAD был `e6a1e6f`; в ходе проверки другие процессы добавили коммиты `7e8e139` (06:07:39 UTC) и `c848681` (06:14:36 UTC), в рабочем дереве оставались незакоммиченные изменения backend/frontend. Это не production. Проверка привязана к развёрнутому SHA `9b3c627`; в ходе проверки ничего не деплоилось.
**Вердикт:** **PASS** по назначенным пунктам 1–6, с оговорками по имени DNS timer и по незавершённому внешнему делегированию DNS (см. §7).

## 1. HTTPS

Команда: `curl -sS -o /dev/null -w '%{http_code} %{ssl_verify_result}' URL`, без follow-redirects.

| URL | HTTP | ssl_verify_result |
|---|---:|---:|
| https://vanilla-dream.cc.cd/ | 200 | 0 |
| https://vanilla-dream.cc.cd/admin/ | 200 | 0 |
| https://vanilla-dream.cc.cd/api/public/now-playing | 200 | 0 |
| https://vanilla-dream.cc.cd/radio.m3u | 200 | 0 |
| https://vanilla-dream.cc.cd/radio.pls | 200 | 0 |
| https://vanilladream.duckdns.org/ | 200 | 0 |
| https://vanilladream.duckdns.org/admin/ | 200 | 0 |
| https://vanilladream.duckdns.org/api/public/now-playing | 200 | 0 |
| https://vanilladream.duckdns.org/radio.m3u | 200 | 0 |
| https://vanilladream.duckdns.org/radio.pls | 200 | 0 |

Все ответы пришли с `<VPS_IPV4>`; `ssl_verify_result=0` на обоих хостах.

Сертификаты:

- `vanilla-dream.cc.cd`: CN=`vanilla-dream.cc.cd`, issuer Let's Encrypt `YE1`, срок 14.12.2026 05:02 UTC – 14.03.2027 05:02 UTC, SAN только `vanilla-dream.cc.cd`.
- `vanilladream.duckdns.org`: CN=`vanilladream.duckdns.org`, issuer Let's Encrypt `YE1`, срок 24.11.2026 18:02 UTC – 22.02.2027 18:02 UTC, SAN только `vanilladream.duckdns.org`.

## 2. Содержимое M3U/PLS

`https://vanilla-dream.cc.cd/radio.m3u`:

```
#EXTM3U
#EXTINF:-1,Vanilla Dream Radio
https://vanilla-dream.cc.cd/radio.mp3
```

`https://vanilla-dream.cc.cd/radio.pls`:

```
[playlist]
NumberOfEntries=1
File1=https://vanilla-dream.cc.cd/radio.mp3
Title1=Vanilla Dream Radio
Length1=-1
Version=2
```

`https://vanilladream.duckdns.org/radio.m3u`:

```
#EXTM3U
#EXTINF:-1,Vanilla Dream Radio
https://vanilladream.duckdns.org/radio.mp3
```

`https://vanilladream.duckdns.org/radio.pls`:

```
[playlist]
NumberOfEntries=1
File1=https://vanilladream.duckdns.org/radio.mp3
Title1=Vanilla Dream Radio
Length1=-1
Version=2
```

Каждый файл указывает на поток своего хоста. GET-ответы: `200`, `audio/x-mpegurl` для M3U и `audio/x-scpls` для PLS на обоих хостах.

## 3. MP3-поток

Команда: `ffmpeg -hide_banner -loglevel info -t 3 -i https://<host>/radio.mp3 -f null -`.

| Хост | ffmpeg exit | Декодировано | Параметры потока |
|---|---:|---|---|
| vanilla-dream.cc.cd | 0 | `time=00:00:03.00` | MP3, 44100 Hz, stereo, 128 kb/s |
| vanilladream.duckdns.org | 0 | `time=00:00:03.00` | MP3, 44100 Hz, stereo, 128 kb/s |

Оба запуска без ошибок и предупреждений. GET `/radio.mp3` отдаёт `200`, `content-type: audio/mpeg`, `icy-br: 128`, `ice-audio-info: channels=2;samplerate=44100;bitrate=128`.

Примечание: `HEAD /radio.mp3` отдаёт `400` от Icecast, `HEAD /radio.m3u` и `/radio.pls` отдают `405` (маршруты принимают GET). Это не влияет на проверку: GET и декодирование работают.

## 4. now-playing

Поля находятся в объекте `station`; верхнеуровневых `base_url`/`stream_url` в этой схеме нет. Значения одинаковы при запросе через оба хоста:

| Поле | Значение |
|---|---|
| `station.base_url` | `https://vanilla-dream.cc.cd` |
| `station.stream_url` | `https://vanilla-dream.cc.cd/radio.mp3` |
| `station.m3u_url` | `https://vanilla-dream.cc.cd/radio.m3u` |
| `station.pls_url` | `https://vanilla-dream.cc.cd/radio.pls` |
| `station.public_origins` | 2 элемента |

```json
[
  {"origin": "https://vanilla-dream.cc.cd", "primary": true},
  {"origin": "https://vanilladream.duckdns.org", "primary": false}
]
```

`base_url` и `stream_url` указывают на новый домен; `public_origins` содержит два адреса, primary один и это `vanilla-dream.cc.cd`, DuckDNS остаётся резервом.

## 5. Браузер

Playwright 1.64.0 (`frontend/node_modules/playwright-core`), Chromium `/usr/bin/chromium`, аргументы `--no-sandbox --disable-dev-shm-usage --disable-gpu`, viewport 1366×768, locale `ru-RU`. Публичная страница и `/admin/` открывались на обоих хостах.

| Проверка | vanilla-dream.cc.cd | vanilladream.duckdns.org |
|---|---|---|
| Первая группа | «Основной адрес», origin `vanilla-dream.cc.cd` | «Резервный адрес», origin `vanilladream.duckdns.org` |
| Первая строка | «Прямой MP3» | «Прямой MP3» |
| Видимый URL | `https://vanilla-dream.cc.cd/radio.mp3` | `https://vanilladream.duckdns.org/radio.mp3` |
| `href` кнопки открытия | `https://vanilla-dream.cc.cd/radio.mp3` | `https://vanilladream.duckdns.org/radio.mp3` |
| Clipboard после «Копировать» | `https://vanilla-dream.cc.cd/radio.mp3` | `https://vanilladream.duckdns.org/radio.mp3` |
| Состояние кнопки | `Скопировано` | `Скопировано` |
| Вторая группа в details | «Резервные ссылки», закрыта | «Основной адрес», закрыта |
| `/admin/` | 200, клиентский переход на `/admin/login` | 200, клиентский переход на `/admin/login` |
| console errors | 0 | 0 |
| page errors | 0 | 0 |
| failed requests | 0 | 0 |

`/admin/` отдаёт 200 HTML; для неавторизованного пользователя интерфейс показывает форму входа. Публичная страница наблюдалась 6 с, `/admin/` 3 с; ошибок консоли, page errors и failed requests нет. Повторная проверка в 06:18 UTC дала те же роль, origin, URL и href.

Визуальная проверка блока ссылок: 1920×1080, 1366×768 и 390×844. На всех размерах `document.documentElement.scrollWidth` равен ширине viewport, URL в первой строке не обрезан (`scrollWidth == clientWidth`), роль и домен читаются, кнопки копирования и открытия доступны. Скриншоты: `plans/dns09-live/evidence/`.

## 6. SSH и состояние сервера

SSH alias `vanilla-dream-vps`, только чтение.

| Проверка | Результат |
|---|---|
| `readlink -f /opt/vanilla-dream-radio/current` | `/opt/vanilla-dream-radio/releases/9b3c62777e252a6b5ceb390ee556b46a5e51173e` |
| `cat current/VERSION` | `1.5.0` |
| `curl 127.0.0.1:8000/healthz` (Adminbot) | `200` |
| `systemctl is-active` API / Icecast / Caddy | `active` / `active` / `active` |
| Локальные API / Icecast | `200` / `200` |
| `systemctl list-timers "dns*"` | `0 timers listed` |
| `vanilla-dream-radio-dns-monitor.timer` | `active`, last run 06:15:12 UTC, `Result=success`, exit 0, next run 06:20:04 UTC |
| `vanilla-dream-radio-dnshe-renew.timer` | `inactive` (disabled) |
| `vanilla-dream-radio-dns-primary.service` | `active`, `NRestarts=0` |

`admin_bot.service` также проверен: `active`.

## 7. Расхождения и ограничения

1. **`list-timers "dns*"` возвращает 0.** Причина в имени unit: фактический таймер называется `vanilla-dream-radio-dns-monitor.timer`, он активен и успешно отработал в 06:15:12 UTC. Это не отказ DNS-мониторинга, но буквальный шаблон `dns*` его не находит.
2. **На момент проверки внешнее делегирование нового домена не выполнено.** Запрос `NS vanilla-dream.cc.cd` не возвращает NS-записей; в authority приходит SOA родительской зоны `cc.cd` от `a.ns.dnshe.org`; A-запись `vanilla-dream.cc.cd -> <VPS_IPV4>` (TTL 600) отдаётся DNSHE. Это соответствует записи о развёртывании, но означает, что независимые авторитетные провайдеры и устойчивость к отказу DNSHE не проверены и не достигнуты. По записи о развёртывании пункты DNS-03/04/09/10 оставались открытыми.
3. **`dnshe-renew.timer` выключен.** На момент проверки автоматическое продление через DNSHE не проверялось; в записи о развёртывании задача AUTO-03 открыта. Домен действует до 14.12.2027, поэтому это не текущий отказ.
4. **`vanilla-dream-radio-dns-primary.service` активен на VPS, но его unit-файла нет в развёрнутом релизе `9b3c627`.** В локальном репозитории файл появился в коммите `7e8e139` (06:07:39 UTC) уже после развёртывания. Это наблюдение вне пунктов 1–6: источник unit и релиз расходятся, проверка скрытого primary не входила в задание.
5. **Локальное рабочее дерево менялось во время проверки.** На 06:16 UTC HEAD был `c848681`, в рабочем дереве оставались незакоммиченные изменения backend/frontend. Production при этом оставался `9b3c627`; настоящий отчёт не является проверкой этих локальных изменений.
6. Других расхождений с ожиданием не выявлено: оба домена отвечают по HTTPS, плейлисты и поток работают, ссылки и clipboard корректны, Adminbot здоров, обязательные сервисы активны.

## Итог

**PASS** для live-проверки production 1.5.0 по пунктам 1–6. Это не полная приёмка DNS-09: независимое внешнее делегирование и автоматическое продление остаются открытыми, поэтому отказоустойчивость DNS пока не доказана.

## Артефакты

- Отчёт: `plans/reports/dns09-live/report.md`.
- Скриншоты: `plans/dns09-live/evidence/vanilla-dream.cc.cd-desktop-1920.png`, `...-desktop-1366.png`, `...-mobile-390.png` и аналогичные для `vanilladream.duckdns.org`. Сохранены как rendered evidence для трёх обязательных viewport; не являются production-данными.
- Временные файлы браузерных и ffmpeg-проверок в `/tmp/opencode` удалены после переноса результатов в отчёт.
