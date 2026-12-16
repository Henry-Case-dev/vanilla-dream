# VD-RADIO-POLISH-16 — реализация STATE (2.1.4)

**База:** main `cdcace4` (VERSION 2.1.3). **Ветка:** `feat/polish16-state`.
Секреты, production-логи и приватные данные не включены.

## Контракт

- Новая аддитивная таблица `playback_operations` в station DB (миграция
  schema v8 идемпотентна, существующие строки/настройки не меняются).
  Хранит `operation_id`, `kind`, `phase` (`accepted`, `executing`,
  `preparing_queue`, `recovering`, `confirmed`, `failed`, `unknown`),
  `accepted_revision`, `required_applied_revision`, `result_revision`,
  `outcome`, терминальную ошибку (`code/message/retryable/error_id/
  correlation_id`), `superseded_by`, временные метки и `idempotency_key`.
- Ответы `/station/start|stop|restart|skip`, playlist play/restart и
  последующие `/station/state`, `/station/status` содержат `operation_id`,
  `phase`, `active_operation`, `last_operation`, `sync`, `server_time`.
  Повтор с тем же `operation_id`/`Idempotency-Key` возвращает существующую
  операцию без повторных lifecycle/sync/selection side effects; новая
  lifecycle-команда помечает предыдущую `superseded_by`.
- Холодный старт/socket-pending/grace/устаревший ACK — `preparing_queue`,
  `application="pending"`, без терминальной ошибки; восстановление —
  `recovering`; `confirmed` только по наблюдаемому факту (`on_air` +
  реальный текущий трек, `desired=stopped/status=off`, целевой pending
  source + полный ACK); доказанный отказ lifecycle/движка — `failed` с
  безопасными `error_id/correlation_id`; потерянный ответ/таймаут —
  `unknown` с reconciliation. При подтверждении очищаются только
  ошибки/`engine_last_error`/`_engine_sync_error` этой или устаревшей
  superseded-операции; несвязанная актуальная ошибка сохраняется.
- Frontend `station-lifecycle` привязывает ожидание/успех/ошибку к
  `operation_id` + фазе операции/снимку (`server_time`, `applied_revision`),
  а не к одному изменению `state_revision`. Таймаут/сеть/Abort переводят
  операцию в `unknown` («Состояние уточняется», «Обновить») без ложной
  ошибки/toast; реальный `failed` показывает одну короткую ошибку с id и
  повтор/остановку; `confirmed` снимает ошибки/toast только своей области;
  onboarding не показывает успех одновременно с ошибкой. Обзор, onboarding,
  плейлисты, PlayerBar, список станций и публичный плеер используют
  согласованный серверный статус; публичный now-playing не раскрывает
  operation id и при восстановлении показывает `starting/engine_starting`.

## Файлы

- Backend: `app/playback_operations.py`, `app/db.py`, `app/schema.sql`,
  `app/queue_engine.py`, `app/station.py`, `app/api_admin.py`,
  `app/api_public.py`, `app/platform/proxy.py`.
- Frontend: `src/lib/station-lifecycle.tsx`, `api.ts`, `apply-result.ts`,
  `types.ts`, `status.ts`, `playlist-air.ts`, `components/Toasts.tsx`,
  `components/OverviewOnboarding.tsx`, `admin/AllStationsPage.tsx`.
- Тесты: `backend/tests/test_polish16_state.py`,
  `frontend/tests/unit/polish16-state.test.ts`,
  `frontend/tests/polish16-state.spec.ts`, обновлённый
  `frontend/tests/mock-server.mjs` и точечные ожидания новых контрактов
  в существующих тестах.

## Проверка

- Backend: `python -m pytest -q` — **1116 passed, 20 skipped** (детерминированный
  fake engine/systemd; добавлено 9 сценариев STATE в
  `tests/test_polish16_state.py`).
- Frontend: `npm run typecheck` — чисто; `npm run test:unit` — **273 passed**
  (25 файлов); `npx playwright test` — **273 passed** (Chromium/Playwright
  против controlled mock API, не production). В существующем
  `experience12-motion.spec.ts` устранена гонка ожидания `data-sheet-snap`
  перед измерением геометрии reduced-motion шторки (проверки не ослаблены).
- Реальный Liquidsoap/VPS в этом контейнере недоступен; production-проверка
  и реальное браузерное прохождение остаются отдельным этапом приёмки.
- Изменения: backend `dc8fc6c`, frontend `806ccda`; docs/evidence — текущий
  коммит ветки `feat/polish16-state` (база `cdcace4`).
