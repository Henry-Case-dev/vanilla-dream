# Runbook

Operations for Vanilla Dream Radio 2.2.1 (platform gateway, root provisioning
worker, isolated station runtimes, shared Icecast). Architecture and API
contracts are in [`PLATFORM.md`](PLATFORM.md), [`ARCHITECTURE.md`](ARCHITECTURE.md)
and [`PUBLIC_INTERFACES.md`](PUBLIC_INTERFACES.md).

## Units

| Unit | Role | Enabled |
| --- | --- | --- |
| `vanilla-dream-radio-api.service` | Platform gateway (`app.platform_main:app`) on 127.0.0.1:8100; unprivileged `vdradio`, `ProtectSystem=strict`, `NoNewPrivileges=yes` | yes |
| `vanilla-dream-radio-provision.service` | Root provisioning/lifecycle worker outside the gateway mount namespace; listens on `/run/vanilla-dream-radio/provision.sock` | yes |
| `vanilla-dream-radio-icecast.service` | Shared Icecast on 127.0.0.1:8101 | yes |
| `vanilla-dream-radio-station@<station_id>.service` | Isolated station backend (`app.main:app`) on its loopback port | enabled per station |
| `vanilla-dream-radio-liquidsoap@<station_id>.service` | Station encoder/engine, started when that station is on air | enabled per station |
| `vanilla-dream-radio-platform-recovery@<operation_id>.service` | Fixed root oneshot for owner global radio recovery; queued with `systemctl start --no-block`, independent of gateway/provision worker cgroup; writes durable status JSON only | template, not enabled |
| `vanilla-dream-radio.slice` | memory/CPU/IO limits for all radio units | — |
| `vanilla-dream-radio-dns-primary.service` | hidden DNS primary (BIND) on `192.255.209.205:53` | yes |
| `vanilla-dream-radio-dns-monitor.timer` | five-minute platform DNS/HTTPS/page/API/broadcast monitor (`python -B -m app.platform.dns_monitor`, same collector as manual check) | yes |
| `vanilla-dream-radio-dnshe-renew.timer` | daily DNSHE renewal check | yes |
| `vanilla-dream-radio-backup.service` / `.timer` | daily compact database backup (`deploy/backup_v2.py`, no music; root, `UMask=0077`) | timer yes |

The gateway has no effective sudo and cannot write `/etc`, accounts or systemd
units. The separate root `vanilla-dream-radio-provision.service` starts before
the gateway (`Before=vanilla-dream-radio-api.service`), runs with
`ProtectSystem=strict` and a minimal `ReadWritePaths` of exactly
`/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow`, `/etc/.pwd.lock`,
`/etc/vanilla-dream-radio`, `/etc/systemd/system`, `/srv/vanilla-dream-radio`
and `/run/vanilla-dream-radio`. `/var/lib/vanilla-dream-radio` is
`ReadOnlyPaths` (the worker can read the platform registry/secret but cannot
write it); `/opt/vanilla-dream-radio`, `/home` and `/root` stay read-only.
Account/group updates use the locked in-place writer in
`deploy/system_accounts.py` with backups under `/etc/vanilla-dream-radio`,
because shadow-utils temp/lock siblings cannot be created in this boundary. The
worker serves the local UNIX socket
`/run/vanilla-dream-radio/provision.sock` (directory `0750 root:vdradio`, socket
`0660 root:vdradio`). Requests are newline-delimited JSON with an HMAC-SHA256
token derived from the platform secret, accepted only from the root/`vdradio`
peer UIDs (`SO_PEERCRED`), limited to a fixed action allowlist and validated
station IDs/slug/ports/names; the worker calls the root-owned `vd-stationctl`
helper with fixed argv only (no shell, no arbitrary paths). The gateway's
`VD_PLATFORM_PROVISION_SOCKET` points to that socket; the command helper
fallback is only for isolated/local installations without a worker.

The legacy single-station `vanilla-dream-radio-liquidsoap.service` is removed
during 2.0.0 installation/migration. Each station has its own directory
`/srv/vanilla-dream-radio/stations/<station_id>/`, config directory
`/etc/vanilla-dream-radio/stations/<station_id>/`, Unix user/group
`vdradio-<station_id>` and Icecast mount `/s-<station_id>.mp3` with unique
source credentials. The platform registry is
`/var/lib/vanilla-dream-radio/platform.db`; each station keeps its own `app.db`.
Station backup archives live under
`/var/lib/vanilla-dream-radio/backups/`; infrastructure/pre-deploy backups under
`/var/backups/vanilla-dream-radio/`.

## Everyday operations

Most day-to-day actions are in the panel (`/admin/stations/<slug>/...` and the
unified settings `/admin/settings/{station,admins,platform}`; legacy
`/admin/platform` and `/admin/admins` redirect). There is no separate
«Управление» block in the sidebar: the main sections are Обзор, Медиатека,
Плейлисты, Расписание, Настройки; «Все станции» and «Создать радио» live in
the station switcher (`/admin/all-stations` remains a direct route). The
commands below are for diagnosis/recovery.

```bash
systemctl status vanilla-dream-radio-api vanilla-dream-radio-provision vanilla-dream-radio-icecast
systemctl status "vanilla-dream-radio-station@<station_id>" \
  "vanilla-dream-radio-liquidsoap@<station_id>"
journalctl -u vanilla-dream-radio-api -n 100 --no-pager
journalctl -u vanilla-dream-radio-provision -n 100 --no-pager
journalctl -u "vanilla-dream-radio-station@<station_id>" -n 100 --no-pager
journalctl -u "vanilla-dream-radio-liquidsoap@<station_id>" -n 100 --no-pager
curl -s http://127.0.0.1:8100/api/public/stations
curl -s http://127.0.0.1:8100/origins.json
curl -s http://127.0.0.1:8100/api/public/stations/<slug>/queue
```

Type the station id without shell wildcards. The gateway delegates lifecycle
and provisioning to the root provisioning worker over the authenticated socket;
`vd-stationctl` is invoked by the worker and can also be used by a root operator
for manual/recovery operations (not through a gateway sudo escalation):

```bash
sudo /usr/local/sbin/vd-stationctl start|stop|restart <station_id>
sudo /usr/local/sbin/vd-stationctl status <station_id>
sudo /usr/local/sbin/vd-stationctl start|stop|restart|status engine <station_id>
sudo /usr/local/sbin/vd-stationctl provision <station_id> <slug> <port> <name>
sudo /usr/local/sbin/vd-stationctl deprovision <station_id>
sudo /usr/local/sbin/vd-stationctl fix-ownership <station_id>
sudo /usr/local/sbin/vd-stationctl sync-icecast
```

`stop` marks `desired_state=stopped` before stopping only the station encoder
so management stays available and the scheduler cannot auto-start it in flight;
`start`/`restart` set desired playing and clear stale recovery/error/bitrate-
restart flags, restoring the prior state if the unit action fails. Product
start/stop from the UI use the legacy station aliases
`POST /api/admin/stations/<slug>/station/start|stop` (and direct API calls
with `operation_id`/`Idempotency-Key`/`X-Operation-Id` may use
`.../start|stop`): the gateway proxies them to the station backend
`/api/admin/station/start|stop`, which records `playback_operations`, returns
the operation correlation fields (`operation_id`, `phase`,
`active_operation`, `last_operation`, `sync`) and drives the engine through
the internal lifecycle endpoint → worker, synchronizing platform desired/
observed state. The gateway still checks session/CSRF/ACL, rejects maintenance
`start` before side effects and pushes effective settings before `start`; if
that pre-apply fails, a successful `start` retries the saved effective
settings after the station started (`attempts=8`, `0.4 s` delay) before
answering, and a failed start never triggers the retry. An already-playing
station with pending bitrate `restart_required` runs one correlated
`restart_engine` for only that station inside the start operation and keeps
the pending flag until that restart succeeds; a stopped station performs an
ordinary start. Product `stop` converges station desired state/current playback/queue and
deferred purge; if the station backend is unreachable, `stop` falls back to
the worker stop and station-local finalizer
`/api/internal/platform/station-stop` (reporting `station_state_sync`/
`station_state_synced` honestly), while an unreachable `start` returns honest
502 `station_unavailable`. A reachable station backend's error response is
relayed unchanged. Non-operation primary `/stop`/`/start` calls keep the worker
stop + finalizer path. Product start/stop remain available to assigned admins
and legacy aliases, but engine/service restart is owner-only (an ordinary
admin receives 403 on `/restart`, `/station/restart` and any proxied station
restart alias). Deleting a
station through the gateway stops and removes its backend, engine, isolated
files/config and mount. Never pass arbitrary systemctl arguments or paths
through `vd-stationctl`; it validates `st_<hex>` ids, ports 8201–8999 and fixed
unit names. The gateway itself cannot invoke sudo (`NoNewPrivileges=yes`);
`vd-stationctl` is executed by the root provisioning worker or by a root
operator. In platform mode the station backend does not call mutating
`systemctl`; its engine paths go through the gateway internal lifecycle
endpoint (`POST /api/internal/platform/engine/lifecycle`,
`start_engine|stop_engine|restart_engine`, per-station HMAC token) to the root
worker, which serializes mutations and refuses `start_engine`/`restart_engine`
with `station_stopped` unless the station DB is `desired_state=playing` and
not `_stopping=1`, and with `maintenance_active` while platform maintenance is
active. Platform/station `desired_state` stay synchronized;
readiness requires Liquidsoap socket, queue ACK, mount and real audio, and a
failed launch is reported as an error instead of an endless «Запуск».

### Owner technical services, maintenance and global recovery

The owner bottom-right «Движок/Службы» controls and «Настройки → Платформа →
Службы» use owner-only platform APIs (ordinary station admins never see or
call them):

- `POST /api/platform/stations/<station_id>/services/<start|stop|restart>`
  (owner + CSRF). `stop` puts the selected station into durable maintenance,
  stops only that station's engine and backend, preserves its desired intent
  and exposes `maintenance`/`maintenance_state` (public/admin status becomes
  `off`, not a false on-air). `start`/`restart` are the explicit owner exit:
  desired `playing` restores the broadcast path; desired `stopped` starts only
  the management backend and never turns on the air engine. Every product
  start/resume path — `start`/`station/start`, playlist `play`/`restart` and
  their proxied aliases — returns 409 `maintenance_active` during maintenance
  before touching the station DB/queue; product `stop` stays available. A
  failed engine start rolls the station backend's `desired_state`/lifecycle
  flags back to the previous intent, so it cannot leave a stale playing
  intent for later auto-start. Operations are recorded in
  `platform_operations` and failures
  return a sanitized diagnostic `error_id`/`operation_id`/`correlation_id`.
- `POST /api/platform/services/radio/restart` (owner + CSRF) returns 202 with
  an `operation_id` and `affected_stations` before any destructive step; a
  duplicate while active returns the existing operation (`reused:true`). The
  executor is the fixed root oneshot
  `vanilla-dream-radio-platform-recovery@<operation_id>.service`
  (`deploy/platform_recovery.py`), queued by the root provision worker via
  `platform_restart` and `systemctl start --no-block`. It restarts only
  `vanilla-dream-radio-provision.service`, shared Icecast and the gateway, then
  starts station backends and only non-empty, non-maintenance stations with
  desired intent `playing`; before starting each backend and its Liquidsoap
  unit it re-reads the current platform station row, so stations stopped,
  put into maintenance or deleted while the operation was queued/running stay
  off air. It does not touch Adminbot, Caddy, BIND/DNSHE, the OS or unrelated
  services. `GET /api/platform/services/operations/<operation_id>` (owner)
  returns durable `queued|running|completed|failed`, `current_step`,
  timestamps, `error_id`/`error` and per-station results;
  `GET /api/platform/services` includes the latest `platform_operation` plus
  maintenance fields. Status is stored in `platform_operations` and atomic
  JSON files under `/var/lib/vanilla-dream-radio/operations/`
  (root:vdradio 0640) with `updated_at`/`heartbeat_at` refreshed on every
  stage and during gateway/service waits while the executor is alive,
  reconciled after a gateway restart. If the dispatch never happened or the
  oneshot never wrote a status file, the gateway re-queues the same
  `operation_id` after a 30 s grace interval (max 3 attempts) and then marks
  the operation `failed` with a sanitized `error_id` instead of leaving it
  active forever; a duplicate owner request cannot start a second parallel
  recovery. The systemd unit has `TimeoutStartSec=240` and `TimeoutStopSec=30`,
  so a hung/killed oneshot is gone before the gateway heartbeat timeout
  (`VD_PLATFORM_OPERATION_STALE_TIMEOUT`, default 300 s); a `running` status
  file with a stale heartbeat/mtime is marked `failed`
  (`platform_recovery_status_timeout`, sanitized `error_id`), unblocking a new
  owner request. Fresh running status files and terminal operations are not
  changed.

Diagnostics:

```bash
systemctl status "vanilla-dream-radio-platform-recovery@<operation_id>.service"
journalctl -u "vanilla-dream-radio-platform-recovery@<operation_id>.service" -n 200 --no-pager
sudo ls -l /var/lib/vanilla-dream-radio/operations/
sudo journalctl -u vanilla-dream-radio-api -u vanilla-dream-radio-provision -n 200 --no-pager
curl -s http://127.0.0.1:8100/api/public/stations
```

**Emergency path only if the gateway itself is completely unreachable**
(owner on the VPS over SSH, narrow fixed commands; never use web UI/API
expectations while the gateway process is down). This path is equivalent to
the owner UI recovery, not a replacement for it:

```bash
# 1. Check only radio units (never restart Adminbot/Caddy/BIND/OS):
systemctl status vanilla-dream-radio-api vanilla-dream-radio-provision vanilla-dream-radio-icecast
systemctl restart vanilla-dream-radio-provision.service
systemctl restart vanilla-dream-radio-icecast.service
systemctl restart vanilla-dream-radio-api.service
# 2. Restore only the intended station services; do not start Liquidsoap for
#    stopped/empty/maintenance stations:
sudo /usr/local/sbin/vd-stationctl status <station_id>
sudo /usr/local/sbin/vd-stationctl start <station_id>   # desired playing only
sudo /usr/local/sbin/vd-stationctl start station <station_id>  # stopped station management only
# 3. Or queue the same fixed global recovery unit for an already-recorded op:
sudo /usr/local/sbin/vd-stationctl platform-recovery <op_id>
```

If `vd-stationctl start <station_id>` is used for a normally stopped station,
prefer `start station <station_id>` (backend only). Do not edit platform or
station SQLite databases manually; use the owner API/UI or these fixed units.

### Pending playlist switch cancellation

If a playlist switch is waiting for the current track (`mode: next`), the
owner/assigned admin can cancel only that pending switch without stopping or
touching current playback:

`POST /api/admin/stations/<slug>/station/pending-source/cancel` with
`{expected_revision?: number|string, playlist_id?: string}` (session + CSRF +
station ACL). Success returns `{cancelled:true, state, station,
engine_synced, application, state_revision, applied_revision}`; missing pending
returns `{cancelled:false, state}`; a stale revision or different target
playlist returns 409 `stale_state` with the current `state` (refresh and
retry). The station backend endpoint is `/api/admin/station/pending-source/cancel`.

### Root provisioning worker and socket diagnostics

```bash
systemctl status vanilla-dream-radio-provision.service
journalctl -u vanilla-dream-radio-provision.service -n 100 --no-pager
stat -c '%a %U:%G %n' /run/vanilla-dream-radio /run/vanilla-dream-radio/provision.sock
ss -xl | grep provision.sock
systemctl restart vanilla-dream-radio-provision.service
```

The socket is recreated by the worker on start; wait until
`provision.sock` exists again. Restarting the worker does not restart stations or
Icecast; the gateway reconnects. Do not change socket/directory permissions to
world-accessible values and do not print the HMAC token or platform secret.
Worker/gateway logs contain sanitized single-line events (`correlation_id`,
`action`, `station_id`, `code`, `stage`, `rc`, `errno`) and never raw secrets or
raw stderr. The fixed worker action `platform_restart` accepts only a validated
`op_<16 hex>` id and queues the recovery template with `systemctl start
--no-block`; it never accepts arbitrary units, paths or shell arguments. If
the socket is missing, check the worker unit journal; if the
worker reports a read-only error (`EROFS`) or `unavailable`, verify the unit's
`ReadWritePaths`/mount namespace and `/etc`/station paths rather than running
`vd-stationctl` from inside the gateway sandbox. On isolated/local hosts without
a worker, set `VD_PLATFORM_RUNTIME_COMMAND` to the CLI helper (tests only); in
production configure `VD_PLATFORM_PROVISION_SOCKET` (default deployed value
`/run/vanilla-dream-radio/provision.sock`).

### The panel says "ошибка" or "восстановление соединения"

```bash
# Gateway reachable? zero stations is a normal answer.
curl -s http://127.0.0.1:8100/api/public/stations
# Resolved origin roles (primary/reserve/allowlist).
curl -s http://127.0.0.1:8100/origins.json
# Provisioning worker and authenticated socket state.
systemctl status vanilla-dream-radio-provision.service
stat -c '%a %U:%G %n' /run/vanilla-dream-radio/provision.sock
# Per-station backend health on its allocated loopback port:
cat /srv/vanilla-dream-radio/stations/<station_id>/station.json
curl -s http://127.0.0.1:<port>/api/internal/health
# Is this station's exact mount present?
curl -s http://127.0.0.1:8101/status-json.xsl | head -c 600
sudo -u "vdradio-<station_id>" \
  liquidsoap --check /etc/vanilla-dream-radio/stations/<station_id>/liquidsoap.liq
sudo /usr/local/sbin/vd-stationctl restart <station_id>
```

Only the affected station's engine/backend is restarted; other stations and
shared Icecast stay running. Check the exact mount `/s-<station_id>.mp3` — do
not infer health from another station's mount. For lifecycle failures inspect
the sanitized admin/API response fields `error_id`/`correlation_id` (never raw
stderr/secrets) and correlate them with `journalctl -u
vanilla-dream-radio-api` and `journalctl -u vanilla-dream-radio-provision`;
station status exposes `last_error`/`last_error_id`/`last_error_correlation_id`.
The public player intentionally shows «Эфир временно недоступен» for technical
engine faults while keeping the station identity; the admin panel keeps the
actionable diagnostic details.

### Change the bitrate / defaults

Owner panel → «Настройки» → вкладка «Платформа» (`/admin/settings/platform`):
platform defaults for bitrate, schedule timezone and default transition.
Changing a default applies only to stations inheriting that field and reports
which active stations need an engine restart. A station override lives in the
«Станция» tab (`/admin/stations/<slug>/settings` or `/admin/settings/station`);
clearing an override returns the station to the platform default. Effective settings are
pushed to the station backend; a bitrate change rewrites only that station's
`encoder.liq` and restarts only its engine (on start/restart or lifecycle
action), briefly reconnecting that station's stream. Active playlist, shuffle
and repeat are not reset.

If a station was temporarily unavailable during a push, retry applying the
already-saved settings after it recovers without editing values again:

- Assigned station admin/owner: `POST /api/admin/stations/<slug>/config/apply`
  (session + CSRF). It re-pushes that station only; a playing station whose
  bitrate needs a restart is restarted only for that station
  (`restarted:true`), while a stopped station is never started. Failures return
  `ok:false` with `runtime_apply.error`/`error_id`; maintenance returns 409
  `maintenance_active` if an engine action would be required.
- Owner only: `POST /api/platform/effective-settings/apply` (owner + CSRF)
  re-pushes current effective defaults/overrides/ANU to all ready stations
  without changing stored values or restarting broadcasts, returning
  `apply_results`/`applied_stations`/`failed`/`restart_stations` for the UI
  retry. `restart_stations` still need a per-station start/restart or the
  admin `config/apply` path.

Programming mutations (`mode`, `override`, `schedule`, `rotation`, playlist
play/restart and playlist edits) require the current `state_revision` from
`GET .../station/state`, `GET .../schedule` or `GET .../rotation`; missing
revision returns 422 `state_revision_required`, stale/other revision returns
409 `stale_state` with the current state — refresh the form and retry. While a
playback operation is active in `preparing_queue`/`recovering`, a recorded
engine sync failure is reported as `application:"pending"` without a terminal
`error`; `application:"error"` with `error:"engine_sync_failed"` is reserved for
a terminal failed operation (or a proven failure with no active operation).

### Аккаунты, ошибки запуска и нижняя панель (2.1.4)

«Заблокировать доступ» сохраняет роль, `can_create` и назначения станций, но
удаляет сессии и отзывает ожидающие reset-ссылки; «Разблокировать доступ»
требует нового входа (старые сессии/reset-токены не восстанавливаются);
«Удалить аккаунт» освобождает логин и удаляет credentials/сессии/reset/назначения/
idempotency-ключи, сохраняя аудит и историю принятых приглашений и не затрагивая
станции, музыку, плейлисты и эфир. Последний активный владелец защищён (409
`last_owner`), при незавершённом создании станции удаление отвечает 409
`account_busy`; существующие `revoked_at`-аккаунты остаются заблокированными
без автоудаления. Аудит: `account.block`, `account.unblock`, `account.delete`
(без credentials).

Команды эфира коррелируются durable-таблицей `playback_operations` в
станционной БД (`operation_id`, фазы `accepted`/`executing`/`preparing_queue`/
`recovering`/`confirmed`/`failed`/`unknown`, `active_operation`/`last_operation`/
`sync` в `/station/state` и `/station/status`). Холодный старт с ещё не готовым
сокетом Liquidsoap — `preparing_queue`, не окончательная ошибка; потерянный
ответ/таймаут — `unknown` с последующей сверкой. Пока активная операция
находится в `preparing_queue`/`recovering`/`unknown` и `desired=playing`,
станция отдаёт неокончательное состояние (`starting` с причиной `recovering`
или `engine_starting`), а не `error/engine_sync_failed|engine_unavailable|
playback_stalled`; окончательный `error` появляется только после `failed`.
Смена фазы операции инкрементирует `state_revision` (SSE/список станций видят
переход без ожидания опроса). Повторный выбор уже активного исправного
источника (`already_active`) возвращает собственную подтверждённую no-op
операцию с `operation_id` этого запроса, исходом `already_active`,
`engine_synced:false` и `application:"already_active"`, не подставляя фазу или
ошибку прошлой операции. При диагностике смотрите последнюю операцию в
`/station/state` и `/station/status`; сырые stderr/пути/исключения остаются в
journal-логах, а API/UI показывают короткую безопасную причину и
`error_id`/`correlation_id`. Нижняя панель центрирует блок управления
независимо от роли/трека/статуса, owner-техблок виден только владельцу, а
единственная кнопка «Публичный плеер» находится в заголовке «Обзора» и ведёт на
канонический `/<slug>/` текущей станции.

### Админ-панель: навигация и настройки

Боковое меню содержит разделы Обзор, Медиатека, Плейлисты, Расписание,
Настройки; отдельного блока «Управление» и пункта «Все станции» нет. Список
плейлистов и блок аккаунта сохранены. Переключатель станций показывает
доступные станции с логотипами и статусами, поиск (при большом числе станций),
прокрутку, длинные имена и мобильную компоновку, а также действия «Все станции»
(`/admin/all-stations`) и «Создать радио» (при праве `can_create`).

Настройки объединены в одну страницу с горизонтальными вкладками: «Станция» (в
том числе `/admin/stations/<slug>/settings`), «Администраторы» (владелец) и
«Платформа» (владелец), маршруты `/admin/settings/station|admins|platform`;
`/admin/settings` открывает подходящую вкладку, старые `/admin/admins` и
`/admin/platform/*` перенаправляют. Обычный администратор видит только
«Станция»; серверный ACL, защита несохранённых изменений, прямые ссылки,
обновление страницы и история браузера работают. При отсутствии станций
владелец может открыть глобальные вкладки, а вкладка «Станция» показывает
пустое состояние с действием создания (если разрешено).

### Stations, slugs, visibility and deletion

- Create via the station switcher («Создать радио»), on «Все станции»
  (`/admin/all-stations`) or `POST /api/admin/stations` (owner or admin with
  `can_create`). The new station
  is empty and stopped; inherit defaults does not copy music or auto-start.
  Creation is a durable short-transaction lifecycle: the gateway reserves the
  station row (`provision_state=pending`, fence, port, slug/ACL/idempotency, disk
  claim) and runs the provisioning worker `provision` + `start_backend` (never
  the engine), waits for `/api/internal/platform/health` readiness, pushes
  effective settings, then atomically publishes `ready`. Pending/failed rows are
  hidden from public and admin catalogs. In production the gateway calls the
  root worker over the HMAC-authenticated UNIX socket, which validates the
  request and runs `vd-stationctl provision` (Unix user, dirs `2770`, config,
  Liquidsoap script, per-mount Icecast credentials, SIGHUP reload of shared
  Icecast). A failure compensates by stopping/deprovisioning/removing only the
  new station; if cleanup is not confirmed the row remains `failed` (hidden,
  repairable) and is retried on the next request/startup. Responses include
  compact `error_id`/`correlation_id`; check the sanitized gateway/worker
  journals with that correlation id for diagnosis. Existing stations are not
  touched. If creation returns `station_provision_failed`/`station_start_failed`/
  `station_health_failed`/`station_effective_settings_failed`, first verify the
  worker/socket status and retry after the worker is healthy; do not edit
  registry rows by hand.
- Public/admin URLs use the editable slug (`/<slug>/`, `/admin/stations/<slug>/`).
  Changing it in station settings atomically updates routing/links after
  confirmation; old copies stop working immediately (404, no redirect). The
  immutable station id, mount, files and DB do not change. Slugs are never
  automatically reused as aliases; assigning a freed slug is an explicit save.
- "Скрыть" removes a station from `/api/public/stations` and the common player
  list; its direct player/stream/API links still work. Hiding is not a privacy
  boundary. Stopped stations remain visible with stopped status.
- Delete is owner-only. Preview (`delete-preview`) shows active tracks
  (`tracks`/`active_tracks` without pending-delete rows), separate
  `pending_delete_tracks`/`pending_delete_bytes`, real occupied
  `music_bytes`/`cover_bytes`/`db_bytes`/`total_bytes`, preserved gateway
  backups (`backup_bytes`/`backup_files`) and required exact station name;
  unreadable measurements are reported as `null`, not `0`. `DELETE` with
  matching `confirm_name` validates the fresh station (optional
  `station_id`/`revision`), rejects a running backup (`409 backup_in_progress`),
  marks it deleting, stops/removes only its services, mount, ledger claims,
  files and config through the provisioning worker, then removes registry/ACL
  rows; agreed backups, slug history and audit remain. A cleanup failure is
  never swallowed: the hidden tombstone keeps `deleting=1`,
  `deleting_error_id` and `last_lifecycle_error`; the API returns
  `delete_incomplete` with `error_id`/`correlation_id`/`stage` and
  `repairable:true`. A tombstone `delete-preview` returns
  `deleting:true`/`delete_status:"incomplete"`/`can_retry:true`. Retry the same
  owner `DELETE` with the exact `confirm_name` (the route resolves the tombstone
  by slug even though it is hidden) or let gateway startup recovery retry; keep
  the tombstone hidden and do not clear `deleting`/`deleting_error_id` by hand.
  Data is not removed before cleanup is confirmed. Interrupted creation cleanup
  is resumed on startup (`recover_pending_creations`) and failed creations
  remain hidden/repairable. No automatic full backup is created; offer the
  owner a manual `full` backup/download first if needed. Deleting the last/first
  station leaves the platform and other stations working.
- Product stop (`POST /api/admin/stations/<slug>/station/stop`, and primary
  `/stop` when operation-aware via `operation_id`/`Idempotency-Key`) proxies to
  the station backend `/api/admin/station/stop`, where the playback operation
  calls the internal engine lifecycle → worker and converges
  `desired_state=stopped`, closes current playback and finishes deferred track
  deletions; the operation response/state expose `operation_id`/`phase`/
  `last_operation`. If the station backend is unreachable, the gateway falls
  back to the worker stop + local finalizer and reports `station_state_sync`/
  `station_state_synced` honestly; a direct non-operation
  `POST /api/admin/stations/<slug>/stop` also uses the worker stop + finalizer.
  A station backend that answers with an error is returned unchanged, and an
  unreachable start returns 502 `station_unavailable`. If the backend was
  unreachable, its next startup reconciles stale stopped playback and pending
  deletions.
- Public queue read: `GET /api/public/stations/<slug>/queue` returns planned
  future positions (`queue_revision`, `server_time`, `stopped`, `items`) and
  excludes the current track. It is read-only: never refills/rebuilds/shuffles
  the queue, advances history or consumes QRNG. A stopped station returns
  `stopped:true` and no items. Use it to diagnose the player's Queue tab; the
  canonical route is station-scoped and cached `no-store`.

### Icecast, per-mount credentials and SIGHUP

Shared Icecast serves `/s-<station_id>.mp3`; every station has its own mount
username/password rendered from its root-owned station env. The global Icecast
source password is an operator-only fallback for unlisted mounts and is never
copied into station env or Liquidsoap config. On `refresh`/update legacy stations
still carrying the old shared credentials are rotated automatically; mount
changes rewrite the config (owned `root:vdradio`, mode `0640`) and send
`SIGHUP` to the active shared Icecast without restarting it or interrupting
other streams. Update always sends `SIGHUP` after applying the rendered Icecast
config and after per-station refresh; rollback also restarts the provisioning
worker if it was active and reloads Icecast.

If a station's stream returns 401/auth errors or another mount is missing:
check the exact mount in `http://127.0.0.1:8101/status-json.xsl`, verify the
Icecast unit is active and the config is group-readable (`stat -c '%a %U:%G'
/etc/vanilla-dream-radio/icecast.xml` → `640 root:vdradio`), inspect
`journalctl -u vanilla-dream-radio-icecast`, and reload only via
`sudo systemctl kill -s HUP vanilla-dream-radio-icecast.service` or the worker
`sync_icecast` path. Restart only the affected station's encoder/backend
(`vd-stationctl restart <station_id>` or its unit) — never restart shared
Icecast or other stations for a normal station operation.

### Playlists and «Вся медиатека»

Each station has its own library and system playlist «Вся медиатека»: it always
contains every available track of that station, cannot be deleted, and tracks
cannot be added/removed from it — delete the file in that station's «Медиатека»
instead. Its own cover and shuffle/repeat settings are editable. To return from
a manual «В эфир» choice to the schedule/rotation/default source, use «Вернуться
к автоматическому». Playlist covers live in
`/srv/vanilla-dream-radio/stations/<station_id>/covers/playlists` and are
removed with their playlist; track covers are separate.

### Upload rejected: «Аудиофайл повреждён»

Uploads and file replacements are decoded with `ffmpeg`, not just tag-checked.
A file whose headers parse but whose audio does not decode is rejected with 422
`corrupt_audio`; a broken replacement never displaces the working file, and the
other files in a batch still import. If `ffmpeg` is missing the API answers 503
`audio_probe_unavailable` instead of accepting the file silently:

```bash
command -v ffmpeg && ffmpeg -version | head -1
ffmpeg -v error -xerror -i /srv/vanilla-dream-radio/stations/<station_id>/music/<file> \
  -f null -   # manual check
```

`VD_FFMPEG_PATH` overrides the binary path. Decodes are capped at two at a time
per station so uploads cannot starve the encoder.

State permissions: `/var/lib/vanilla-dream-radio` is `0750`; `platform.db`,
`platform.db-wal`, `platform.db-shm` and `platform.secret` are `0600`
(private platform gateway state/secrets). Station data directories
`/srv/vanilla-dream-radio/stations/<id>` are `2770` (setgid) owner
`vdradio-<id>`, group `vdradio`, and all station files including `app.db`,
`app.db-wal` and `app.db-shm` are `0660`, other=0. The station backend applies
these station modes (not the platform `0750`/`0600`) on every SQLite open; new
WAL/SHM sidecars inherit group `vdradio`/`0660` from the setgid directory and
`UMask=0007`. The gateway `vdradio` reads the station DB read-only through the
shared group for delete preview and backups without cross-station access:
reads use the shared private SQLite snapshot helper (`backend/app/sqlite_snapshot.py`,
copy DB + optional WAL into a private temp dir with stable source identity;
source files are never opened by SQLite, so no foreign `-wal`/`-shm` are
created), and partial/symlinked/rollback-journal states fail closed. The same
snapshot helper is used by update normalization, recovery, backup and
provision reads for `platform.db` and station DBs; unsafe sidecars stop the
operation with a clear error without creating files.
`deploy/update.sh` and idempotent `deploy/migrate_v2.py` re-normalize existing
ready station trees in place (chmod/chown only, no DB replacement or service
restart) so preview works without interrupting a broadcast; an unreadable
station DB still reports `null`/«Неизвестно», never `0`. Verify after a deploy:

```bash
stat -c '%a %U:%G %n' /var/lib/vanilla-dream-radio \
  /var/lib/vanilla-dream-radio/platform.db* /var/lib/vanilla-dream-radio/platform.secret \
  /srv/vanilla-dream-radio/stations /srv/vanilla-dream-radio/stations/* |
  tail -10
```

### Quantum shuffle and ANU

The platform gateway owns the shared QRNG chain: ANU (configured and reachable)
→ LfDR → local `SystemRandom`; there is no separate quantum mode and shuffle off
consumes no entropy. Keys are stored encrypted (global key in `platform.db`,
`platform.secret` supplies at-rest encryption; station own keys in the station
registry row) and are never returned to the browser, logs or public API. The
monthly ANU quota ledger is shared per key across global/own scopes; a failed
own key falls back to LfDR, not silently to the global key.

Owner panel → «Настройки» → «Платформа» (`/admin/settings/platform`)
sets/checks the global key (owner-only `/api/platform/anu` and
`/api/platform/anu/check`). The station «Станция» settings tab
(`/admin/stations/<slug>/settings`) chooses `inherit` or `own`, enters/checks a
station key (`/api/admin/stations/<slug>/anu/check`) and shows status/quota/
last source/error category only. Empty field on normal save keeps the saved key;
switching to `inherit` removes only the local override and keeps spent quota.
A QRNG outage never changes station state or interrupts playback. Never log or
paste the ANU key or raw QRNG bytes.

Status payload semantics (additive; `/api/platform/anu`, station
`config`/`effective.anu`, and station QRNG diagnostics):

- `key_status` is independent from source availability: `connected`,
  `not_configured`, `key_rejected` (401/403), or `unknown` (configured but not
  checked yet). Exhausted quota leaves the key configured/valid.
- `availability` / `source_availability` and per-source
  `sources.<anu|lfdr|local>.availability` + `label`: `active_connected`,
  `quota_exhausted`, `rate_limited`, `temporarily_unavailable`, `key_rejected`,
  `not_configured`, `unknown` (or `available` for local SystemRandom).
  Only ANU's exact/normalized monthly message `429 {"message":"Limit
  Exceeded"}` (or normalized Quota Exceeded/Monthly limit reached/Quota
  exhausted) means monthly `quota_exhausted`; transient `429 {"message":"Rate
  limit exceeded"}`/generic rate limit is `rate_limited` (bounded `Retry-After`
  backoff, no month-scoped error, never `anu_quota_exhausted` on validate/save);
  401/403 is `key_rejected`; network/timeout/server errors are
  `temporarily_unavailable`. Quota exhaustion is a neutral provider limit, not
  a generic app error.
- Station runtime platform-mode diagnostics (`GET /api/admin/settings/qrng`,
  effective-settings `qrng` response) use the gateway's authoritative
  diagnostics propagated in effective-settings pushes and QRNG fetch responses:
  actual fallback `last_used_source` (ANU/LfDR/SystemRandom), `availability`,
  `key_status`, per-source `sources`, and real key-scoped `quota`
  (`used`/`limit`/`remaining`/`fill_percent`/`reset_at`/`scope`). A gateway
  LfDR/SystemRandom fallback is never shown as ANU `active_connected`; once ANU
  succeeds again the diagnostics clear `last_error` and return
  `active_connected`.
- `quota` is key-scoped (`scope: "key"`, `scope_mode: global|inherit|own`,
  `per_station: false`, `shared`) with `used`, `limit`, `remaining`,
  `fill_ratio`, `fill_percent`, `month`, `period: "monthly"`,
  `period_timezone: "UTC"`, `period_start`, and `reset_at` (first day of the
  next UTC calendar month, computed from the clock). ANU's free plan is 100
  requests per calendar month.
- `last_used_source` + `last_used_source_label` and per-source states show the
  fallback actually used (ANU/LfDR/SystemRandom). Logo generation does not
  overwrite the music-shuffle last source.

Safe verification without spending provider quota: read `GET /api/platform/anu`
(or station `config` `effective.anu`) and inspect `quota.used`/`limit`/
`fill_percent`/`reset_at`, `key_status`, `availability`, `last_error`,
`sources`, and `last_used_source`. A read-only SQLite check of monthly usage is:

```bash
sudo -u vdradio sqlite3 'file:/var/lib/vanilla-dream-radio/platform.db?mode=ro' \
  "SELECT month, SUM(used), MAX(updated_at) FROM quota_ledger GROUP BY month ORDER BY month DESC;"
```

Do not repeatedly call `/api/platform/anu/check` or the provider endpoint to
diagnose quota exhaustion. While the local monthly ledger is exhausted the
gateway skips provider requests until the UTC month rolls over, then resumes
ANU automatically on the next operation without key reconnect or restart.
Transient rate limits/network errors use bounded backoff (honouring
`Retry-After`) with LfDR/SystemRandom fallback and recover automatically on the
next successful ANU fetch; successful fetches clear `last_error`.

### Queue, pass remainder and recovery

- `GET /api/admin/stations/<slug>/station/state` reports that station's desired
  vs actual state, unit/mount, engine instance, recovery pending/blocked and
  queue snapshot.
- `GET /api/admin/stations/<slug>/queue/remainder` is a read-only page of the
  unstarted actual pass; it never shuffles or consumes QRNG and does not change
  the queue.
- A present Icecast mount is not proof of sound. Technical silence and missing
  audio are reported as such.
- For a hung but active engine, the station backend reconciles the queue first.
  A controlled restart is bounded and only happens when reconciliation is
  ineffective; a station stopped by the owner or an empty source is not restarted.
  Other stations are unaffected.

### Switching sources (1.2.0)

- «В эфир» on a playlist = immediate switch in `playlist` mode; the menu has
  «После текущего трека» and «Начать сначала».
- The overview source block has two modes, `Плейлист` and `Автоматически`; the
  dropdown selects the permanent playlist. Switching modes never starts a stopped
  station.
- A temporary switch appears as a banner with «Завершить переключение» and
  disappears with the override, not with the next track.
- To recover from a stuck switch: check
  `GET /api/admin/stations/<slug>/station/state` (`mode`,
  `selected_playlist_id`, `effective_source`, `pending_source`), then use the UI
  actions or `POST .../station/pending-source/cancel` with `expected_revision`
  (and optional `playlist_id`); manual SQL edits are not required.

### Premium public player

`/` and `/<slug>/` render the full-screen public player: crossfading artwork/
background (or StationLogo/color fallback when a track has no cover), a
swipeable station deck (1:1 pointer drag, flick, arrows, keyboard, cancel/
commit, interruptible transitions, reduced motion) and a continuous bottom
sheet snapped collapsed/half/full. The sheet has four tabs: «Ссылки»,
«Очередь», «История», «О станции»; Queue uses the read-only public queue API,
Links shows primary/reserve direct links, and About shows station status,
source, bitrate and origin role. In full mode the sheet is a focus-trapped
dialog and the hero/header are inert; Escape collapses it. The public UI has one
`<audio>` per tab, keeps local volume/listening intent, and never controls the
server broadcast or queue. If metadata fails over to the reserve origin, the
Queue/History tabs use the same platform origin pool; audio keeps playing.
For a technical engine fault the player shows the calm «Эфир временно
недоступен» state (station name and links remain) instead of exposing
technical errors; intentionally stopped/empty stations keep their own state.

## Backups

There are two independent layers.

### User station backups (owner panel, off by default)

«Настройки» → «Платформа» → backups (`/admin/settings/platform`) or
`/api/platform/backups...` (owner-only). Default
policy: `auto_backups=false`, type `settings_data`, all stations, 24 h schedule,
retention keep 1 latest successful automatic copy. Enabling does not create an
archive immediately; the in-process scheduler runs only when enabled and due.
Types:

- `settings_data` — station SQLite (sanitized `_qrng*`/`_platform*` markers/
  sessions/old admin rows, checkpointed and rebuilt with `VACUUM`) and
  `station.json`, no audio/covers. Restoring keeps existing audio/covers and
  cannot recover deleted audio files.
- `full` — same plus that station's `music/**` and `covers/**` (can be large).

Before create/restore, `GET /api/platform/backups/estimate?station_id=|slug=&type=`
shows estimate/free/remaining/fits plus `floor_bytes`, `reserved_bytes` and
`available_bytes`; the shared persistent disk reservation ledger enforces the
floor (`VD_PLATFORM_DISK_RESERVE_BYTES`, default `VD_MIN_FREE_BYTES` = 3 GiB)
plus all active station/backup/restore/create claims, and the reserve is
rechecked before writing. `POST /api/platform/backups {station_id|slug, type}`
atomically reserves the estimate and returns 202 (507 `insufficient_disk` when
unavailable), then streams the archive in the background; the panel can cancel
(`POST .../{id}/cancel` or `DELETE .../{id}`), download
(`GET .../{id}/download`) and delete finished archives. Retention prunes only older successful automatic archives of the same
station/type after a new archive is verified; manual archives are never pruned
automatically. Failed/cancelled jobs clean staging and keep older successes.

Restore (`POST /api/platform/backups/{id}/restore {confirm:true}`) validates the
archive/manifest/type, SQLite `integrity_check`, slug collision, disk ledger
claims (temporary extract + final target, released in `finally`), stops only the
target station through the provisioning worker, swaps only its DB/files with
rollback, preserves the current ANU key, restores a deleted station with the same
id/slug, runs `fix-ownership` before service start (failure returns 502
`restore_ownership_failed` and rolls back), keeps a stopped station stopped
(management backend available) or restarts it if it was playing, pushes effective
settings and leaves all other stations/accounts untouched. Do not test restore
against production data without a verified archive; rehearse on an isolated copy.

### Infrastructure database backup (daily timer)

```bash
sudo systemctl start vanilla-dream-radio-backup.service
ls -la /var/backups/vanilla-dream-radio
```

`deploy/backup_v2.py` writes compact consistent SQLite online copies
`platform-<stamp>.db` and `station-<station_id>-<stamp>.db` (never music/covers),
checks `PRAGMA integrity_check`, sets `0600` (`UMask=0077`) and keeps the newest 7
per series. It never follows symlinks. Databases are read through the shared
private SQLite snapshot helper (copy DB + optional WAL into a private temp dir
with stable source-identity checks; source files are never opened by SQLite),
so no root-owned sidecars are created; incomplete/symlinked/journal sidecar
state fails the backup instead of producing a stale copy. If the service fails, fix
the reported state and rerun `systemctl start vanilla-dream-radio-backup.service`.
Source files for a manual database restore
are these copies; stop the affected service before replacing a DB, keep WAL/SHM
handling consistent (remove old `-wal`/`-shm` only after stopping), restore
ownership/mode (`0600 vdradio:vdradio` for platform DB/secret/WAL/SHM;
`2770` station-user:vdradio dirs and `0660` station-user:vdradio files
including station `app.db`/`-wal`/`-shm`, e.g. through `vd-stationctl
fix-ownership`/update normalization) and verify
`PRAGMA user_version` matches the release you start. Keep backup files `0600`;
delete temporary copies afterwards. Backups contain settings/provider keys, so
they are never public and are never committed.

Pre-deploy and pre-migration copies are stored under
`/var/backups/vanilla-dream-radio/pre-deploy/` (old `app-*.db` and compact
platform/station DBs) and `/var/backups/vanilla-dream-radio/pre-v2/` (legacy DB
copy before 1.5.1 → 2.0.0 migration), with migration manifests under
`/var/backups/vanilla-dream-radio/v2-migration/<stamp>/manifest.json`.

## Platform migration 1.5.1 → 2.0.0

`deploy/install.sh` and `deploy/update.sh` run `deploy/migrate_v2.py migrate`
automatically when `/var/lib/vanilla-dream-radio/app.db` exists (old
single-station layout). It is idempotent and refuses unsafe/ambiguous states.
Manual checks/rehearsal use the same script (never against live production until
the verified deploy plan):

```bash
sudo python3 deploy/migrate_v2.py check
sudo python3 deploy/migrate_v2.py migrate --dry-run
sudo python3 deploy/migrate_v2.py migrate [--manifest-path <path>]
sudo python3 deploy/migrate_v2.py rollback-manifest \
  /var/backups/vanilla-dream-radio/v2-migration/<stamp>/manifest.json
```

What migration does: validates the 1.5.1 DB (schema ≤ 6) and paths; takes a
consistent copy `pre-v2/app-<stamp>.db` and writes the manifest; creates
`platform.db`; moves old DB/music/covers/exports into
`stations/<station_id>/` without duplicating media; rewrites stored paths;
preserves tracks, playlists, queue/cycles/rotation/schedule, history,
`desired_state`, settings, origins and ANU key/quota (legacy quota file →
`quota_ledger`), and stores the validated effective primary origin as
`public_primary_url`; creates owner account `Henry-Case-dev` (or
`VD_PLATFORM_OWNER_USERNAME`) from the existing password hash/salt without
printing/resetting a password; invalidates old single-admin sessions; sets
platform defaults/global encrypted ANU key; chooses slug `vanilla-dream` and
station id/port (8201 or next free); renders station config/unit/mount.
`check` prints observable state; a second complete `migrate` reports
`already-migrated` without overwriting data.

Rollback of migration (`rollback-manifest`) restores old DB from the pre-v2 copy,
moves media back to legacy paths, moves `platform.db` aside in a timestamped
`rollback-*` directory and updates the manifest. It refuses if the platform DB
has post-migration accounts/stations/sessions/invitations/backups unless
`--force` is explicit after exporting required data. Deploy rollback calls it
automatically only when that deploy performed the migration; the platform DB is
preserved, not silently destroyed. DNS/BIND/DNSHE/timers, shared Icecast outside
the rendered station mount, Adminbot and unrelated services are not modified.

## Hidden DNS primary (BIND)

The station is authoritative for `vanilla-dream.cc.cd` through
`vanilla-dream-radio-dns-primary.service`, a separate BIND instance that listens
on `192.255.209.205:53` only; the distribution `named.service` stays disabled.
Application deploys never touch it: the primary unit is not in `DNS_UNITS`, and
no install/update script starts, reloads or reconfigures BIND.

```bash
systemctl status vanilla-dream-radio-dns-primary.service
named-checkconf -z /etc/bind/vanilla-dream/current/primary.conf
dig +short @192.255.209.205 vanilla-dream.cc.cd SOA
ss -lntup | grep ':53 '
journalctl -u vanilla-dream-radio-dns-primary.service -n 50 --no-pager
```

A zone or ACL change stages a new version directory and lets the install script
validate it, switch `current` and restart the unit. It keeps the previous version
and restores it automatically when the daemon does not come up or does not answer
the new SOA serial; an unchanged tree is a no-op. The TSIG include
(`keys/<name>.conf`, `0640 root:bind`) must be in the new version directory
first. The complete procedure is in [DNS and origin rollout](DNS.md).

```bash
sudo /opt/vanilla-dream-radio/current/deploy/dns/install_primary.sh \
  --stage /etc/bind/vanilla-dream/v4 ... --check-only
sudo /opt/vanilla-dream-radio/current/deploy/dns/install_primary.sh \
  --stage /etc/bind/vanilla-dream/v4 ...
```

The only copy of the TSIG secret, the DNSHE API credentials, the renewal
snapshot and `/etc/vanilla-dream-radio/env` (the `VD_DNS_*` monitor settings and
`VD_PUBLIC_ORIGINS`, needed to restore the DNS/HTTPS monitor) is the private
archive, never in Git. The current one is
`/home/node/.secrets/vanilla-dream-dns/vanilla-dream-dns-backup-20261214T152649Z.tar.gz`
(`0600`, with a `.sha256` next to it, alongside the existing
`dns-credentials.txt`). After a host loss, upload it and restore:

```bash
sudo /opt/vanilla-dream-radio/current/deploy/dns/install_primary.sh \
  --restore /root/dns-backup.tar.gz --restore-state
dig +short @<secondary> vanilla-dream.cc.cd SOA   # transfers still work
rm /root/dns-backup.tar.gz                         # do not leave it on the host
```

The `.sha256` next to the archive is required: without it the restore stops. The
archive is parsed strictly (regular files and directories only, known paths only)
and every manifest path is re-validated, so symlinks, `..`, absolute paths,
duplicates, foreign paths and files not covered by the manifest are refused
before any write. The manifest must cover the whole archive, including
`MANIFEST.txt`, the unit and every version; archives made before this rule are
history only. `--restore-state` runs after the configuration is active and writes
`renew.env`, `registration.json` and the radio env only when they are absent or
identical; symlinks, hard links or a differing live file stop it before any state
is written. Compare and merge it by hand, then re-run. `--check-only` never
touches state.

Refresh the archive with `deploy/dns/backup_primary.sh` from the checkout after
a zone, TSIG or renewal change and copy it off the workstation as well. The
script refuses to replace an existing archive or checksum without `--force`, and
refuses symlinked output paths; keep the `.tar.gz` and its `.sha256` together.

After a `bind9` package upgrade check that `named.service` stayed disabled and
that the hidden primary is active. The versioned configuration and the `current`
symlink are not part of the package.

### DNSHE domain renewal

`vanilla-dream-radio-dnshe-renew.timer` checks the free `vanilla-dream.cc.cd`
registration daily. The free renewal window opens 180 days before expiry;
`VD_DNSHE_FREE_WINDOW_DAYS` is optional (unset or not positive means 180) and
`VD_DNSHE_FREE_POLICY_UNTIL` is diagnostic only. A closed window (`422
renewal_not_yet_available`, `not_due`) is normal and is not an error. A normal
renewal of an active free domain inside the window is free; `renewal_price` and
`renewal_cost` are optional in the read responses. A non-zero price or charge in
a read response vetoes the POST; a `paid`/`402` answer to the renewal request is
sticky for that expiry until DNSHE shows a later term or an operator re-arms it
with `--resolve=retry-refused`.

```bash
systemctl list-timers 'vanilla-dream-radio-dnshe*'
systemctl status vanilla-dream-radio-dnshe-renew.service
sudo cat /var/lib/vanilla-dream-dns/registration.json   # status snapshot, no secrets
```

A `pending` marker means a POST whose answer was lost. The worker keeps reading
and never repeats the POST; confirm the term in the DNSHE cabinet and resolve it
explicitly. Root reads the root-only `renew.env`, the worker runs as `vdrenew`:

```bash
sudo systemd-run --unit=vd-dnshe-resolve --property=Type=oneshot --wait --collect \
  --uid=vdrenew \
  --property=EnvironmentFile=/etc/vanilla-dream-dns/renew.env \
  --property=WorkingDirectory=/opt/vanilla-dream-radio/current/backend \
  /opt/vanilla-dream-radio/venv/bin/python -B -m app.dnshe_renew \
  --resolve=renewed --expires="2027-06-12 00:00:00"
```

Replace the last line with the decision that matches the cabinet:

- `--resolve=renewed` — the read API already shows the later term.
- `--resolve=renewed --expires="<term>"` — the cabinet shows a later term but the
  API is stale; pass it exactly as shown (`YYYY-MM-DD HH:MM:SS`, in
  `VD_DNSHE_TIMEZONE`).
- `--resolve=renewed --charge-confirmed` — the renewal happened and nothing was
  charged.
- `--resolve=not-performed` — the old term is still in place and nothing was
  charged (refused while a possible charge is recorded).
- `--resolve=retry-refused` — re-arm a `paid` refusal after an explicit decision.

`pending` is required for `renewed`/`not-performed`; `--resolve=renewed
--charge-confirmed` also works after automatic reconciliation closed `pending`
but left `charge_unconfirmed` (an optional later `--expires` updates the term).
Otherwise the command changes nothing. If the timer currently holds
`registration.lock`, it exits non-zero; retry after it finishes.
`charge_unconfirmed: true` means the renewal is confirmed but the absence of a
charge is not: check the cabinet. It is a warning, not a failed renewal, and it
does not block the next period.

### Domain monitor with the platform

`vanilla-dream-radio-dns-monitor.timer` runs
`python -B -m app.platform.dns_monitor` every five minutes. It calls the same
platform collector as the owner's manual check (`POST
/api/platform/domains/check`): `/` SPA and `/api/public/stations` on the pinned
IPv4, plus the existing DNS/topology/certificate checks, never the removed
`/api/public/now-playing`/`/radio.mp3`. The snapshot reports DNS (`ok`/`mismatch`/`unconfigured`/`unknown`), HTTPS
connection/certificate, page and public API (`ok`/`http_error`/`invalid`/
`unavailable`/`unknown`) and aggregate broadcast state separately
(`no_stations`/`stopped`/`on_air`/`unavailable`/`degraded`). Zero stations is
normal (`no_stations`), and stopped or faulty stations do not mark the domain
itself unavailable; a page/API error is not reported as an HTTPS/certificate
error. Primary change requires a fresh confirmed check of DNS, HTTPS/
certificate, page and API; `DomainsCard` renders these statuses separately.
DNSHE/DuckDNS policy, renewal state and BIND are shared infrastructure and are
not duplicated per station.

## Deploy / rollback (2.2.1)

```bash
# from the developer machine
pwsh deploy/deploy.ps1

# directly on the host: always run the script of the release being deployed.
# The installed current/deploy/update.sh can be an older copy, so stage the
# commit first and use its own script; it re-execs the staged copy and refuses a
# staged SHA mismatch (install.sh verifies the staged identity the same way).
sudo git clone --no-checkout https://github.com/Henry-Case-dev/vanilla-dream.git \
  /opt/vanilla-dream-radio/releases/<sha>
sudo git -C /opt/vanilla-dream-radio/releases/<sha> checkout <sha>
sudo bash /opt/vanilla-dream-radio/releases/<sha>/deploy/update.sh \
  --sha <sha> --frontend /path/frontend.tar.gz
```

Fresh install (`deploy/install.sh --sha <commit> [--admin-password-file <path>]`)
creates the platform gateway, the root `vanilla-dream-radio-provision.service`
and socket, shared Icecast, `vd-stationctl` and zero stations (or migrates an
existing 1.5.1 installation). Updates stage `releases/<sha>` with their own
virtualenv in `venvs/<sha>`, verify the staged SHA/frontend artifact, snapshot
configuration (including the provision unit), write pre-deploy database backups
(`pre-deploy/app-*.db` plus compact `platform-*.db`/`station-*.db`), render and
validate units/Icecast XML, install and restart the provision worker and wait
for `/run/vanilla-dream-radio/provision.sock`, and switch only the gateway
coherently. The deploy runs migration if needed, refreshes per-station configs
(including per-mount credential rotation for legacy shared credentials), restarts
only active stations whose code/config/unit actually changed, always sends
Icecast `SIGHUP` after applying its config and again after station refresh, and
starts a migrated station backend (and engine only if it was active/desired
playing). Stopped stations and unrelated services stay untouched. On a failed
check `update.sh` restores previous release/virtualenv/frontend/configuration,
provision unit and Caddy site, restarts the provision worker if it was active and
reloads Icecast, restores a deploy-performed migration, and verifies gateway
health, station health/exact mount, Adminbot and Caddy on both configured
origins.

Before starting a previous release, `update.sh` reads that release's own
`SCHEMA_VERSION` (`releases/<old-sha>/backend/app/db.py`) and the actual
`PRAGMA user_version` of `/var/lib/vanilla-dream-radio/app.db` when that legacy
path exists/is applicable; rollback is allowed only when they match (or no
database exists yet). A migration rollback moves the station DB back to that
legacy path and restores the pre-migration DB copy; a deploy-performed migration
rolls back only if the platform DB has no post-migration data. The database is
not otherwise rolled back automatically; additive migrations mean new uploads
and edits survive.

### Caddy and both origins

Caddy is the only public listener; the radio site is rendered from the verified
release by `deploy/caddy/site.sh` into
`/etc/caddy/sites/vanilla-dream.caddy` (shared `/etc/caddy/Caddyfile` and
Adminbot's site are read-only inputs). It routes `/api/*`, `/origins.json` and
`/<slug>/radio.{mp3,m3u,pls}` to the gateway `127.0.0.1:8100`, serves SPA static
assets with fallback, returns 404 for `/api/internal/*`, `/internal/*`, legacy
`/radio.{mp3,m3u,pls}` and any other audio extension, and keeps plain HTTP
canonical public stream/API routes for players that require HTTP while other
HTTP paths redirect to HTTPS. Both `https://vanilla-dream.cc.cd` (primary) and
`https://vanilladream.duckdns.org` (reserve) serve the same canonical layout;
origin roles come from the platform resolver and allowlist, not from host order
or health. `GET /origins.json` returns the resolved primary/reserve/allowlist
bootstrap; an owner can change the primary within the allowlist via
`/api/platform/domains/primary` (roles are shown in «Настройки» →
«Платформа» Domains), which persists the preference and pushes effective
settings to stations.

Any Caddy change (including deploy) validates, reloads and then verifies
Adminbot health (`http://127.0.0.1:8000/healthz`) and radio HTTPS endpoints on
all configured hosts (gateway `/api/public/stations`, `/origins.json`, legacy
root 404s, internal API 404, canonical M3U/PLS/stream assets). On failure only
`/etc/caddy/sites/vanilla-dream.caddy` is restored (or removed if it was absent)
and revalidated/reloaded; shared files and Adminbot are never restored or
mutated. Verify Adminbot after any rollback.

### Application tree permissions

`/opt/vanilla-dream-radio` is code, not user data. It is `root:root 0755` and the
service user (`vdradio`) can read but never write it. The same policy covers the
release checkouts, the per-release virtualenvs and the built frontend:

| Path | Owner | Mode | Why |
| --- | --- | --- | --- |
| `/opt/vanilla-dream-radio` | `root:root` | `0755` | the service and Caddy must traverse it, nobody may replace `current` |
| `/opt/vanilla-dream-radio/current` | `root:root` | symlink | points at the active `releases/<sha>`; the link lives in a root-owned directory |
| `/opt/vanilla-dream-radio/releases/<sha>` | `root:root` | dirs `0755`, files `0644` | immutable source; `vdradio` reads and executes it |
| `/opt/vanilla-dream-radio/venvs/<sha>` | `root:root` | dirs `0755`, executables keep `x` | virtualenv used by the units; entry points must stay executable |
| `/opt/vanilla-dream-radio/frontend-dist` | `root:root` | dirs `0755`, files `0644` | Caddy serves it as an unprivileged user |

Executable bits are preserved, so the venv keeps working; only group/other write
bits are removed and read/traverse bits are added (`a+rX,go-w`). No recursive
`chmod -R 777`/`chmod -R 755` is used: the latter would strip the virtualenv
executables.

`deploy/update.sh` applies this policy at the start of every deploy and again to
the new frontend build and virtualenv, so it also repairs an inherited
world-writable installation. `deploy/install.sh` applies the same policy. The
frontend artifact is extracted with `--no-same-permissions` because a build made
on Windows records every entry as `0777`/`0666` and GNU tar, when run as root,
would otherwise restore those modes.

To repair an existing installation without deploying a new release, run the
newly staged release's script (an older `/opt/.../current` still lacks the flag):

```bash
sudo bash /opt/vanilla-dream-radio/releases/<sha>/deploy/update.sh --fix-permissions
```

It is idempotent, does not touch `/etc`, the database, music or backups, does not
restart any service and exits after normalizing the tree. Verify:

```bash
stat -c '%a %U:%G %n' /opt/vanilla-dream-radio \
  /opt/vanilla-dream-radio/releases /opt/vanilla-dream-radio/frontend-dist
# expect 755 root:root for all three
find /opt/vanilla-dream-radio/releases /opt/vanilla-dream-radio/frontend-dist \
  -perm /022 -print -quit   # must print nothing
```

### Rollback refused: the previous release does not match the database schema

`update.sh` never starts a release that cannot handle the actual schema. If the
failed release already migrated the database (`PRAGMA user_version` grew), the
automatic rollback stops the API, then refuses to continue and prints:

```text
ERROR: rollback refused: incompatible: previous release expects schema 6 but database is 7
ERROR: previous release was not started; the API stays stopped
ERROR: forward-fix by deploying a compatible release, or restore the database
ERROR: from the pre-deploy backup explicitly (see docs/RUNBOOK.md)
ERROR: pre-deploy database backup: /var/backups/vanilla-dream-radio/pre-deploy/app-<stamp>.db
ERROR: configuration snapshot kept at: /opt/vanilla-dream-radio/.config-backup.<random>
```

Nothing is switched back: `current`, the units and the configuration stay at the
failed release (the only release that matches the migrated database), the API is
stopped and the command exits non-zero. Decide explicitly — this choice is never
automatic:

1. **Forward-fix (preferred).** Fix the defect and deploy a commit whose
   `SCHEMA_VERSION` is equal to or newer than the database. Migrations are
   additive and idempotent, so the corrected release starts on the already
   migrated database; the data written by the failed release is kept.
2. **Roll the database back — only if data written after the pre-deploy backup
   can be discarded.** The backup was taken before the migration, so it has the
   old schema and the old data:
   ```bash
   systemctl stop vanilla-dream-radio-api.service
   sudo -u vdradio cp /var/backups/vanilla-dream-radio/pre-deploy/app-<stamp>.db \
     /var/lib/vanilla-dream-radio/app.db
   rm -f /var/lib/vanilla-dream-radio/app.db-wal /var/lib/vanilla-dream-radio/app.db-shm
   chown vdradio:vdradio /var/lib/vanilla-dream-radio/app.db
   chmod 0600 /var/lib/vanilla-dream-radio/app.db
   # must print the SCHEMA_VERSION of the release you are about to start:
   sudo -u vdradio /opt/vanilla-dream-radio/venv/bin/python -c \
     "import sqlite3;print(sqlite3.connect('file:/var/lib/vanilla-dream-radio/app.db?mode=ro',uri=True).execute('PRAGMA user_version').fetchone()[0])"
   ```
   Then point `current`/`venv` at the old release (below), start the API and
   verify it. The configuration snapshot named in the error message holds the
   previous units, `env`, `liquidsoap.liq`, sudoers, logrotate and tmpfiles.
3. A database older than the previous release, a missing or unparsable
   `backend/app/db.py` in the previous release, an unreadable database, or a
   missing previous release directory are refused as well: compatibility is not
   proven, so the gate fails closed and the operator decides.

For a 1.5.1 → 2.0.0 rollback, also ensure the deploy-performed migration was
reverted with its manifest (the script does this automatically when applicable;
see “Platform migration” above). Never restore `platform.db` or a station DB over
live data without explicit export/confirmation.

Manual rollback to a previous release:

```bash
# check the target release against the live schema first (both must print the same N):
grep -m1 '^SCHEMA_VERSION' /opt/vanilla-dream-radio/releases/<old-sha>/backend/app/db.py
sudo -u vdradio /opt/vanilla-dream-radio/venv/bin/python -c \
  "import sqlite3;print(sqlite3.connect('file:/var/lib/vanilla-dream-radio/app.db?mode=ro',uri=True).execute('PRAGMA user_version').fetchone()[0])"

sudo ln -sfn /opt/vanilla-dream-radio/releases/<old-sha> /opt/vanilla-dream-radio/current.tmp
sudo mv -Tf /opt/vanilla-dream-radio/current.tmp /opt/vanilla-dream-radio/current
# only for a release that has its own venv directory:
sudo ln -sfn /opt/vanilla-dream-radio/venvs/<old-sha> /opt/vanilla-dream-radio/venv
# the root worker runs deploy/provision_worker.py from the active release tree:
sudo systemctl restart vanilla-dream-radio-provision.service
sudo systemctl restart vanilla-dream-radio-api.service
# apply the previous rendered Icecast config without restarting active streams:
sudo systemctl kill -s HUP vanilla-dream-radio-icecast.service
```

A manual rollback has the same rule: if the two numbers differ, do not start the
old release; forward-fix or restore the database explicitly as described above.
Releases before 1.4.0 may keep the virtualenv as a plain directory or at the path
recorded by the previous deploy; check `readlink /opt/vanilla-dream-radio/venv`
and restore the matching one instead of pointing at a missing directory.

For manual rollback between 2.0.x releases there is no legacy
`/var/lib/vanilla-dream-radio/app.db`; check the platform registry
(`PRAGMA user_version` = `backend/app/platform/db.py` `SCHEMA_VERSION`, currently
1) and each station database
(`PRAGMA user_version` = `backend/app/db.py` `SCHEMA_VERSION`, currently 6)
against the target release before switching `current`/`venv`. Stop the gateway
and affected station services during the switch; do not edit/restore live
platform/station DBs without a verified backup and explicit confirmation.

Verify the gateway `/api/public/stations`, affected station backends/mounts, the
canonical public stream on both origins and Adminbot afterwards; do not treat an
HTTP 200 from an old API as proof that rollback succeeded.

### Disk space

Station music lives in
`/srv/vanilla-dream-radio/stations/<station_id>/music`. The shared ledger
refuses uploads when available space is below the configured system reserve
(persisted owner setting `disk_reserve_bytes`, default 3 GiB, minimum 512 MiB,
editable in «Настройки» → «Платформа» via `GET /api/platform/disk` /
`PUT /api/platform/disk/reserve`) or above an explicit configured
`max_library_gb`; there are no artificial quotas by default. Values below
`min_reserve_bytes` are rejected 422; legacy stored values below the minimum
are applied fail-safe as the minimum without rewriting the DB, and freeing
space/deleting music remains available at the reserve limit. A 507 response
names the concrete reason and available bytes; cancellation, errors and a
station backend restart release claims (`/internal/platform/disk/reset` for
that station). Check with `df -h /srv`. Exports live under each station's `exports/<job>/`; an archive is
kept while any download is active and expires after the configured TTL once
idle. Replaced or deleted audio versions stay on disk until the engine, an export
snapshot, an open download or a preview releases the concrete version hold, so
short-term free space can be lower than the catalog size. Platform-wide free space is enforced by the persistent shared disk reservation
ledger: persisted `disk_reserve_bytes` (fallback `VD_PLATFORM_DISK_RESERVE_BYTES`
/ `VD_MIN_FREE_BYTES` = 3 GiB, clamped fail-safe to the 512 MiB minimum) plus
all active station reservations and gateway
create/backup/restore claims. The owner change applies to every station
immediately; every ledger operation reads it. Station runtimes reserve peak
usage before multipart/staging/copy/cover/replacement/export/backup work and
hand written bytes back with `note_written` after the downstream has consumed
each multipart chunk (no double counting). Aggregated
disk status is available to station admins (`GET .../storage/disk`) and shown
in the «Загрузка музыки» dialog (total/used/available/reserve segments,
pre-upload warning, concrete 507 reason/available, honest error state, polling);
removing music and managing broadcast remain available at the reserve limit.
Check «Настройки» → «Платформа» resources or `GET /api/platform/resources`,
`GET /api/platform/disk`, and `GET /api/platform/backups/estimate` for backups.

## Safety notes

- Never disable `caddy`, `admin_bot.service`, fail2ban or the firewall.
- The hidden DNS primary is not part of an application release. Never add its
  unit to `DNS_UNITS`, never restart or reconfigure BIND from a deploy, and never
  copy the TSIG include into Git or a shared directory; use
  `deploy/dns/install_primary.sh` for every BIND change.
- Never publish ports 8100/8101/station ports or the provisioning/Icecast UNIX
  sockets; never expose `/api/internal/*` or `/internal/*` through Caddy. The
  provisioning socket must stay under `/run/vanilla-dream-radio` (`0750
  root:vdradio`) with mode `0660 root:vdradio`; never make it world-writable or
  expose the HMAC token.
- Never log or paste the ANU key, raw QRNG bytes, session/invitation tokens,
  platform secret or station env secrets. The platform DB, `platform.secret`
  and their WAL/SHM sidecars must stay `0600` (platform state directory `0750`);
  station data dirs stay `2770` (setgid) station-user:`vdradio` and station
  DB/`-wal`/`-shm` plus other station files stay `0660`, other=0 (shared gateway
  group for read-only preview/backups without cross-station access);
  platform/backup directories stay `0750` owned by the service user.
  `/etc/vanilla-dream-radio/env` and per-station env
  files are `0640 root:vdradio` (station env root:station-group where applicable).
  Do not relax permissions to “make a script work”.
- `/opt/vanilla-dream-radio` and everything below it is `root:root`, never
  writable by `vdradio`, station users or Caddy. Gateway and station units run
  with `ProtectSystem=strict` and deliberately do not list the application tree
  in `ReadWritePaths`; a regressed on-disk mode still cannot let a service modify
  code or the frontend build.
- The gateway runs as unprivileged `vdradio` with `ProtectSystem=strict` and
  `NoNewPrivileges=yes`; it must not regain write access to `/etc`, systemd
  units, accounts or the application tree. Provisioning/lifecycle crosses the
  root `vanilla-dream-radio-provision.service` boundary only over the
  HMAC-authenticated UNIX socket; the worker validates each request and invokes
  root `/usr/local/sbin/vd-stationctl` with fixed argv (no shell/paths/arbitrary
  systemctl). The worker's minimal write surface is the account database files,
  `/etc/vanilla-dream-radio`, `/etc/systemd/system`, station/run data and its
  socket; `/var/lib/vanilla-dream-radio` is read-only to it. Never widen those
  paths, use shadow-utils temp files or add generic sudo/systemctl/shell access
  for the web service; never allow web administrators to edit Caddy/BIND files.
- `/etc/vanilla-dream-radio` is `0750 root:vdradio`; legacy files and per-station
  `stations/<id>/` configs are validated as data (single-line `VD_*`
  assignments, no shell evaluation). Per-station `stations/<id>/` is `0750
  root:station-group` (no group write) and the station unit mounts only the
  specific `encoder.liq`/`station.liq` files writable; these includes are
  rewritten in place by the backend without temp/rename in the directory, so
  root-owned `env`, `liquidsoap.env.liq` and `liquidsoap.liq` cannot be replaced
  by the station process. Both install and
  update re-install supervisor-owned units, sudoers, logrotate and tmpfiles from
  the release, validate/reload Caddy and reconcile per-station configs, so a
  stale or tampered copy is corrected on the next update; site fragments are
  rendered only from the verified release. See [DNS and origin rollout](DNS.md)
  for prerequisites and rollback.
- Station deletion and restore must only affect that station's directories/units;
  never remove `/srv/vanilla-dream-radio` or all station roots as a shortcut.
  Preserve `platform.db`, backups, DNS state, Adminbot and unrelated services.
