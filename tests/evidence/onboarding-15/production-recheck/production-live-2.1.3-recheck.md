# Release 2.1.3 — production recheck после фикса PROD-213-01 (VD-RADIO-ONBOARDING-15-PROD-VERIFY)

**Вердикт: PASS.** Материальный дефект `PROD-213-01` (удаление станции из Настроек
застревало на «Станция не найдена или удалена» без перехода и очистки onboarding state)
на развёрнутом кандидате **`293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`** не воспроизводится
и исправлен; успешный DELETE, network-error, client timeout 120с и повторный реальный
DELETE, а также 404-параллельное удаление и close hidden проверены через реальный UI/backend.
Остальные проверенные production-сценарии также PASS.

- **Кандидат/код:** `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58` (`VERSION=2.1.3`),
  worktree `/scratch/vdr-o15-prod` HEAD `57940ad`, tracked-дерево чистое (только untracked
  evidence и `frontend/node_modules`). `/opt/vanilla-dream-radio/current` →
  `/opt/vanilla-dream-radio/releases/293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`,
  git HEAD release = `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`.
- **Production:** `https://vanilla-dream.cc.cd` (primary),
  `https://vanilladream.duckdns.org` (reserve). Окно recheck: **2026-12-16
  03:56:28–04:09:26 UTC** (baseline 03:56:28, cleanup/parity 04:09:26).
- **Executor:** независимый non-authoring executor. Tracked-код/тесты/планы не
  изменялись, коммиты/push не выполнялись. Production-изменения только в рамках
  приёмки (две временные станции, приглашённый admin, приглашение, сессии, тестовый MP3
  и временный seed в localStorage/15 сек. route-hold при проверке), всё временное
  удалено/восстановлено. Adminbot, Caddy/DNS/BIND/DNSHE/сертификаты, Vanilla Dream
  (кроме чтения/проверок), чужие аккаунты/станции и harness не изменялись.
- **Секреты:** пароли, cookies/session tokens, invite token, ключи и содержимое
  конфигов в evidence/логи не попали; автоматический скан evidence по значениям
  защищённых/temp-файлов — 0 совпадений. Старый untracked
  `tests/evidence/onboarding-15/production-final/` (отчёт и PNG по `828107f` с дефектом)
  сохранён без изменений как история.
- **Evidence-файлы:** [`prod-2.1.3-recheck-results.json`](prod-2.1.3-recheck-results.json);
  46 компактных PNG `prod-2.1.3-recheck-*.png` (7 МБ) в этом каталоге. Временная
  директория `/tmp/opencode/o15-prod-recheck/` и remote backup удалены; локальные
  Chromium завершены.

## 1. Deploy identity / health / baseline — PASS

- Symlink/release/git/VERSION совпадают (`293c228…`, `2.1.3`). Frontend assets на обоих
  доменах и deployed build совпали побайтно:
  `index.html` sha256 `e241a9d4c3a086beba2284a8437834cf170b8cd4b235b3b876932574d82f2f6b`,
  `assets/index-CXoia1Zr.js` sha256
  `e5b9aa63331f42f26bf487cf49e5f3415fef5ba6ef0b0036258bb84fa3966d78`,
  `assets/index-CfmFTYw4.css` sha256
  `4ba726a2845a3f05d6d3de0ff19f96c56ac4d528156754420dd60f89765ccdff`.
- Active: `vanilla-dream-radio-api`, `vanilla-dream-radio-provision`,
  `vanilla-dream-radio-icecast`, `admin_bot`,
  `vanilla-dream-radio-station@st_105239ab2e39`,
  `vanilla-dream-radio-liquidsoap@st_105239ab2e39`,
  `vanilla-dream-radio-dns-primary`, `vanilla-dream-radio-dns-monitor.timer`,
  `vanilla-dream-radio-backup.timer`, `vanilla-dream-radio-dnshe-renew.timer`.
  Adminbot `/healthz` 200; gateway `/api/public/stations` 200 — только `vanilla-dream`,
  `on_air`; Icecast source Vanilla live (`audio/mpeg`, 128 kb/s, 2ch/44.1kHz).
- Legacy `/radio.mp3`, `/api/public/now-playing`, `/api/internal/health`, `/internal/health`
  — 404 на обоих доменах. `/origins.json` на обоих: primary
  `https://vanilla-dream.cc.cd`, reserve `https://vanilladream.duckdns.org`, allowlist оба.
  Сертификаты Let's Encrypt valid: cc.cd до 2027-03-14 05:02:09 GMT, duckdns до
  2027-02-22 18:02:02 GMT. Owner `/api/platform/domains`:
  `registration.action=not_due`, `error_code=null`, `auto_renew=true`,
  expires `2027-12-14T00:52:32.000Z`.
- **Baseline (03:56:28Z, mode=ro WAL-aware):** platform `quick_check=ok`; accounts 4 —
  owner `Henry-Case-dev` (`acc_fb546a717cf5`), admin `test` (`acc_838bf78695ca`, уже
  отозван до recheck `2026-12-16T02:43:27.750Z`), `test1` (`acc_8d289be41cd1`),
  `test2` (`acc_a8bebf92f41c`); stations 1 (`st_105239ab2e39` / `vanilla-dream`);
  station_admins 1; invitations 6 (`inv_972f7dd20a32`, `inv_cbe926093f22`,
  `inv_75b1ed740f24`, `inv_81b363578a8d`, `inv_9b6aa3602d8c`, `inv_6969cabf1bc5`);
  sessions 2 owner (`ses_0be0c40aef828ee0aa6ba087`, `ses_3eba6824ecd808017690dce0`);
  slug_history 3 (`testovoe`, `testovoe-radio`, `vanilla-dream`); `disk_reservations=[]`,
  `platform_operations=[]`, idempotency_keys 4, backups 0, disk_reserve_bytes
  `3221225472`; audit_log count 117 / max id 136 / last `2026-12-16T03:06:36.083Z`.
  Этот baseline уже содержал следы предыдущей production-активности (test/test1/test2,
  приглашения, slug `testovoe`); они **не** затрагивались, очищались только собственные
  временные строки recheck.
- Vanilla DB: `quick_check=ok`, 140 треков, 2 плейлиста (`fc51728a48404aa191446b13ad73da11`
  «Приснись нам, Земля», `library` «Вся медиатека»), 140 playlist_tracks, history 8719,
  settings `bitrate=128`, `default_transition=after_track`, `desired_state=playing`,
  `schedule_enabled=0`, `timezone=Asia/Magadan`, `station_name=Vanilla Dream Radio`,
  `public_base_url=https://vanilla-dream.cc.cd`. PID Vanilla backend `363527`, Liquidsoap
  `4145208`.

## 2. Реальный основной сценарий — PASS

**Owner UI и приглашение.** Owner вошёл через реальный `/admin/login` (существующий
защищённый источник credentials; значение не выводилось), `/api/auth/me` — owner,
`stations=['vanilla-dream']`. В `/admin/settings/admins` через «Пригласить» создано
приглашение `inv_82c0330efe91` (`can_create=true`, без станций, TTL 72 ч, до
`2026-12-19T03:59:12.564Z`); ссылка с токеном сохранена только в приватном temp-файле.
Invite-страница в чистом контексте: 1366/390, overflow 390=0
(`-invite-1366.png`, `-invite-390.png`).

**Принятие в чистом browser context.** Логин `onb213fixadmin97a5` (пароль введён в UI и не
сохранён в evidence), принят через `/invite/<token>`; подтверждённая сессия
`/api/auth/me` — `role=admin`, `can_create=true`, `stations=[]`, account
`acc_5d252d304068`. Onboarding:
- Шаг 1: диалог «Создать радио» открыт автоматически один раз, блок «Первый эфир /
  Шаг 1 из 3 / Создайте своё радио», account `localStorage` = `{"status":"active"}`.
- X → честное пустое «Нет доступных станций», ровно одна primary «Создать радио»,
  «Первый запуск» виден, `{"status":"skipped"}`; reload и новая вкладка `/admin` не
  открывают диалог самопроизвольно (0/0).
- «Первый запуск» → `{"status":"active","resumed":true}`, диалог создания активен.
- Создана станция `st_74c2e3662421`, slug `onb213fix-97a57d`, название «Fix 213 Проверка»,
  случайный логотип; `POST /api/admin/stations` 201, реальный provisioning. Переход строго
  на `https://vanilla-dream.cc.cd/admin/stations/onb213fix-97a57d/library` (query снят),
  штатный UploadDialog открыт один раз, блок «Шаг 2 из 3» активен,
  `desired=stopped/status=off`, POST `/station/start` = 0 (автостарта нет). Reload
  повторно диалог не открывает.
- Пустая медиатека: «Добавьте музыку» / «Загрузите хотя бы один трек, чтобы запустить
  эфир», одна CTA «Загрузить музыку», dropzone, toolbar=0/table=0, CTA запуска
  отсутствует; overflow 390=0.
- Загрузка через штатный UploadDialog: реальный MP3 `recheck-tone.mp3` (48 470 Б, 12 с,
  ID3 «Recheck 213 Tone»), UI «Добавлено: 1», сервер `/tracks` total=1/library.bytes
  48 470. Появилась CTA «Перейти к запуску эфира»; скриншоты `-library-empty-1366/390.png`,
  `-upload-added-1366.png`, `-library-track-1366.png`.
- CTA → Overview: блок «Шаг 3 из 3 / Запустите эфир», источник «Вся медиатека»
  (`library`), режим `playlist`, кнопка `broadcast-btn--start` с label «Запустить эфир»,
  статус «Эфир остановлен», `desired=stopped`, `startPosts=0`. Overflow 390=0.
- Явный старт: observed «Эфир запускается…», POST `/station/start` 200 →
  подтверждённый `on_air` (`status=on_air`, `desired=playing`, public `now-playing`
  `on_air`, `state_revision=4`, UI «Ваше радио в эфире», main label «Остановить эфир»,
  kind `on_air`).
- **Первый звук (ffmpeg):** primary
  `https://vanilla-dream.cc.cd/onb213fix-97a57d/radio.mp3` — **352 800 Б PCM** за 2 с;
  reserve `https://vanilladream.duckdns.org/onb213fix-97a57d/radio.mp3` — **352 800 Б PCM**
  за 2 с; оба ok.
- Публичный плеер в новой вкладке: `https://vanilla-dream.cc.cd/onb213fix-97a57d/`,
  название станции видно; `state_revision` админки 5 → 5, статус `on_air` не изменился.
  «Скопировать ссылку на эфир» после clipboard API дала точный URL
  `https://vanilla-dream.cc.cd/onb213fix-97a57d/radio.mp3` (clipboard exact=true).
- **Реальные localStorage/sessionStorage ключи (без секретов):** до «Готово» —
  `vd.onboarding.v1:station:acc_5d252d304068:st_74c2e3662421` (`{"status":"active"}`),
  `vd.onboarding.v1:account:acc_5d252d304068` (`{"status":"active"}`),
  `sessionStorage['vd.admin.station']='onb213fix-97a57d'`; после «Готово» — оба ключа
  `{"status":"completed"}`, sessionStorage всё ещё slug; после reload блок onboarding
  не возвращается (0), станция остаётся `on_air` (`state_revision=5`).
- Остановка эфира через штатную кнопку в Overview: UI «Запустить эфир»/«Эфир остановлен»;
  API `desired=stopped, status=off, reason=stopped_by_owner` (`state_revision=6`).
  Скриншоты 1366/390 ключевых состояний: `-step1-1366/390`, `-skip-1366/390`,
  `-resume-1366`, `-library-empty-1366/390`, `-upload-added-1366`, `-library-track-1366`,
  `-overview-step3-1366/390`, `-final-onair-1366/390`.

## 3. PROD-213-01 — исправление подтверждено на production (PASS)

**Preview удаления станции с 1 треком (owner UI из Настроек).** Owner открыл
`/admin/stations/onb213fix-97a57d/settings` → «Удалить радио» → диалог «Удалить радио?».
Preview: «Треков (активных) 1 трек», «Объём данных 248 КБ», «Музыка 47,3 КБ»,
«Обложки 0 Б», «База данных 200 КБ», «Эфир Остановлен», без «Неизвестно»; overflow 390=0.
Скриншоты `-delete-preview-1366.png`, `-delete-preview-390.png`. В owner-браузер перед
удалением засеяны scoped onboarding ключи (целевой `...:acc_5d252d304068:st_74c2e3662421`,
другой `...:acc_other:st_74c2e3662421`, сохраняемый `vd.onboarding.v1:station:acc_keep:st_keep`,
account `acc_other`) и `sessionStorage['vd.admin.station']='onb213fix-97a57d'`.

**(a) Network error (`route.abort('failed')` до сервера, 1 прерванный DELETE).** UI остался
на `/admin/stations/onb213fix-97a57d/settings`, диалог открыт, показана ошибка «Нет связи
с сервером. Проверьте подключение и повторите попытку. Нет связи с сервером. Проверьте
состояние станции и повторите попытку.», busy=false (кнопка «Удалить навсегда» снова
enabled), terminal «Станция не найдена или удалена» отсутствует, success-toast
«Радио удалено» отсутствует, навигации нет, scoped-ключи/keep-ключ/`vd.admin.station`
сохранены; серверный `delete-preview` по-прежнему 200 (станция существует).
Скриншоты `-delete-network-error-1366/390.png`.

**(b) Client timeout 120с.** Playwright `page.clock.install` + `fastForward(120_500 мс)` на
стороне теста (продукт не менялся), при этом DELETE-запрос удерживался на route-слое и
**не дошёл до сервера**: после таймаута `GET delete-preview` вернул 200 с тем же
`station_id=st_74c2e3662421`, `deleting=false`. Пока запрос удерживался: диалог и
Настройки открыты, URL settings, terminal не появился. По истечении 120с показана честная
ошибка «Превышено время ожидания удаления. Проверьте состояние станции и повторите.» и
hint «Сервер мог ещё завершать удаление. Проверьте данные станции и повторите попытку или
закройте окно.», busy снят (`deleteDisabled=false`), confirm name сохранён, scoped-ключи и
`vd.admin.station` сохранены, success-toast/навигации нет; dialog/URL remain. Скриншоты
`-delete-timeout-error-1366/390.png`.

**(c) Повторный реальный DELETE (retry).** DELETE был отправлен на реальный backend; его
ответ `route.fetch()` реально удалил станцию (`200`, body keys `ok, deleted_station_id,
slug, correlation_id, backups_preserved, backup_files, backup_bytes, station_dir_removed`,
`ok=true`, `station_dir_removed=true`) и удерживался 5 с перед `fulfill` для наблюдения
in-flight:
- В полёте (через ~1.3 с): URL settings, диалог открыт, busy=true (кнопка disabled),
  settings heading виден, scoped-ключ станции ещё есть, terminal-наблюдатель (MutationObserver
  на текст «Станция не найдена или удалена») **не сработал** (`terminalSeen=false`), success
  toast отсутствует. Фоновые запросы при уже удалённой на сервере станции реально получили
  **9 × 404** (`/api/public/stations/<slug>/now-playing` ×6,
  `/api/admin/stations/<slug>/config`, `/api/public/stations/<slug>/events`,
  `/api/admin/stations/<slug>/station/status`). Скриншоты `-delete-inflight-1366/390.png`.
- После подтверждённого ответа: **replace-переход на `/admin/all-stations`** (URL
  `/admin/all-stations`), показан success-toast «Радио удалено» (видим), terminal-экрана
  «Станция не найдена или удалена» не было ни в полёте, ни после (`terminalSeen=false`,
  `terminal=false`), станция исчезла из списка/auth (`/api/auth/me` и
  `/api/admin/stations`: только `vanilla-dream`), название станции отсутствует в UI.
- **Очистка state:** целевой scoped-ключ станции (для обоих аккаунтов) удалён;
  сохраняемые `vd.onboarding.v1:station:acc_keep:st_keep` и
  `vd.onboarding.v1:account:acc_other` остались; `sessionStorage['vd.admin.station']=null`;
  итоговые localStorage onboarding-ключи — только keep/account. Скриншоты
  `-delete-success-1366/390.png`.
- **Reload/back:** reload остаётся на `/admin/all-stations` без terminal; back не
  возвращает удалённую станцию (уходит на blank), terminal нет.
- **Серверные ресурсы:** `DELETE` response `station_dir_removed=true`; каталоги
  `/srv/vanilla-dream-radio/stations/st_74c2e3662421` и
  `/etc/vanilla-dream-radio/stations/st_74c2e3662421` отсутствуют, units/Unix user/group
  `vdradio-st_74c2e3662421` отсутствуют, mount `/s-st_74c2e3662421.mp3` отсутствует,
  slug `/api/public/stations/onb213fix-97a57d/now-playing` = 404; аудит
  `station.delete.complete` в `2026-12-16T04:05:33.206Z`.

**Пустая станция (0 треков) + реальный parallel-404.** Вторая временная станция
`st_eb1a8a50a850` / `onb213fix-empty-46bc` «Fix 213 Пустая 46bc» создана через owner UI.
Preview в Настройках: «Треков (активных) 0 треков», «Музыка 0 Б», «Эфир Остановлен», без
«Неизвестно» (`-delete-empty-preview-1366.png`). При открытом диалоге станция удалена
другим owner-вызовом API (`DELETE` 200 `ok=true, station_dir_removed=true`); диалог и
Настройки остались смонтированы, terminal не появился. После подтверждения названием
DELETE вернул 404: честная ошибка «Станция не найдена. Станция не найдена или уже
удалена. Закройте окно, чтобы вернуться к списку станций.», preview facts исчез,
confirm/delete disabled, «Отмена» enabled, dialog открыт, URL settings, terminal
отсутствует, success-toast отсутствует, scoped-ключ станции сохранён (честно — без
ложной очистки). По «Отмена» диалог закрыт → **`/admin/all-stations`**, terminal нет,
список без удалённой станции, сохраняемый keep-ключ на месте; аудит
`station.delete.complete` в `2026-12-16T04:05:49.634Z`. Скриншоты
`-delete-parallel-404-1366/390.png`, `-delete-parallel-closed-1366.png`.

**Ограничение production:** реальный серверный `delete_incomplete`/tombstone с намеренным
сбоем очистки на production не инсценировался (нельзя безопасно ломать очистку/диск живой
платформы). Он подтверждён независимым mock-render `render-final2` (18/18) и unit/Playwright
тестами; на production подтверждены реальные success, network abort до сервера, клиентский
120с timeout с удержанным запросом, реальный retry success, 0-tracks preview и реальный
parallel-404 закрытие.

## 4. Визуал / ACL / доступность — PASS

- **Обзор (реальная временная станция, fallback обложки):** 288×288 на 1920×1080 и
  1366×768 (`data-empty=true`), 390×844 → 224×224, overflow X=0. Контраст
  `.links-panel .link-row--primary .link-row__url` — **5.65:1** (`rgb(170,164,181)` на
  `rgb(47,43,62)`), primary label — **12.01:1**. На реальном Overview grouped links
  отдают `description=null`, поэтому `.link-row--primary .link-row__hint` в DOM
  отсутствует (count=0); тот же muted-токен измерен на URL — 5.65:1 (наблюдение, не
  дефект контраста).
- **Settings admin/owner:** admin clean — top about/broadcast 98/98 (`Δ=0`), canonical
  preview 1 (host виден 1 раз), 3 disabled «Сохранить», «Отмена»/«Нет изменений»/«Есть
  изменения» отсутствуют, single-tab strip отсутствует, опасных действий 0; dirty —
  «Сохранить» активна, «Отмена» 1, «Есть изменения» есть; после «Отмена» clean восстановлен;
  overflow 390=0. Owner — tabs «Станция/Администраторы/Платформа», «Опасные действия»/
  «Удалить радио» 1, top edges 156/156 (`Δ=0`), canonical 1, overflow 390=0; clean/dirty
  аналогично. Скриншоты `-settings-admin-clean-1366/390.png`,
  `-settings-admin-dirty-1366.png`, `-settings-owner-clean-1366/390.png`,
  `-settings-owner-dirty-1366.png`.
- **PlayerBar/ACL:** admin — `player-bar--admin`, `.pb-engine`=0, owner-блок=0;
  `/api/platform/admins`, `/services`, `/disk` → 403, прямой `/admin/settings/platform`
  показывает «Раздел доступен только владельцу платформы.», platform-карточек/tabs нет
  (`-admin-boundary-1366.png`). Owner — `player-bar--owner`, `.pb-engine`=1, owner engine
  block=1; owner endpoints 200; диалог «Перезапустить радиоплатформу?» открыт и закрыт
  кнопкой «Закрыть» без запуска: POST `/api/platform/services/radio/restart` = 0,
  `platform_operations=[]` (`-owner-restart-dialog-1366.png`).
- **Touch/focus/motion:** `.first-broadcast__link` — 24 px height на desktop 1366,
  44×44 на coarse-pointer mobile 390; keyboard Tab focus — `outline 2px solid
  rgb(188,161,244)` на ссылках/кнопках; `prefers-reduced-motion: reduce` —
  transition/animation duration `1e-05s`.

## 5. Оба домена / fallback / регрессия — PASS

- HTTP на обоих доменах: `/api/public/stations`, `/api/public/stations/vanilla-dream`,
  `/now-playing` 200; `/vanilla-dream/radio.mp3` 200 `audio/mpeg` (прочитано 3569 Б);
  `.m3u` 200 `audio/x-mpegurl` с `#EXTM3U` и URL своего домена; `.pls` 200
  `audio/x-scpls` с `[playlist]`/URL своего домена; `/origins.json` 200; legacy/internal
  404 на обоих. `ffmpeg` Vanilla: primary и reserve — по **352 800 Б PCM** за 2 с.
- **Healthy primary (1366/390):** metadata origin/role `primary/primary`, lastWorking
  primary, надписи «Подключено через резервный адрес»/`.public-connection-note`/
  `.player-links__connected` нет; About `vanilla-dream.cc.cd · основной`; Links primary
  connected=true, reserve false; локальный play: один `<audio>`, `src=.../vanilla-dream/radio.mp3`
  primary, `paused=false`, `currentTime 0.37→1.37 c`, reserve-запросов 0; overflow 390=0.
- **Healthy reserve:** metadata `reserve/reserve`, About
  `vanilladream.duckdns.org · резервный` без primary; Links reserve connected=true;
  локальный play reserve `0.36→1.26 c`, один `<audio>`; overflow 390=0.
- **Fallback/recovery:** с abort только primary `/api/public/**` metadata/audio ушли на
  reserve (`metadataRole=reserve`, после play `audioOrigin=reserve`, About metadata+audio
  `резервный`, ложной надписи/класса нет), reserve MP3 `0.36 c`. После снятия abort
  штатный recheck вернул metadata на primary за **8196 мс**: About
  `vanilla-dream.cc.cd · основной` + аудиопоток `vanilladream.duckdns.org · резервный`,
  Links оба connected=true; активный reserve-поток не прерван: один `<audio>`, тот же
  reserve `src`, `paused=false`, `currentTime 2.01 → 10.21 → 11.11 c`. Новый play после
  stop/start пошёл через primary (`src=https://vanilla-dream.cc.cd/...`, `0.37 c`).
  Повторная блокировка в чистом context снова дала fallback на reserve; overflow 320/390=0;
  page errors 0, console errors — только ожидаемые network-abort (15).
- Скриншоты: `-public-healthy-primary-1366/390.png`,
  `-public-healthy-reserve-1366/390.png`, `-public-fallback-1366.png`,
  `-public-recovered-1366.png`, `-public-recovered-primary-1366.png`,
  `-public-refallback-320/390.png`.

## 6. Очистка / baseline parity — PASS

- Временный admin `onb213fixadmin97a5` (`acc_5d252d304068`) отозван через реальный owner
  UI: `DELETE /api/platform/accounts/acc_5d252d304068` → 200 `ok=true`,
  `account.revoked_at` присутствует. Временные станции `st_74c2e3662421` и
  `st_eb1a8a50a850` удалены (main — штатным UI с переходом на `/admin/all-stations`;
  empty — owner API в parallel-404 сценарии и штатным закрытием диалога); каталоги
  `/srv`/`/etc`, units, Unix users/groups и Icecast mounts этих станций отсутствуют.
- Перед точечной очисткой platform DB сделан backup `/tmp/o15-recheck-platform-backup.db`
  (294 912 Б, sha256 `51209d507079e01cc14ec99b673703bd91139169e2891523da72152834637bb5`,
  `quick_check=ok`; после сверки файл и sidecars удалены). Удалены только собственные
  строки recheck: accounts 1 (`acc_5d252d304068`), invitations 1 (`inv_82c0330efe91`),
  sessions 1 (owner-сессия recheck), slug_history 2 (`onb213fix-97a57d`,
  `onb213fix-empty-46bc`), idempotency_keys 2 (temp admin и owner-создание empty-станции),
  station_admins/station_anu_state/disk_reservations/platform_operations — 0 к удалению.
  **Audit-журнал сохранён как история:** count 117 → 128, max id 136 → 147, последний
  `2026-12-16T04:08:34.571Z`.
- **Финальный parity (04:09:26Z):** accounts 4 (те же id/состояния, включая
  сохранённые test/test1/test2), invitations 6 (те же id), sessions 2 (те же id/account/
  created/expires; у baseline-сессии `ses_3eba…` штатно обновился `last_seen`), station_admins 1,
  stations 1 (`vanilla-dream`), slug_history 3, disk_reservations `[]`,
  `platform_operations=[]`, idempotency_keys 4, station_anu_state только Vanilla, backups 0,
  disk_reserve_bytes `3221225472` — совпало с baseline. Orphan-ресурсов нет: `/srv` и
  `/etc` станционные каталоги, users/groups, systemd units и Icecast mounts — только
  Vanilla `st_105239ab2e39`; remote `/tmp` очищен.
- **Vanilla Dream:** 140 треков, 2 плейлиста (тот же состав), 140 playlist_tracks,
  settings те же, `desired_state=playing`, `quick_check=ok`, history 8719 → 8723 (+4
  штатно); PID backend 363527 и Liquidsoap 4145208 не менялись; API PID 363535 (deploy
  01:30, до recheck). Все 10 сервисов active; Adminbot active `/healthz` 200; Caddy/DNS/
  BIND/DNSHE/сертификаты не менялись; DNS registration `not_due`.

## 7. Ограничения и замечания

- Материальных production-дефектов не найдено. `PROD-213-01` — **resolved** на `293c228`.
- Серверный реальный `delete_incomplete`/tombstone с намеренным сбоем очистки на
  production не инсценировался; он подтверждён независимым mock-render `render-final2`
  (18/18) и регрессиями, а на production проверены реальные success, network abort,
  client timeout 120с (page.clock ускорение на клиенте, запрос удержан до сервера),
  retry success, 0-tracks preview и parallel-404 закрытие.
- На реальном Overview grouped links не рендерят `.link-row__hint` (`description=null`);
  primary URL с тем же muted-токеном измерен 5.65:1.
- В baseline присутствовали чужие/ранее созданные аккаунты и строки (`test`, `test1`,
  `test2`, `testovoe` и др.); они сохранены без изменений, очищались только собственные
  временные строки recheck.
- Секреты не выводились и не сохранялись; временные credential/token/storage-файлы и
  `/tmp/opencode/o15-prod-recheck/` удалены. Старое evidence `production-final/` сохранено
  как история.
