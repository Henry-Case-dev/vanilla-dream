# VD-RADIO-USABILITY-14-B-DIAG — read-only диагностика (production 2.1.1, `95c53a6`)

Дата проверки: 2026-12-15 13:28–13:33 UTC. Режим: только чтение (SSH `vanilla-dream-vps`, SQLite `mode=ro`), без изменений файлов/БД/сервисов/Caddy/DNS/Adminbot. Секреты не выводились.

## 1. Установленные факты по случаю владельца

Удалённая тестовая станция: `st_791dca511669`, slug `testovoe-radio`, имя «Тестовое радио», порт 8202, создана 2026-12-15T07:13:13Z аккаунтом `test` (`acc_838bf78695ca`).

Единственный трек станции (из pre-deploy бэкапов БД станции и журналов):
- id `abbfbdbd459c4e7e98a385278ff11424`, title `Cvlt`, artist `:Waijdan:`, path `abbfbdbd459c4e7e98a385278ff11424.mp3`, size 8 954 735 байт, загружен 2026-12-15T07:13:36.421Z.

Хронология (UTC, journald + platform audit):
- 12:53:23 — последний `POST /api/internal/engine/track-start` (трек играл, repeat all).
- 12:54:33–12:54:34 — `POST /api/admin/stations/testovoe-radio/station/stop` 200; Liquidsoap остановлен (`vd-provision-worker action=stop ... rc=0`). **На station backend запроса stop нет** — платформенный lifecycle stop не синхронизировал `app.db` станции.
- 12:55:17 — `POST /api/admin/stations/testovoe-radio/tracks/bulk-delete` 200. Режим в UI по умолчанию `after`; трек в этот момент в station DB всё ещё считался текущим (`playback_state`/`queue_positions.state='current'` с 12:53:23), а `desired_state` станции оставался `playing`.
- 12:55:30 — `GET /api/admin/stations/testovoe-radio/delete-preview` 200 — именно окно удаления радио.
- 12:55:55–12:55:56 — `DELETE /api/admin/stations/testovoe-radio` 200; stop/deprovision `ok`, `station.delete.begin` (audit id 85, 12:55:55.006Z), `station.delete.complete` (audit id 86, 12:55:56.730Z). Каталог станции удалён.

## 2. Первопричина наблюдаемого «трек/файл продолжал числиться»

Это **не был физический orphan**: файл и строка `tracks` оставались в состоянии отложенного удаления (`pending_delete=1`) на момент открытия окна удаления станции, а preview/UI показывал их как активные.

1. **Платформенный stop не остановил station backend.** В `95c53a6` `backend/app/platform/routes_admin.py::_lifecycle_endpoint` для `stop` вызывает только `run_lifecycle(runner, station_id, "stop")` и `update_lifecycle_state(...)` платформенной БД. Он не проксирует `/api/admin/station/stop` в station backend и не передаёт `desired_state=stopped`. Поэтому в `st_791dca511669/app.db` остались `desired_state='playing'`, `playback_state` и `queue_positions` текущего трека после остановки Liquidsoap.
2. **bulk-delete пометил pending, но не purge.** `backend/app/media.py::bulk_delete` ставит `pending_delete=1` и удаляет только future-позиции (`pending/prepared`). В `backend/app/api_admin.py::bulk_delete` при `desired playing` вызывается `_sync`, который не может синхронизироваться с остановленным движком (`_engine_sync_error`), а трек входит в `result["current"]`, поэтому `purge_confirmed()` пропускает его. Ответ 200, `pending=[track_id]`, `deleted=[]`. Файл и строка остаются на диске/в БД. (Frontend показывает toast «Помечено на удаление… Файлы удалятся после освобождения движком».)
3. **delete-preview считает pending как активные треки и учитывает файлы в размере.** `backend/app/platform/registry.py::delete_preview` (строки 1964+) делает `SELECT COUNT(*) FROM tracks` без `WHERE pending_delete = 0`, а `total_bytes/music_bytes` обходит весь каталог, включая файл pending-трека. Поэтому в окне удаления радио отобразились «Треков: 1» и объём с музыкой 8,95 МБ, хотя медиатека (`playlist_available_rows`) уже исключила трек (`pending_delete=0`). Это ровно расхождение из раздела 5.1 плана.
4. После `DELETE` станции в 12:55:56 `vd-stationctl deprovision` остановил backend, удалил каталог `/srv/.../st_791dca511669`, конфиг `/etc/.../stations/st_791dca511669`, пользователя/группу `vdradio-st_791dca511669`, mount `/s-st_791dca511669.mp3`, запись `stations` и привязки. Физического остатка трека/станции на диске нет.

Дополнительные дефекты UI/кэша (подтверждены кодом, не правились): `DeleteStationDialog.tsx` грузит preview только при open/смене slug и не разделяет active/pending; `AllStationsPage.tsx` держит локальный `trackCounts` по slug без инвалидации при изменении медиатеки; toast массового удаления не различает немедленный purge и pending.

## 3. Текущее состояние production

- `current -> /opt/vanilla-dream-radio/releases/95c53a6559f54b5ebeacdfff77611a54d9a8a25e`, VERSION `2.1.1`.
- active/running: `vanilla-dream-radio-api`, `icecast`, `provision`, `station@st_105239ab2e39`, `liquidsoap@st_105239ab2e39`, `caddy`, `admin_bot.service` (Adminbot active/running, не трогали). DNS primary/timers active.
- Единственная станция: `st_105239ab2e39` (`vanilla-dream`, порт 8201), platform row `desired_state=playing, observed_state=running, provision_state=ready`, public now-playing `on_air`, слушателей 1, mount Icecast только `/s-st_105239ab2e39.mp3`.
- Platform DB `/var/lib/vanilla-dream-radio/platform.db`: `quick_check ok`; 68 audit events; `stations` 1, `station_admins` 1 (только owner), `backups` 0, `disk_reservations` 0, `slug_history` 2 (`vanilla-dream`, `testovoe-radio` released 12:55:56.730Z). Аккаунты: owner `Henry-Case-dev`, admin `test` (can_create=1, не revoked). Приглашения: 3 (2 активных неиспользованных до 18.12, 1 принято). Idempotency: 2 записи `station_create` (`testovoe-radio`, `exp211-k7m2`), истекают 2026-12-16.
- Station DB `/srv/vanilla-dream-radio/stations/st_105239ab2e39/app.db`: `quick_check ok`; `tracks` 140, `pending_delete=1` — 0, сумма размеров 949 151 493 байт; на диске 140 mp3 с тем же суммарным размером, missing=0, orphans=0, size mismatch=0; обложек 140 на диске = 140 referenced, unreferenced=0. `queue_positions` 7 (ссылки валидны), `playlist_tracks` 140, `history` 8470 (20 строк по 2 давно удалённым track_id — исторические, файлов нет), `retained_files/file_holds/export_jobs` 0. `pending_uploads`: 114 added, 6 skipped; у 6 skipped в БД остались старые `temp_path/cover_temp` в `music/.pending`, но файлов на диске нет (bookkeeping, не orphan). `music` 906M, `covers` 9.5M, `app.db` 2.7M, `exports/tmp` и `.pending` пусты.
- `/var/lib/vanilla-dream-radio/backups` и `exports` пусты; `/srv/music/.pending`, `/srv/covers/playlists` пусты.
- Открытые удалённые fd у процессов, принадлежащие удалённой станции/треку: не обнаружены (проверены `/proc/*/fd`; только journald держит свой удалённый journal-файл, не относится к радио).

## 4. Остатки удалённых тестовых ресурсов (read-only, ничего не удалялось)

Подтверждённые остатки именно `st_791dca511669`:
1. `/var/backups/vanilla-dream-radio/pre-deploy/station-st_791dca511669-20261215T094943Z.db` — 204 800 B, `root:root 0600`, mtime 09:49:43Z.
2. `/var/backups/vanilla-dream-radio/pre-deploy/station-st_791dca511669-20261215T104844Z.db` — 212 992 B, `root:root 0600`, mtime 10:48:44Z.
   - Оба — pre-deploy снимки БД удалённой станции (внутри трек `abbf...` `Cvlt`, `pending_delete=0`, repeat/db на момент снимка; 09:49 и 10:48). Это **backup-retention деплоя**, а не активные данные; безопасный кандидат на удаление позже только после разрешённой ревизии retention/rollback.
3. `/etc/vanilla-dream-radio/account-backups/{passwd,group,shadow,gshadow}.bak` — `root:root 0600`, mtime 12:55:56Z; в passwd/group/shadow/gshadow-бэкапах осталась запись `vdradio-st_791dca511669`. Живого пользователя/группы уже нет; это служебные root-бэкапы учётных файлов, не активный ресурс. Не удалять без отдельного решения.
4. Записи платформы по контракту/retention (не orphan): `slug_history` slug `testovoe-radio`; `audit_log` id 85/86; `idempotency_keys` ответ `station_create` для `testovoe-radio` (до 2026-12-16T07:13:14Z); journald-журналы удалённых unit'ов.

По другим ранее удалённым тестовым станциям (`exp211-k7m2`, `exp211-extra1..4`, `exp211-recheck1`, `exp-probe-03fa`, rollback `st_fcf0e5ffb62e`):
- каталогов в `/srv/vanilla-dream-radio/stations`, `/etc/vanilla-dream-radio/stations`, пользователей/групп, systemd unit'ов, Icecast mount, файлов в backups/exports/staging — **не найдено**;
- отдельных station-бэкапов для них нет (в `/var/backups/.../pre-deploy` только `st_105239ab2e39` и `st_791dca511669`); в `slug_history` их slug'ов нет; в audit_log остались только штатные события create/delete/rollback.
- `/opt/vanilla-dream-radio/.frontend-stage.mgpxWn` (804K, Nov 30) и старые релизы/venv `ca4768e...` (64M), `dab8da1...` (64M+62M) — это deploy-артефакты, не остатки тестовых станций; классифицированы отдельно, не трогались.

## 5. Журналы/ошибки

- За 12:54–12:56 по station/gateway/provision: ошибок purge/sync/unlink/permission/507 нет; provision worker `stop`/`deprovision` `code=ok stage=done rc=0`. В 12:55:55–57 после удаления: ожидаемые 404 на удалённый slug и перезагрузка Icecast-конфига (WARN Icecast про static/hostname — штатный warning конфига, не ошибка).
- Caddy warnings `aborting with incomplete response` на `/api/public/stations/vanilla-dream/events` (12:57, 13:11, 13:26) — обрывы SSE клиентом, не связаны с удалением.
- Ранее (12:55:17) в station DB должен был записаться `_engine_sync_error` и событие недоступности движка по коду `queue_engine.sync_engine`; сам app.db удалённой станции уже отсутствует, прямая строка/событие не читаются.

## 6. Рекомендации для направления B (только рекомендации, изменений не вносилось)

1. Исправить lifecycle-контракт stop: платформенный stop должен приводить station backend к согласованному stopped-состоянию (очистка `playback_state`/`queue_positions`, `desired_state=stopped`, вызов `delete_pending_after_change`/purge), либо проксировать stop в station backend; иначе pending не очищается и scheduler/UI видят ложное `playing`.
2. `delete_preview`: отдельно `COUNT(*) WHERE pending_delete=0` (активные), отдельно pending-файлы/строки и реальные байты; не смешивать pending с доступными треками.
3. Обеспечить durable retry pending purge после успешного sync/stop/старта (не оставлять вечно pending при `_engine_sync_error`), честные статусы/toast.
4. Инвалидировать `trackCounts` в `AllStationsPage` и обновлять preview при изменениях/после удаления.
5. После отдельного разрешённого решения по retention — рассмотреть удаление 2 pre-deploy снимков `station-st_791dca511669-*.db` (417 792 B суммарно); ничего не удалять автоматически.

## 7. Ограничения проверки

- `st_791dca511669` физически удалена вместе с `app.db` и каталогом в 12:55:55–56; прямого снимка её `app.db` на 12:55:30 нет. Вывод о `pending_delete=1` на момент preview основан на журнале запросов/времени, pre-deploy снимках (09:49/10:48), коде `95c53a6` и подтверждённом отсутствии stop-вызова к station backend.
- Проверка выполнена только read-only; никакие orphan/backup/служебные файлы не удалялись и сервисы не перезапускались.
