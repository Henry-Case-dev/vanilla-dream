# VD-RADIO-ONBOARDING-15-RENDER-VERIFY — итог независимой проверки финального кандидата

**Вердикт: PASS** — кандидат `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`
(`293c228`, `fix(frontend): keep station deletion dialog across tombstones and timeout`;
база `a783658`, код `828107f`, VERSION 2.1.3).

Проверка независимым non-authoring executor в detached worktree
`/scratch/vdr-o15-render` (HEAD `293c22848efa55a2edd9e28e9d6ec6a35bdf5d58`,
tracked-дерево чистое) на локальном mock-стенде `frontend/tests/mock-server.mjs`
(порт 4201, `dist` кандидата) в Chromium (Playwright 1.64.0) и Browser Use
(реальные CDP-клики). Tracked исходники/тесты не менялись, коммитов/push/деплой
не было; production/VPS/Adminbot/harness/секреты не затрагивались. Старые
untracked evidence-каталоги `tests/evidence/onboarding15-render/` и
`onboarding15-render-fix/` оставлены без изменений; новое evidence —
`tests/evidence/onboarding15-render-final2/`.

## 1. Инструментальные проверки на `293c228`

| Проверка | Результат | Лог |
| --- | --- | --- |
| `npm run typecheck` | exit 0, чисто | `typecheck.log` |
| `npm run test:unit` | **266 passed / 24 files** | `unit.log` |
| `npm run build` | exit 0 (только Vite warning chunk >500 kB) | `build.log` |
| `npx playwright test --reporter=list` (полный) | **265 passed, 0 failed, 0 skipped** (11.2m), exit 0 | `playwright-full.log`, `playwright-exit.txt` |

**Флейки:** в полном прогоне на `293c228` флейков нет (265 passed / 0 failed /
0 skipped); оба теста `experience12-motion.spec.ts` прошли (✓34, ✓35),
изолированный повтор не потребовался.

**Новые регрессии (не fake oracle):**
- `onboarding15.spec.ts` — **29** тестов (24 прежних + 5 новых), все исполнены:
  - `Settings delete_incomplete over hidden tombstone keeps dialog and retries with fresh preview` (✓123 at line 1715);
  - `Settings delete 404 for station removed in parallel keeps dialog honest and exits cleanly` (✓124 at 1793);
  - `hung station DELETE times out with honest error, clears busy and retries successfully` (✓125 at 1882);
  - `timeout then server finishes deletion: retry reports honest 404 without success or stuck state` (✓126 at 1946);
  - `Settings delete 400, 422 and network errors keep dialog, state and URL, then succeed` (✓127 at 2016).
  `visual15-ui.spec.ts` — **7** тестов, все прошли; `test.skip/only/fixme`
  отсутствуют. Тесты реально создают станции (с треком/пустые), seeded scoped
  onboarding ключи и `sessionStorage`, держат DELETE на mock (tombstone/404/
  timeout/timeout_finish/error/conflict), проверяют сетевые 404 и список без
  станции, отсутствие terminal-экрана, busy=false, error/ID/hint/retry, свежий
  preview после tombstone/409, `timeout_finish` → 404, cleanup/keep keys,
  sessionStorage, отсутствие ложного успеха/навигации; unit-тесты покрывают pin/
  unpin deletion state, abort hung DELETE по таймауту и очистку таймера на
  success/error (`getTimerCount()==0`). Существующие USABILITY-14, Premium
  Player, public/origins/admin13 спеки не ослаблены (набор вырос 260 → 265).

## 2. Независимая проверка PROD-213-01 (`delete-station-verify.mjs`, 18/18 pass)

Mock настроен production-like: `deletingStations` скрывает станцию из
`allStations()/accessibleStations()/findStation()` → фоновые station API 404
`station_not_found`, список/`auth.stations` временно без неё; `delete-preview` и
повторный `DELETE` находят tombstone по slug; `incomplete/error/tombstone`
оставляют tombstone с увеличенным revision; `timeout` ждёт abort клиента,
`timeout_finish` после abort завершает очистку.

**Успешный путь:**
- **Settings delete, 1 трек, seeded scoped keys, 1366×768:** preview «1 трек»;
  в полёте DELETE 2500 мс — фоновые 404 `/api/public/stations/prod-delete-track/now-playing`
  (2), `GET /api/admin/stations` без станции (2), прямой `/api/auth/me` в этот
  момент также без станции; диалог/URL settings сохраняются, busy, нет terminal/
  success; scoped keys и `sessionStorage` целы. После `DELETE 200 {ok:true,
  station_dir_removed:true, deleted_station_id, slug}` → replace `/admin/all-stations`,
  toast «Радио удалено», terminal-экрана не было ни разу; station-id ключи обоих
  аккаунтов удалены, `st_keep` сохранён, `sessionStorage=null`, `/api/auth/me`
  обновлён; reload/back не возвращают. PNG `del-01..04`.
- **Пустая станция 390×844:** preview «0 треков», те же фоновые 404/список без
  станции, overflow **0** на preview/in-flight/after, toast, очистка state.
  PNG `del-05..07`.
- **Реальный onboarding-путь → Settings delete:** owner `Первый запуск` → create
  `onb-delete` → реальный MP3 через UI («Добавлено: 1») → реальные scoped-ключи;
  после удаления orphan-ключей нет, `sessionStorage` очищен, `keep-station` и
  её ключ сохранены. PNG `del-08`.
- **AllStations delete + две вкладки:** выбранная станция из списка с задержкой:
  фоновые 404/список без неё, диалог остаётся, terminal нет; после success диалог
  скрыт, toast, список консистентен, `keep-other` и вторая вкладка (SSE) не
  затронуты, scoped keys/sessionStorage очищены; удаление другой станции при
  выбранной `keep-selected` сохраняет выбранную станцию/ключ/`sessionStorage`.
  PNG `del-15..18`.

**Incomplete/tombstone:**
- **Tombstone semantics loop (1366):** `incomplete` (500 `delete_incomplete` +
  ID/repairable-подсказка), `tombstone` (200 `{ok:false,incomplete:true,tombstone:true}`,
  сообщение «Станция ожидает повторного удаления.»), `server_error` (503) — во
  всех станция **скрыта** из `/api/admin/stations` и `/api/auth/me`,
  `delete-preview` доступен (200, tombstone preview с station id), диалог и
  Settings остаются, busy=false, URL `/settings`, keys/session целы, нет
  terminal/success; после preview refresh/подтверждения retry (mode ok) успешен →
  `/admin/all-stations`, toast, keys cleared. `conflict` 409 и network abort —
  станция остаётся в списке, confirm очищается (409) / сохраняется (network),
  те же гарантии, retry успешен. PNG `del-09`, `del-10`, `del-10b`, `del-11`, `del-12`.
- **Incomplete с 1 треком (1366):** preview «1 трек»; DELETE 500
  `delete_incomplete` (ID `err_mock_delete_incomplete`), фоновые 404 + список без
  станции; dialog/Settings/URL сохранены, busy=false, preview перечитан по
  tombstone, confirm сохранён, retry enabled; список/auth/me станцию не содержат,
  `delete-preview` 200; retry → `/admin/all-stations`, toast, keys cleared.
  PNG `del-19`, `del-20`.
- **Закрытие при скрытом tombstone (1366):** после incomplete ошибки/свежего
  preview кнопка «Отмена» → диалог скрыт, переход `/admin/all-stations`; terminal
  и success-toast отсутствуют, scoped keys/sessionStorage **сохранены** (нет
  ложной очистки), `st_keep` цел, tombstone скрыт из списка, `Остаётся` на месте,
  overflow 0; `delete-preview` по-прежнему 200 (tombstone доступен повтору);
  старый URL после снятия pin показывает честный terminal «Станция не найдена или
  удалена»; обычное удаление следующей станции работает (pin не залип).
  PNG `del-21`, `del-22`.
- **Parallel 404 (станция удалена другой вкладкой/API):** при открытом диалоге
  станция удалена по API; фоновые 404 (public/admin now-playing/state/status/events),
  диалог/Settings остаются, URL settings, terminal подавлен pin'ом. DELETE по
  confirm → 404: ошибка «Станция не найдена» + hint «Станция не найдена или уже
  удалена. Закройте окно, чтобы вернуться к списку станций.»; preview facts скрыт,
  confirm/delete disabled, Отмена enabled; диалог/Settings/URL сохранены, terminal
  exact-текста нет, success toast нет, scoped keys/sessionStorage сохранены;
  `auth/me` содержит keep и не содержит удалённую; «Отмена» → `/admin/all-stations`
  без terminal, список консистентен, ложной очистки нет; после снятия pin старый
  URL даёт честный terminal (обычный 404 не подавлен). PNG `del-23`, `del-24`.

**Timeout/abort (детерминированно, без 120с ожидания и без test-only продуктовых
параметров: тест-сторона ускоряет `setTimeout` ≥120000 мс до 150 мс; продуктовая
константа `STATION_DELETE_TIMEOUT_MS=120000` не менялась):**
- **hung DELETE (`mode=timeout`):** DELETE оборван `net::ERR_ABORTED` по
  клиентскому таймауту; ошибка «Превышено время ожидания удаления. Проверьте
  состояние станции и повторите.» + hint «Сервер мог ещё завершать удаление…»;
  busy=false, dialog/Settings/URL сохранены, keys/session целы, terminal/success
  нет; станция скрыта из list/auth, `delete-preview` 200 (tombstone), preview
  перечитан, confirm сохранён, retry enabled. Retry (mode ok delay 0) → all-stations,
  toast, keys cleared. После retry + ожидания сверх ускоренного таймаута лишних
  failed DELETE/ошибок нет (`failedDeleteCountAfterCleanup=1`), новая станция
  открывается штатно — таймер/abort очищены. PNG `del-25`, `del-26`.
- **timeout_finish (сервер завершил после abort):** timeout-ошибка и tombstone
  preview показаны; сервер после abort завершил удаление (poll `delete-preview`
  → 404); повторный DELETE по confirm → 404 «Станция не найдена» + hint
  «Станция не найдена или уже удалена…», dialog/Settings/URL сохраняются,
  delete disabled/Отмена enabled, terminal/success нет, keys/session сохранены;
  «Отмена» → `/admin/all-stations`, список консистентен, без terminal и без
  ложной очистки state. PNG `del-27`, `del-28`.
- **400/422/network/503/409:** 422 и 400 (route-fulfilled) дают honest error/hint,
  confirm очищается и preview перечитывается, station остаётся в списке; network
  abort — «Нет связи с сервером…» + hint, confirm/keys/session сохранены; 503/409 —
  через modes loop (см. выше); после каждого retry успешен. PNG `del-29..31`.
- **Мобильные 390×844 edge states:** incomplete/tombstone error + close (список,
  keys сохранены, no terminal/no success), parallel 404 + close, timeout + close;
  overflow **0** на всех состояниях. PNG `del-32..36`.

## 3. Browser Use (реальные клики, 1440×813)

- **Успех Settings delete:** станция `bu-final-delete` (1 трек), seeded keys →
  реальные клики «Удалить радио» → confirm → ввод имени → «Удалить навсегда»;
  in-flight: URL settings, диалог/loading, нет terminal/success; после DELETE 200
  `/admin/all-stations`, toast «Радио удалено», ключи удалённой станции/session
  очищены, `st_keep`/account сохранены, reload не возвращает. PNG
  `bu-final2-01..04`.
- **Incomplete/repairable + retry:** реальный DELETE → ошибка/ID/подсказка,
  dialog/Settings/URL/keys/session сохранены, busy=false, tombstone preview
  виден; после mode ok клик retry → all-stations, toast, keys cleared. PNG
  `bu-final2-05`, `bu-final2-06`.
- **Timeout/abort + close:** через CDP `Page.addScriptToEvaluateOnNewDocument`
  ускорен клиентский таймер ≥120000 мс → 150 мс; реальный клик delete →
  «Превышено время ожидания удаления…» + hint, busy=false, URL/keys/session целы,
  нет terminal/success; «Отмена» → `/admin/all-stations`, без ложной очистки.
  PNG `bu-final2-07`, `bu-final2-08`.
- **Onboarding smoke:** fresh invitation → accept реальными кликами → диалог/
  блок «Шаг 1 из 3» → X → честное пустое состояние → «Первый запуск» → активный
  блок, `{"status":"active","resumed":true}`. PNG `bu-final2-09`. Лог:
  `browser-use.log`.

## 4. Регрессии O15-RENDER-01/02, USABILITY-14 и визуал

- **`flow-verify.mjs` — 11/11 pass**: invite→X→honest empty→resume→create→
  `library?upload=1` с однократным `UploadDialog` и активным блоком; reload/back/
  forward; X на шагах 2/3; Library/AllStations resume skipped/completed; owner/
  existing scoping; Settings delete cleanup; assigned/no-right; network/502/
  idempotent retry; upload cancel/partial batch; start error/pending close/on_air;
  ACL revoke; admin boundary; token/session errors.
- **`visual-verify.mjs` — pass**:
  - O15-RENDER-02: `.link-row--primary .link-row__hint` 1366 и 390 —
    **5.65:1** (`rgb(170,164,181)` на `rgb(47,43,62)`); non-primary hint 4.53;
    primary label/url 12.01/5.65; public DetailsSheet label/url **14.28 / 6.72**
    (hint 0); стоп 5.11, старт 5.00, nav 7.37, metric label 4.53, metric value
    14.98, page title 16.67, queue time 7.05, sidebar role 4.73.
  - Обложка **288×288** на 1920×1080 и 1366×768 (baseline 288×288); 390/320 224,
    landscape 200, zoom200 224; fallback 404 **288×288**; overflow 0 везде;
    Settings кромки Δ**14 → 0**, очередь/ссылки Δ**14 → 0**, очередь **59.1%**,
    bulk shift 0; Settings clean/dirty/один canonical URL; PlayerBar `.pb-engine`
    owner 1 / admin 0; Schedule 4 состояния с одной primary; reduced-motion
    1e-05s; touch queue 36×36; «Первый запуск» 96.8×24 / 104.8×44; long Cyrillic/
    no-art fallback 288; USABILITY-14 smoke (start/stop, owner dialogs, public).
- **`onboarding-visual.mjs` — pass**: 6 viewports × 12 состояний (1920, 1366, 390,
  320, landscape, zoom200) — **72 PNG**, overflow 0.
- **`extra-verify.mjs` — 3/3 pass** (поздний ответ, фактический ACL 403,
  playlists); **`public-origins-smoke.mjs` — pass** (primary radio.example,
  «radio.example · основной», без reserve-строки, overflow 0).

## 5. PNG и просмотр

Просмотрены ключевые PNG: успех preview/confirm/in-flight/toast (1366), пустая
390, incomplete/tombstone/error/conflict/network/404/timeout/close/retry на 1366
и 390, AllStations in-flight/after, другая станция, Browser Use confirm/in-flight/
success/incomplete/timeout/close/onboarding, before/after Overview/Settings,
onboarding 6 viewport, Schedule 4 состояния, public/About. Ошибки/hint/ID видны
после scroll, на 390 всё помещается (overflow 0), toast не перекрывает критичные
действия; после успеха — список станций + toast без terminal; в ошибках/404/
timeout диалог и Settings остаются, busy снят, есть честный текст/повтор/выход.

## 6. Ограничения

- Локальный mock + Chromium; production recheck (реальное удаление/systemd/
  provisioning, оба домена, invite→first sound) ещё предстоит после deploy.
- Production-like tombstone/404/timeout семантика моделируется mock-server;
  реальный backend не менялся. Timeout воспроизведён ускорением клиентского
  `setTimeout` на тестовой стороне (продуктовая константа 120000 мс не менялась,
  test-only продуктовых параметров нет).
- 200% zoom проверен эквивалентом CSS viewport 683×384 @DPR2.
- Onboarding-предпочтение хранится только в localStorage (не синхронизируется
  между устройствами).
- Backend/engine/ACL/DNS не менялись; backend suite и production live в этом
  render-прогоне не запускались.

## 7. Сохранённые пути

Новое self-contained evidence:
`/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2/` —
`verification-summary.md`, `rendered-evidence.json`, логи (`typecheck.log`,
`unit.log`, `build.log`, `playwright-full.log`, `playwright-exit.txt`,
`delete-station-verify.log`, `flow-verify.log`, `visual-verify.log`,
`onboarding-visual.log`, `extra-verify.log`, `public-origins-verify.log`,
`browser-use.log`, `mock-server.log`), результаты (`delete-station-results.json`,
`flow-results.json`, `visual-results.json`, `onboarding-visual-results.json`,
`extra-results.json`, `public-origins-results.json`), **185 PNG** в `shots/`
(37 PROD-213-01 delete, 9 Browser Use, 17 flow, 72 onboarding-visual, 42 visual,
6 USAGE-14 smoke, 2 extra), 6 before-PNG в `before/`, `fixtures/verify-tone.mp3`
(sha256 `7d0cd033…f82653`), скрипты в `scripts/`.

Старые `tests/evidence/onboarding15-render/` и `onboarding15-render-fix/` не
изменялись. Tracked код не изменён (`git status --short`: только
`frontend/node_modules` и три untracked evidence-каталога); временный mock 4201
остановлен, `/tmp/opencode/o15-render-final2/` очищен; production/VPS/Adminbot/
harness не затрагивались.
