# VD-RADIO-EXPERIENCE-12 — независимая финальная проверка кандидата 2.1.0

- Финальный кандидат: `d93943f9f55d14e84633b57ae7ae9f160f0331e9` (`main`), рабочая копия `/workspace/vanilla-dream`.
- База первичной проверки (motion/artwork/tabs/20 cycles): `5e0ccc361f4cb3cca831ed8bc242168954bade97`; исправления `1809a28` (D2/D3 и др.) и `d93943f` (D1) проверены отдельно/повторно.
- База production (read-only baseline): `9d7e4e115448754c6b6e02310926b9ab5d7657d0`, `VERSION=2.0.1`; production в этой проверке не изменялась и остаётся на 2.0.1.
- Дата проверки: 15.12.2026. Исполнитель non-authoring: tracked-файлы не редактировались, коммитов/пушей/деплоя не было; обновлены/созданы только evidence-файлы в `tests/evidence/release-2.1.0/` и временные логи в `/tmp/opencode/vd-exp12/`.

## Итог: PASS (повторная проверка d93943f; первичный прогон 5e0ccc3 был FAIL)

Повторная проверка на `d93943f9f55d14e84633b57ae7ae9f160f0331e9`:
1. **D1 (selector) — ЗАКРЫТ.** Реальный Chromium/Browser Use (mouse-click координаты) и `page.mouse.click` Playwright: portal-меню видно целиком, влезает в viewport, `elementFromPoint` возвращает `role=option`, клик переключает станцию/URL/audio src; проверены desktop 1366×768, mobile 390×844, 320×568, half-шторка (z-index 100 поверх sheet z-index 20, snap сохраняется), full (меню закрывается), Escape/outside click (фокус возвращается на trigger), hidden direct (скрытой станции нет в списке), resize/orientation, volume/deck/sheet не сломаны, overflow и console/page errors отсутствуют. Evidence: `selector-fixed.png`, `selector-fixed-half.png`, `selector-fixed-mobile.png`, `selector-fixed-320.png`, `motion-evidence.json` → `retestD939`.
2. **D2 (station unit ReadWritePaths/тест) — ЗАКРЫТ.** В `1809a28` unit снова ограничивает `/etc/...` только `encoder.liq` и `station.liq`, комментарий синхронизирован; targeted `pytest -q tests/test_corrective_07_permissions.py` → **15 passed**; полный backend на ветке (лог `/tmp/opencode/vd-exp12/backend-pytest-final.log`) → **961 passed, 20 skipped**, 2 warnings, 284.30 s.
3. **D3 (docs/2.1.0) — ЗАКРЫТ.** README:5/223/305, docs/PLATFORM, RUNBOOK, ARCHITECTURE, DEVELOPMENT и CHANGELOG отражают 2.1.0; `VERSION`/backend/package = 2.1.0. Остаточное косметическое замечание: два внутренних docstring (`deploy/provision_worker.py:2`, `deploy/station_provision.py:1`) всё ещё говорят «2.0.1» — не влияет на публичный контракт/версию.

Повторные targeted проверки на `d93943f` (порт 4199):
- `cd frontend && npm run typecheck` — exit 0;
- `npm run test:unit` — **16 файлов, 182 passed** (929 ms);
- `npx playwright test tests/experience12-player.spec.ts tests/experience12-motion.spec.ts tests/network08.spec.ts tests/origins.spec.ts tests/public04.spec.ts` — **65 passed** (3.7 m), exit 0.
Лог: `/tmp/opencode/vd-exp12/targeted-e2e-d939.log`, `/tmp/opencode/vd-exp12/unit-d939.log`, `/tmp/opencode/vd-exp12/typecheck-d939.log`.

## 0. Повторная проверка D1 на d93943f (addendum)

- Инструмент: Browser Use локальный Chromium (активная вкладка), стенд `frontend/dist` (сборка d93943f) + локальная копия mock-server `/tmp/opencode/vd-exp12/mock-server-audio.mjs` на `127.0.0.1:4212` (как и в первичном прогоне, отличается только валидными MPEG-кадрами `/radio.mp3`). Реальные mouse-click координаты (`click_at_xy`/CDP), desktop 1366×768, mobile 390×844, 320×568.
- Desktop collapsed: меню `x=203,y=74,w=380,h=430` (viewport 1366×768, portal parent `BODY`), 7 опций, `secret=false`, центр опции «Второе радио» → `elementFromPoint` `SPAN` внутри `[role=option]`; реальный клик → `/second-radio/`, имя «Второе радио», меню закрыто, один `<audio>` с `http://127.0.0.1:4212/second-radio/radio.mp3`, `paused=false`, `readyState=4`.
- Escape: меню закрыто, URL/станция не изменились, `activeElement.className=public-switcher__trigger`. Outside click (по логотипу): меню закрыто, станция не изменилась.
- Half 1366×768 (sheet top=422): меню поверх шторки (`z-index 100 > 20`), опция «Седьмое радио» center y=477 > sheetTop 422, `elementFromPoint` → `role=option`; клик → `/seventh-radio/`, `snap=half` сохранён, один audio переключился на `/seventh-radio/radio.mp3`. Full: из half с открытым меню клик по «Развернуть подробности» → `snap=full`, меню закрыто, `role=dialog`, main inert, header hidden.
- Mobile 390×844: меню `x=12,y=64,w=366,h=430` (right=378, bottom=494 в 390×844), 7 опций, скрытой нет, все 7 опций видны/скроллируются, `hitRole=option`; клик «Третье радио» → `/third-radio/`, audio src `/third-radio/radio.mp3`, `paused=false`, нет overflow. Half 390×844 (sheetTop=464): «Седьмое радио» centerY=467 >464, hitRole=option, клик → `/seventh-radio/`, `snap=half` сохранён.
- 320×568: меню `x=12,y=62,w=296,h=430` (right=308, bottom=492 в 320×568), скрытой нет, hitRole=option; клик «Седьмое радио» → `/seventh-radio/`, audio src седьмой, `paused=false`, `scrollWidth=320`.
- Resize/orientation при открытом меню: 390×844 → 844×390 меню пересчитано (`x=165,y=68,w=380,h=311`, bottom=379 в 390), hitRole=option, клик «Шестое радио» → `/sixth-radio/`, audio src, `paused=false`; 320×568 и обратно — без overflow.
- Hidden direct `/secret-radio/`: меню открыто, показан note «Станция открыта по прямой ссылке…», 7 видимых опций, «Секретное радио» отсутствует, hitRole=option; Escape закрывает меню, URL не меняется, фокус на trigger.
- Портал не ломает hero/deck/sheet/громкость: геометрия `.player-card/.player-deck__stage/.play-fab/.player-sheet__handle/.player-volume__toggle/.logo` при открытом меню не смещается (delta=0), hero volume popover и sheet-header volume popover открываются со слайдером, deck arrow после закрытия меню переключает станцию; `window.__errs=[]` во всех сценариях; overflow 0.
- Исторический `selector-open-clipped.png`, `bu-switcher-open.png` и прежний `recheck.selector` сохранены как доказательство дефекта на `5e0ccc3`; новые доказательства исправления — `selector-fixed.png`, `selector-fixed-half.png`, `selector-fixed-mobile.png`, `selector-fixed-320.png`.

## 1. Автотесты и сборка (первичный прогон 5e0ccc3; фактические числа)

> Числа ниже относятся к первичному прогону `5e0ccc3`; повторные targeted-числа для `d93943f` приведены выше в разделе «Итог»/§0. D2/D3 закрыты в `1809a28`.

| Проверка | Команда | Результат |
|---|---|---|
| Backend full | `cd backend && .venv/bin/python -m pytest -q` | **1 failed, 958 passed, 20 skipped**, 2 warnings, 283.80 s, exit 1 |
| Frontend typecheck | `npm run typecheck` | exit 0 (clean) |
| Frontend unit | `npm run test:unit` | **15 файлов, 178 passed** (655 ms) |
| Frontend build | `npm run build` | exit 0, `✓ built in 2.11s` |
| Frontend e2e | `npm run test:e2e` (Playwright, порт 4199) | **143 passed** (6.5 m), exit 0 |

Логи: `/tmp/opencode/vd-exp12/backend-pytest.log`, `frontend-typecheck.log`, `frontend-unit.log`, `frontend-build.log`, `frontend-e2e.log`.

### D2 — упавший backend-тест

`FAILED tests/test_corrective_07_permissions.py::test_radio_config_migration_and_engine_writes`

- Ожидалось тестом: в `deploy/systemd/vanilla-dream-radio-station@.service` `ReadWritePaths` для `/etc/...` содержит только `.../%i/encoder.liq` и `.../%i/station.liq`.
- Фактически: `ReadWritePaths=/srv/vanilla-dream-radio/stations/%i /etc/vanilla-dream-radio/stations/%i` (изменено коммитом `9d7e4e1 fix(2.0.1): allow station runtime atomic config writes`).
- При этом комментарий в unit всё ещё утверждает: «Only its encoder.liq/station.liq metadata files in /etc are writable by the station backend; env and liquidsoap.liq stay read-only».
- Влияние: (a) полный backend suite красный на проверяемом кандидате; (b) фактическая область записи station backend расширена на весь каталог конфигурации станции (включая `env`/`liquidsoap.liq` при компрометации процесса) при противоречивом контракте/комментарии; (c) расхождение теста, unit и docs не устранено. Нужно согласовать контракт: либо вернуть файловый allowlist (и решить atomic-write иначе, например station-scoped writable dir), либо явно принять/задокументировать и обновить тест/комментарий с оценкой риска.

## 2. Секреты и версии

- Secret scan по tracked-дереву (те же паттерны, что в CI, значения не выводились): **436 tracked files, 0 findings** (`private-key`, GitHub/AWS/Slack/Google/OpenAI/Stripe tokens, запрещённые пути секретов).
- Дополнительный grep по `tests/evidence`, docs и README на invite/reset-токены/пароли: совпадений нет.
- `VERSION` = `2.1.0`; `backend/app/__init__.py` `__version__ = "2.1.0"`; `frontend/package.json` `version = 2.1.0`; `frontend/package-lock.json` 2.1.0; `CHANGELOG.md` содержит раздел `2.1.0`.
- **D3:** `README.md` отстаёт: строка 5 «Vanilla Dream Radio 2.0.1», строка 202 таблица Release `2.0.1`, строка 284 ссылка на `release-2.0.1.md`. Также заголовки/вводные `docs/ARCHITECTURE.md:477`, `docs/DEVELOPMENT.md:4`, `docs/PLATFORM.md:1,3`, `docs/RUNBOOK.md:3,540` и docstrings `deploy/provision_worker.py:2`, `deploy/station_provision.py:1` указывают 2.0.1. CHANGELOG не отстаёт.

## 3. Production read-only baseline (SSH только чтение)

- `/opt/vanilla-dream-radio/current` → `/opt/vanilla-dream-radio/releases/9d7e4e115448754c6b6e02310926b9ab5d7657d0`, `git rev-parse HEAD` = `9d7e4e115448754c6b6e02310926b9ab5d7657d0`, `VERSION` = `2.0.1`.
- `systemctl is-active`: `vanilla-dream-radio-api`, `vanilla-dream-radio-provision`, `vanilla-dream-radio-icecast`, `vanilla-dream-radio-station@st_105239ab2e39`, `vanilla-dream-radio-liquidsoap@st_105239ab2e39` — **active**; `admin_bot.service` — **active**.
- Adminbot `http://127.0.0.1:8000/healthz` = **200**.
- `/origins.json`: primary `https://vanilla-dream.cc.cd`, reserve `https://vanilladream.duckdns.org`, allowlist из двух origin'ов.
- Публичная станция `st_105239ab2e39` / `vanilla-dream`: `desired=playing`, `status=on_air`; read-only SQLite `/srv/vanilla-dream-radio/stations/st_105239ab2e39/app.db` (`mode=ro`): **140 tracks**, 2 playlists, 8339 history rows; публичный gateway MP3 `200 audio/mpeg`; legacy `/radio.mp3`, `/api/public/now-playing`, `/api/public/history` → **404**.
- `/var/lib/vanilla-dream-dns/registration.json`: `action=not_due`, `domain=vanilla-dream.cc.cd`, `checked_at=2026-12-15T04:27:29.455Z` (секреты не выводились).
- Наблюдение вне задачи: `vanilla-dream-radio-backup.service` в статусе `failed` на момент проверки (production не менялась). Production осталась на 2.0.1; деплой 2.1.0 в этой проверке не выполнялся.

## 4. Независимая браузерная проверка (Browser Use + Playwright)

Подробности Browser Use: [`browser-use-independent.md`](browser-use-independent.md). Машиночитаемые кадры/проверки: [`motion-evidence.json`](motion-evidence.json).

- Стенд: локальный `frontend/tests/mock-server.mjs` + собранный `frontend/dist`, порт `4199` для полного e2e и `4212` для независимой проверки. Для независимого стенда использована копия mock-server в `/tmp/opencode/vd-exp12/mock-server-audio.mjs`, отличающаяся только ответом `/radio.mp3` (валидные MPEG-кадры; штатный mock отдаёт пустое тело). Production/реальные Icecast/Liquidsoap не использовались.
- Viewports `1920×1080`, `1366×768`, `390×844`, `320×568`, `844×390` (landscape), `683×384` (200%-подобный zoom): горизонтального/вертикального overflow при закрытой шторке нет; cover/Play/ручка в viewport; cover 445×445 desktop, 327.6×327.6 mobile, 240×240 на 320px. Скриншоты: `desktop-main-1920.png`, `desktop-main-1366.png`, `desktop-main.png`, `mobile-main.png`, `mobile-main-390.png`, `mobile-320-main.png`, `mobile-landscape-main.png`, `desktop-zoom200-main.png`.
- Тексты: длинное русское/English название и исполнитель переносятся/ограничены без overflow и без смещения controls; `title` содержит полный текст. Скриншот `cover-white.png`.
- Обложки: белая прямоугольная 1200×600 `object-fit: contain`, состояние `valid`, геометрия controls отличается ≤4px; чёрная 600×600 остаётся `valid`; маленькая 16×32 `contain`; повреждённый PNG → `unavailable` fallback с glyph, 0 `<img>`, 1 запрос; 404 → `unavailable` fallback, 1 запрос; отсутствие URL → сразу `no-art` (без сети) с векторным glyph, 2 фоновых слоя, controls на месте, `no-cover.png`; поздний decode cover A после перехода на B игнорируется (на B нет `slow-cover-a.svg`, `state=no-art`).
- Motion (desktop Playwright + trace/video, Browser Use):
  - drag 10%: 1:1 `-127.859px` при ширине stage 1278.59; URL/эфир/звук без изменений; кадры возврата содержат промежуточную позицию, финал `none`;
  - commit swipe left: один commit URL, промежуточные `outgoing=-979.269`, `current=+299.731`, один audio переключился на `/second-radio/radio.mp3`, громкость 0.8; flick right и стрелки/клавиатура работают в своих направлениях;
  - быстрый A→B→C (2 клика через 90 ms): финал `/third-radio/`, один audio `/third-radio/radio.mp3` `paused=false` `readyState=4`, один slide, outgoing 0, следов старого трека/аудио нет;
  - шторка: мышью collapsed→half→full→half→collapsed (handle/expand/collapse), drag 1:1 (top 422→172 при −250px), capture во время settle следует за pointer (516→376 при −140px, финал full), pointercancel touch возвращает full top=68 без зависания, focus trap 8×Tab внутри dialog, Escape → collapsed + inert + focus на ручке, horizontal-жест по tabs и scroll истории не меняют станцию и top шторки;
  - mobile touch 390×844: touch-swipe влево/вправо с промежуточным transform 1:1, drag ручки 464→124 при −340px, full `top=68` (92%), `pointercancel` без застревания; orientation 844×390: full .player-sheet__inner 31..390 в viewport 390, overflow 0;
  - reduced motion: `data-reduced-motion=1`, transform 0 при drag, нет outgoing-слоя, half открывается сразу (top 422), `reduced-motion.png`;
  - 20 последовательных смен станций + открытий/закрытий шторки: audio=1, audiosWithSrc=1, img=0, DOM узлов 218 (старт 227), фоновых слоёв ≤2, slides=1, outgoing=0, console/page errors 0; серверные `desired=playing/status=on_air` и queue (4 items, revision 3) не изменились.
- Шторка и разделы:
  - «Ссылки»: primary первым, reserve в свёрнутом `<details>` (раскрывается), canonical URL обоих origins `https://radio.example/vanilla-dream/radio.mp3|m3u|pls|` и `https://reserve.example/...`; копирование primary MP3 даёт точную строку и «Скопировано»; footer «Панель управления» → `/admin`; в публичном DOM нет invite/reset-токенов, QRNG/ANU/LfDR, DNS/внутренних деталей;
  - «Очередь»: реальный запрос `GET /api/public/stations/vanilla-dream/queue`, текущий трек + 4 будущих позиций, «Порядок может измениться», кнопок нет; error 503 → «Очередь временно недоступна» + «Повторить» → 4 строки; stopped → «Эфир остановлен», ссылки остаются с пояснением; пустая очередь → «Следующие треки пока не запланированы»;
  - «История»: локальное время Europe/Moscow `07:00`, `06:00`; «Показать ещё» 6→12 строк; пусто «История пока пуста»; error 503 + retry; скролл не двигает sheet;
  - «О станции»: логотип, название, жанр, описание, статус, источник «Ночной сиреневый», 128 кбит/с, 3 слушателя; unknown listeners отображается «Слушатели нет данных», не 0;
  - станции 1/2/3: 0/1/2 preview без дублей, нет стрелок при 1; hidden direct открывается, отсутствует в списке и показывает пояснение; 404 «Станция не найдена» без плеера/шторки; zero catalog «Пока нет радиостанций» + `/admin`, без fake tabs/стрелок;
  - при смене станции с открытой half-шторкой сохраняются snap и активная вкладка, данные прошлой станции не показываются, звук не автозапускается при остановленном намерении.
- Ошибки: неожиданных `pageerror`/console errors в позитивных сценариях нет. В негативных сценариях ожидаемо браузер пишет resource-console 404 (намеренно отсутствующая обложка/станция) и 503 (намеренно сбойные queue/history).

## 5. Материальные дефекты/замечания первичного прогона 5e0ccc3 (история; D1/D2/D3 закрыты на d93943f)

> Статус на `d93943f`: D1 закрыт (portal-меню, см. §0), D2 закрыт (`1809a28`, 15 passed targeted / 961 passed full), D3 закрыт для README/docs/version (остаточные два deploy-docstring «2.0.1» — косметическое замечание).

| ID | Severity | Ожидалось | Фактически | Влияние/evidence |
|---|---|---|---|---|
| D1 | High / P1 | Selector станции по имени открывает видимый кликабельный список; скрытая станция не в общем списке | `.public-switcher__menu` обрезано `.player__station-identity {overflow:hidden}`; в collapsed и half опции невидимы, `elementFromPoint` попадает в hero/artwork, реальный клик не меняет URL | Требуемая функция выбора станции по имени недоступна указателю; при >3 станциях остаются только свайп/стрелки. `bu-switcher-open.png`, `selector-open-clipped.png`, `motion-evidence.json` → `recheck.selector` |
| D2 | Medium / P1 | Полный backend suite зелёный; station sandbox пишет только разрешённые файлы | `test_corrective_07_permissions.py` FAILED: unit разрешает весь `/etc/vanilla-dream-radio/stations/%i` вместо двух `.liq`, комментарий unit противоречит; `1 failed, 958 passed, 20 skipped` | Красный релизный gate; расширена область записи station backend. `backend-pytest.log`, `deploy/systemd/vanilla-dream-radio-station@.service:44` |
| D3 | Low / note | README/docs отражают 2.1.0 | README:5,202,284 и docs/deploy-заголовки указывают 2.0.1; CHANGELOG 2.1.0 есть | Вводит в заблуждение при релизе/деплое; не блокирует функциональность |

## 6. Ограничения проверки

- Проверка выполнена на локальном mock-стенде и Chromium (Playwright/Browser Use); реальные Icecast/Liquidsoap/два production-домена в этом прогоне не вещались, production только read-only baseline (там пока 2.0.1). Это не заменяет live-smoke после фактического деплоя 2.1.0.
- Штатный mock-server не отдаёт валидный MP3; для проверки `<audio>` использована патченная только по `/radio.mp3` копия в `/tmp/opencode` (исходники и `dist` не менялись).
- Видео и трассы не коммитились (объём): `/tmp/opencode/vd-exp12/traces/trace-motion-desktop.zip`, `trace-motion-mobile.zip`, `/tmp/opencode/vd-exp12/videos/motion-desktop.webm`, `motion-mobile.webm`.
- Скриншоты/JSON в этой папке не содержат секретов, invite/reset-токенов и production-данных.
- Остальные проверки (motion/artwork/tabs/20 cycles, трейсы/видео) выполнены на базе `5e0ccc3`+исправления; на `d93943f` повторно пройдены targeted Playwright (65 passed), unit (182 passed), typecheck и независимые Browser Use проверки D1. Production live smoke обоих доменов/реального MP3 — отдельно при фактическом деплое 2.1.0.

## 7. Сохранённые пути (evidence)

- `tests/evidence/release-2.1.0/verification-summary.md`
- `tests/evidence/release-2.1.0/browser-use-independent.md`
- `tests/evidence/release-2.1.0/motion-evidence.json`
- Новые скриншоты повторной проверки: `selector-fixed.png`, `selector-fixed-half.png`, `selector-fixed-mobile.png`, `selector-fixed-320.png`; исторические `selector-open-clipped.png`, `bu-switcher-open.png` сохранены.
- Компактные скриншоты в `tests/evidence/release-2.1.0/`: `desktop-main.png`, `desktop-main-1366.png`, `desktop-main-1920.png`, `desktop-half.png`, `desktop-full.png`, `desktop-drag-intermediate.png`, `desktop-sheet-drag-intermediate.png`, `desktop-capture-settle.png`, `desktop-zoom200-main.png`, `cover-white.png`, `cover-black.png`, `no-cover.png`, `reduced-motion.png`, `mobile-main.png`, `mobile-main-390.png`, `mobile-320-main.png`, `mobile-half.png`, `mobile-full.png`, `mobile-drag-intermediate.png`, `mobile-sheet-drag-intermediate.png`, `mobile-landscape-main.png`, `mobile-landscape-full.png`, `bu-about-tab.png`, `bu-commit-intermediate.png`, `bu-queue-tab.png`, `bu-sheet-switch-next.png`, `bu-switcher-open.png`, `selector-open-clipped.png`.
- Трассы/видео: `/tmp/opencode/vd-exp12/traces/trace-motion-desktop.zip` (19 MB), `/tmp/opencode/vd-exp12/traces/trace-motion-mobile.zip` (5.4 MB), `/tmp/opencode/vd-exp12/videos/motion-desktop.webm` (2.9 MB), `/tmp/opencode/vd-exp12/videos/motion-mobile.webm` (779 KB).
- Временные дубликаты/логи не включены в evidence; tracked-файлы не изменены (`git status` показывает только untracked `tests/evidence/release-2.1.0/`). Сгенерированные `frontend/dist` и `frontend/test-results` удаляются при передаче (в evidence не входят).
