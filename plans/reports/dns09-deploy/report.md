# DNS-09: production deployment 1.5.0

Дата: 2026-12-14, UTC. Кандидат: `9b3c62777e252a6b5ceb390ee556b46a5e51173e` (1.5.0).
Предыдущий релиз: `b696776743aef12c5bd68de755560cfb01ea5498` (1.4.2).
VPS: `vanilla-dream-vps` (<VPS_IPV4>). Adminbot, DNSHE и A-записи не изменялись.

## Итог

Развёртывание успешно: `current -> releases/9b3c627…`, API/Icecast/Caddy/Liquidsoap active,
оба HTTPS-хоста отдают 200 с валидными сертификатами, `/radio.mp3` декодируется, БД сохранена.
Автоматический откат не срабатывал. Primary переключён на `https://vanilla-dream.cc.cd`
параллельным исполнителем задачи `VD-RADIO-DNS-FAILOVER-09-DEPLOY`
(закрыта в 06:06:31, evidence `e6a1e6f:tests/evidence/dns09-deploy.md`); DuckDNS остаётся
резервным origin. Мои команды primary не меняли и не откатывали.

## Артефакты

| Артефакт | sha256 |
|---|---|
| `/tmp/vdr-dist-9b3c627.tar.gz` (frontend `dist`, 11 файлов) | `7ee2d335310a11771232c66bf6e0aae5be5d75ef9df4fe9164516171b05fcfcf` |
| `/tmp/vdr.git.tar.gz` (bare-репозиторий с 9b3c627) | `c34f4fc5fcb1480b7cbd34011306f074cb9aea1a421cbaf057bb6f5764a8be7a` |
| `/opt/vanilla-dream-radio/frontend-dist` (манифест 11 файлов) | `9100b1068101990b4fdecdf94a1eb8e7954b136c7a55b60a6031cab6fd491b27` |
| `assets/index-CLXVLfG3.js` (локально и на VPS) | `d728a8bd8e3589e62429f4bf7ba0c40f9c2af8182335a2f53b8808deb0259359` |
| `/etc/caddy/sites/vanilla-dream.caddy` | `0a09a7ccb210db396aa91ca101b0bf5d56dfd92ce47fd30adcc1a7e12c55d2bf` |

Локальная сборка: `npm ci` exit 0, `npm run build` exit 0 (`tsc --noEmit && vite build`).

## Подготовка и preflight

| Проверка | Значение |
|---|---|
| `readlink -f /opt/vanilla-dream-radio/current` | `releases/b696776…`, 1.4.2 |
| `systemctl is-active` api/icecast/caddy/liquidsoap | active / active / active / active |
| Adminbot `http://127.0.0.1:8000/healthz` | 200, `{"status":"ok","version":"2.58.346"}` |
| Диск `/` | 99G, занято 73G, доступно 21G (79% → 78%) |
| `env` до изменения | `640 root:vdradio`, 1174 байта, строки `VD_PUBLIC_ORIGINS` нет |
| `VD_PUBLIC_BASE_URL` | `https://vanilladream.duckdns.org` (не менялся) |
| БД до | `user_version=6`, 21 таблица, tracks=140, playlists=2, playlist_tracks=140, queue_positions=7, history=7914, settings=49, admin=1 |
| Backup env | `cp -a /etc/vanilla-dream-radio/env /root/env.dns09.bak` → `cmp` OK, 1174 байта |

DNS: `getent ahostsv4 vanilla-dream.cc.cd` → `<VPS_IPV4>` (совпадает с VPS).
До изменения Caddy новый хост не обслуживался (TLS internal error), HTTP отдавал 308.

## Изменение env

Добавлена ровно одна строка (duplicate/пустых нет):

```
VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org
```

Файл записан атомарно (`os.replace`), права/владелец сохранены: `640 root:vdradio`,
27 строк; `VD_PUBLIC_BASE_URL` остался DuckDNS. `diff` с backup показал только добавление
`VD_PUBLIC_ORIGINS`.

## Deployment

Команда (VPS):

```
export VDR_REPO_URL=/tmp/vdr.git
bash /opt/vanilla-dream-radio/current/deploy/update.sh --sha 9b3c62777e252a6b5ceb390ee556b46a5e51173e \
  --frontend /tmp/vdr-dist-9b3c627.tar.gz
```

| Запуск | Время (UTC) | Exit | Результат |
|---|---|---|---|
| 1 | 05:58:59 | 0 | Релиз переключён на 9b3c627; запустился старый (1.4.2) `update.sh`, поэтому Caddy-site и DNS-юниты ещё не обновились |
| 2 | 06:00:23–06:00:56 | 0 | Скрипт 9b3c627: оба хоста в Caddy, сертификат выпущен, DNS-юниты установлены, `dns-monitor.timer` включён |
| параллельный | 06:00:33–06:00:48 | 0 | Тот же SHA/артефакт вторым исполнителем (лог `/root/dns09-deploy.log`); идемпотентно, итог совпал |

Ключевые строки запуска 2: `Audio probe: yes`, `Engine script/unit unchanged — engine keeps playing`,
`Deployed 9b3c627…`, `adminbot: {"status":"ok","version":"2.58.346"}`,
`database permissions: 600 vdradio:vdradio`. Логи: `update-run1.log`, `update-run2.log`.

ACME: `http-01` для `vanilla-dream.cc.cd` прошёл 06:00:37–06:00:41, `certificate obtained successfully`.

## Проверки после развёртывания

Сырые выводы: `checks.log`. Проверки выполнены снаружи (публичный DNS/HTTPS) и на VPS.

| Проверка | `vanilla-dream.cc.cd` | `vanilladream.duckdns.org` |
|---|---|---|
| TLS | TLSv1.3, `Verification: OK`, Let's Encrypt YE1, до 2027-03-14 | TLSv1.3, `Verification: OK`, LE YE1, до 2027-02-22 |
| `/` | 200 text/html | 200 text/html |
| `/admin/` | 200 | 200 |
| `/api/public/now-playing` | 200 application/json | 200 application/json |
| `/radio.m3u` | `https://vanilla-dream.cc.cd/radio.mp3` | `https://vanilladream.duckdns.org/radio.mp3` |
| `/radio.pls` | `File1=https://vanilla-dream.cc.cd/radio.mp3` | `File1=https://vanilladream.duckdns.org/radio.mp3` |
| `/radio.mp3` | 200 `audio/mpeg` | 200 `audio/mpeg` |
| ffmpeg, 3 с | exit 0, stderr 0 байт; mp3 44100 Hz, 2 ch, 128 kbps | exit 0, stderr 0 байт; mp3 44100 Hz, 2 ch, 128 kbps |
| JS MIME | `assets/index-CLXVLfG3.js` 200 `text/javascript` | то же |

Система на VPS:

- `current=releases/9b3c627…`, `git rev-parse HEAD=9b3c627…`, `VERSION=1.5.0`; deploy-файлы без diff.
- api/icecast/caddy/liquidsoap — active; `admin_bot` active; Adminbot health 200.
- Icecast: `channels=2;samplerate=44100;bitrate=128`, источник есть, title трека меняется; API `status=on_air`.
- Таймеры: `vanilla-dream-radio-dns-monitor.timer` enabled+active, запуски 06:05, 06:10, следующий 06:15; `backup.timer` active.
- `dnshe-renew.service/.timer` установлены, но `disabled/inactive`: нет `/etc/vanilla-dream-dns/renew.env`. DNSHE не трогал.
- `dns-observations.json` обновляется таймером; оба origin присутствуют, но статус `unknown`, т.к. `VD_DNS_*` (включая `VD_DNS_IPV4`) в env не заданы — конфигурация монитора вне рамок этой задачи.
- БД после: `user_version=6`, 21 таблица; tracks=140, playlists=2, playlist_tracks=140, queue_positions=7, settings=49, admin=1, pending_uploads=120, overrides=3, upload_batches=29 — без изменений. history 7914→7919 и events 392→393 — естественный ход эфира.
- `/radio.m3u` и `/radio.pls` на каждом хосте содержат URL своего хоста (проверено после смены primary).
- `https://…/api/public/now-playing` возвращает `base_url=https://vanilla-dream.cc.cd`, `stream_url=…/radio.mp3` (primary нового домена, DuckDNS в `public_origins`).

## Что изменилось

1. `/opt/vanilla-dream-radio/current` → `releases/9b3c627…`; `/opt/vanilla-dream-radio/venv` → `venvs/9b3c627…`.
2. `/opt/vanilla-dream-radio/frontend-dist` заменён сборкой 9b3c627 (11 файлов, манифест совпал с локальной).
3. `/etc/vanilla-dream-radio/env`: +`VD_PUBLIC_ORIGINS` (одна строка), `VD_PUBLIC_BASE_URL` не менялся.
4. `/etc/caddy/sites/vanilla-dream.caddy`: HTTPS/HTTP-блоки для обоих хостов; выпущен сертификат нового домена. Caddyfile и Adminbot-блок не менялись.
5. Установлены `vanilla-dream-radio-dns-monitor.{service,timer}` и `vanilla-dream-radio-dnshe-renew.{service,timer}`; включён только dns-monitor.
6. БД: миграции до `user_version=6` (уже была 6), данные сохранены; pre-deploy backup создан.
7. Primary: `public_base_url` = `https://vanilla-dream.cc.cd` — изменение выполнено параллельным исполнителем в 06:03:18 (`/tmp/dns09-switch.sh`, прямой UPDATE SQLite при остановленном API). Мои команды этого не делали; состояние соответствует закрытой задаче DNS-09-DEPLOY.

## Откат

Откат не потребовался. Материалы:

- env до изменения: `/root/env.dns09.bak` (1174 байта, без `VD_PUBLIC_ORIGINS`); ещё три копии параллельного запуска — `/root/env.dns09.bak.17972279*` (уже с origins).
- БД: `/var/backups/vanilla-dream-radio/pre-deploy/app-20261214T055859Z.db` (до моих изменений), `…060033Z.db`, `…060056Z.db`.
- Прежний релиз `b696776` остаётся в `/opt/vanilla-dream-radio/releases/`; release-venv и frontend-бэкап скрипт удаляет только после успеха.
- Автоматический откат `update.sh` (release/site/config/Adminbot) не активировался: exit 0, Adminbot не регрессировал.

Если нужно вернуть только DuckDNS-origin: убрать `VD_PUBLIC_ORIGINS` из env (или оставить только DuckDNS) и повторить
`update.sh --sha 9b3c627…` — Caddy перерендерится на один хост; сертификат нового домена останется, трафик на него
перестанет обслуживаться. Полный откат релиза: развернуть `b696776` тем же `update.sh` (релиз сохранён).
Возврат primary на DuckDNS (если потребуется): остановить API, `UPDATE settings SET value='https://vanilladream.duckdns.org' WHERE key='public_base_url'`, `PRAGMA wal_checkpoint(TRUNCATE)`, запустить API; сейчас не выполнялся.

## Замечания

- Дублирование: параллельный исполнитель запускал тот же деплой и переключил primary; оба запуска идемпотентны, финальное состояние согласовано. Следы: `/root/dns09-deploy.log`, `/tmp/dns09-prepare.sh`, `/tmp/dns09-verify.sh`, `/tmp/dns09-switch.sh`, `/tmp/verify.out`.
- Первый запуск использовал установленный 1.4.2 `update.sh` (staged-реэкек ещё не было); это не ошибка, но Caddy/DNS-часть применилась только вторым запуском. Рекомендация: при переходе с 1.4.2 сразу выполнять повторный запуск, если нужен новый Caddy-site.
- DNSHE, A-записи и primary-выбор моими командами не изменялись; `dnshe-renew` не активирован из-за отсутствия `renew.env`.
- Секретов в отчёте и логах нет.
