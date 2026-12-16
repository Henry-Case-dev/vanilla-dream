# VD-RADIO-POLISH-16-PROD-VERIFY — production recheck `756ee40` (2.1.4)

**Вердикт: PASS.** Реальный production gateway operation contract исправлен и подтверждён на
`756ee409479b01050fdfbe69def0f140cacb7baa`; все проверенные пользовательские сценарии,
восстановление, оба домена и очистка прошли. Код/тесты/планы не изменялись; коммитов/push/деплоя
не было. Старое evidence `production-final/` (e021b15) сохранено без изменений.

- **Кандидат:** `756ee409479b01050fdfbe69def0f140cacb7baa`, `VERSION` 2.1.4.
  `/opt/vanilla-dream-radio/current` → `/opt/vanilla-dream-radio/releases/756ee409479b01050fdfbe69def0f140cacb7baa`,
  Git HEAD релиза совпадает. Worktree `/scratch/vdr-p16-prod` (HEAD `756ee40`, tracked-дерево чистое).
- **Окно UTC:** baseline `2026-12-16T14:00:36Z`, owner-проверки `14:01:44Z`, cleanup/финальная
  сверка `14:26:44Z`.
- **Домены:** primary `https://vanilla-dream.cc.cd`, reserve `https://vanilladream.duckdns.org`.

## 1. Identity / health / baseline

- **Задеплоенные исходники совпадают с release `756ee40`:**
  `routes_admin.py` sha256 `ee4d97828699bfcf03bab55f8c605c3134b4193e96ed9c5eee81a7ecd9224658`,
  `proxy.py` `22974dc4ce1958a0ab932a11715259cfeb54d1c08ee6ab51e278b91739a63d60`,
  `station.py` `62a63a9cb815d7e43f6719c91e8884f72eaf7cfbebc0c3db90eb42932266921f`,
  `api_admin.py` `92a334b02d840a14b29791af4d14b0e7fef82af4ac46b3b05e719f82718aa8a2`,
  `playback_operations.py` `10a41e43c2f6bfe98619eb82f9adc8b6538a760ee1de0b004c90f5d10726ab64`.
- **Ассеты на обоих доменах совпадают:** `index.html` sha256 `2b406bd496cca5aa0752c5f3601be2d8e8ec0a67e4aa9d786ace3720b8f656c6`;
  `index-CwULI3Sm.js` (sha256 `c75183818ce60a61b85402b7792c46526f8b6e08a3b77e1bd88924e9ff7b4644`);
  `index-BglHV_ro.css` (sha256 `3a9f874f3b9033dc838771ee9c62e5bec4083a4d7dd812d606f2ffd136d88ed7`).
- **Сервисы/таймеры:** `vanilla-dream-radio-api`, `-provision`, `-icecast`, `admin_bot`,
  station/liquidsoap Vanilla — все `active`; таймеры `dns-monitor`, `dnshe-renew`, `backup` — `active`.
- **PIDs baseline → final:** API `599164 → 599164`; station backend Vanilla `599156 → 599156`;
  Liquidsoap Vanilla `535065 → 535065`; Icecast `3009603 → 3009603`.
- **Gateway/Adminbot:** `/api/public/stations` 200, только `vanilla-dream` `on_air/playing`;
  Icecast mount `s-st_105239ab2e39.mp3` live `bitrate=128`; Adminbot `/healthz` 200 на старте и в конце.
  В журнале `admin_bot.service` в окне отмечены внешние stop/start события (не команды этого
  recheck); сервис оставался `active`/healthy, файлы и конфиг Adminbot не затрагивались.
- **404:** `/radio.mp3`, `/api/public/now-playing`, `/api/internal/health`, `/internal/health` — 404
  на обоих доменах; `/vanilla-dream/` и `/origins.json` — 200.
- **Домены/HTTPS/DNS:** `/api/platform/domains` → registration `vanilla-dream.cc.cd`, `action=not_due`,
  `auto_renew=true`, `expires_at=2027-12-14T00:52:32Z`; оба имени резолвятся в `192.255.209.205`
  (`getent hosts`); сертификаты: `vanilla-dream.cc.cd` до `Mar 14 05:02:09 2027 GMT`,
  `vanilladream.duckdns.org` до `Feb 22 18:02:02 2027 GMT`.
- **Baseline platform:** accounts 4, stations 1 (`vanilla-dream`, rev 4), station_admins 1,
  invitations 6, sessions 2, slug_history 3, idempotency_keys 4, password_reset_tokens 0,
  disk_reservations 0, platform_operations 0, platform_settings 17, backups 0; audit 155 / max id 174.
- **Baseline Vanilla:** quick_check `ok`, schema 8, tracks 140, playlists 2, playlist_tracks 140,
  history 8900, playback_operations 0, настройки (`bitrate=128`, `desired_state=playing`,
  `public_base_url=https://vanilla-dream.cc.cd`, `schedule_enabled=0`, `timezone=Asia/Magadan`,
  `station_name=Vanilla Dream Radio`, `default_transition=after_track`) без изменений.

## 2. Реальный gateway operation contract (2 полных цикла)

Owner UI создал приглашения (`can_create`, без станций); чистые browser context приняли их,
создали уникальные temp-станции через UI (реальный provisioning), загрузили реальный короткий
MP3 через `input[type=file]` в единственном upload dialog, перешли в Overview и выполнили
холодный старт / stop / повторный start. Перехвачены реальные сетевые ответы.

### Цикл 1 — `p16r-s1-4ca5b8` (`st_2452ee2ab4f6`)
- **Start #1:** request `operation_id == Idempotency-Key == op_b8a26959b84d4624b6e051f4`;
  HTTP 200 JSON содержит top-level `operation_id`, `phase`, `active_operation`, `last_operation`,
  `application`, `engine_sync`, `engine_synced`, `applied_revision`, `state_revision`, `state`,
  `status`, `desired` (и полный набор полей station status). Ответ:
  `operation_id=op_b8a26959b84d4624b6e051f4`, `phase=preparing_queue`, `state/status=starting`,
  `desired=playing`, `application=applied`, `engine_sync={acknowledged:true,application:applied}`,
  `engine_synced=true`, `active_operation.operation_id == last_operation.operation_id == op…`,
  `state_revision=6`, `applied_revision=6`.
  В ходе старта UI показывал неокончаемое «Запускается…»; `GET /station/state` дал 171 сэмпл с
  этим `operation_id` (75 non-final, фазы `preparing_queue → recovering → confirmed`); ложных
  `fault`/«Повторить запуск»/error toast — 0. Финально UI `on_air`/«Остановить эфир» и финальный
  экран «Ваше радио в эфире».
  В station DB `playback_operations`: `kind=start`, `phase=confirmed`, `outcome=on_air`,
  `result_revision=9`; platform `desired_state=playing`, `observed_state=running`.
  `ffmpeg -t 2` PCM primary/reserve = **352800 / 352800 байт**; clipboard точно равен
  `https://vanilla-dream.cc.cd/p16r-s1-4ca5b8/radio.mp3`; после «Готово» onboarding-ключи
  `completed`, reload скрывает финальный блок.
- **Stop:** request `op_f85e565e258449869a72e41b` (Idempotency-Key совпал); HTTP 200 с теми же
  top-level operation-полями: `phase=confirmed`, `state/status=off`, `desired=stopped`,
  `application=applied`, `engine_sync.acknowledged=true`, `engine_synced=true`,
  `active_operation=null`, `last_operation.operation_id=op…`, `state_revision=17`,
  `applied_revision=14`; DB row `kind=stop`, `phase=confirmed`, `outcome=stopped`; platform
  `stopped/stopped`; UI `stopped`/«Запустить эфир», ошибок нет.
- **Restart после остановки:** новый `operation_id == Idempotency-Key == op_b718794c5db94b459238f8ec`
  (отличается от start/stop); ответ HTTP 200 с operation-полями, `phase=preparing_queue`,
  `state/status=starting`, `desired=playing`, `application=applied`, `engine_sync`/`engine_synced`
  согласованы; DB row `start/confirmed/on_air`, platform `playing/running`; UI финально `on_air`
  без stale ошибок; ffmpeg primary/reserve снова 352800/352800; GET state/status показывают
  `operation_id`/`last_operation` этого запуска.

### Цикл 2 — `p16r-s2-4ca5b8` (`st_93152ed49b29`)
- **Start #1:** `operation_id == Idempotency-Key == op_438180b4209d411395d55ada`; HTTP 200 с
  `phase=preparing_queue`, `state/status=starting`, `desired=playing`, `application=applied`,
  `engine_sync={true,applied}`, `engine_synced=true`, active/last op совпадают,
  `state_revision=applied_revision=6`; 168 state-сэмплов с operation_id (75 non-final, фазы
  `preparing_queue → confirmed`); UI starting → on_air, ложных ошибок 0; DB row
  `start/confirmed/on_air` (`result_revision=10`), platform `playing/running`; ffmpeg
  primary/reserve 352800/352800; clipboard canonical; onboarding done/reload.
- **Stop:** `op_f69d514a578b467fbb9e75f9`, HTTP 200, `phase=confirmed`, `state=off`,
  `desired=stopped`, `application=applied`, `engine_synced=true`, active=null, last=op…,
  revisions 19/18; DB row stop/confirmed/stopped; platform `stopped/stopped`.
- **Restart:** новый `op_2f08bfe1ac7e47a4acddc54c`; HTTP 200 с operation-полями, финально
  `on_air`/confirmed, DB `start/confirmed/on_air` (`result_revision=26`), platform
  `playing/running`; ffmpeg 352800/352800.
- Во всех циклах `console_errors=[]`, `page_errors=[]`; вторая станция и Vanilla не затронуты.

## 3. Потерянный ответ на start

На temp-станции `p16r-s1-4ca5b8` (остановлена штатным stop) Playwright `route.fetch()` отправил
реальный POST `/station/start` с новым `operation_id == Idempotency-Key ==
op_85a885ec37e94ab8ae3c09b3` и оборвал ответ клиенту (`abort`).
- `routeHits=1` (ровно один POST); серверный ответ содержал operation-поля:
  `operation_id=op_85a885ec…`, `phase=preparing_queue`, `state/status=starting`,
  `desired=playing`, `application=applied`, `engine_sync/engine_synced`, active/last op,
  `state_revision=applied_revision=66`.
- UI-хронология: `starting/Запускается…` (51 мс) → `unknown/Состояние уточняется` + «Обновить»
  (6959 мс, без ошибок/toast) → `starting` → `on_air/Остановить эфир` (8065 мс); подтверждено
  **автоматически** по тому же operation_id, без ручного действия. Скриншоты:
  `prod-2.1.4-recheck-lost-response-unknown-1366.png`,
  `prod-2.1.4-recheck-lost-response-onair-1366.png`.
- В station DB ровно 1 строка с этим operation_id: `start/confirmed/on_air` (`result_revision=68`);
  в окне создана 1 новая операция; Liquidsoap temp PID `0 → 607877`, journal start count = **1**
  (один worker start side effect, дублей нет); platform `playing/running`; ffmpeg 352800/352800;
  UI финально `on_air`, `err=0`, `heroErr=0`, error toasts=0.

## 4. Pending bitrate restart / pre-apply

На играющей temp-станции `p16r-s1-4ca5b8` (192 kb/s до проверки не было: для чистого замера
станция была возвращена на 128 kb/s продуктовым operation-aware start) через Settings UI
(`Вещание` → `Битрейт` 128→192 → «Сохранить вещание» → диалог «Изменить битрейт этой станции?» →
«Сохранить», без кнопки перезапуска) выполнено изменение:
- PUT `/config` HTTP 200: `runtime_apply={applied:true, status_code:200,
  path:/api/internal/station/effective-settings, restart_required:true,
  response:{ok:true, restart_required:true, applied.bitrate:192, revision:22}}`;
  в station DB `_platform_bitrate_restart_required=1`, `bitrate=192`, `desired_state=playing`;
  `liquidsoap` temp PID до/после сохранения не изменился; UI показывает предупреждение и кнопку
  «Перезапустить эфир для применения битрейта».
- Operation-aware `POST /api/admin/stations/p16r-s1-4ca5b8/station/start` через реальный
  gateway/browser context с `operation_id == Idempotency-Key == op_bitrate_1a27f368094403e`:
  HTTP 200; top-level `operation_id=op_bitrate_1a27f368094403e`, `phase=preparing_queue`,
  `state/status=reconnecting`, `desired=playing`, `application=applied`,
  `engine_sync={acknowledged:true,application:applied}`, `engine_synced=true`,
  `active_operation`/`last_operation` с тем же id, `state_revision=applied_revision=151`.
  Финально state/status `on_air`/`confirmed` с тем же operation_id; DB row
  `start/confirmed/on_air` (`result_revision=154`).
- Флаг `_platform_bitrate_restart_required` очищен; `bitrate=192`; событие станции
  «Движок перезапущен после смены настроек» (14:16:51Z); `liquidsoap_started_count=1` в окне.
  PID temp Liquidsoap `611568 → 612055` (ровно один restart); PID temp2 Liquidsoap `606333`,
  Vanilla Liquidsoap `535065`, Vanilla/temp backends `599156/604669/605746` не изменились.
  Platform: temp1 `playing/running`, temp2 `playing/running`, `last_lifecycle_error=null`.
- Icecast: temp mount `bitrate=192`, Vanilla mount `bitrate=128`; `ffprobe` temp потока
  `bit_rate=192000`; ffmpeg 2с PCM temp primary/reserve 352800/352800, Vanilla 352800.
  После reload Settings UI показывает фактический битрейт 192; скриншот
  `prod-2.1.4-recheck-bitrate-192-1366.png`.
- Transient pre-apply retry (искусственный сбой push effective-settings) на production не
  инжектировался (потребовал бы ломать pre-apply); он покрыт backend/controlled-тестами
  кандидата, production подтвердил успешный pre-apply и operation-aware путь.

## 5. Реальный отказ / автовосстановление temp-движка

Остановлен Liquidsoap только temp-станции `st_2452ee2ab4f6` (`systemctl stop`):
- state endpoint: `error/engine_unavailable` через ~285 мс (`desired=playing`,
  `operation_id` последней confirmed-операции, active=null); UI перешёл в `fault`
  («Повторить запуск», «Движок недоступен»/«Движок не отвечает. Проверьте службу.») к ~692 мс,
  затем `starting/Запускается…`/«Эфир запускается…»; устойчивого ложного `on_air`/ошибок после
  восстановления нет. Автовосстановление завершилось через **8899 мс** (`on_air/playing`,
  UI `on_air`/«Остановить эфир», `err=0`, `heroErr=0`, error toasts=0).
- После восстановления звук primary/reserve 352800/352800; temp Liquidsoap PID
  `612055 → 612934`; Vanilla PID `535065`, temp2 `606333`, backends `599156/604669/605746`
  не изменились; Vanilla sound 352800/352800. Скриншот
  `prod-2.1.4-recheck-engine-failure-1366.png`.

## 6. Регрессия non-STATE на `756ee40`

### Аккаунты (UI + API)
- Исходно «Активных: 5 · Заблокировано: 1». Last-owner: пункты меню disabled с подсказками
  «Нельзя заблокировать/удалить последнего владельца»; API DELETE/block → 409 `last_owner`;
  неверная ревизия → 409 `revision_conflict`, отсутствующая → 422 `revision_required`;
  чужой станции/платформа → 403 ACL.
- **Block temp-админа:** UI-диалог «Заблокировать доступ?», toast «Доступ заблокирован»,
  summary «Активных: 4 · Заблокировано: 2», `details.admins-blocked` изначально collapsed
  «Заблокированные (2)», строка содержит «Заблокирован», станцию и кнопки
  «Разблокировать доступ»/«Удалить аккаунт», overflow 390=0.
  Старая вкладка/сессия: `/api/auth/me` `authenticated=false`; tracks/upload/export/
  change-password → 401; focus/visibility переводит на login и очищает
  `vd.onboarding.v1*`, `vd.upload.batch*`, `vd.export.job*`, `vd.admin.station`; вход
  заблокированного → 401. Станция при этом `on_air`, 1 трек, звук primary/reserve 352800/352800.
- **Unblock:** UI-диалог «Разблокировать доступ?», toast, summary снова 5/1; старая сессия
  остаётся недействительной (`authenticated=false`), fresh login работает, станция видна.
- **Delete:** диалог «Удалить аккаунт?», кнопка disabled до точного логина, несовпадение
  показывает «Логин не совпадает»; удаление без reload (SPA-маркер сохранён), строка исчезает,
  toast, логин → 401; станция остаётся `on_air`, трек 1, звук 352800/352800. Повторное
  приглашение с тем же логином создано и принято (затем temp-аккаунт удалён при очистке).
- Скриншоты `prod-2.1.4-recheck-account-block-dialog-1366.png`,
  `-account-blocked-collapsed-1366.png`, `-account-blocked-expanded-1366.png`,
  `-account-blocked-390.png`, `-account-delete-dialog-1366.png`, `-account-deleted-1366.png`.

### Удаление станции через Settings (PROD-213-01)
Temp-станция `p16r-s2-4ca5b8` (1 трек, on_air): «Удалить радио» → preview (имя/slug, 1 трек,
«Сейчас в эфире — будет остановлен», Overflow 390=0; скриншоты preview 1366/390) → подтверждение
названием (disabled до совпадения, mismatch hint) → «Удалить навсегда» → HTTP 200, переход
`/admin/all-stations`, toast «Радио удалено», без terminal error и без reload, scoped onboarding
key удалён, ключ другой станции сохранён, `sessionStorage vd.admin.station` очищен. После:
в списке станции нет, state 404, public now-playing 404, mp3 HEAD 404; `/srv` и `/etc` каталоги
отсутствуют, юниты inactive, пользователь удалён, mount refs 0, platform row null. Станция 1 и
Vanilla продолжили звучать (352800/352800). Скриншот `prod-2.1.4-recheck-delete-success-1366.png`.

### Приглашения/ошибки
Invite unassigned: без запрещённой строки, «Создайте аккаунт, чтобы запустить собственное радио.»;
assigned: «Доступные станции: Vanilla Dream Radio», «Можно создавать свои радиостанции»;
overflow 390=0; невалидный invite показывает очищенный текст «Приглашение недействительно.
Запросите новое приглашение у владельца.» без raw/stack/дубля. Скриншоты
`prod-2.1.4-recheck-invite-1366.png`, `-invite-390.png`.

### PlayerBar / AMEND-1 / визуал
Owner (Vanilla, read-only) и admin (temp station1), viewports 1920/1366/1024/390/320/844×390:
- max |центр `.pb-center` − центр `.player-bar`| = **0 px**, overflow = **0** у обоих; `.pb-engine`
  1 owner / 0 admin; слова «Локально» нет; кнопки имеют aria-label/title.
- Cover 288×288 на desktop 1920/1366 (owner и admin), fallback `.cover__station-logo` 288×288 на
  temp-станции без обложки (скриншот `prod-2.1.4-recheck-cover-fallback-1366.png`).
- Contrast (owner Overview): primary label **12.01**, primary URL **5.65**, non-primary label
  **14.98**, non-primary URL **7.05** (все ≥4.5; label > URL).
- Settings Δ0: `.settings-panel--about` vs `.settings-panel--broadcast` top delta = **0** на
  1920 и 1366, overflow 0.
- AMEND-1: ровно одна нейтральная ссылка `btn btn--ghost overview-public-link` «Публичный плеер»
  в `main.main .page-header` справа/после broadcast (owner `/vanilla-dream/`, admin
  `/p16r-s1-4ca5b8/`); 0 в sidebar/mobile/nav/station-selector/onboarding; при переключении
  станции через UI href меняется `/vanilla-dream/ → /p16r-s1-4ca5b8/`; mobile 390/320: 1 ссылка,
  высота 44 px, focus outline 2px solid, overflow 0. Скриншоты
  `prod-2.1.4-recheck-playerbar-owner-1366.png`, `-owner-390.png`, `-admin-1366.png`,
  `-admin-390.png`.

### Публичный плеер и оба домена
- Оба домена: `/vanilla-dream/` 200, `/origins.json` 200, M3U/PLS 200 и содержат MP3 только
  своего origin; now-playing `on_air/playing`; public stations 200; legacy/internal 404.
  ffmpeg 2с PCM **352800** на обоих; `ffprobe` Vanilla поток `128000` bps на обоих.
- Healthy primary: metadata origin/role `primary`, audio origin пуст, reserve banner отсутствует,
  overflow 390/320 = 0; скриншоты `prod-2.1.4-recheck-public-healthy-1366.png`, `-390.png`.
- Primary metadata 503 через Playwright route: metadata уходит на reserve, клик Play запускает
  реальный reserve-поток (`currentTime` 0.258 с, paused=false, error=null, 1 audio); при
  возврате primary metadata снова primary, audio остаётся reserve с тем же src/currentSrc,
  paused=false, 1 audio, `currentTime` выросло 0.258 → 6.761; повторный 503 → metadata reserve,
  audio reserve продолжает идти (9.043 с); разрыва аудио нет. Скриншоты
  `prod-2.1.4-recheck-public-reserve-audio-1366.png`, `-public-recovered-1366.png`.

## 7. Очистка и baseline parity

- Temp-станции удалены (station2 через Settings UI, station1 и failed temp — owner API);
  temp-аккаунты удалены/уже отсутствуют; 5 temp-приглашений и 3 temp `slug_history` удалены
  точечно; лишние сессии (owner-сессия recheck и temp-сессии) удалены; idempotency/станционные
  назначения/пароли-сбросы temp-аккаунтов удалены.
- Перед SQL создан backup platform DB (`quick_check=ok`, 307200 байт, sha256
  `864b478bc0636b1178e85ecf7b8da1e192a2a9df713f9a313017cbb7fbf64733`), затем удалён с VPS.
- **Итог platform DB:** accounts 4 (исходные id/роли/revoked/revision совпали), stations 1
  (`vanilla-dream`, rev 4), station_admins 1, invitations 6 (исходные id), sessions 2 (исходные
  owner), password_reset_tokens 0, slug_history 3 (исходные), idempotency_keys 4 (исходные),
  disk_reservations 0, platform_operations 0, platform_settings 17; audit сохранён и вырос:
  155 → **189** строк, max id 174 → **208**. Audit содержит account.block/unblock/delete и
  station.delete.begin/complete события (история сохранена).
- **Temp-ресурсы:** каталоги `/srv`/`/etc` трёх temp-станций отсутствуют, юниты inactive,
  пользователи `vdradio-st_*` удалены, ссылок в `icecast.xml` 0; в `/srv`/`/etc` осталась только
  `st_105239ab2e39`; пользователи только `vdradio`, `vdradio-st_105239ab2e39`.
- **Vanilla после:** PIDs API/backend/Liquidsoap `599164/599156/535065` и Icecast `3009603` не
  менялись; quick_check `ok`, schema 8, tracks 140, playlists 2, playlist_tracks 140,
  `playback_operations` 0, settings совпали, history 8900 → 8907 (прирост); gateway `/api/public/stations`
  содержит только `vanilla-dream on_air/playing`; Icecast Vanilla `bitrate=128`; Adminbot
  `/healthz` 200, сервис active; DNS-таймеры active.
- 28 компактных PNG `prod-2.1.4-recheck-*.png`, JSON, `scripts/` (14 файлов), `logs/` (10
  санитизированных логов) в каталоге evidence; `/tmp/opencode/p16-prod-recheck/` удалена после
  сборки evidence; tracked-дерево worktree чистое (только untracked evidence + `frontend/node_modules`);
  секреты в evidence проверены сканом (0 совпадений).

## 8. Ограничения

- Transient pre-apply retry (искусственный сбой effective-settings push) на production не
  инжектировался; покрыт backend/controlled-тестами. Production подтвердил успешный pre-apply и
  operation-aware start/restart.
- Для чистого свидетельства 128→192 станция была предварительно возвращена с 192 на 128
  продуктовым operation-aware start после отладочного прогона; в основном замере
  128→192 подтверждён ровно один restart (`liquidsoap_started_count=1`).
- В журнале `admin_bot.service` во время окна присутствуют внешние stop/start события, не
  инициированные этим recheck; сервис оставался active/healthy, Adminbot не затрагивался.
- Матрица PlayerBar для состояний stopped/error/audio и прочие состояния на production
  исчерпывающе не переснималась (измерены on_air owner/admin на 6 viewport + cover/contrast/
  settings/AMEND-1); полная матрица покрыта предыдущим candidate-bound `render-final-3` evidence.
- Локальный mock и Chromium этим recheck не запускались; все Playwright contexts закрыты.
  Старые evidence (`production-final/`, `render-final*`) не изменялись; код/тесты/планы не
  редактировались.

## 9. Сохранённые пути

- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-recheck/production-live-2.1.4-recheck.md`
- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-recheck/prod-2.1.4-recheck-results.json`
- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-recheck/prod-2.1.4-recheck-*.png` (28)
- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-recheck/scripts/` (14)
- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-recheck/logs/` (10)
