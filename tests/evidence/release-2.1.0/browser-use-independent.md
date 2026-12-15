# Независимая Browser Use проверка — VD-RADIO-EXPERIENCE-12 / 2.1.0

- Кандидат первичного прогона: `5e0ccc361f4cb3cca831ed8bc242168954bade97`; финальный повторный кандидат: `d93943f9f55d14e84633b57ae7ae9f160f0331e9` (`main`, `/workspace/vanilla-dream`).
- Исполнитель: non-authoring, только чтение tracked-файлов, production не изменялась.
- Инструмент: Browser Use (`browser_exec`, локальный Chromium на временном профиле, не production Chrome) + локальный стенд `frontend/tests/mock-server.mjs` с собранным `frontend/dist` на `127.0.0.1:4212`.
- Важная деталь стенда: штатный mock-server на `/radio.mp3` отдаёт пустое тело, поэтому для проверки реального `<audio>`/громкости/намерения использована локальная копия mock-server в `/tmp/opencode/vd-exp12/mock-server-audio.mjs` (изменён только ответ `/radio.mp3`: валидные MPEG-кадры 128 kbps; приложение и dist не менялись). Это локальный mock, не замена реальному Icecast/Liquidsoap.


## Повторная проверка D1 на финальном кандидате d93943f — PASS (D1 исправлен)

- Стенд: `frontend/dist` собран из `d93943f`; локальный mock-server `/tmp/opencode/vd-exp12/mock-server-audio.mjs` на `127.0.0.1:4212` (валидные MPEG-кадры `/radio.mp3`), Browser Use локальный Chromium, реальные mouse-click координаты (`click_at_xy`/CDP), активная вкладка.
- **Desktop 1366×768 collapsed**: portal-меню в `BODY`, rect `{x:203,y:74,w:380,h:430}` в viewport 1366×768; 7 опций, «Секретное радио» отсутствует; `elementFromPoint` в центре опции «Второе радио» → `SPAN` внутри `[role=option]`; реальный клик → URL `/second-radio/`, имя «Второе радио», меню закрыто, один `<audio>` `src=http://127.0.0.1:4212/second-radio/radio.mp3`, `paused=false`, `readyState=4`.
- **Escape**: меню закрыто, URL не изменился, фокус на `.public-switcher__trigger`. **Outside click** по логотипу: меню закрыто, станция не изменилась.
- **Half 1366×768** (`sheetTop=422`): меню поверх шторки (`z-index 100` vs sheet `20`), «Седьмое радио» center y=477 > 422, `hitRole=option`; клик → `/seventh-radio/`, `snap=half` сохранён, audio src седьмой станции. **Full**: из half с открытым меню клик «Развернуть подробности» → `snap=full`, меню закрыто, `role=dialog`, main inert, header hidden.
- **Mobile 390×844**: меню `{x:12,y:64,w:366,h:430}`, right=378/bottom=494 в 390×844, 7 опций, скрытой нет, `hitRole=option`; клик «Третье радио» → `/third-radio/`, audio src `/third-radio/radio.mp3`, `paused=false`, overflow 0. Half (sheetTop=464): «Седьмое радио» centerY=467 >464, `hitRole=option`, клик → `/seventh-radio/`, `snap=half` сохранён.
- **320×568**: меню `{x:12,y:62,w:296,h:430}`, right=308/bottom=492, 7 опций, «Секретное» нет, `hitRole=option`; клик «Седьмое радио» → `/seventh-radio/`, audio src седьмой, `paused=false`, `scrollWidth=320`.
- **Resize/orientation при открытом меню**: 390×844 → 844×390: меню пересчитано `{x:165,y:68,w:380,h:311}`, bottom=379 в 390, hitRole=option; клик «Шестое радио» → `/sixth-radio/`, audio src, `paused=false`, overflow 0.
- **Hidden direct `/secret-radio/`**: note «Станция открыта по прямой ссылке…», 7 видимых опций без «Секретного радио», hitRole=option, Escape закрывает меню, URL сохраняется, фокус на trigger.
- **Регрессии**: геометрия `.player-card/.player-deck__stage/.play-fab/.player-sheet__handle/.player-volume__toggle/.logo` при открытом меню не меняется (delta=0); hero volume popover (slider 112×18) и sheet-header volume popover открываются; deck arrow после закрытия меню переключает станцию; `window.__errs=[]`; overflow 0 во всех проверках.
- Новые скриншоты: `selector-fixed.png`, `selector-fixed-half.png`, `selector-fixed-mobile.png`, `selector-fixed-320.png`. Исторические `bu-switcher-open.png`, `selector-open-clipped.png` сохранены как доказательство дефекта на `5e0ccc3`.
- Targeted Playwright на `d93943f`: `experience12-player/motion + network08 + origins + public04` — **65 passed** (3.7 m); unit **182 passed** (16 файлов); typecheck exit 0. Полный backend на ветке: **961 passed, 20 skipped** (лог `/tmp/opencode/vd-exp12/backend-pytest-final.log`).

## Фактически выполненные интерактивные действия

1. Desktop 1366×768, 3 станции (`vanilla-dream`, `second-radio`, `third-radio`):
   - клик по Play реальным указателем: один `<audio>`, `paused=false`, `readyState=4`, `currentSrc=/vanilla-dream/radio.mp3`, кнопка «Прекратить прослушивание», подпись «Слушаете эфир»;
   - медленный drag hero на 10% ширины (127.9 px): во время удержания `matrix(1,0,0,1,-127.859,0)` (1:1), URL `/`, станция и `currentSrc` не меняются; после отпускания transform `none`, звук продолжает идти (время растёт), 1 audio;
   - swipe влево на 30%: промежуточный кадр `outgoing=-979.269`, `current=+299.731`, URL `/second-radio/` один раз, 1 audio с `/second-radio/radio.mp3`, громкость 0.8 сохранена;
   - два быстрых клика Next (90 ms) с B привели к финальному `/vanilla-dream/` (цикл 3 станций), 1 slide, 1 audio, без outgoing;
   - ArrowLeft/ArrowRight переключают станции в правильном направлении; Back/Forward возвращают canonical `/<slug>/`; один audio сохраняется;
   - открытие шторки (клик по ручке) → half: `top=422` при `h=768`, содержимое не inert; звук не прерван (время 7.84→8.64 c), URL не изменился;
   - drag ручки half→full: `top` следовал за указателем 1:1 (`422→172` при смещении −250px), после отпускания `full top=61`, `role=dialog`, `aria-modal=true`, hero/main `inert`;
   - Tab 8 раз в full: фокус остаётся внутри `.player-sheet` (handle/expand/play/volume/tab/body); клик по Play/Stop в full-header остановил звук (`paused=true`), шторка и URL не изменились, 1 audio;
   - Escape из full → `collapsed`, `content inert=true`, `main inert=false`, фокус вернулся на `.player-sheet__handle` «Открыть подробности»;
   - клик по ручке в half → `collapsed`; повторное открытие half → expand → full → «Свернуть до половины» → half;
   - вкладки «Ссылки»/«Очередь»/«История»/«О станции» переключались реальными кликами: «Ссылки» первая, MP3/M3U/PLS/веб-плеер, копирование MP3 дало в буфере `http://127.0.0.1:4212/vanilla-dream/radio.mp3`, UI «Скопировано»; «Очередь» показала текущий трек и 4 будущих позиции; «История» — строки с временем; «О станции» — логотип, жанр, описание, «В эфире», источник, 128 кбит/с, 3 слушателя, адрес станции;
   - смена станции стрелкой при открытой half-шторке и активной вкладке «О станции» сохранила `snap=half` и активную вкладку, обновила данные на «Второе радио», без строк старой станции; звук не запустился, так как локальное намерение было остановлено пользователем;
   - горизонтальный drag по ряду вкладок при half не переключил станцию; прокрутка body не сдвинула sheet;
   - reduced motion (`prefers-reduced-motion: reduce`, перезагрузка): `data-reduced-motion=1`, drag не смещает карточку (`transform` 0), commit без outgoing-слоя, шторка half открывается без движения (top 422 сразу);
   - клик по Play/Stop и копирование проверены реальными координатами; clipboard-read выдан через CDP `Browser.grantPermissions`.

2. Mobile 390×844 с touch-эмуляцией (`Emulation.setTouchEmulationEnabled`):
   - композиция без overflow (`scrollWidth=390`), обложка 327.6px, Play и ручка видимы;
   - touch-swipe влево: промежуточный transform `-53.7px` = 15% ширины 1:1, commit → `/second-radio/`, 1 audio; touch-swipe вправо вернул на `/vanilla-dream/`;
   - touch drag по ручке из collapsed на −300px дал `top=488` (1:1), отпускание → `half top=464`; затем expand → `full top=68/844` (92%), `role=dialog`, main inert, без overflow;
   - тап по ручке в collapsed → half; touchCancel/pointercancel проверен в Playwright (возврат без зависания).

## Исторический дефект D1 на 5e0ccc3 (исправлен в d93943f; подтверждён Browser Use впервые)

**D1. Меню выбора станции не видно и по нему нельзя кликнуть (клиппинг).**
- Ожидалось: клик по имени станции открывает список радиостанций, пункты видны, кликабельны, скрытая станция не попадает в общий список.
- Факт: `.public-switcher__menu` создаётся в DOM (`menuRect {x:166,y:74,w:360,h:178}`, `z-index:60`), но родитель `.player__station-identity` имеет `overflow:hidden` (высота 54px, нижняя граница ~68px) и полностью обрезает меню. В коллапсе и в half `document.elementFromPoint` в центре опции «Второе радио» возвращает `ARTICLE.player-card.public-hero` или `IMG.artwork__image`; реальный клик закрывает меню, URL остаётся `/`. Клавиатурный фокус на невидимые пункты также не даёт визуального выбора.
- Evidence: `bu-switcher-open.png` (меню не видно), `selector-open-clipped.png`, `motion-evidence.json` → `sections.recheck.selector` (coords/hit tags/URL после клика). Playwright e2e-тест не ловит дефект, потому что `locator.click()` программно прокручивает overflow-hidden контейнер перед кликом; независимый реальный pointer-клик Browser Use и Playwright `page.mouse.click` его воспроизводят.

## Ограничения

- Проверка выполнена на локальном mock-стенде; реальные Icecast/Liquidsoap/производственные домены в этой задаче не проверялись (production только read-only baseline, см. `verification-summary.md`).
- В Browser Use локальный Chromium корректно декодирует MP3 только на активной вкладке (в скрытой вкладке rAF/media замирают — это свойство фоновой вкладки Chromium, а не продукта); старая лишняя вкладка была закрыта, после чего media/rAF работали штатно.
- Локальный mock не содержит production-медиатеки и токенов; слепок UI не содержит секретов.
