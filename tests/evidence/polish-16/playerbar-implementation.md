# POLISH-16 / PLAYERBAR: реализация и проверки

- Задача: `VD-RADIO-POLISH-16-PLAYERBAR` (P2, целевой релиз 2.1.4).
- Worktree: `/scratch/vdr-p16-playerbar`, ветка `feat/polish16-playerbar`.
- База: `main` `e4c9274` (STATE + ACCOUNTS + аудиты), `VERSION` `2.1.3`.
- Production/VPS/Adminbot/DNS/harness/секреты не затрагивались; push/merge не выполнялись.
- Evidence: этот файл и скриншоты `tests/evidence/polish-16/playerbar/`.

## 1. Изменённые файлы

- `frontend/src/admin/PlayerBar.tsx` — симметричная сетка `minmax(0,1fr) auto minmax(0,1fr)`, единый блок управления, фиксированный `aria-live` слот состояния, короткие tooltip/aria, удалена постоянная подпись «Локально».
- `frontend/src/admin/OwnerEngineControls.tsx` — короткие подписи/`title`, короткий статус, предупреждения перенесены в диалоги подтверждения, устранён дубль ошибки «в диалоге и toast».
- `frontend/src/admin/AdminLayout.tsx` — удалена дублирующая ссылка «Публичный плеер» из нижней части sidebar, удалены неиспользуемые `publicHref` и импорт `Radio`.
- `frontend/src/admin/OverviewPage.tsx` — единственная нейтральная (`btn--ghost`) ссылка «Публичный плеер» в `PageHeader` рядом с `BroadcastAction`; канонический href `/<slug>/` текущей станции, сохраняется в loading/error ветках.
- `frontend/src/components/OverviewOnboarding.tsx` — удалена дублирующая CTA «Открыть публичный плеер»; финальные действия: копирование ссылки и «Готово»; короткие тексты по аудиту; убрано дублирование текста ошибки lifecycle (остаётся следующий шаг), STATE-логика не менялась.
- `frontend/src/styles/layout.css` — новая сетка/адаптив PlayerBar (1920/1366/1024, 2-строчная раскладка <=1000, компактная <=640 и <=360), volume доступен на всех ширинах, удалены мёртвые `.sidebar__footer-links/-link`.
- `frontend/src/styles/components.css` — mobile/touch 44px для `.overview-public-link` в header.
- `frontend/src/styles/network.css` — удалены мёртвые sidebar footer-link стили; статусный слот вместо удалённой подписи.
- Тесты: `frontend/tests/polish16-playerbar.spec.ts` (новый), обновлены `admin13-nav.spec.ts`, `core03-live.spec.ts`, `core03.spec.ts`, `network08.spec.ts`, `onboarding15.spec.ts`, `usability14-a.spec.ts`, `usability14-c-ui.spec.ts`, `visual15-ui.spec.ts`.

Вне зоны не редактировались: `InviteAcceptPage.tsx`, `AdminsPage.tsx`, `SettingsPage.tsx`, `PlatformPage.tsx`, `BackupsCard`, `frontend/src/lib/station-lifecycle.tsx`, backend.

## 2. Геометрия центрального блока: before / after

Метод: реальный Chromium (Playwright), mock-server, измерение `getBoundingClientRect()` для `.player-bar` и `.pb-center` при переключении роли, заголовка трека, состояния эфира, раздела и состояния аудио. `barOffset = center.cx − (bar.x + bar.width/2)`, допуск теста ≤ 1.5 px (фактически 0 px).

| Viewport | Сценарий | barOffset до | center.x / width до | barOffset после | center.x / width после | overflow после |
|---|---|---:|---:|---:|---:|---:|
| 1920×1080 | owner, on_air, длинный трек | -0.01 px | 765.03 / 389.92 | +0.00 px | 737.00 / 446.00 | 0 |
| 1920×1080 | admin, on_air, длинный трек | +660.87 px | 1425.91 / 389.92 | +0.00 px | 737.00 / 446.00 | 0 |
| 1366×768 | owner, on_air, длинный трек | -0.01 px | 488.03 / 389.92 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | owner, on_air, короткий трек | -0.01 px | 488.03 / 389.92 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | admin, on_air, длинный трек | +383.87 px | 871.91 / 389.92 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | owner, stopped | +0.00 px | 481.30 / 403.41 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | owner, error (engine_unavailable) | -0.01 px | 488.03 / 389.92 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | owner, AllStations (showStationName) | -0.01 px | 488.03 / 389.92 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | owner, audio connecting | -0.01 px | 470.55 / 424.89 | +0.00 px | 460.00 / 446.00 | 0 |
| 1366×768 | owner, audio reconnecting/error | +0.00 px | 456.08 / 453.84 | +0.00 px | 460.00 / 446.00 | 0 |
| 1024×768 | owner, on_air, длинный трек | +0.00 px | 432.50 / 159.00 | +0.00 px | 333.50 / 357.00 | 0 |
| 1024×768 | admin, on_air, длинный трек | +328.33 px | 760.83 / 159.00 | +0.00 px | 333.50 / 357.00 | 0 |

До исправления: админская роль уводила центр на 660.87 px (1920), 383.87 px (1366) и 328.33 px (1024); остановленная станция и состояния аудио меняли ширину центрального блока (389.92 → 403.41 / 424.89 / 453.84). После: центр совпадает с центром панели во всех сценариях (0 px), ширина блока постоянна при фиксированном viewport (446 px для 1920/1366, 357 px для 1024), позиции shuffle/repeat/next/play/volume не сдвигаются.

Скриншоты (crop нижней панели, реальный рендер):
- `tests/evidence/polish-16/playerbar/before-1920-owner.png`
- `tests/evidence/polish-16/playerbar/after-1920-owner.png`
- `tests/evidence/polish-16/playerbar/before-1366-owner.png`
- `tests/evidence/polish-16/playerbar/after-1366-owner.png`
- `tests/evidence/polish-16/playerbar/before-390-owner.png`
- `tests/evidence/polish-16/playerbar/after-390-owner.png`
- `tests/evidence/polish-16/playerbar/before-320-owner.png`
- `tests/evidence/polish-16/playerbar/after-320-owner.png`

## 3. Поведение панели и tooltip

- Центральный блок: `shuffle`, `repeat`, `next`, `play/пауза/локальное прослушивание`, `volume` — всегда в `.pb-center`; `volume` доступен на 1920/1366/1024/390/320.
- Постоянная подпись «Локально» удалена. Временные состояния (`Подключение…`, `Переподключение…`, `Буферизация…`, `Эфир остановлен`, `Нажмите Play`, `Поток недоступен`) выводятся в `.pb-local__status` с `role="status"` и `aria-live="polite"`, фиксированной шириной и ellipsis, без сдвига кнопок.
- Короткие подписи/tooltip: «Слушать эфир», «Остановить прослушивание», «Отменить подключение», «Повторить подключение», «Следующий трек», «Включить/Выключить перемешивание», состояния повтора «Без повтора»/«Повтор плейлиста»/«Повтор трека» и действия «Включить повтор плейлиста»/«Включить повтор трека»/«Выключить повтор». Причины недоступности: «Повтор задаёт ротация», «Нет данных об эфире», «Источник не выбран», «Загружаем настройки…», «Эфир ещё не подтверждён», «Сначала запустите эфир», «Состояние уточняется», «Доступ к станции отозван», «Станция не найдена», «Станция недоступна».
- Убраны длинные технические `detail` из `title` трека/статуса эфира/статуса движка.
- `OwnerEngineControls`: «Запустить движок», «Остановить движок», «Перезапустить движок», «Управление службами»; `role=group aria-label="Управление службами станции"`; пункт меню «Перезапустить платформу». Причины недоступности: «Станция не выбрана», «Выполняется другая операция».
- Предупреждения о последствиях сохранены в диалогах подтверждения: остановка — «Эфир прекратится, другие станции не затронуты», «Настройки и очередь сохранятся»; перезапуск — «Возможен короткий перерыв эфира», «Настройки и очередь сохранятся», «Остановленный эфир не запустится сам».
- Разделение ролей сохранено: owner tech block рендерится только владельцу; admin не получает кнопок служб и owner API; продуктовый старт/стоп эфира остаётся в `BroadcastAction` и не дублируется в lower bar.
- Доступность: сохранены `aria-label`, `title`, `aria-pressed`, `aria-busy`, focus-ring (2px accent), клавиатурный фокус; `aria-live` слот для переходных состояний.

## 4. AMEND-1 «Публичный плеер»

- Нижняя часть sidebar: ссылка и `.sidebar__footer-links/.sidebar__footer-link` удалены из `AdminLayout.tsx` и CSS (`layout.css`, `network.css`); в sidebar/mobile nav/StationSelector ссылки «Публичный плеер» нет (desktop/tablet/mobile, owner/admin).
- На странице «Обзор» в `PageHeader` ровно одна нейтральная ссылка `.overview-public-link` (`btn btn--ghost btn--md`, `data-testid="overview-public-link"`) рядом с `BroadcastAction`; доступна owner и admin; href — канонический `/<slug>/` (trailing slash) текущей станции, меняется при переключении станции через StationSelector (`/vanilla-dream/` → `/second-radio/`), не `/admin` и не `st_<id>`.
- Loading/error ветки `OverviewPage` содержат одну ссылку (missing-station ветка показывает «Доступные станции» без ссылки плеера, т.к. станции нет).
- `OverviewOnboarding` больше не содержит кнопки «Открыть публичный плеер»; текст: «Публичный плеер открывается кнопкой «Публичный плеер» вверху.»; остались «Скопировать ссылку на эфир» и «Готово».
- На <=560 px ссылки в `PageHeader` идут колонкой: broadcast action, затем публичный плеер; touch-target ≥44 px; на 390/320/768/1366 горизонтального overflow нет; focus-ring виден.
- `AllStationsPage` контекстный пункт меню «Публичный плеер» оставлен (отдельная страница/контекстное действие станции, согласно ui-audit 3.4 п.4); гостевые back-links на login/invite/reset не менялись.

Тексты по `ui-audit.md` в зоне:
- `OverviewOnboarding`: «Добавьте музыку, чтобы запустить эфир.», «Нет музыки для эфира. Загрузите треки или выберите другой источник.», «Станция на обслуживании. Эфир вернётся после восстановления служб.»
- `OwnerEngineControls`: короткий статус служб, короткие тексты диалогов без пересказа архитектуры (backend/gateway убраны из пользовательского текста), устранён дубль ошибки в toast при ошибке из диалога.
- `PlayerBar`: короткие tooltip/aria, без длинных технических detail в `title`.

## 5. Проверки

- `npm run typecheck` — успешно.
- `npm run test:unit` — 25 файлов, 274 теста пройдено.
- `npm run build` — успешно (Vite production build; предупреждение только о размере чанка >500 kB, как и до изменений).
- `npx playwright test tests/polish16-playerbar.spec.ts` — 4 теста пройдено (desktop geometry, tooltips/dialogs/roles, narrow 390/320/landscape, AMEND-1 single public link + loading/error/switch/onboarding).
- Целевые обновлённые спеки: `admin13-nav`, `core03-live`, `core03`, `usability14-c-ui`, `usability14-a`, `visual15-ui`, `onboarding15`, `network08`, `polish16-state` — пройдено.
- Полный `npx playwright test`: **281 passed (12.4m), EXIT 0** (включая новый `tests/polish16-playerbar.spec.ts`, все обновлённые и остальные спеки).
- Сохранены проверки обложки 288×288, контраста 5.65:1 и STATE/ACCOUNTS/USABILITY-15/ONBOARDING-15 (`visual15-ui`, `polish16-state`, `polish16-accounts`, `usability14-*`, `onboarding15`).

## 6. Риски и заметки координации

- Повторяющийся `aria-label` повтора теперь состояние (`Без повтора`/`Повтор плейлиста`/`Повтор трека`), а `title` — действие; имя плейлиста из aria/title убрано (короткие подсказки), это отражено в обновлённых тестах `core03`.
- `OwnerEngineControls`: перезапуск служб переименован в «Перезапустить движок» / диалог «Перезапустить службы станции «…»?» / подтверждение «Перезапустить службы»; пункт меню «Перезапустить платформу» (заголовок `RadioRestartDialog` остаётся «Перезапустить радиоплатформу?» — файл вне зоны PLAYERBAR, при необходимости синхронизируется TEXT-задачей).
- Параллельная TEXT-задача может затрагивать те же тестовые файлы (`network08`, `admin13-nav`, `usability14-a`, `visual15-ui`) и тексты `BroadcastAction`/status; при интеграции проверить пересечения.
- `OverviewOnboarding` больше не показывает `lifecycle.error.message` в своём блоке (ошибка один раз в `BroadcastAction`, onboarding показывает следующий шаг), STATE-логика/условия `confirmedOnAir`/`starting`/`unknown` сохранены.
- `VolumeControl.tsx` вне разрешённой зоны не менялся; существующие подписи кнопок звука короткие («Включить звук»/«Выключить звук»), `aria-label` range — «Громкость локального плеера».
- Полный `npx playwright test` финально прошёл без падений: 281 passed (12.4m), EXIT 0; параллельные задачи используют mock-server на других портах (4299), пересечения по 4199 в финальном прогоне нет.
