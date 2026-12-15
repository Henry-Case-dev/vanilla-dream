# Release 2.1.2 — production-live приёмка (VD-RADIO-USABILITY-14-VERIFY)

> **Recheck `4f43acc77dc2a76578ef9ad908e3f7139512bc48` (2026-12-15 21:48–22:02 UTC): PASS — `PROD-212-01` resolved.**
> Итоговый verdict: **PASS**; исходный отчёт по `5c79f99` ниже сохранён как история.

- **Кандидат/код:** code candidate `c470679`, deployed release
  `5c79f999da8f0bf86d3be535b130379d5f9c08cf`, `/opt/vanilla-dream-radio/current` ->
  `/opt/vanilla-dream-radio/releases/5c79f999da8f0bf86d3be535b130379d5f9c08cf`,
  `VERSION=2.1.2`.
- **Production:** `https://vanilla-dream.cc.cd` (primary, `192.255.209.205`),
  `https://vanilladream.duckdns.org` (reserve). Время приёмки: 2026-12-15
  20:10–21:06 UTC.
- **Исполнитель:** независимый non-authoring executor (DeepSeek V4.1 Flash).
  Tracked-код/тесты не изменялись, коммиты/push не выполнялись. Production-изменения
  только в рамках разрешённой приёмки (временная станция/приглашённый admin/сессии/
  треки/плейлисты/временная смена reserve), всё временное удалено/восстановлено;
  Adminbot, DNS/BIND/DNSHE/таймеры/сертификаты, эфир и данные Vanilla Dream и
  аккаунт `test` не изменялись.
- **Вердикт: FAIL — 1 материальный production-дефект** (`PROD-212-01`: owner
  delete-preview не может прочитать active/pending счётчики треков на production).
  Все остальные проверенные сценарии (deploy identity, public fallback на обоих
  доменах с реальным MP3, реальные SQLite/systemd/Liquidsoap/Icecast, owner
  services/maintenance/ACL, глобальный recovery wiring, playlist CRUD/revision,
  bitrate/retry apply, удаление/pending/bulk/sync-failure, disk reserve, DomainsCard/
  hidden station/DNS/Adminbot, cleanup baseline) — **PASS**.
- **Структурированные данные:** [`prod-2.1.2-results.json`](prod-2.1.2-results.json)
  (секреты вырезаны). Скриншоты: `prod-2.1.2-*.png` (35 компактных PNG, 5.3 МБ) в
  этом каталоге. Временные файлы `/tmp/opencode/vd-prod-2.1.2/` удалены после
  записи evidence.

## 1. Deploy identity / health / baseline — PASS

- Release symlink и `VERSION=2.1.2` совпадают; frontend assets на обоих доменах:
  `assets/index-D-DsNdNQ.js` + `assets/index-Dl0WWgcY.css` (sha256 release/local
  совпадают: js `8b947494…`, css `447ff8fe…`, index.html `934c00d0…`).
- Active: `vanilla-dream-radio-api`, `vanilla-dream-radio-provision` (worker),
  `vanilla-dream-radio-icecast`, `vanilla-dream-radio-dns-primary`,
  `vanilla-dream-radio-dns-monitor.timer`, `vanilla-dream-radio-backup.timer`,
  `vanilla-dream-radio-dnshe-renew.timer`, `admin_bot`, station+Liquidsoap
  `st_105239ab2e39`. Adminbot `/healthz` 200; gateway `/api/public/stations` 200.
- Legacy `/radio.mp3`, `/api/public/now-playing`, `/api/internal/health` — 404 на
  обоих доменах. `/origins.json` на обоих: primary `https://vanilla-dream.cc.cd`,
  reserve `https://vanilladream.duckdns.org`, allowlist оба.
- Pre-deploy backup/rollback: `/var/backups/vanilla-dream-radio/pre-deploy/`
  `platform-20261215T195244Z.db` (204800 Б) и
  `station-st_105239ab2e39-20261215T195244Z.db` (2830336 Б), режим 0600 root,
  `PRAGMA integrity_check=ok`; migration manifest
  `/var/backups/vanilla-dream-radio/v2-migration/20261214T220645Z/manifest.json`
  на месте; предыдущие релизы `95c53a6`/`dab8da1` сохранены. Отдельного JSON
  «rollback manifest» у update-скрипта нет (используются pre-deploy DB-бэкапы +
  каталоги релизов).
- Recovery unit `/etc/systemd/system/vanilla-dream-radio-platform-recovery@.service`
  идентичен release, `TimeoutStartSec=240`, `TimeoutStopSec=30`; schema
  `platform_operations.dispatch_attempts/last_dispatch_at` и `stations.maintenance*`
  присутствуют. Permissions `/etc/vanilla-dream-radio/*`, `/var/lib/vanilla-dream-radio/*`,
  `/usr/local/sbin/vd-stationctl`, `/run/vanilla-dream-radio/provision.sock` совпадают
  с baseline.
- Baseline: только `vanilla-dream` (`st_105239ab2e39`), аккаунты owner
  `Henry-Case-dev` и admin `test`, `station_admins` 1, invitations 3 (`inv_972f7dd20a32`,
  `inv_cbe926093f22`, `inv_75b1ed740f24`), sessions 2 owner, `disk_reservations=[]`,
  `platform_operations=0`, `disk_reserve_bytes=3221225472`; Vanilla 140 треков,
  2 плейлиста (`library`, `fc51728a48404aa191446b13ad73da11` «Приснись нам, Земля»),
  140 playlist_tracks, history 8581, настройки `bitrate=128`, `desired_state=playing`,
  `timezone=Asia/Magadan`, `default_transition=after_track`, `schedule_enabled=0`,
  `station_name=Vanilla Dream Radio`; `testovoe-radio` отсутствует; Icecast только
  `/s-st_105239ab2e39.mp3` (128 kb/s). DNS registration `action=not_due`.
- Временная станция `st_fc69fedfbf11` / `exp212-q7a` «Проверка 212 QA» создана
  приглашённым admin `exp212admin` через реальный UI (инвайт создан owner UI,
  accept через `/invite/<token>`, CreateStationDialog).

## 2. Public fallback в реальном браузере (оба домена) — PASS

Playwright Chromium (реальные страницы production) — 3/3 сценария PASS; Browser Use
— реальные клики по видимым элементам на обоих доменах.

- **Healthy primary** (`https://vanilla-dream.cc.cd/vanilla-dream/`, 1366/390/320):
  metadata origin/role `primary/primary`, audioOrigin пуст, lastWorking primary;
  надписи «Подключено через резервный адрес» нет в шапке/body/Links,
  `.public-connection-note`=0, `.player-links__connected`=0; Links primary
  connected=true (vanilla-dream.cc.cd, прямые ссылки), reserve connected нет;
  About: «Метаданные vanilla-dream.cc.cd · основной», строки audio/reserve нет;
  локальный play реального MP3: `src=https://vanilla-dream.cc.cd/vanilla-dream/radio.mp3`,
  `paused=false`, `currentTime 0.65→1.56 c`, один `<audio>`; запросов к reserve нет;
  page/console errors 0; overflow 390/320 нет.
- **Healthy reserve domain** (`https://vanilladream.duckdns.org/vanilla-dream/`):
  metadata origin/role `reserve/reserve`, About «vanilladream.duckdns.org · резервный»,
  ложной надписи/строки audio нет; Links reserve connected=true, primary нет;
  локальный play реального reserve MP3 (`src=https://vanilladream.duckdns.org/vanilla-dream/radio.mp3`,
  `paused=false`, `currentTime 0.63→1.43 c`); errors 0; overflow 390 нет.
- **Fallback/recovery на primary** (Playwright `route.abort` только
  `https://vanilla-dream.cc.cd/api/public/*`; DNS/сервер не менялись):
  metadata/history/queue/cover/audio ушли на реальный reserve
  (`audioOrigin=https://vanilladream.duckdns.org`, About metadata+audio reserve,
  локальный play reserve MP3 `currentTime=0.70 c`); фразы/классов reserve нет.
  После снятия abort без перезагрузки штатный recheck primary за 8603 мс вернул
  metadata/queue/history на primary, активный reserve-аудиопоток не прервался:
  тот же `src`, один `<audio>`, `paused=false`, `currentTime 0.81→9.42→10.32 c`;
  About: metadata primary/основной + audio reserve/резервный; Links оба connected;
  новый play после stop/start пошёл через primary
  (`src=https://vanilla-dream.cc.cd/vanilla-dream/radio.mp3`, `paused=false`);
  повторная блокировка снова увела fallback на reserve; mobile 390/320 без overflow;
  page errors 0; console errors только ожидаемые network-abort (11), badResponses 0.
- **Реальное аудио/DNS/TLS:** ffmpeg decode обоих доменов — 352800 Б PCM за 2 с
  (128 kb/s), оба HTTPS 200, сертификаты Let's Encrypt valid
  (cc.cd до 2027-03-14, duckdns до 2027-02-22), DNS A `192.255.209.205`.
- **Browser Use:** открыл оба домена, кликами открыл sheet/About/Links, нажал
  play/stop; атрибуты origin/role и отсутствие фразы подтверждены. Встроенный
  Chromium Browser Use выставлял `audio.src` и `paused=false`, но `readyState`
  оставался 0 (`currentTime=0` за 12 с) на обоих доменах — ограничение окружения
  Browser Use; Playwright Chromium на тех же потоках реально играл (см. выше).
- Скриншоты: `prod-2.1.2-public-healthy-primary-1366.png`,
  `-healthy-primary-about-1366.png`, `-healthy-primary-390.png`,
  `-healthy-reserve-about-1366.png`, `-healthy-reserve-playing-1366.png`,
  `-healthy-reserve-390.png`, `-fallback-about-1366.png`, `-fallback-links-1366.png`,
  `-fallback-390.png`, `-recovered-about-1366.png`, `-recovered-links-1366.png`,
  `-recovered-primary-1366.png`, `-refallback-about-320.png`,
  `-browseruse-primary.png`, `-browseruse-reserve.png`.

## 3. Owner services / maintenance + ACL + global recovery wiring — PASS

Временная станция `st_fc69fedfbf11`/`exp212-q7a` (4 реальных MP3, upload через
UploadDialog; 4×201, 237 КБ). Реальный звук/очередь/mount проверялись ffmpeg/Icecast.

- Owner `POST /api/platform/stations/st_fc69fedfbf11/services/stop` (200):
  `maintenance=true`, `maintenance_reason=owner_service_stop`, backend+engine
  `inactive`, `desired_state=playing` сохранён, `observed_state=stopped`; public
  `status=off`, `maintenance=true`, `reason=maintenance` (не ложный on_air);
  admin state endpoint вернул 502 `station_unavailable` (backend остановлен).
- Во время maintenance продуктовые `POST .../start`, `.../station/start`,
  `.../playlists/library/play`, `.../playlists/library/restart` — все **409
  `maintenance_active`** до side effects; снимок station DB/очереди до/после
  идентичен (`blockedNoSideEffects=true`).
- Продуктовый stop во время maintenance — 200, `desired_state=stopped`,
  `observed_state=stopped`, public `off/maintenance`.
- Owner `services/start` при desired=stopped — 200, maintenance снят, backend
  `active`, engine `inactive`, public `off`, эфир не запущен; owner
  `services/restart` для stopped — backend active, engine inactive, эфир не
  запущен. Продуктовый `start` -> `playing`; owner `services/restart` для
  playing — backend+engine active, `runtime running`, эфир восстановлен (позже
  подтверждены on_air/Icecast/ffmpeg).
- ACL: admin на owner endpoint/`services/stop`/global restart/restart-алиасах —
  **403 forbidden**; anonymous — **401 unauthorized** (контракт аутентификации);
  owner без/с неверным CSRF — **403 csrf_failed**; admin `config/apply` своей
  станции — 200. Per-station Unix user `vdradio-st_fc69…`: connect
  `/run/vanilla-dream-radio/provision.sock` -> `PermissionError 13`, `test -w` rc=1;
  `runuser ... systemctl start` -> rc=1 Interactive authentication required, unit не
  изменён. Per-station tokens `VD_INTERNAL_TOKEN`/`VD_PLATFORM_INTERNAL_TOKEN` на
  owner endpoints (Bearer и cookie) — 401 (значения не выводились).
- **Global recovery (wiring, без запуска live):** подтверждено — unit установлен и
  идентичен release, `TimeoutStartSec=240`/`TimeoutStopSec=30`, ExecStart root
  `/opt/.../deploy/platform_recovery.py --operation-id %i`; worker allowlist
  `platform_restart` (provision_worker.py строки 80,330,343,352,622,696); gateway
  маршруты `POST /api/platform/services/radio/restart` (202) и
  `GET /api/platform/services/operations/{id}`; schema dispatch columns; существующие
  station-операции `completed` (`dispatch_attempts=0`, `last_dispatch_at=null`),
  `all_radio_count=0`; lookup операции owner 200, admin 403, anon 401, invalid id
  404; admin/anon/no-CSRF/bad-CSRF restart — 403/401/403/403. **Полный live global
  restart на production намеренно НЕ исполнялся** (по инструкции); покрыт
  локальными/изолированными executor/fake-systemd тестами release evidence и этой
  проверкой wiring.
- Скриншоты: `prod-2.1.2-temp-station-created-1366.png`,
  `-upload-4tracks-1366.png`, `-temp-onair-1366.png`, `-owner-admins-1366.png`.

## 4. Playlist CRUD/revision, config apply/retry, deletion/disk — PASS (кроме preview counts, см. дефект)

### 4.1 Playlist CRUD/revision — PASS

Реальный UI временной станции: создание «Плейлист 212 QA», edit/rename, add 2 трека,
drag-reorder, remove, rotation, Library TrackMenu add/remove, shuffle/repeat settings,
delete. Все 18 мутаций существующих плейлистов содержали числовой `state_revision`
(rev 145…166). Два клиента (UI + отдельный owner HTTP-клиент) дали 7 реальных
**409 `stale_state`** на add/edit/order/remove/rotation/settings/delete; side effects
отсутствовали: AddTracksDialog сохранил поиск/выбор, Edit — название/описание,
reorder откатился, settings shuffle авто-обновил baseline и успешно повторил
(rev 162→163), повтор edit/remove/rotation/delete succeeded; вечного 409 нет.
Rotation содержит плейлист, удаление плейлиста прошло; page errors 0 (console
только ожидаемые 409/404). Скриншоты: `-playlist-add-stale-1366.png`,
`-playlist-edit-stale-1366.png`, `-playlist-detail-1366.png`,
`-playlist-delete-stale-1366.png`.

### 4.2 Config apply/retry/битрейт — PASS

- Admin UI: битрейт 128→192; PUT `/config` 200, `runtime_apply.applied=true`,
  `restart_required=true`; баннер «Сохранено, но требуется перезапуск движка» с
  продуктовой кнопкой «Перезапустить эфир для применения битрейта» (без owner).
  POST `/config/apply` 200 `ok=true`, `restarted=true`, `restart_required=false`;
  Icecast mount temp стал `bitrate=192`, ffmpeg decode 192 kb/s, station DB
  `bitrate=192`, `_platform_bitrate_restart_required` отсутствует; Vanilla всё
  время on_air и 128 kb/s. Скриншоты: `-config-bitrate-restart-required-1366.png`,
  `-config-bitrate-applied-1366.png`.
- Retry-apply: owner `services/stop` (backend недоступен, maintenance), затем
  страница настроек загружена заново (revision после maintenance bump), смена
  перехода/битрейта сохранена — ответ 200 `runtime_apply={applied:false,error:"unreachable"}`;
  UI честно показал danger-баннер «Битрейт сохранён в платформе, но не применён на
  станции / служба станции недоступна» и кнопку «Повторить применение»; после
  owner `services/start` (эфир поднялся) кнопка применена без повторного ввода и
  без owner-секретов: POST `/config/apply` 200 `ok=true`, `applied=true`,
  `restart_required=false`, effective bitrate=192/transition=after_track.
  Скриншоты: `-config-apply-unreachable-1366.png`, `-config-apply-retried-1366.png`.
- Owner `POST /api/platform/effective-settings/apply` на текущих настройках:
  200 `ok=true`, apply_results для Vanilla+temp applied=true, failed=0,
  restart_required=false; platform settings/ANU/effective configs не изменились,
  Vanilla on_air; admin 403, anon 401, owner без CSRF 403.

### 4.3 Удаление/файлы — PASS (кроме preview counts, см. `PROD-212-01`)

- Загрузка 4 реальных MP3 (Tone A–D) + duplicate copy upload `toneA-copy.mp3`
  через UploadDialog/DecisionsDialog («Сохранить копию», HTTP 200): копия получила
  отдельный path (`distinctPaths=true`, тот же sha256); удаление копии mode=now
  вернуло `deleted=true,pending=false,file_removed=true,shared_file=false`,
  оригинал и его файл сохранены; ledger 0. (Общий path для дубликата в штатном
  copy-пути не создаётся — shared_file=false честно.)
- Unused `mode=now` через UI: 200 `deleted=true,pending=false,file_removed=true,
  shared_file=false`; строка/файл/playlist-связи удалены (count 4→3, файлов 4→3,
  UI-строка исчезла), ledger 0.
- Pending current `mode=after`: UI показывает «Сейчас в эфире / Ожидает удаления»;
  response 200 `pending=true,current=true,pending_reason_code=current_track,
  file_removed=false`; строка pending_delete=1 и файл на диске сохраняются; при
  смене трека авто-purge за 3301 мс, строка/файл удалены, ledger 0. Скриншот:
  `-delete-pending-current-1366.png`.
- Bulk `mode=after` (2 трека): 200, `marked=2`, `deleted/purged=1`, `pending=1`,
  `pending_reasons={current_track: ...}`, `file_removed` и `shared_files` maps по
  обоим id (false/true честно), UI-сводка «Часть файлов ожидает удаления /
  Исключено 2 / Удалено с диска 1 / Ожидает 1 / текущий 1»; pending-файл удержан
  до продукта `stop`, затем purge (tracks=0, files=0, ledger=0). Скриншот:
  `-bulk-delete-result-1366.png`.
- Sync-failure при остановленном Liquidsoap (backend active, desired playing):
  удаление текущего длинного трека `mode=now` через UI вернуло **502
  `engine_sync_failed`** со structured extra `pending=true,
  pending_reason_code=queue_sync_failed,file_removed=false,current=true`; UI показал
  «Ожидает удаления / Причина: Движок ещё не подтвердил обновлённую очередь»,
  файл удержан; продукт `stop` завершил purge (tracks/files/ledger=0).
  Скриншот: `-delete-sync-pending-1366.png`.
- `station delete preview` / stale / fresh delete: preview возвращает 200,
  `station_id`, `revision`, `total_bytes`, `music_bytes`, `cover_bytes`,
  `db_bytes`, `backup_bytes`, `can_delete`; **active/pending counts возвращаются
  null** (дефект `PROD-212-01`, UI «Треков (активных): Неизвестно»). Stale DELETE
  с `revision-1` — 409 `station_changed`, станция не удалена (preview 200). Свежий
  DELETE через owner UI-диалог «Удалить радио?» (подтверждение названием) — 200
  `ok=true, deleted_station_id=st_fc69fedfbf11, slug=exp212-q7a,
  station_dir_removed`, строка исчезла из списка; каталоги `/srv/.../st_fc69...` и
  `/etc/.../st_fc69...` отсутствуют, Unix user/group удалены, units/mount
  отсутствуют, временные данные удалены. Скриншот `-delete-station-dialog-1366.png`.
- Disk reserve: default 3 GiB (`3221225472`, min `536870912`); API PUT 256 MiB ->
  **422 `invalid_reserve_bytes`**, значение не изменилось; UI ввод 0.25 ГиБ —
  кнопка сохранения disabled, подсказка «минимум: 512 МБ» (inline error не
  показывается, т.к. save disabled). UI 3→3.5 ГиБ -> 200,
  `/api/admin/stations/.../storage/disk` сразу `reserve=3758096384`, подсказка UI
  «Сейчас на сервере: 3,50 ГБ»; возврат 3 ГиБ -> 200 `3221225472`, UploadDialog
  показывает «Системный резерв 3,00 ГБ»; ledger `reserved_bytes=0`,
  `disk_reservations=[]`. (В самом UploadDialog значение 3.5 ГиБ не открывалось;
  проверен тот же API `/storage/disk` + hint; при возврате UploadDialog 3.00 ГБ.)
  Скриншоты: `-reserve-below-min-1366.png`, `-reserve-3_5-1366.png`,
  `-upload-dialog-reserve-1366.png`.

## 5. Мониторинг/DNS/Adminbot — PASS

- Временная станция скрыта (`visible=false` via owner config PUT) и остановлена:
  публичный каталог `/api/public/stations` содержит только `vanilla-dream`;
  owner `/api/platform/domains/check` (200) и DomainsCard показывают оба origin
  `online`: DNS ok, HTTPS connection ok, сертификаты valid (cc.cd 2027-03-14,
  duckdns 2027-02-22), страница 200/ok, API 200/ok, broadcast `on_air`,
  `stations_total=2,on_air=1,stopped=1,unavailable=0,unknown=0`, hidden temp
  (`visible:false,desired:stopped,status:off`) учтён в summary; streams checked=1
  ok=1 failed=0. Скрытая станция не показана в public catalog, остановленная не
  ломает домен.
- `vanilla-dream-radio-dns-monitor.timer` active; штатный запуск timer в 21:05:20
  обновил `/var/lib/vanilla-dream-radio/dns-observations.json` (`checked_at
  21:05:20.851Z`) уже после cleanup: оба origin online, `stations_total=1,
  on_air=1, stopped=0, unavailable=0`, только `vanilla-dream`. Ручной check также
  обновлял snapshot (`21:00:05.069Z`).
- DNS registration `/var/lib/vanilla-dream-dns/registration.json`: `domain
  vanilla-dream.cc.cd`, `action=not_due`, `state=automatic`, `error=null`,
  `error_code=null`, `auto_renew=true`. Adminbot `admin_bot` active,
  `/healthz` 200; конфиги Adminbot/Caddy не затрагивались.
- Скриншот: `prod-2.1.2-owner-domains-checked-1366.png`.

## 6. Cleanup и финальный baseline — PASS

- Временная станция удалена через owner UI (200, `station_dir_removed`); временный
  admin `exp212admin` отозван через owner API (200), временное приглашение
  `inv_1057d53b21ce` удалено; удалены только собственные временные строки
  `accounts/invitations/sessions/slug_history/platform_operations/idempotency_keys`
  (включая временную owner-сессию). Audit-журнал сохранён как история.
- Platform DB совпадает с baseline (проверено `baseline_parity`): accounts 2
  (`Henry-Case-dev` owner, `test` admin), станции 1 (`st_105239ab2e39` /
  `vanilla-dream`, playing/running/revision 3), station_admins 1, invitations 3
  (те же id), sessions 2 (те же id), disk_reservations 0, disk_reserve_bytes
  3221225472, platform_operations 0, slug_history 2 (vanilla-dream, testovoe-radio
  released), station_anu_state только Vanilla, idempotency_keys 2 baseline.
- Orphan-ресурсы: `/srv/vanilla-dream-radio/stations` и `/etc/vanilla-dream-radio/stations`
  содержат только `st_105239ab2e39`; Unix users/groups только `vdradio` и
  `vdradio-st_105239ab2e39`; systemd станции/движки только Vanilla; Icecast только
  `/s-st_105239ab2e39.mp3` (128 kb/s); `testovoe-radio` (`st_791dca511669`) и
  temp `st_fc69fedfbf11` отсутствуют; `station_dir_removed`.
- Vanilla Dream: 140 треков, 2 плейлиста, 140 playlist_tracks, история 8581→8601
  (+20, штатно выросла; 2.2-секундный sample в финале не попал на границу трека),
  настройки не изменились (`bitrate=128`, `desired_state=playing`,
  `timezone=Asia/Magadan`, `default_transition=after_track`, `schedule_enabled=0`,
  `station_name=Vanilla Dream Radio`), public `on_air`, Icecast title «Iketa - Sky».
- Финальные проверки: все сервисы active (api/provision/icecast/dns-primary/
  dns-monitor.timer/backup.timer/dnshe.timer/admin_bot/station/liquidsoap), Adminbot
  health 200, gateway public 200, legacy 404 оба домена, `/origins.json` корректен,
  оба домена HTTPS/TLS valid, ffmpeg decode обоих потоков — 352800 Б PCM за 2 с
  (128 kb/s); финальный Playwright healthy primary — title «Sky», metadata
  primary/primary, фразы reserve нет, errors 0. Временные файлы
  `/tmp/opencode/vd-prod-2.1.2/` удалены; screenshot/JSON evidence сохранены компактно.

## Материальный дефект (не исправлялся исполнителем)

1. **PROD-212-01 — owner delete-preview не отдаёт active/pending счётчики в
   production.** При наличии pending-трека (`pending_delete=1`, файл на диске) и
   при пустой станции
   `GET /api/admin/stations/exp212-q7a/delete-preview` вернул
   `tracks=null, active_tracks=null, pending_delete_tracks=null,
   pending_delete_bytes=null`; UI DeleteStationDialog показывает «Треков
   (активных): Неизвестно» (`prod-2.1.2-delete-station-dialog-1366.png`).
   `bytes/music/cover/db/backup/revision/can_delete` корректны (например, 341 КБ,
   backup_bytes=0, revision 50). Причина: `backend/app/platform/registry.py::
   _station_track_usage` открывает `app.db` от пользователя gateway `vdradio`, но
   `app.db` имеет режим `0600` и владельца `vdradio-st_<id>:vdradio`
   (`backend/app/db.py::DB_FILE_MODE=0o600`), поэтому
   `sqlite3.connect(...mode=ro)` падает `unable to open database file`, функция
   возвращает null; unit-тесты не воспроизводят production-разделение UID.
   Удаление/stale 409/очистка работают, но разделение active/pending из B-фикса в
   production фактически недоступно владельцу.

## Ограничения/наблюдения

- Полный live global restart `POST /api/platform/services/radio/restart` намеренно
  не исполнялся на production (по инструкции); проверены wiring/ACL/CSRF/unit/
  schema/worker allowlist/status, executor покрыт локальными/изолированными тестами.
- Один из ранних единичных прогонов healthy primary кратковременно перешёл на
  reserve при сетевом сбое primary API; 5/5 повторных загрузок healthy primary и
  финальный прогон стабильно primary, без reserve-надписей.
- Встроенный Chromium Browser Use не доводил MP3 до `readyState`/`currentTime`
  (см. раздел 2); воспроизведение реального production-потока подтверждено
  Playwright Chromium и ffmpeg на обоих доменах и при fallback/recovery.
- Anonymous на owner endpoints получает 401 `unauthorized` (admin 403, owner CSRF
  403) — контракт аутентификации.
- Значение резерва 3.5 ГиБ проверено через UI hint + `/storage/disk` API
  (источник UploadDialog) и немедленное отображение; сам UploadDialog при 3.5 ГиБ
  не открывался, при возврате 3 ГиБ показал «Системный резерв 3,00 ГБ».
- Секреты (cookie/сессионные токены, пароли, ANU-ключи/дайджесты, invite-токены)
  в evidence не включены; приглашение/сессия owner/admin удалены после cleanup.


## Recheck `4f43acc77dc2a76578ef9ad908e3f7139512bc48` — PASS, `PROD-212-01` resolved

**Вердикт recheck: PASS.** Production обновлён на `4f43acc77dc2a76578ef9ad908e3f7139512bc48`
(`2918704` permissions + `4f43acc` WAL-safe read-only), `VERSION=2.1.2`;
`PROD-212-01` закрыт. Исходный отчёт/дефект по `5c79f99` сохранён выше как история.
Время recheck: 2026-12-15 21:48–22:02 UTC. Tracked-код/тесты не изменялись,
коммиты/push нет; временные ресурсы полностью удалены.

### Identity / deploy / permissions

- `/opt/vanilla-dream-radio/current` -> `/opt/vanilla-dream-radio/releases/4f43acc77dc2a76578ef9ad908e3f7139512bc48`,
  `VERSION=2.1.2`; release `2918704` и предыдущий `5c79f99` сохранены.
  Frontend assets на обоих доменах прежние: `assets/index-D-DsNdNQ.js` (933289 Б,
  sha256 `8b947494…`), `assets/index-Dl0WWgcY.css` (157329 Б, `447ff8fe…`),
  index.html `934c00d0…`.
- Update log (`exp-deploy-4f43acc.log`): `normalized 1 station data trees`,
  `Deployed 4f43acc…`, `current -> …/4f43acc…`, `platform db permissions: 600 vdradio:vdradio`.
  Pre-deploy backup нового деплоя:
  `/var/backups/vanilla-dream-radio/pre-deploy/platform-20261215T214654Z.db`
  (253952 Б) и `station-st_105239ab2e39-20261215T214654Z.db` (2842624 Б),
  оба `0600 root:root`, `integrity_check=ok`; migration manifest есть.
- Active: api, provision (worker), icecast, dns-primary, dns-monitor.timer,
  backup.timer, dnshe-renew.timer, admin_bot, station+Liquidsoap Vanilla.
  Adminbot `/healthz` 200; gateway `/api/public/stations` 200 (только `vanilla-dream`,
  on_air/playing); `/origins.json` primary `https://vanilla-dream.cc.cd`, reserve
  `https://vanilladream.duckdns.org`; legacy `/radio.mp3`, `/api/public/now-playing`,
  `/api/internal/health` — 404 на обоих доменах. Recovery unit идентичен release,
  `TimeoutStartSec=240`/`TimeoutStopSec=30`.
- Permissions:
  - `/var/lib/vanilla-dream-radio` `0750 vdradio:vdradio`; `platform.db`
    `0600 vdradio:vdradio`; `platform.secret` `0600 vdradio:vdradio` (32 Б,
    mtime `2026-12-14 22:06:53 UTC` — не изменялся); `platform.db-wal`/`-shm`
    отсутствуют (не созданы root/vdradio-owned); backups dir `0750`, fresh
    pre-deploy backups `0600 root:root`.
  - Vanilla station dir `/srv/.../st_105239ab2e39` — `2770` setgid
    `vdradio-st_105239ab2e39:vdradio`; `app.db` — `0660` group `vdradio`, other=0;
    на момент финальной проверки `app.db-wal/-shm` отсутствуют (checkpoint/closed);
    при активном WAL ранее наблюдались/создаются станцией с `0660` group vdradio
    (не root/vdradio-gateway). `other`/`nobody` доступ к `app.db`, `platform.db`,
    `platform.secret` — `PermissionError`.
  - Gateway-пользователь `vdradio` читает station DB read-only:
    `runuser -u vdradio -- python ... mode=ro&immutable=1` -> `tracks=140,
    playlists=2, history=8617` (rc=0), sidecars до/после отсутствуют и не созданы
    (`sidecars_unchanged=true`); raw `mode=ro` ранее также прочитал
    `140/2/8614`. Чужие/несуществующие пути (`st_791dca511669`,
    `st_fc69fedfbf11`, `st_8b4417985db0`) — `unable to open database file`.
  - Во время ручного raw `mode=ro` чтения Vanilla SQLite кратковременно создал
    sidecars с uid `vdradio`; station backend при следующей записи восстановил
    корректные sidecars/состояние, PID не менялись, эфир не прерывался; финальный
    `immutable=1` read и preview sidecars не создают.

### Delete-preview: active/pending и empty/stopped/WAL — PASS

- Временная станция `st_8b4417985db0` / `exp212-rchk` «Проверка 212 Recheck»
  создана owner API; загружены 3 реальных MP3 (360607, 64689, 72630 Б) через
  station admin upload. Library запущена (`on_air/playing`), длинный трек
  `Recheck Long 212` (360607 Б) принудительно сделан текущим, удалён `mode=after`
  -> 200 `pending=true, current=true, pending_reason_code=current_track,
  file_removed=false`.
- **API preview (pending):** `tracks=2, active_tracks=2, pending_delete_tracks=1,
  pending_delete_bytes=360607` (не null), `sizes` согласованы
  (`active_tracks=2, pending_delete_tracks=1, pending_delete_bytes=360607,
  total_bytes=860173, music_bytes=497926, db_bytes=361200, backup_bytes=0`),
  `revision=2`, pending-файл удерживается и учтён в байтах (352 КБ).
- **UI DeleteStationDialog (1366 / 390):** «Треков (активных) 2 трека»,
  «Ожидают удаления файлов 1 трек · 352 КБ», «Объём данных 695 КБ»,
  «Музыка 486 КБ», «База данных 208 КБ», «Эфир Сейчас в эфире — будет остановлен»;
  слова «Неизвестно» нет; mobile overflow=false, page errors 0.
  Скриншоты: `prod-2.1.2-preview-active-pending-1366.png`,
  `prod-2.1.2-preview-active-pending-390.png`.
- **Empty/stopped + WAL safety:** продукт stop + удаление всех треков (tracks=0,
  files=0); owner `services/stop` 200 -> `maintenance=true`, backend+engine
  `inactive`, public off; sidecars перед preview: только `app.db` (`0660`
  station:vdradio, 212992 Б, mtime фиксирован), `app.db-wal/-shm/-journal`
  отсутствуют. Preview: `tracks/active_tracks/pending_delete_tracks/pending_delete_bytes
  = 0/0/0/0` (не null), `sizes` все 0, total_bytes 214039, db_bytes 212992.
  Sidecars после preview — полностью идентичны before (`sidecarDiff.same=true`
  для app.db и всех отсутствующих sidecars; mtime/size/owner не изменились,
  новых файлов нет). UI (1366/390): «Треков (активных) 0 треков», «Эфир Остановлен»,
  «Ожидают удаления файлов» отсутствует, «Неизвестно» нет, overflow=false.
  Скриншоты: `prod-2.1.2-preview-empty-stopped-1366.png`,
  `prod-2.1.2-preview-empty-stopped-390.png`.
- После empty/stopped owner `services/start` 200 -> maintenance=false, backend
  `active`, engine `inactive` (desired=stopped), station state 200 `off`;
  sidecars после старта имеют корректных владельцев/режимы (`0660`
  station:vdradio); удаление станции 200 `ok=true,
  deleted_station_id=st_8b4417985db0, station_dir_removed=true`; preview перед
  удалением по-прежнему 0/0/0.

### Vanilla/on-air/DNS/Adminbot во время recheck

- Vanilla: 140 треков, 2 плейлиста (`library`, `Приснись нам, Земля`), 140
  playlist_tracks, settings прежние (`bitrate=128`, desired playing,
  timezone Asia/Magadan, transition after_track, schedule_enabled=0); history
  8614 (начало recheck) -> 8618 (финал) +4, относительно baseline 8581 -> +37;
  public `on_air/playing`, Liquidsoap active, Icecast только
  `/s-st_105239ab2e39.mp3` `128 kb/s`. PID Liquidsoap `4145208` и station
  `297209` не менялись от начала до конца recheck — перерыва/рестарта Vanilla не
  было.
- Реальный звук: ffmpeg decode primary и reserve — по 352800 Б PCM за 2 с;
  Playwright на обоих доменах: healthy primary/reserve без фразы «Подключено
  через резервный адрес» и `.public-connection-note`/`.player-links__connected`,
  Links корректны (primary connected только на primary-домене, reserve — на
  reserve), About фактические origin/roles (primary/primary, reserve/reserve),
  локальный play: primary `currentTime 0.34→1.24 c`, reserve `0.40→1.30 c`,
  один `<audio>`, page errors 0. (Один ранний замер reserve-домена кратковременно
  получил metadata/audio с primary из-за сетевого сбоя; повторный прогон 2/2 и
  debug 3/3 стабильно reserve.)
- Adminbot active, `/healthz` 200; DNS registration `action=not_due`,
  `error_code=null`; DNS timer active, snapshot `21:55:12.679Z` оба origin online;
  сертификаты не менялись (cc.cd до 2027-03-14, duckdns до 2027-02-22);
  legacy/internal 404 на обоих доменах.

### Cleanup / final baseline — PASS

- Temp station `st_8b4417985db0`/`exp212-rchk` удалена через owner API (200,
  `station_dir_removed=true`); временная owner-сессия и temp-строки
  `slug_history/platform_operations/station_admins/station_anu_state/disk_reservations`
  удалены. Platform DB совпадает с baseline: accounts 2
  (`Henry-Case-dev` owner, `test` admin), stations 1 (`vanilla-dream`,
  playing/running/revision 3), station_admins 1, invitations 3 (те же id),
  sessions 2 (те же id), slug_history 2, station_anu_state только Vanilla,
  `disk_reservations=[]`, `disk_reserve_bytes=3221225472`, platform_operations 0,
  idempotency_keys 2; audit_log 91 (история сохранена).
- Orphan-ресурсов нет: `/srv/.../stations` и `/etc/.../stations` только
  `st_105239ab2e39`; users/groups только `vdradio`, `vdradio-st_105239ab2e39`;
  units только Vanilla station+Liquidsoap; Icecast только Vanilla; temp station и
  `testovoe-radio` отсутствуют (`temp_station_absent=true`,
  `testovoe_absent=true`).
- Evidence обновлено: этот раздел + `prod-2.1.2-results.json` (`verdict: PASS`,
  `previous_verdict: FAIL (5c79f99 / PROD-212-01)`, `material_defects[0].status:
  resolved`, `recheck` со всеми фактами/числами) + 4 новых компактных скриншота
  `prod-2.1.2-preview-*.png`. Секреты не включены; временная директория
  `/tmp/opencode/vd-prod-2.1.2-recheck/` удалена.

### Материальные замечания

- Открытых материальных дефектов после recheck нет. `PROD-212-01` — **resolved**
  в `4f43acc77dc2a76578ef9ad908e3f7139512bc48`.
- Ограничения: recheck точечный (deploy/perms/WAL-safe preview active/pending/
  empty/stopped + Vanilla/on-air/DNS/Adminbot); полный CRUD/owner/fallback-recovery
  набор остаётся покрыт предыдущим production evidence `5c79f99` (frontend не
  менялся) и локальными тестами; полный live global restart на production
  по-прежнему намеренно не исполнялся.
