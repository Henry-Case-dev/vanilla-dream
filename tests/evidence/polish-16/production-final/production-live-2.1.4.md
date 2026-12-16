# VD-RADIO-POLISH-16-PROD-VERIFY — production acceptance 2.1.4

**Вердикт: FAIL** — подтверждён материальный дефект production-интеграции контракта STATE.
Остальные проверенные области (приглашения/циклы, аккаунты, удаление станции, реальный
сбой/автовосстановление движка, PlayerBar/AMEND-1, публичный плеер и оба домена,
очистка/паритет) прошли. Код не изменялся, коммитов/push/деплоя не было.

- **Кандидат:** `e021b1532c1179862453929609ddd619efdf42c9` (`VERSION` 2.1.4),
  `/opt/vanilla-dream-radio/current` → `/opt/vanilla-dream-radio/releases/e021b1532c1179862453929609ddd619efdf42c9`,
  Git HEAD релиза совпадает; worktree `/scratch/vdr-p16-prod` (HEAD `82bee85`, только docs/evidence поверх `e021b15`).
- **Домены:** primary `https://vanilla-dream.cc.cd`, reserve `https://vanilladream.duckdns.org`;
  ассеты совпадают на обоих: `index-CwULI3Sm.js`, `index-BglHV_ro.css` (sha256 совпали с
  задеплоенным билдом), HTML sha256 `2b406bd496cca5aa0752c5f3601be2d8e8ec0a67e4aa9d786ace3720b8f656c6`.
- **Окно проверки:** 2026-12-16 10:58–11:35 UTC. Production-мутации только временными станциями,
  приглашениями, аккаунтами и сессиями; Vanilla Dream — только чтение/проверка; Adminbot,
  Caddy/DNS/BIND/DNSHE и сертификаты не менялись.

## 1. Материальный дефект STATE (FAIL)

**Причина (по задеплоенному коду, sha256 совпадает с `e021b15`):** gateway
`backend/app/platform/routes_admin.py` (sha256 `2523d393…`) явно регистрирует
`POST /api/admin/stations/{slug}/station/start|stop` (`legacy_station_start/stop` →
`_lifecycle_endpoint` → `run_lifecycle`/`stationctl`) до catch-all proxy. Запросы
frontend с `operation_id` и `Idempotency-Key` до станционного backend
`/api/admin/station/start|stop` (где реализованы `playback_operations`) не доходят.

Фактически на production:

- `POST /api/admin/stations/<slug>/station/start` вернул HTTP 200 и ключи
  `["ok","action","correlation_id","station","runtime","runtime_apply"]` — без
  `operation_id`/`phase`/`application`/`engine_synced`; `operation_id` и
  `Idempotency-Key` из запроса проигнорированы.
- `GET .../station/state` во всех циклах: `operation_id=null`, `phase=null`,
  `active_operation=null`, `last_operation=null`; в станционной БД
  `playback_operations` = **0 строк** после всех стартов/стопов/восстановления.
- `POST .../station/stop` также без operation-полей (legacy-ответ с `station_state_sync`).

**Наблюдаемые последствия для пользователя:**

1. **Ложная ошибка при обычном холодном старте/рестарте.** Воспроизведено на временной
   станции `p16-s1-774c27` (попытка 1): во время успешного запуска UI на **3350 мс**
   (68 сэмплов по 50 мс) показал `data-broadcast-kind="fault"`, кнопку **«Повторить запуск»**
   + «Остановить эфир» и подсказку «Станция должна вещать, но сервер сообщает о неисправности…»;
   шапка при этом «Тишина в эфире / Эфир восстанавливается…», PlayerBar «НЕТ МУЗЫКИ».
   Через 3.35 с станция реально вышла в эфир (`on_air`). Скриншот:
   `prod-2.1.4-false-fault-1366.png`.
2. **Потерянный ответ (`route.fetch()` → abort), один POST.** В двух прогонах:
   - UI показал `starting` вместе с устаревшей inline-ошибкой «Сервер сообщил об ошибке
     запуска эфира…» и без кнопки «Обновить» (`prod-2.1.4-lost-response-stale-error-1366.png`);
   - в другом прогоне UI дошёл до честного `unknown`/«Состояние уточняется» + «Обновить»
     без ошибок/toast, но **остался в unknown, когда сервер уже был `on_air`** — авто-подтверждение
     по `operation_id` невозможно, т.к. операции на сервере нет
     (`prod-2.1.4-lost-response-unknown-1366.png`).

В циклах 2–3 ложный fault не проявился (гонка), но отсутствие operation-полей и нулевое
`playback_operations` воспроизвелось так же. Контракт STATE (operation_id/phase, lost-response
reconciliation, non-final `starting/recovering` без ложных ошибок) через реальный пользовательский
entrypoint production не работает.

## 2. Фактические проверки

| Область | Результат | Ключевые факты |
| --- | --- | --- |
| Идентичность релиза/домены/инфра | PASS | symlink/HEAD/VERSION 2.1.4; хэши gateway/station/api_admin/playback_operations совпали с `e021b15`; оба домена отдают одинаковые ассеты; регистрация домена `not_due`, auto_renew; 10 сервисов active и Adminbot `/healthz` 200 на старте; legacy/internal 404 на обоих доменах. |
| Приглашения/визуал Invite | PASS | 4 временных приглашения через owner UI; тексты unassigned/assigned корректны, запрещённой строки нет; overflow 390 = 0 (`prod-2.1.4-invite-1366.png`, `-390.png`). |
| 3 полных цикла (invite→аккаунт→станция→онбординг→загрузка→эфир→ffmpeg→публичная ссылка→clipboard→Готово→стоп→рестарт) | FAIL (STATE) / PASS (функционально) | Циклы 1, 2, 3: реальные инвайты/аккаунты/станции `p16-s1-774c27`, `p16-s2-486775`, `p16-s3-486775`; onboarding шаги 1–3, skip/reload/resume (цикл 1), загрузка 1 MP3, `playback_operations=0`; холодный старт → `on_air`; ffmpeg 2 с PCM primary/reserve = **352800 байт** (циклы 1–3, рестарт 352800); публичная вкладка из header `/<slug>/` не меняет state_revision; clipboard точно равен `https://vanilla-dream.cc.cd/<slug>/radio.mp3`; «Готово» → ключи onboarding `completed`, reload скрывает блок; stop → `off`, restart → `on_air` с уникальными клиентскими operation_id. Во всех циклах start-response без operation-полей. |
| STATE ложный fault/lost response | **FAIL** | См. §1; `prod-2.1.4-false-fault-1366.png`, `prod-2.1.4-lost-response-stale-error-1366.png`, `prod-2.1.4-lost-response-unknown-1366.png`. |
| Реальный сбой/автовосстановление движка (только temp) | PASS | Остановлен Liquidsoap только `st_561ff05e77b7`; state endpoint перешёл `on_air → starting/engine_starting → on_air`; UI `on_air → starting «Запускается…» → on_air`; автовосстановление **8842 мс**; звук после восстановления primary/reserve по 352800 байт; `prod-2.1.4-engine-failure-1366.png`. Vanilla PID 533882/535065 не изменились. |
| Аккаунты (owner UI + API) | PASS | Исходно «Активных: 6 · Заблокировано: 1»; block temp-админа: диалог, toast «Доступ заблокирован», summary «Активных: 5 · Заблокировано: 2», collapsed `details.admins-blocked` «Заблокированные (2)», строка сохраняет станцию; station2 остаётся `on_air`, трек 1, звук 352800; старые cookie/API: `/api/auth/me` `authenticated:false`, tracks/upload/export/change-password = 401; focus/visibility завершает сессию, чистит `vd.onboarding.v1*`, `vd.upload.batch*`, `vd.export.job*`, `vd.admin.station`; blocked login 401. Unblock: диалог/тост, старые сессии не восстановлены, fresh login работает, станция доступна. Delete: подтверждение логином (disabled/несовпадение), строка исчезает без reload, toast, логин 401, станция/музыка/эфир сохранены; повторное приглашение с тем же логином и принятие работает (затем тестовый аккаунт удалён). Last-owner: UI пункты disabled с подсказками, API DELETE/block → 409 `last_owner`; неверная ревизия → 409 `revision_conflict`, отсутствующая → 422 `revision_required`; чужой станции/платформа → 403 ACL. Скриншоты `prod-2.1.4-account-*.png`. |
| Удаление станции через Settings (PROD-213-01) | PASS | Станция `p16-s3-486775`: «Удалить радио» → preview (имя/slug, 1 трек, «Сейчас в эфире — будет остановлен»), подтверждение названием (disabled до совпадения), «Удалить навсегда» → `/admin/all-stations`, toast «Радио удалено», без terminal screen и без reload, scoped onboarding/session ключи очищены, ключ другой станции сохранён; overflow 390 диалога 0; после: state 404, public now-playing 404, mp3 HEAD 404, `/srv` и `/etc` каталоги удалены, юниты inactive, пользователь удалён, mount в icecast.xml = 0. `prod-2.1.4-delete-preview-1366.png`, `-390.png`, `prod-2.1.4-delete-success-1366.png`. |
| PlayerBar / AMEND-1 / визуал | PASS | Owner (Vanilla, read-only) и admin (temp station1), viewports 1920/1366/1024/390/320/844×390: max |центр `.pb-center` − центр `.player-bar`| = **0 px**, overflow = **0** у обоих; `.pb-engine` = 1 owner / 0 admin; слова «Локально» нет; кнопки имеют aria-label/title; cover 288×288 на desktop (fallback 288 на admin temp), 248/224/224/200 на меньших; AMEND-1: ровно 1 нейтральная `btn--ghost` ссылка «Публичный плеер» в header (`/vanilla-dream/` → `/p16-s1-774c27/` при смене станции), 0 в sidebar/mobile/onboarding; mobile 390/320: высота ссылки 44 px, focus outline 2px solid, overflow 0; Settings header top 85, overflow 0. Скриншоты `prod-2.1.4-owner-overview-*.png`, `prod-2.1.4-admin-overview-*.png`, `prod-2.1.4-amend1-admin-390.png`. |
| Публичный плеер и оба домена | PASS | Оба домена: player 200, ffmpeg 2 с PCM 352800, M3U/PLS следуют запрошенному origin и содержат только его MP3, now-playing 200 `on_air/playing` с origin-специфичными URL, `/api/public/stations` 200, legacy `/radio.mp3`, `/api/public/now-playing`, `/api/internal/health` = 404. Healthy primary: metadata primary, audio origin пуст, нет reserve-caption; Links/About: текущее primary, metadata роль primary, audio kind 0, reserve 0. Primary metadata 503 → metadata reserve, клик Play → реальный audio reserve (`currentTime` растёт 0.20→12.09 с); возврат primary → metadata снова primary, audio остался reserve, src/currentSrc тот же, paused=false, 1 `<audio>`, `currentTime` выросло; повторный 503 → metadata reserve, audio reserve продолжает играть (15.31 с). Overflow public 390/320 = 0. Скриншоты `prod-2.1.4-public-*.png`. |
| Очистка и паритет baseline | PASS | Удалены temp-станции 1/2 (station3 через Settings), temp-аккаунты, 5 временных приглашений, 3 временных slug_history, тестовая owner-сессия и temp-сессии; перед SQL сделан backup platform DB (quick_check ok, sha256, 307200 байт) и удалён после проверки. Итог platform: accounts 4, stations 1 (`vanilla-dream`, rev 4), station_admins 1, invitations 6, sessions 2 (исходные owner), slug_history 3, idempotency_keys 4, password_reset 0, platform_operations 0, disk_reservations 0; audit сохранён (155 строк, max id 174 ≥ 128/147). Temp ресурсы: каталоги `/srv`/`/etc` удалены, юниты inactive, пользователи удалены, mount-ссылок 0. Vanilla: PIDs 533882/535065 без изменений, Icecast PID 3009603 без изменений, quick_check ok, schema 8, tracks 140, playlists 2, playlist_tracks 140, playback_operations 0, settings без изменений, history 8865 (было 8856, прирост); gateway public только `vanilla-dream on_air`; оба домена player/MP3 200. |

## 3. Ограничения

- Полная матрица PlayerBar для состояний stopped/error/audio и значения контраста на
  production не повторялась исчерпывающе (на production измерены on_air owner/admin на 6
  viewport; состояния/контраст покрыты предыдущим candidate-bound `render-final-3`).
- Browser Use в этом production-проходе не перезапускался; production-клики и скриншоты
  выполнены Playwright/Chromium (viewport 1920/1366/1024/390/320/landscape).
- Adminbot health 200 и проверки сертификатов/DNS зафиксированы на старте реcheck; Adminbot
  не затрагивался. Историческое ~6-секундное прерывание Vanilla при деплое (10:50 UTC) —
  контекст baseline, не следствие этой проверки; PIDs Vanilla в ходе recheck не менялись.
- Временная директория `/tmp/opencode/p16-prod` удалена после сборки evidence; локальный
  mock не запускался, Chromium-процессы остановлены; tracked-дерево worktree чистое (только
  untracked evidence и `frontend/node_modules`). Секреты в evidence не сохранены (проверено
  сканом).

## 4. Сохранённые пути

- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-final/production-live-2.1.4.md`
- `/scratch/vdr-p16-prod/tests/evidence/polish-16/production-final/prod-2.1.4-results.json`
- 35 компактных PNG `prod-2.1.4-*.png` в том же каталоге (приглашения, шаги онбординга,
  ложный fault, lost response, сбои/движок, аккаунты, удаление станции, overview owner/admin,
  AMEND-1 mobile, публичный плеер healthy/reserve/recovered).
- Старые evidence 2.1.3/`render-final*` не изменялись; код/тесты/планы не изменялись.
