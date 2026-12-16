# VD-RADIO-POLISH-16 — аудит состояния первого запуска (STATE)

**Ветка:** `docs/polish16-audit` · **База:** main `05eb133` / VERSION 2.1.3 · **Production deployed:** `293c228` · **Дата:** 16.12.2026 UTC.  
**Границы:** только read-only аудит и контракт; код и тесты реализации в этой ветке не менялись. Секреты, токены, cookies, конфиги и IP в evidence не включены.

## 1. Findings (production, read-only)

Журналы journald показывают штатный холодный старт новых станций и реальный кратковременный сбой синхронизации очереди до появления Liquidsoap socket:

| Время (UTC) | Событие |
|---|---|
| 02:50:06 | `testovoe` (`st_e6ba4052f38c`): `POST /api/admin/stations/testovoe/station/start` → `200 OK`; station backend: `liquidsoap command socket unavailable: [Errno 2] No such file or directory`; gateway: `start_engine ok` |
| 02:50:09 | Liquidsoap создаёт socket; `vd_sync: 1 ok, 0 fail of 1 request(s)`; первый `POST /internal/engine/track-start` (задержка ~3 с) |
| 01:48:36–42 | `onb213-421491` (`st_95aef1e3fe07`): socket unavailable 01:48:36, `POST /station/start` 200 01:48:38, socket создан 01:48:41, `vd_sync: 1 ok` и первый track-start 01:48:42 (задержка ~4–6 с) |

В обоих случаях systemd/lifecycle не падали; станция штатно выходила в эфир. Клиент во время запуска опрашивал `/station/state` примерно каждые 600 мс. **Вывод: реальный transient queue sync failure/timeout при холодном запуске есть (socket появляется через несколько секунд), но серверный контракт и frontend неверно трактуют переходное состояние как окончательную ошибку.**

## 2. Root cause в коде

1. `backend/app/api_admin.py:1774–1938` (`play_playlist`, ветка `start_needed` → `station.start`): при холодном старте sync может не получить полный ACK, и ответ содержит `engine_synced=false`, `application="error"`, `error="engine_sync_failed"`, хотя станция в grace-окне `starting/engine_starting` и штатно запускается. Ветка `elif` различает `engine_starting`/socket pending, ветка первого старта — нет.
2. `frontend/src/lib/station-lifecycle.tsx:1490–1505` (`startPlaylistInner`): `isFailedSync(result)` сразу снимает pending, сохраняет `LifecycleError` и показывает error-toast. Поздний `on_air` уже не имеет pending и не очищает ошибку.
3. `station-lifecycle.tsx:1155–1160, 1157–1269`: `revisionChanged` считается доказательством результата операции, хотя `state_revision` — глобальная ревизия (desired, статус, источник, track-start, другие вкладки/операции). Условие `desired=playing && status=error && revisionChanged` немедленно завершает pending окончательной ошибкой и toast, хотя `error` мог быть промежуточным/восстановимым или чужим.
4. `station-lifecycle.tsx:1161–1174`: успешный `settle()` не вызывает `updateError(null)`; ошибка, сохранённая ранее (промежуточный `isFailedSync`, прежняя операция, onboarding), остаётся после подтверждённого `on_air`. `OverviewOnboarding` (`confirmedOnAir`, строки ~100–190) показывает «Ваше радио в эфире», а `BroadcastAction`/`SourceControl`/Overview одновременно показывают оставшуюся ошибку.
5. `station-lifecycle.tsx:1293–1322`: `CONFIRMATION_TIMEOUT_MS=20s` снимает pending, запускает `reconcile`, затем создаёт `LifecycleError(kind:'network', retryable:true)` и toast. Результат на сервере неизвестен/может завершиться позже — это ложная окончательная ошибка с потерей автоматического подтверждения.
6. `station-lifecycle.tsx:1390–1421`: `startBroadcast/retryBroadcast` игнорируют тело ответа `/station/start` (`engine_sync`/будущая операция). `frontend/src/lib/api.ts:5043–5050` (`stationAction`) возвращает `void` для start/stop/restart/skip.
7. Нет объекта операции/корреляции: `/station/state`, `/station/status`, SSE и mutation-ответы не содержат `operation_id`/фазы; `_engine_sync_error`, grace, `applied_revision`, `_engine_start_synced` разрознены. `state_revision` не может подтвердить конкретную операцию.

Уже существующие полезные механизмы: `station.status()` (`backend/app/station.py:687–853`, grace 10 c), `note_status_transition` (`855–892`), `queue_engine.sync_engine` (`backend/app/queue_engine.py:3631–3800`, полный ACK → очистка `_engine_sync_error`/`engine_last_error`), `recover_playback`/`auto_start_if_needed` (`station.py:1328–1569`), scheduler tick (`backend/app/scheduler.py:669–815`), `live.tsx` stale/server_time/rollback-проверки.

## 3. Целевой контракт (кратко)

- **Operation:** `operation_id` (`op_...`), `kind`, `phase ∈ {accepted, executing, preparing_queue, recovering, confirmed, failed, unknown}`, `accepted_revision`, `required_applied_revision`, `result_revision`, `created_at/updated_at/completed_at`, `error` только терминальная (`code/message/retryable/error_id/correlation_id`), `superseded_by`. Хранить в новой идемпотентно создаваемой таблице `playback_operations`; idempotency по `operation_id`/Idempotency-Key; незавершённые операции при restart → `recovering/unknown` и сверка scheduler-ом. Активную операцию/последнюю отдавать аддитивно в `/station/state`, `/station/status`, SSE и ответах мутаций вместе с `server_time`, `state_revision`, `applied_revision`, `sync` (pending/retry).
- **Серверные фазы:** `accepted` — команда принята; `executing` — lifecycle/намерение; `preparing_queue` — cold-start socket pending, ожидание socket/grace, задержанный/устаревший ACK; `_record_sync_failure` здесь не финальная ошибка (`application="pending"`, `error` отсутствует); `recovering` — auto_start/recover_playback/повторный sync; `confirmed` — только наблюдаемый факт (`on_air` с `has_current`/полный ACK и `applied_revision >= required`, для stop — `desired=stopped/status=off`, для next — целевой pending source + ACK); `failed` — только доказанный отказ lifecycle/движка после исчерпания повторов/grace/recovery или 403/404/422/507; `unknown` — потерянный ответ/таймаут/перезапуск/неоднозначность, не успех и не ошибка. При `confirmed` очищать только ошибки этой операции и связанные с ней `engine_last_error`/`_engine_sync_error`; несвязанные ошибки сохранять.
- **Frontend:** состояние операции по `operation_id` + серверной фазе/`applied_revision`/`server_time`; изменение `state_revision` само по себе ничего не подтверждает и не завершает ошибкой. Таймаут/сеть/Abort → `unknown` + reconcile (без ошибки/тоста), не блокирует навсегда и не подменяет желаемым `playing`. `settle(success)` снимает ошибку/устаревший toast только этой операции; `failed` показывает одну короткую ошибку с безопасным id; onboarding/Overview/BroadcastAction/Playlists/PlayerBar/AllStations/Public используют единый нормализованный источник. Публичный плеер не раскрывает внутренние ошибки/ID.
- **Совместимость:** поля аддитивны; для переходного cold-start сбоя `application` становится `"pending"` вместо `"error"` (старый клиент не покажет ложную ошибку); окончательные отказы остаются `"error"`. Миграция не удаляет существующие данные; rollback/stale-логика `live.tsx` сохраняется. Таймауты вслепую не увеличиваются.

## 4. Приёмочная матрица

| Сценарий | Проверка |
|---|---|
| Несколько последовательных холодных запусков новых станций | Backend fake engine с задержкой socket/ACK + реальный браузер: приглашение→регистрация→создание→1 трек→запуск ×3; только `preparing_queue→confirmed`, без ложных ошибок, реальный звук |
| Запуск после остановки | start→stop→start; новый `operation_id`, нет наследования старых ошибок, stop только по подтверждённому `off` |
| Задержанный ACK очереди | Задержать `sync_report`/устаревший ACK; сервер держит `preparing_queue`, stale ACK не даёт ложной ошибки; после ACK — confirmed |
| Медленный API | Задержать `/station/state`, `/station/start`, `/station/status`; таймаут → `unknown`/уточнение, затем сверка по `operation_id` без ложного успеха/ошибки |
| Настоящий отказ движка | Lifecycle fail и отказ активного engine после grace/повторов → `failed` с сообщением/id, повтор/остановка доступны, нет ложного «в эфире» |
| Автоматическое восстановление | Падение → `recovering` без финальной ошибки → auto-recover → `confirmed`, снять ошибки операции/toast, сохранить чужие ошибки |
| Потерянный ответ команды | Обрыв после принятия сервером; повтор/refresh с тем же idempotency key: без дубля side effect, `unknown`→сверка→подтверждение |
| Конкурентные операции | Две вкладки/параллельные start/stop/next/режим, 409 `stale_state` без side effects, смена станции; старые ответы отброшены по станции/generation/operation_id |
| Граница таймаута подтверждения | Успех после 20 c: таймаут даёт `unknown`, не ошибку; поздний `on_air`/SSE переводит в `confirmed` и снимает ожидание |

## 5. Риски / write-scope

- Риски: нельзя скрывать реальные отказы и подменять подтверждённый эфир `playing`; `state_revision` разделяется с оптимистичными мутациями/rollback (`live.tsx`); операции должны переживать restart без дублей side effects; общие UI-файлы координировать с параллельным аудитором; production только read-only, без секретов/IP.
- Основной write-scope STATE: `backend/app/station.py`, `backend/app/queue_engine.py`, `backend/app/api_admin.py`, `backend/app/scheduler.py`, `backend/app/db.py` (+ миграция/таблица), backend-тесты; `frontend/src/lib/station-lifecycle.tsx`, `live.tsx`, `api.ts`, `types.ts`, `apply-result.ts`, `status.ts`, `onboarding.ts`, `frontend/src/components/OverviewOnboarding.tsx`, `BroadcastAction.tsx`, `SourceControl.tsx`, `Toasts.tsx`, `frontend/src/admin/OverviewPage.tsx`, `PlaylistDetailPage.tsx`, `AllStationsPage.tsx`, `PlayerBar.tsx`, публичный плеер; unit/e2e/реальные проверки. Ветка `docs/polish16-audit` меняет только `plans/VD-RADIO-POLISH-16.md`, `.gitignore`, `plans/README.md` и этот evidence.
