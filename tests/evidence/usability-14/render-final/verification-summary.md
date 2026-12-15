# VD-RADIO-USABILITY-14-RENDER-VERIFY-FINAL4 — финальная независимая rendered/browser проверка

**Вердикт: PASS**

- **Кандидат:** `ecc11406fd713a1ddcf61732ed4383cf0fcd48d7` (2.1.2; code candidate `c470679`).
- **Worktree:** `/scratch/vdr-u14-render` (detached); предыдущее evidence `22493f1` — `/tmp/opencode/u14-render-22493f1`.
- **Исполнитель:** независимый non-authoring executor (DeepSeek V4.1 Flash / `deepseek-flash`).
- **Изменения исходников/тестов:** нет; добавлен только untracked каталог `tests/evidence/usability-14-render-final4/`. Коммиты/push не выполнялись.
- **Стенд:** локальный mock `node frontend/tests/mock-server.mjs` на `http://127.0.0.1:4199` с production-сборкой `frontend/dist`; временные harness в `/tmp/opencode/u14-render-final4/`: live-harness (`4220`: SSE 503→polling, управляемые снимки/аудио) и origin-harness (`4210` primary / `4211` reserve). Production/VPS/Adminbot/harness/секреты не затрагивались.

## Сборка, unit и полный Playwright

| Проверка | Фактический результат |
| --- | --- |
| `npm run typecheck` | clean, exit 0 |
| `npm run test:unit` | **253 passed / 22 files**, exit 0 |
| `npm run build` | exit 0; `tsc --noEmit` + Vite build clean (только существующее предупреждение о размере чанка) |
| **Полный Playwright** (все 22 spec-файла, включая FIX-LIVE2 admin-first rollback tests) | **229 passed, 0 failed**, exit 0, 9.7m (`logs/playwright-full.log`) |
| Собственные независимые Playwright-сценарии (скрипты в `/tmp/opencode/u14-render-final4/`, не tracked) | **13/13 PASS**: LIVE2 2, LIVE 3, PUBLIC 2, CRUD 2, MISC 4 (`logs/verify-*.log`, `logs/results-*.json`) |
| Browser Use реальные клики/видимые элементы | **PASS**: live-harness polling rollback/play/stop, public fallback healthy/fallback/recovery About/Links/play/stop, playlist CRUD |

Непредусмотренных console/page errors нет; ожидаемые `Failed to load resource` только в намеренных негативных сценариях (SSE disabled/ERR_FAILED, 503 origin down, 409 stale, 422/500, 403/404).

## FIX-LIVE2 admin-control-first rollback

- **server_time barrier:** начальный public R100/T00 «До restore T00» и control R100/T00 playlist. Старый public HTTP-ответ R100/T03 удержан в полёте; admin-control `GET .../station/state` первым вернул rollback R5/T04 с `mode=auto`. UI переключился в «Автоматически», старый заголовок сменился (после control rollback снимок сброшен, «В эфире»). После release удержанного public R100/T03 он отклонён: «СТАРЫЙ PUBLIC» не появился, режим остался «Автоматически». Затем новый public R6/T05 «После restore R6/T05» + control R6/T05 playlist применены: заголовок обновился, режим «Плейлист», новый public-запрос выполнен (5 public/5 control запросов).
- **legacy без `server_time`:** та же последовательность без `server_time` в снимках/control. Rollback R5 с admin-control ставит legacy-ceiling 100 и mode auto; задержанный R100 без `server_time` отклонён (legacy ceiling), режим остался auto; новый R6 без `server_time` применён, UI обновился (заголовок «Legacy После restore R6», режим «Плейлист»).
- **public-first polling rollback + активное аудио:** R15/T1 → rollback R3/T2: активный аудиопоток не прервался (`src` тот же, `paused=false`, `currentTime` 0.39→1.16 c, один `audio`); delay-stale R60/T2 отклонён (title не изменился, аудио 2.02 c); следующий R22/T5 применён (title «Публичный Эпсилон», аудио 2.64 c).
- **SSE rollback:** ordered SSE понизил ревизию (наблюдаемая история заголовков «SSE Альфа» → «SSE Бета»), затем polling после закрытия SSE принял R12/T3 «SSE Гамма» (3 вызова now-playing).
- **Primary recheck rollback:** fallback reserve R12/T2 + активное reserve-аудио → primary выздоровел со снимком-rollback R5/T3 (меньшая ревизия, новое время) → metadata origin primary/primary, аудио reserve продолжило играть (src неизменен, 0.42→6.56→6.58 c, один audio), следующий primary R8/T4 «Recheck Primary Новый» применён.
- **Browser Use (live-harness, реальные клики):** play `http://127.0.0.1:4220/vanilla-dream/radio.mp3` (paused=false, 2.11 c) → rollback R4/T2 «Live4 Browser Бета» через polling (аудио 4.13 c) → stale R99/T2 после 7.2 c отклонён (осталось «Бета», аудио 19.96 c) → R25/T3 «Live4 Browser Гамма» применён (23.19 c) → real click stop (`paused=true`, `src=null`). Скриншот `shots/bu-live-rollback-public.png`.

## Регрессии

- **Public fallback (оба origin-сценария):** healthy primary — `.public-connection-note` 0, фразы «Подключено через резервный адрес» нет в header/body/Links, `.player-links__connected` 0; Links primary connected=true, reserve null; About только metadata primary · основной без audio/reserve; запросов к reserve нет. Fallback — metadata/history/queue/cover/audio через reserve (UI и запросы), About/Links фактические reserve-роли, фразы нет. Recovery — metadata/queue/history возвращаются на primary; активный reserve audio не сброшен (`src` тот же, `paused=false`, время растёт, один audio); About metadata primary + audio reserve; Links primary и reserve connected (фактические metadata/audio), фразы нет; новый запуск via primary, затем reserve не current; re-fallback снова работает; mobile 390/320 без overflow. Browser Use: healthy About/Links/play/stop, fallback About/play reserve, recovery About (metadata primary/audio reserve) + src/time continuity + new play primary.
- **F2 playlist CRUD:** создание/редактирование/добавление трека (AddTracksDialog и Library TrackMenu)/drag-reorder/удаление трека/ротация/удаление плейлиста реальными действиями; все мутации существующих плейлистов содержат числовой `state_revision` (13 мутаций в CRUD-1 + Library add/remove rev=5/7); stale 409 сохраняет поиск/выбор/название/описание/порядок/диалог и повтор succeeds; drag заказ возвращается при stale и применяется при повторе; rollback настроек 10→3 и lifecycle 10→2→1 без вечного 409 и с успешным повтором.
- **A/B/C/owner/admin/maintenance/recovery timeout:** Overview кнопка red rgb(196,61,73) contrast 5.11:1 / green rgb(31,127,78) 5.00:1, 210×42, mobile 366×46/296×46, без overflow 1920/1366/390/320/zoom 683×384; Tab-focus-ring; stop/start меняют серверное состояние. Admin: `.pb-engine=0`, owner aria labels 0, air buttons 0, player-bar--admin, локальные контролы на месте, platformRequests=0, owner API 403, чужая станция 403, config retry с ID err_apply_unreachable_mock и успехом. Owner: диалог служб с целью/последствиями/отменой без side effects; maintenance блокирует плейлист («Обслуживание», disabled), прямой start 409 `maintenance_active`, продуктовый stop работает, после выхода запуск возобновляется; global restart timeout/failed показывает heartbeat-ошибку + `platform_recovery_status_timeout` + «Проверить состояние служб», затем повтор создаёт `op_restart_2` и завершается. Удаление: shared-file «общий файл сохранён» без «Удалён с диска»; sync-failure честный pending с причиной/retry и purge после stop; station stale 409 с `station_id`/`revision`, очисткой подтверждения и успешным повтором.

## Визуальная инспекция (57 свежих PNG)

Просмотрены ключевые свежие PNG: FIX-LIVE2 admin-first server_time/legacy, public-first audio и primary recheck, Browser Use live/public/CRUD, public healthy/fallback/recovered About/Links, Overview 1920/1366/390/320/zoom, admin, F2 stale dialogs, F6 timeout.

- Интерфейс стабилен: после admin-first rollback и нового public снимка отображается актуальный заголовок/режим; публичные About/Links однозначны, без фразы reserve-подключения; F2 stale-диалоги сохраняют ввод; F6 timeout ясно показывает ошибку/ID/действие.
- **Неблокирующие наблюдения (не FAIL):** временные toast-уведомления (4–7 c) могут визуально перекрывать часть кнопки до автозакрытия; существующее многоточие в узком селекторе станции/заголовке публичной шторки на 390; после отзыва доступа сайдбар в открытой вкладке может временно сохранять ранее загруженные названия плейлистов при закрытых контролах/звуке.

## Ограничения

- Локальный mock и временные live/origin harness (остановлены), не production/VPS; реальные production-домены (primary/reserve DNS/TLS/аудио), systemd/Liquidsoap/Icecast и живой global recovery проверяются после deploy.
- Звук — mock MPEG и браузерный audio-элемент, не реальный production-поток.
- Zoom 200% проверен эквивалентным CSS-viewport 683×384.
- Browser Use — собственный headless Chromium на временном профиле; в Library→«Добавить в плейлист» select p2 ранее выставлялся через DOM value/change, остальные ключевые действия — реальные клики по видимым элементам/aria-label.
- Backend pytest не перезапускался этим rendered-executor; release evidence `tests/evidence/usability-14/final3-backend-tests.log` для `c470679` — 1095 passed/20 skipped.
- Секреты не публиковались; evidence содержит mock-данные и диагностические ID.

## Evidence

- `tests/evidence/usability-14-render-final4/verification-summary.md`
- `tests/evidence/usability-14-render-final4/rendered-evidence.json`
- `tests/evidence/usability-14-render-final4/shots/` — 57 компактных PNG
- `tests/evidence/usability-14-render-final4/logs/` — `playwright-full.log`, `typecheck-unit-build.log`, `browser-use-observations.json`, логи и JSON независимых сценариев

Mock-сервер, live-harness и origin-harness остановлены; код кандидата не исправлялся.
