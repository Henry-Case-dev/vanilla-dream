# POLISH-16 FIX-UI: один источник ошибки Overview и остаточные тексты (2.1.4)

- Задача: `VD-RADIO-POLISH-16-FIX-UI` (P2, целевой релиз 2.1.4).
- Worktree: `/scratch/vdr-p16-fix-ui`, ветка `fix/polish16-ui`, база `main`
  `5f69d86` (STATE + ACCOUNTS + PLAYERBAR + TEXT), `VERSION` `2.1.3`.
- Production/VPS/Adminbot/DNS/harness/секреты не затрагивались; push/merge не
  выполнялись.

## 1. Что изменено

- `frontend/src/lib/station-lifecycle.tsx`:
  - `mapLifecycleError` отдаёт короткую причину без встроенного `(ID: …)`;
    диагностические id остаются в `diagnosticIds` и выводятся один раз в
    inline-блоке/ID-строке. Для 507 — «Недостаточно свободного места на диске.»,
    для 502/422/прочих — безопасный `caught.message`/fallback.
  - Broadcast/source/pending-cancel ошибки показываются постоянным inline-блоком
    на странице действия (`BroadcastAction` / `.playlist-action-error` /
    `SourceControl` / `PendingSwitchPanel`) и больше не дублируются toast.
    Toast оставлен только для коротких `command`-ошибок без постоянного
    inline-места (skip, снятие override) и содержит безопасные ID.
  - Убрано дублирование `notice` + `error` + toast при `application=error`
    (`runSimpleCommand`); `error` остаётся единственным источником.
  - `clearOverride` переведён на scope `command`, чтобы ошибка была видна toast
    на странице плейлиста, где нет `SourceControl` (не теряется и не дублируется).
- `frontend/src/components/BroadcastAction.tsx`: `.broadcast-action__error`
  показывает только `broadcast`-ошибки (один постоянный inline-блок: причина +
  безопасный `ID: …` + действие/повтор).
- `frontend/src/admin/PlaylistDetailPage.tsx`: `.playlist-action-error` —
  только `broadcast`, добавлен компактный `ID: …`; `command` не дублируется.
- `frontend/src/admin/OverviewPage.tsx`:
  - при наличии основного inline-блока (`BroadcastAction` или `SourceControl`)
    `.np-hero__error` не рендерится, шапка показывает краткий статус/причину без
    повторного ID;
  - при серверном `status=error` без `lifecycle.error` компактный
    `.np-hero__error` остаётся единственным persistent-блоком с причиной и ID;
    `errorLastError`/`errorIds` санитизированы;
  - onboarding получает состояние без противоречий.
- `frontend/src/components/OverviewOnboarding.tsx`: реагирует только на
  `broadcast`-ошибки (чужие source/command не делают onboarding ошибочным);
  показывает только следующий шаг/состояние без текста ошибки и ID; для
  `fault` без `lifecycle.error` — «Запустите эфир заново» / «Нажмите
  «Повторить запуск» вверху», без ложного успеха.
- `frontend/src/components/PendingSwitchPanel.tsx`: добавлен компактный ID.
- `frontend/src/styles/components.css`: компактный стиль ID для
  `.broadcast-action__error-id`, `.playlist-action-error__id`,
  `.source-control__error-id`.
- Проверены остаточные пункты `text-residual.md` в защищённых ранее файлах:
  `PlayerBar.tsx`, `OwnerEngineControls.tsx`, `AdminLayout.tsx`,
  `OverviewPage.tsx`, `OverviewOnboarding.tsx` — правки PLAYERBAR уже закрыли
  короткие tooltip/aria, «Локально», дубль sidebar-ссылки «Публичный плеер»,
  дубль CTA/ошибки onboarding и дубль dialog+toast; FIX-UI закрыл только
  реально оставшийся дубль ошибки Overview. Геометрия PlayerBar (центр 0 px),
  `OwnerEngineControls`, обложка 288×288, контраст 5.65 и touch/aria не менялись.

## 2. Тесты

- Новый `frontend/tests/polish16-fix-ui.spec.ts` (5 тестов):
  - серверный `status=error` без `lifecycle.error` — один hero-блок с
    причиной+ID, ID не дублируется в шапке/onboarding;
  - ошибка запуска при серверном `status=error` — ровно один inline-блок
    `BroadcastAction` с причиной+ID, без hero/onboarding/toast-дубля, без ложного
    «В эфире»;
  - source-ошибка — ровно один блок `SourceControl`, без BroadcastAction/hero/
    toast;
  - unknown после потери ответа — нейтральное состояние и onboarding без
    ложного успеха/ошибки;
  - raw traceback/секреты в `last_error` скрыты, ID сохранён.
- Обновлены оракулы под новый единый источник (не ослаблены, добавлены
  negative-проверки отсутствия дублей):
  - `polish16-state.spec.ts` — broadcast/source ошибки проверяются в постоянном
    inline-блоке, toast отсутствует, чужая source-ошибка сохраняется после
    подтверждённого stop/start;
  - `network08.spec.ts` — engine failure с ID проверяется в single inline-блоке;
  - `hotfix07-recovery.spec.ts` — ошибки recovery/502 проверяются в
    `.playlist-action-error`;
  - `usability14-c-ui.spec.ts` — source stale/failed sync проверяются в
    `.source-control__error`, без notice/toast-дубля.
- `tests/evidence/polish-16/text-residual.md` обновлён: отмечены закрытые
  пункты и ссылка на эту запись.

## 3. Проверки

- `npm run typecheck` — успешно.
- `npm run test:unit` — 26 файлов, 278 тестов пройдено.
- Targeted Playwright (`polish16-fix-ui`, `polish16-state`, `polish16-text`,
  `hotfix07-recovery`, `network08`, `polish16-playerbar`, `usability14-a`,
  `usability14-c-ui`, `onboarding15`, `visual15-ui`): **121 passed**;
  единственное падение `network08: public player switches two stations...`
  было артефактом ENOENT trace zip из-за пересечения двух параллельных
  Playwright-процессов (не ошибка UI; в чистом последовательном прогоне
  `network08.spec.ts:97` прошёл).
- Полный `npx playwright test` — **291 passed (11.9m), EXIT 0** (включая
  новый `polish16-fix-ui.spec.ts`, обновлённые `polish16-state`,
  `network08`, `hotfix07-recovery`, `usability14-c-ui`, а также
  `onboarding15`, `visual15-ui`, `polish16-playerbar`, `polish16-text`,
  `usability14-a/b`, все ACCOUNTS/STATE/USABILITY/ONBOARDING-спеки).

## 4. Риски и границы

- Контракт STATE не менялся (operation phases, корреляция, очистка ошибок,
  неизвестный результат); изменён только способ доставки ошибки пользователю:
  toast для broadcast/source заменён единственным constant inline-блоком, тесты
  обновлены с сохранением проверок причины+ID и очистки после успеха.
- Ошибки 403/404 по-прежнему переводят приложение в безопасный экран
  (`STATION_FORBIDDEN_EVENT`/`STATION_REMOVED_EVENT`), а не показываются как
  рабочее состояние.
- Backend не менялся; release-версия и production-конфигурация не затрагивались.
- `frontend/node_modules` — предсуществующий симлинк worktree, не добавлялся в
  коммит.
