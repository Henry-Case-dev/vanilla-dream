# POLISH-16: UI-аудит к релизу 2.1.4 (аккаунты, тексты, нижняя панель, tooltip, кнопка плеера)

- Worktree: `/scratch/vdr-p16-audit-ui`, ветка `docs/polish16-audit-ui`.
- База: `main` `05eb133`, `VERSION` `2.1.3`; аудит read-only, код/тесты реализации не изменялись.
- Production/VPS/Adminbot/harness/секреты не затрагивались; секреты и приватные значения не приводятся.
- Evidence: этот файл; docs-коммит в `docs/polish16-audit-ui`, без push/merge.

## 1. Аккаунты (P1)

### 1.1 Текущее поведение и причина дефекта

- `POST/DELETE`-семантика смешана: `backend/app/platform/routes_platform.py:1323-1330` вызывает
  `accounts.revoke_account()` (`backend/app/platform/accounts.py:783-813`). Он ставит
  `accounts.revoked_at`, удаляет `sessions` и `station_admins`, пишет аудит `account.revoke`,
  но строку `accounts` не удаляет. Логин навсегда занят (`username_lower UNIQUE`,
  `db.py:23`, `deploy/platform_schema.sql:8`), credentials (`password_hash`, `salt`) остаются.
- `accounts.list_admins()` (`accounts.py:196-215`) возвращает все строки, включая
  `revoked_at IS NOT NULL`; `account_payload()` отдаёт `active: revoked_at is None`,
  `revoked_at`, `is_last_owner`, но Frontend `normalizeAdminAccount()`
  (`frontend/src/lib/api.ts:2837-2857`, тип `frontend/src/lib/types.ts:1445-1457`) эти поля
  теряет. `AdminsPage.tsx:505,643-687` рисует всех одной лентой `.admin-row` и для любого
  `role==='owner'` блокирует действия (`disabled: isOwner`, строки 657-675), а не только
  для последнего владельца.
- При блокировке сейчас теряются назначения (`DELETE FROM station_admins`,
  `accounts.py:807`), что противоречит требованию «блокировка сохраняет права, но запрещает
  их использование». После разблокировки нет старого API вообще.
- Остаточные pending reset-токены старого revoke не отзываются (удаляются только сессии,
  `accounts.py:806`); публичные проверки их отклоняют по `revoked_at`
  (`accounts.py:552-579,597-621`), но строки токенов остаются до истечения.
- Проверки доступа уже централизованно смотрят `revoked_at`:
  - `find_session()` (`security.py:113-160`, проверка `:134`) удаляет сессию и возвращает
    `None` при `revoked_at`;
  - gateway ACL: `registry.has_station_access()` (`registry.py:598-606`),
    `_require_fresh_station_access()` (`routes_admin.py:779-799`),
    `_acl_still_allowed()` (`routes_admin.py:1102-1124`);
  - owner-only службы: `station_services.require_current_owner()` (`station_services.py:36-50`);
  - `/api/auth/me` и `/api/auth/change-password` (`routes_auth.py:104-122,157-164`);
  - вход `accounts.verify_login()` (`accounts.py:815-821`).
  Это хорошая основа для block/unblock: блокировка = `revoked_at` без удаления прав;
  нельзя оставлять ни одного пути, который полагается только на наличие session/assignment.
- Дополнительные ссылки на account id (полный разбор ниже): `sessions`,
  `password_reset_tokens`, `station_admins`, `invitations.created_by/accepted_by`,
  `stations.create_account_id`, `backups.created_by`, `platform_operations.created_by`,
  `idempotency_keys.account_id`, `audit_log.actor_id`, `password_reset_tokens.created_by`.
  `disk_reservations.owner_id` — это `station_id` / `backup:<id>` / `create:<hex>`
  (`registry.py:1066`, `backups.py:721,1439`, `disk.py:297-360`), не account id.

### 1.2 Предлагаемая модель данных и API

**Схема:** переиспользовать существующую колонку `accounts.revoked_at` как время блокировки
(`blocked_at` в API/UI-семантике). Это меньшее и безопасное изменение: `backend/app/platform/db.py:20-31`
и зеркало `deploy/platform_schema.sql:5-17` уже содержат колонку; существующие revoked-аккаунты
однозначно становятся заблокированными без переписывания таблицы и без автоматического удаления.
В payload добавить явные поля, сохранив `revoked_at` как deprecated alias:

```json
{
  "id": "acc_…", "username": "…", "role": "admin",
  "status": "active|blocked", "active": true, "blocked": false,
  "blocked_at": null, "revoked_at": null,
  "can_create": true,
  "stations": [{"id":"st_…","slug":"…","name":"…"}], "station_ids": ["st_…"],
  "revision": 3, "is_last_owner": false
}
```

`GET /api/platform/admins` вернуть раздельно:
`{ "admins": [active...], "blocked_admins": [blocked...], "invitations": [...],
"owner_count": active owners, "active_count": active accounts, "blocked_count": blocked }`.
`admins` больше не содержит заблокированных; `blocked_admins` содержит сохранённые
`station_ids`/`stations`/`can_create` (owner в blocked показывает все станции по роли).
`is_last_owner` истинно только для единственного **активного** owner; `owner_count` считает
активных (`_last_active_owner_id` уже так делает, `accounts.py:44-60`).

**Эндпоинты (все owner + CSRF, body `{revision}` для optimistic concurrency; сейчас
`DELETE` body revision frontend отправляет, но backend игнорирует — исправить):**

| Действие | Эндпоинт | Поведение |
|---|---|---|
| Заблокировать | `POST /api/platform/accounts/{id}/block` | Установить `revoked_at=now`; `station_admins`, `role`, `can_create` **не менять**; удалить все `sessions`; отозвать pending `password_reset_tokens` (`revoked_at=now`, `used_at IS NULL`); `revision++`; аудит `account.block`; вернуть `account`. Идемпотентно для уже blocked. |
| Разблокировать | `POST /api/platform/accounts/{id}/unblock` | Только для blocked: `revoked_at=NULL`, `revision++`; назначения уже сохранены и снова действуют; старые сессии и reset-токены не восстанавливать (остаются удалёнными/отозванными); аудит `account.unblock`; вернуть `account`. |
| Удалить окончательно | `DELETE /api/platform/accounts/{id}` | Транзакционный hard delete с очисткой ссылок/credentials (см. 1.3); возврат `{ok:true, deleted_id}`; аудит `account.delete`. |
| Изменить доступ | существующий `PATCH .../accounts/{id}` | Без изменения контракта; для blocked можно либо запретить (409 `account_blocked`) либо разрешить только ACL без доступа; минимально — сохранить запрет `account_revoked`→`account_blocked` с понятным текстом. |

- **Защита последнего owner:** для block/unblock/delete/демоции проверять в той же
  `BEGIN IMMEDIATE`-транзакции: если цель — owner и после операции не остаётся ни одного
  активного owner (или при удалении/блокировке активного owner это последний активный
  owner) → 409 `last_owner` с текстом «Нельзя заблокировать/удалить последнего владельца
  платформы». Это же защищает владельца от случайного удаления. Проверка по БД, не только
  UI; иначе конкурентные запросы или прямой API обойдут disabled.
- **Revision conflict:** stale revision → 409 `revision_conflict`, `current` в payload
  (как `update_account`, `accounts.py:680-694`). Идемпотентность block для already blocked:
  вернуть текущий account без повторного изменения (или 409? предпочтительно 200, чтобы
  повтор после таймаута не пугал); ошибка `account_not_found` для удалённой.
- **Проверка пароля/сброса:** `create_password_reset()` и route
  `routes_platform.py:1334-1366` для blocked возвращают 409 `account_blocked`
  («Аккаунт заблокирован.») вместо «отозван»; для deleted — 404 `account_not_found`.
  Публичный `reset`/`consume` и `verify_login` для blocked/deleted не раскрывают, существует
  ли логин (401/410/404 по контракту).
- **Никаких остановок эфира:** block/unblock/delete не вызывают lifecycle/proxy/services,
  не меняют `stations.desired_state`, `observed_state`, музыку/плейлисты/файлы.

### 1.3 Удаление: hard delete и целостность ссылок

**Рекомендация: hard delete строки `accounts`** (не soft-delete), в одной транзакции,
с явной очисткой зависимостей, не полагаясь только на `ON DELETE CASCADE`.

Обоснование:
- `username_lower` имеет `UNIQUE` (`db.py:23`, `platform_schema.sql:8`); только удаление
  строки освобождает логин для нового приглашения/регистрации. Soft-delete потребовал бы
  миграции уникального индекса на partial (`WHERE deleted_at IS NULL`) и оставлял бы
  `password_hash`/`salt`/персональные ссылки в БД.
- Технический аудит не требует FK на `accounts`: `audit_log` уже хранит `actor_id`/`details`
  без FK (`db.py:194-201`), `log_audit` пишет только переданный JSON (`db.py:459-473`).
  История сохраняется в `audit_log`, а credentials удаляются вместе со строкой.
- Все FK на `accounts` (`sessions.account_id`, `password_reset_tokens.account_id`,
  `station_admins.account_id`) имеют `ON DELETE CASCADE`, но явный `DELETE` в правильном
  порядке делает инвариант проверяемым и не зависит от `PRAGMA foreign_keys` на конкретном
  соединении.

Порядок очистки в `delete_account()` (внутри `db.transaction`):

| Таблица/поле | Действие при delete | Причина/примечание |
|---|---|---|
| `sessions` | `DELETE WHERE account_id=?` | Удалить сессии/сессионные токены (хранятся только hash), немедленный logout. |
| `password_reset_tokens` | `DELETE WHERE account_id=?`; для pending-токенов, созданных этим аккаунтом другим (`created_by=?`, `account_id<>?`), `UPDATE revoked_at=now` | Удалить reset-токены самой учётной записи; не оставлять выданные ею действующие ссылки; не хранить/не логировать токены. |
| `station_admins` | `DELETE WHERE account_id=?` | Удалить только назначения; `stations`, музыка, плейлисты, эфир не трогать. |
| `idempotency_keys` | `DELETE WHERE account_id=?` | В кеше ответов могут быть персональные/станционные данные аккаунта. |
| `invitations` | pending-приглашения с `created_by=?` пометить `revoked_at=now`; принятые/истёкшие строки оставить | Связанные приглашения: удалённый аккаунт не должен оставлять действующий grant; история принятых приглашений сохраняется. `created_by`/`accepted_by` не FK (`db.py:44-56`): после удаления `invitation_payload()` (`accounts.py:258-280`) вернёт `accepted_by=null` (текущая реализация уже ищет account и молча даёт `null`); это допустимо, при желании можно оставить opaque id в audit, но не восстанавливать credentials. |
| `stations.create_account_id` (и `create_reservation_owner` не account id) | `UPDATE stations SET create_account_id=NULL WHERE create_account_id=?` | Не удалять и не менять статус станции. Если у аккаунта есть активный `provision_state='pending'` create (`stations.create_account_id=?`), безопаснее вернуть 409 `account_busy` до завершения создания/компенсации, чтобы не оставить станцию без владельца; не блокировать удаление уже готовых станций. |
| `backups.created_by`, `platform_operations.created_by`, `audit_log.actor_id`, `audit_log.details` | Оставить opaque id (без credentials) | Технический аудит/история; не содержат password_hash/salt/токены. `audit_log` append-only; `account.delete` пишет `actor_id` действующего owner и `details={"account_id": target, "role": ...}` без пароля/токенов/username при необходимости минимизации PII. |
| `accounts` | `DELETE WHERE id=?` | Освобождает `username_lower`, удаляет `password_hash`/`salt`, `can_create`, персональные поля. |
| `platform_settings` | `migrated_owner_id` — служебная метаданная миграции, не персональные настройки; не удалять автоматически (проверить, не используется ли для восстановления; при желании очистить только если ссылается на удалённый id); `public_primary_owner_set` — флаг платформы | Отдельных account-scoped таблиц настроек в platform DB нет. |
| `disk_reservations`, `station_anu_state`, `slug_history`, `quota_ledger`, `platform_settings` остальные | Не трогать по account id | Нет account FK; `disk_reservations.owner_id` — station/backup/create owner. |

- **Персональные настройки:** серверных user-preference таблиц нет (только `accounts.can_create/role`
  и связи выше). Onboarding/UI-предпочтения хранятся в браузере (`frontend/src/lib/onboarding.ts`,
  ключи `vd.onboarding.v1:*` по account id) и недоступны серверу для чужого браузера; при
  401/удалении `auth.tsx::clearLocalSession` уже чистит upload/export ключи — расширить очисткой
  onboarding-ключей/локального аудио-намерения при logout, чтобы не оставалось персональных
  следов на устройстве.
- **Аудит без credentials:** проверить все `db.log_audit()` (сейчас `accounts.py:468,641,775,810,856`,
  `backups.py`, `routes_platform.py`, `registry.py` — только id/слаг/поля); запретить передачу
  `password`, `password_hash`, `salt`, `token`, `token_hash`, session cookie в `details`.
  `account.delete` не должен логировать удалённую строку целиком. Тест: после delete в
  `audit_log`/`platform_operations`/`backups` нет `password_hash`/`salt`/`token_hash` target.
- **Миграция существующих revoked:** `revoked_at IS NOT NULL` остаются blocked, **не удаляются
  автоматически**; старые права уже потеряны старым `revoke_account` (вернуть их невозможно —
  не выдумывать назначения); при первом запуске/`init_db` идемпотентно добить инвариант:
  удалить оставшиеся сессии таких аккаунтов, отозвать pending reset-токены, не менять
  `username`, не удалять строку. `deploy/migrate_v2.py::init_platform_schema()`
  (`:226-247`) и `db.py::_migrate_locked()` (`:302-352`) и `platform_schema.sql` должны
  оставаться зеркальными; при переиспользовании `revoked_at` новая колонка не нужна, но
  cleanup-миграция и тест parity нужны. Учесть: `migrate_v2.py:1001-1040,1530-1548` создаёт
  owner при первичной миграции — не трогать существующего revoked owner автоматически.
- **Удаление аккаунта не должно трогать:** станции/музыку/плейлисты/эфир; для owner-аккаунта
  `stations_for_account(role='owner')` возвращает все станции по роли — удаление строки
  ничего не меняет в станциях.

### 1.4 Немедленный отзыв доступа: матрица путей и пробелы

| Путь | Что уже защищает | Нужно проверить/добавить |
|---|---|---|
| Открытые вкладки, оба домена | Все admin API идут через `api.ts::request`; 401 → `onUnauthorized` → `clearLocalSession` + `guest` (`api.ts:548-550`, `auth.tsx:88-95`); `upload.ts:101` вызывает `handleUnauthorized()` для XHR | После block/delete серверные сессии удалены → cookie невалидна на обоих origin. Но idle-вкладка может не сделать запрос сразу: `AdminLayout.tsx:150-158` обновляет станции раз в 30 с только при visible. Добавить visibility-aware периодическую проверку `api.auth.me()` (или лёгкий auth-probe) и обновление при `visibilitychange/focus`; при 401/`authenticated:false` — guest + очистка локальных upload/export/onboarding ключей, остановка admin-поллинга. Проверить два origin (основной/резервный) в браузерном стенде. |
| SSE админки | Catch-all `routes_admin.py:1160-1240` передаёт `check_allowed=_acl_still_allowed`; `proxy.py:268-270` `check_interval=1.0`, проверка перед началом и на каждом чанке (`:328-350`) | **Пробел:** если upstream молчит (нет чанков), проверка не выполняется и поток может висеть после block/delete. Для SSE использовать таймаут ожидания чанка/периодическую проверку (например, `anext` с timeout и закрытие при отзыве) или heartbeat от station; тест «тихий» SSE: после block поток закрывается за bounded время, данные после отзыва не доставляются. Публичный `/api/public/.../events` не требует аккаунта и должен продолжать работать (эфир не останавливается). |
| Загрузки | `api.ts` upload XHR с cookie+CSRF; gateway catch-all `require_account` + CSRF + `check_acl` (`routes_admin.py:1160-1240`), стриминг ответа проверяет ACL каждые 1 с | **Пробел:** долгий upload request body стримится в `proxy_station_request` (`proxy.py:277-300`) без проверки `check_allowed` во время приёма тела; block во время загрузки может пропустить завершение запроса. Добавить проверку `check_allowed` в итераторе тела/перед отправкой upstream и до коммита; при отзыве рвать запрос (клиент получит 401/403, `handleUnauthorized`). Тест in-flight multipart upload + block → нет новых треков/нет доступа. |
| Экспорт | Polling `exports.tsx:85-95` каждые 1.2 с → 401; archive stream через gateway catch-all с `check_allowed`; `api.ts` 401 | Проверить: уже скачиваемый архив обрывается при block/delete (та же оговорка про поток без чанков/1 с); новые `POST /exports`, `GET /exports/{id}`, `/archive` → 401/403; station backend job не должен быть доступен напрямую (loopback + token). При необходимости отменять/помечать orphan-job не требуется для доступа, но задокументировать. |
| Смена пароля | `routes_auth.change_password` проверяет `row is None or revoked_at` → 401 (`routes_auth.py:157-166`); `require_csrf_account` использует `find_session` → 401; текущая сессия сохраняется только для активной | Для blocked: старый пароль не даёт войти; `/api/auth/change-password` с сохранённой cookie → 401; смена пароля другим активным аккаунтом не воскрешает blocked; после unblock новый вход работает, старая cookie — нет. |
| Прямые API | `find_session` проверяет свежий `revoked_at`; `require_owner(_read)` проверяет роль из свежей строки; `_require_fresh_station_access`/`_acl_still_allowed`/`require_current_owner` проверяют `revoked_at` | Тест всех групп: `/api/platform/*` (read/write), `/api/admin/stations*`, `/api/admin/logo/random`, station service owner endpoints, upload/export, invitations accept (deleted username свободен, blocked username занят), password reset issue/consume. Возвращать 401 для невалидной сессии (не 500), 403 для ACL/ownership без утечки данных. |
| Block vs delete | Block сохраняет `station_admins`; при этом `_acl_still_allowed` проверяет `revoked_at` первым (`routes_admin.py:1106-1110`), `has_station_access` тоже (`registry.py:599-600`) | Проверить, что после block нельзя получить доступ даже при сохранённых назначениях; после unblock тот же `station_admins` снова даёт доступ; прямой запрос к station backend (loopback) не считается внешним entrypoint, но gateway проксирует только после проверки. |

### 1.5 Frontend AdminsPage / API / типы

- `types.ts`: `AdminAccount` добавить `status: 'active'|'blocked'`, `active`, `blocked`,
  `blockedAt`, `isLastOwner`; `api.ts::normalizeAdminAccount` читает
  `status`/`blocked`/`blocked_at`/`revoked_at`/`is_last_owner` (сейчас теряет).
- `api.ts`: `platformAdminsList()` возвращает раздельные active/blocked (поддержать
  текущий формат `admins`/`accounts` для mock и обратную совместимость, но новые поля
  обязательны); добавить `accountBlock(id, revision)`, `accountUnblock(id, revision)`,
  `accountDelete(id, revision)` (DELETE body revision). `accountUpdate` — без изменений.
- `AdminsPage.tsx`:
  - Активные: текущая лента активных (без blocked); заголовок «Учётные записи»/«Активные
    администраторы»; счётчики при необходимости `Активных N · Заблокировано M`.
  - Заблокированные: компактный свёрнутый `<details className="admins-blocked">` с
    `summary` «Заблокированные (N)», по умолчанию collapsed; строки с явным бейджем/иконкой
    «Заблокирован», логином, ролью, сохранёнными станциями; действия «Разблокировать доступ»,
    «Удалить аккаунт». Не показывать их обычными активными администраторами.
  - Меню активной строки: «Изменить доступ» (disabled для owner/если правило сохраняется),
    «Сбросить пароль» (disabled для owner), «Заблокировать доступ» (danger; disabled только
    если `isLastOwner` или target self? минимум `isLastOwner`; подсказка «Нельзя заблокировать
    последнего владельца»), «Удалить аккаунт» (danger, отдельный пункт; disabled для
    `isLastOwner` с подсказкой). Для **не-последнего** owner block/delete должны быть
    доступны (сервер разрешает), в отличие от текущего `disabled: isOwner`.
  - Диалоги подтверждения: block — «Заблокировать доступ?»: вход и активные сессии
    отключаются, права сохранятся, станции/музыка/эфир не меняются; delete — «Удалить
    аккаунт?»: логин освободится, учётные данные/сессии/reset-токены/назначения удалятся,
    аудит сохранится, станции/музыка/эфир не изменятся; для удаления — danger + ввод
    логина (или явное подтверждение) как защита от случайного удаления. Убрать формулировку
    «Отозвать доступ» из UI и api-документации.
  - После delete: немедленно убрать строку из локального списка (optimistic remove после
    успеха + `admins.reload(true)` с защитой от гонки устаревшего ответа), закрыть открытые
    диалоги edit/reset/block/delete для этого id; при удалении собственного аккаунта —
    ожидать 401/редирект на вход. После block/unblock — обновить/переместить строку между
    секциями без ручного refresh; не дублировать ошибку в `rowError` и toast (сейчас
    `AdminsPage.tsx:555-556,570-571` делают и то, и другое — оставить одно место).
  - Ошибки: 409 `last_owner`/`revision_conflict`/`account_blocked` короткие, с текущими
    данными/revision; blocked row label aria/семантика доступна с клавиатуры (`<details>`
    нативный summary, кнопки имеют aria-label/меню).
  - Убрать ошибку/статус «Аккаунт отозван» → «Аккаунт заблокирован».

### 1.6 Тесты и сценарии (ACCOUNTS)

Backend (`backend/tests/test_platform_auth.py`, `test_platform_proxy.py`,
`test_platform_invitations.py`, новые/расширенные):
1. Block: `station_admins`, `can_create`, `role` сохранены; все `sessions` удалены;
   pending `password_reset_tokens` отозваны; login 401; старый cookie → 401 на
   `/api/auth/me`, `/api/admin/stations`, `/api/platform/admins`, `/api/platform/*`;
   `_acl_still_allowed`/`_require_fresh_station_access` false; `owner_count`/`blocked_count`
   корректны; список разделён; аудит `account.block` без credentials.
2. Unblock: `revoked_at=NULL`; старый session cookie остаётся 401; старый reset token
   остаётся недействителен; новый login работает; доступ к сохранённой станции
   восстановлен; новые операции/аудит.
3. Delete: строка удалена; credentials (`password_hash`/`salt`), sessions, reset tokens,
   station_admins, idempotency keys удалены; логин можно снова принять по новому
   приглашению (409 если username был blocked, 201 после delete); `stations`, музыка/плейлисты,
   `desired_state`/`observed_state`, эфир не изменились (проверять счётчики/файлы/mock runner
   no lifecycle calls); связанные pending invitations отозваны, accepted история/аудит
   сохранены; `PRAGMA foreign_key_check` пуст; нет credentials в audit/backups/operations.
4. Last owner: block/delete/демоция последнего активного owner → 409 `last_owner`
   (включая гонку двух запросов: один успешен, второй 409); удаление/блокировка второго
   owner при наличии активного разрешены; удаление blocked owner при активном owner
   разрешено; попытка удалить/заблокировать owner при 0 активных owner отклоняется.
5. Concurrency/revision: stale revision → 409; повторный block/unblock/delete идемпотентен
   или 404 по контракту; параллельные block/delete не оставляют частичных строк.
6. Immediate revocation: in-flight SSE (chunked + silent) обрывается; in-flight upload
   после block не создаёт трек; in-flight export archive/download обрывается; смена пароля
   401; reset-password issue 409/404; прямой API 401/403; публичный эфир/SSE продолжает
   работать.
7. Migration/FK: legacy DB с `revoked_at` (и старым удалением station_admins, сессиями/
   токенами) → после `init_db`/`migrate` аккаунт blocked, не удалён, login запрещён,
   cleanup идемпотентен при повторном запуске; `platform_schema.sql`/`migrate_v2.py` parity;
   существующие active админы/owner не затронуты.
8. Invitations: `accepted_by` deleted → `null`, pending by deleted → revoked; `created_by`
   не ломает FK/список; username после delete доступен для accept.

Frontend Playwright (mock-server обновить: `platformAccountsPayload()`/`mockAccounts`
получают `status/blocked_at/is_last_owner`, новые POST block/unblock, DELETE semantics):
- admins: активные vs compact collapsed blocked; badge; actions; last owner disabled/hint;
  second owner actions enabled; confirmations; delete row исчезает без ручного refresh;
  block/unblock без refresh и с обновлением счётчиков; ошибки показываются один раз;
  mobile/390 collapsed/overflow.
- immediate revocation UI: два контекста/origin; вкладка заблокированного теряет доступ
  (probe/следующий запрос → login), SSE/upload/export abort, локальные storage ключи
  очищены; станция у другого клиента продолжает эфир; console/page errors 0.
- InviteAccept: `stations=[] && can_create=true` показывает приглашение создать своё радио
  без запрещённой строки; с назначениями — названия доступных станций; defensive empty
  without can_create.
- update existing tests: `frontend/tests/network08.spec.ts:1078,1283-1290`,
  `admin13-nav.spec.ts:91,409,429`, `usability14-a.spec.ts:80`,
  `core03-live.spec.ts:57`, `usability14-c-ui.spec.ts:131,218` (последние — про подпись
  «Локально»), mock-server.
- real/isolated: `platform_env` + stub station transport для быстрых проверок; отдельный
  isolated gateway+station стенд (loopback, без production) для in-flight upload/export/SSE
  и двух origin; production не используется. Визуальная проверка 1920/1366/390 + скриншоты,
  keyboard/focus на block/delete dialogs и collapsed summary; independent Reviewer/Browser
  Use — после реализации.

### 1.7 Write-scope ACCOUNTS

- `backend/app/platform/accounts.py`
- `backend/app/platform/routes_platform.py`
- `backend/app/platform/db.py` (idempotent cleanup/миграция; без обязательного изменения схемы)
- `deploy/platform_schema.sql` только если решено менять колонки (рекомендация — не менять);
  `deploy/migrate_v2.py` — при добавлении cleanup/parity проверки
- `backend/app/platform/proxy.py` — проверка `check_allowed` в теле запроса/тихом SSE
  (если выносится в отдельную задачу, зафиксировать пересечение)
- `backend/app/platform/security.py` — при необходимости helper/единый revoke
- `frontend/src/admin/AdminsPage.tsx`, `frontend/src/lib/api.ts`,
  `frontend/src/lib/types.ts`, `frontend/src/lib/auth.tsx` (очистка/периодическая проверка),
  `frontend/src/components/Toasts.tsx` не менять без необходимости
- CSS блоков/секций admins (`frontend/src/styles/pages.css`/`components.css` по месту)
- тесты: `backend/tests/test_platform_auth.py`, `test_platform_proxy.py`,
  `test_platform_invitations.py`, `test_platform_compat.py`/новый migration FK тест,
  `frontend/tests/mock-server.mjs`, `frontend/tests/network08.spec.ts`,
  `frontend/tests/admin13-nav.spec.ts` и новые account/revocation spec.
- **Не пересекать** с TEXT/PLAYERBAR: `InviteAcceptPage.tsx` (TEXT), `PlayerBar.tsx`,
  `OwnerEngineControls.tsx`, `AdminLayout.tsx`, `OverviewPage.tsx` (PLAYERBAR/TEXT).

## 2. Тексты P2 (ограниченная ревизия)

### 2.1 InviteAcceptPage (обязательное изменение)

`frontend/src/admin/InviteAcceptPage.tsx:291-296`:

| Условие | Сейчас | Предлагаемый текст |
|---|---|---|
| `stations.length > 0` | `Доступ к станциям: A, B` | `Доступные станции: A, B` (названия реально доступных станций; без длинного «к существующим») |
| `stations.length === 0 && can_create` | `Доступ к существующим станциям не назначен` + `Можно создавать собственные радиостанции` | **Убрать первую строку.** `Создайте аккаунт, чтобы запустить собственное радио.` (краткое приглашение; при желании второй строкой «Можно создавать свои радиостанции», но не дублировать смысл) |
| оба `can_create` и станции | две строки `Доступ к станциям: …` и `Можно создавать…` | `Доступные станции: A, B` + `Можно создавать свои радиостанции` |
| `stations.length === 0 && !can_create` (backend запрещает, defensive) | запрещённая строка | `Создайте аккаунт администратора.` (или «Станции назначит владелец.») |

Также сократить:
- `InviteAcceptPage.tsx:128-136` sessionError network: «Аккаунт создан, но не удалось
  подтвердить сессию из-за сбоя связи. Проверьте подключение и повторите проверку.» →
  «Аккаунт создан. Не удалось проверить сессию — проверьте подключение.»
- `:137-144` unauthenticated: «Аккаунт создан, но сессия не установлена или истекла.
  Войдите с созданным логином, чтобы открыть панель.» → «Аккаунт создан, но сессия не
  открылась. Войдите с новым логином.»
- `invalidReason()` `:17-30` оставить короткие разные причины, но убрать повтор финального
  `return` (две одинаковые ветки); «Запросите новое приглашение у владельца» достаточно один раз.
- `:15-30` проверка `status === 404 || 410` иначе дублирует fallback; сохранить коды.

### 2.2 Конкретные замены по админке/onboarding

Принцип: одна ошибка — одно место; известные причины — короткая конкретная фраза,
неизвестные — «Неизвестная ошибка» + `Код`/`ID` (не произвольный `exception.message`);
не пересказывать архитектуру (`backend`, `gateway`, `provision worker`, `хеш на сервере`)
в пользовательских описаниях.

| Файл:строка | Сейчас | Предлагается |
|---|---|---|
| `AdminsPage.tsx:585` | «Доступы, приглашения и сброс паролей» | «Администраторы, приглашения и сброс паролей» |
| `AdminsPage.tsx:275` | «Одноразовая ссылка для входа и создания личного аккаунта.» | «Одноразовая ссылка для входа.» |
| `AdminsPage.tsx:325` | «Сможет создать свои радиостанции и получит к ним доступ» | «Сможет создавать свои радиостанции» |
| `AdminsPage.tsx:420` | «Доступ изменён другим администратором. Проверьте актуальные данные и примените выбор повторно.» | «Доступ уже изменён. Обновите данные и повторите.» |
| `AdminsPage.tsx:803-809` | «Одноразовая ссылка действует 1 час. Текущий пароль нигде не показывается.» / длинное описание | «Ссылка действует 1 час. Старый пароль перестанет работать.» / «Создать ссылку для смены пароля?» |
| `AdminsPage.tsx:835-838` | «Пользователь получит одноразовую ссылку для установки нового пароля. Существующие сессии будут инвалидированы после смены пароля.» | «После смены пароля все сессии будут завершены.» |
| `AdminsPage.tsx:845-865` | «Отозвать доступ администратора?» + длинное описание | «Заблокировать доступ?» / «Удалить аккаунт?» с краткими последствиями из 1.5 |
| `AccountPasswordDialog.tsx:67` | «Минимум 8 символов. Пароль хранится только в виде хеша на сервере.» | «Минимум 8 символов.» (убрать пересказ реализации; hint уже есть) |
| `SettingsPage.tsx:1389` | «Backend и движок только этой станции» | «Службы станции» |
| `SettingsPage.tsx:992` | «Используется в метаданных ICY вместо названия станции, если задано» | «Название для метаданных потока» |
| `SettingsPage.tsx:1255` | «История в публичном плеере всегда показывается во времени браузера слушателя» | «История показывается в часовом поясе слушателя» |
| `PlatformPage.tsx:910` | «Глобальные настройки, инфраструктура и обслуживание» | «Настройки платформы, службы и обслуживание» |
| `PlatformPage.tsx:600` | «Icecast, gateway, станционные службы и операции перезапуска платформы» | «Общие службы и перезапуск платформы» |
| `PlatformPage.tsx:622,626` | «Перезапуск радиоплатформы уже выполняется» / «Перезапустить gateway и общие службы всех радиостанций» | «Перезапуск уже выполняется» / «Перезапустить платформу» |
| `PlatformPage.tsx:703` | `backend: {…}, движок: {…}` | «Сервер: … · Движок: …» (человеческие подписи состояний) |
| `RadioRestartDialog.tsx:61-67` | «Переподключение к gateway… Ждём возвращения сервиса и подтверждения операции.» / «Операция завершена. Проверяем службы после возврата gateway…» | «Переподключение…» / «Проверяем службы…»; completed/failed коротко |
| `RadioRestartDialog.tsx:180,196-210` | «Техническая операция владельца… gateway, provision worker, общие службы… Adminbot, Caddy, DNS/BIND… VPS…» | «Затрагивает все радиостанции.» + «Перезапустятся все радиостанции и общие службы. Возможен короткий перерыв вещания. Остановленный эфир не запустится сам. Другие службы сервера не затрагиваются.» (детали архитектуры убрать) |
| `OwnerEngineControls.tsx:55` | «Станция «…»: backend …, движок …» | «Службы станции: сервер …, движок …» (или короткий статус) |
| `OwnerEngineControls.tsx:97,303-323` | `Службы станции … будут остановлены: backend станции остановится…` / `Будут перезапущены backend и движок…` | «Остановятся службы станции «…». Эфир прекратится, другие станции не затронуты.» / «Короткий перерыв эфира станции «…». Настройки и очередь сохранятся, остановленный эфир не запустится сам.» |
| `OverviewOnboarding.tsx:200-220` | «В выбранном источнике нет доступной музыки. Загрузите треки или выберите другой источник.» / «Службы станции временно остановлены владельцем…» | «Нет музыки для эфира. Загрузите треки или выберите другой источник.» / «Станция на обслуживании. Эфир вернётся после восстановления служб.» |
| `OverviewOnboarding.tsx:164-175` | «Загрузите хотя бы один трек, чтобы запустить эфир.» | «Добавьте музыку, чтобы запустить эфир.» |
| `status.ts:28-120` | длинные `detail` с Liquidsoap/Icecast/60 секунд (строки 73-93) | `engine_unavailable`: «Движок не отвечает. Проверьте службу.»; `engine_sync_failed`: «Движок не принял очередь.»; `playback_stalled`: «Эфир не подтвердил запуск трека.»; `stats_unavailable`: «Нет данных о слушателях.»; `no_source`: «Нет доступной музыки для эфира.»; `stopped_by_owner`: «Эфир остановлен. Запустите его, когда будете готовы.» |
| `AccountPasswordDialog.tsx:37-45`, `LoginPage.tsx:30-36`, `ResetPasswordPage.tsx:72-77`, `InviteAcceptPage.tsx:152-168` | «Пароль должен содержать минимум 8 символов» / «Введите логин» и др. | Унифицировать короткие: «Введите логин», «Введите пароль», «Минимум 8 символов», «Пароли не совпадают» (без повторов в разных формах) |
| `AllStationsPage.tsx:331-337` | меню «Публичный плеер» | Контекстное действие оставить/согласовать с AMEND-1 (см. 3.4); не дублировать в sidebar |
| `ApplyOutcomeNotice.tsx:14-34,130-210` | «Сохранено в платформе, но не применено на станции», длинные абзацы-предупреждения | «Сохранено, но не применено на станции»; «Настройки применены не на всех станциях (X из Y)»; неизвестный код ошибки не показывать сырым (`?? value`) — «Не удалось применить настройки» + ID |
| `DeleteStationDialog.tsx`, `BackupsCard.tsx`, `UploadDialog.tsx`, `ExportDialog.tsx`, `SchedulePage.tsx` | длинные пояснения/повторы предупреждений | Сократить дублирующие абзацы до одного предложения; последствия — в confirm-диалоге, не в toast+баннере |

### 2.3 Дубли ошибки в блоках и toast (найденные места)

- `AdminsPage.tsx:555-556` (`setRowError` + `toast.notify`) и `570-571` — показывать один раз.
- `OwnerEngineControls.tsx:173-185` — при `fromDialog` ошибка попадает в `setDialogError`
  **и** в `toast.notify('error', ...)`; в диалоге toast не нужен.
- `SettingsPage.tsx:742-745,766,798` — одновременно warning-state/ApplyOutcomeNotice и
  toast об ошибке применения; оставить inline в карточке (или один toast), не оба.
- `BackupsCard.tsx:476-478,525-526,599-601` — `actionError` + toast одной ошибки.
- `PlatformPage.tsx:286-300` — `retryError` + toast; `PlatformAnuCard.tsx` — `actionError` и
  `data.lastError` одновременно (условие `!actionError` частично спасает; проверить все ветки).
- `OverviewPage.tsx` + `BroadcastAction.tsx:110-116` + `OverviewOnboarding.tsx:190-197` —
  одна `lifecycle.error` может показываться в `np-hero__error` (`OverviewPage:805-813`),
  в `broadcast-action__error` и в onboarding; оставить один основной блок у действия,
  onboarding показывает только следующий шаг/повтор.
- `SchedulePage.tsx:308-315,431-435` — stale-state текст приклеивается к message; сократить
  до «Состояние устарело. Обновлено — повторите действие.» без дублирования причины.

### 2.4 Внутренние исключения/секреты/технические строки

- Frontend `api.ts:387-395`: `errorMessage()` для произвольного `Error` возвращает
  `error.message`; `PayloadError`/неожиданные ошибки парсинга не должны показывать
  технический текст. Возвращать «Неизвестная ошибка» + код/ID (для `ApiError` — как сейчас
  `(ID: …)`), сырой текст только в console/лог.
- Backend `station.py:379-389,637` сохраняет `engine_last_error` из `engine_lifecycle.py:251`
  (`stdout`/`stderr` systemctl, `str(exc)`), а UI выводит его без фильтра:
  `SettingsPage.tsx:1410,1459`, `OverviewPage.tsx:807`, `service-diagnostics.ts:86`,
  `PlatformAnuCard.tsx:369`, `PlatformPage.tsx` service errors. Нужно на границе station
  backend/API маппить известные ошибки в короткие сообщения (`Не удалось запустить Liquidsoap`,
  `Движок не принял очередь`, `Сервер не отвечает`, `Недостаточно места`, `Нет доступа`),
  хранить сырой stdout/stack только в защищённом логе; наружу отдавать безопасный `code` +
  `error_id`/`correlation_id`. Не выводить пути, команды, секреты, traceback.
- `queue_engine.py:3623` возвращает `{"error": str(exc)}` в sync-ответ; `ApplyOutcomeNotice`
  fallback на неизвестный код отдаёт сырую строку (`?? value`) — заменить на безопасный
  маппинг/«Неизвестная ошибка» + ID.
- `PlatformAnuCard.tsx:369` показывает `data.lastError` (строка от backend) — мапить/
  показывать только безопасный статус; API-ключи/маски не логировать.
- `api.ts:439-459` берёт `detail.message`/`detail` string как есть; backend 500 уже
  санитизирован (`platform/app.py:202-205`, `main.py:373-376`), но проверить, что никакой
  `ApiError` не кладёт `str(exc)`/секрет в `message`/`details` (грепом по `str(exc)`,
  `detail=` в обработчиках; см. `engine_lifecycle.py:248`, `station.py:290/312`, `queue_engine.py:3623`).
- Ошибки с кодом: формат UI — короткая фраза причины; если причина неизвестна —
  «Неизвестная ошибка» и ниже `Код: <code> · ID: <error_id/correlation_id>` (как уже
  делают `apiErrorDiagnosticIds`/`errorMessage`); не несколько одинаковых больших блоков.

### 2.5 Onboarding: общий источник состояния (пересечение STATE)

Сейчас состояние размазано:
- localStorage `frontend/src/lib/onboarding.ts`: `getAccountOnboarding`,
  `getStationOnboarding`, `shouldShowStationOnboarding`, `primeAccountOnboarding`,
  `activateCreatedStationOnboarding`, `skip/complete...` + `ONBOARDING_CHANGED_EVENT`;
- `auth.tsx::login` (`:185-199`) prime для не-owner `canCreate` без станций;
- `InviteAcceptPage.tsx:140-147` также prime;
- `AllStationsPage.tsx:52-110` заново считает `showCreateOnboarding` из localStorage,
  `auth.canCreate`, `isOwner`, `guidedResumed`, `stations.length`, `autoOpenConsumed`;
- `OverviewOnboarding.tsx:51-104` считает `visible` из localStorage + `accountId/stationId`,
  а шаги — из `useStationLifecycle`, `hasMusic/libraryError`, `links`; `dismiss/finish`
  пишут разные статусы в зависимости от `lifecycle.control/displaysStatus`;
- `CreateStationDialog`/`create-station-flow.tsx` активируют onboarding при создании.

Противоречия/риски: разные условия входа в один и тот же шаг (owner vs admin, invited vs
login), дублирование ошибок lifecycle в онбординге и основном действии, локальное
предпочтение не синхронизируется между устройствами, удалённый аккаунт оставляет ключи.
**Решение для STATE:** один селектор/хук, например `deriveOnboardingView({account, stations,
stationState, lifecycle, library, uploads, links, preference})` в `lib/onboarding` (или
новом `lib/onboarding-state.ts`), возвращающий `{visible, step: 'create'|'music'|'air'|'done'|
'hidden', primaryAction, canDismiss, error}`; источник фактов — server state (`auth`,
`useStationLifecycle`, library/links/upload), локально — только явное `skipped/completed/
resumed` предпочтение и `autoOpen`; `OverviewOnboarding`, `AllStationsPage`,
`CreateStationDialog` и `auth.login`/`InviteAcceptPage` используют его (не считают шаг
повторно); ошибка lifecycle показывается один раз у `BroadcastAction`, onboarding не
дублирует error-блок; `dismiss` не зависит от локального расчёта статуса, а фиксирует
`skipped`/`completed` из селектора; очистка ключей при logout/401/удалении.
**Write-scope STATE:** `frontend/src/lib/onboarding.ts` (+ новый селектор),
`frontend/src/components/OverviewOnboarding.tsx`, `frontend/src/admin/AllStationsPage.tsx`,
`frontend/src/admin/CreateStationDialog.tsx`/`lib/create-station-flow.tsx`,
`frontend/src/lib/auth.tsx`, `frontend/src/admin/InviteAcceptPage.tsx` (только вызов
селектора, тексты — TEXT), тесты onboarding. Не смешивать с ACCOUNTS без координации
(`auth.tsx`/`InviteAcceptPage.tsx` пересекаются).

### 2.6 Write-scope TEXT

- `frontend/src/admin/InviteAcceptPage.tsx`, `ResetPasswordPage.tsx`, `LoginPage.tsx`,
  `AdminsPage.tsx` (тексты/подписи; API-часть — ACCOUNTS), `SettingsPage.tsx`,
  `PlatformPage.tsx`, `BackupsCard.tsx`, `UploadDialog.tsx`, `ExportDialog.tsx`,
  `SchedulePage.tsx`, `DeleteStationDialog.tsx`, `AccountPasswordDialog.tsx`,
  `PlatformAnuCard.tsx`, `RotationPanel.tsx`, `PlaylistDetailPage.tsx`, `LibraryPage.tsx`,
  остальные `frontend/src/admin/*.tsx` только по найденным строкам.
- `frontend/src/components/{OverviewOnboarding,BroadcastAction,ApplyOutcomeNotice,RadioRestartDialog,DeleteTrackDialog,States}.tsx`
  (кроме PlayerBar/OwnerEngineControls — PLAYERBAR), `frontend/src/lib/{status,create-station-error,upload,delete-feedback,playlist-air,format,service-diagnostics,station-lifecycle}.ts(x)`.
- `frontend/src/lib/api.ts` — только централизованные сообщения/безопасный `errorMessage`
  (координация с ACCOUNTS по нормализации аккаунтов).
- backend user-facing короткие сообщения `backend/app/platform/accounts.py` (blocked/last
  owner — ACCOUNTS), `backend/app/engine_lifecycle.py`/`station.py`/`queue_engine.py`
  (санитизация ошибок — TEXT или отдельная backend-задача; согласовать с ACCOUNTS).
- тесты текстов/скриншоты: `frontend/tests/usability14-a.spec.ts`, `network08.spec.ts`,
  `admin13-nav.spec.ts`, `visual15-ui.spec.ts`, новые текстовые снимки 1366/390.

## 3. Нижняя панель, tooltip и кнопка «Публичный плеер»

### 3.1 PlayerBar: текущая разметка/CSS и причины смещения

Разметка `frontend/src/admin/PlayerBar.tsx:168-292`:
- `<footer className={player-bar player-bar--owner|--admin}>` — три области:
  `.pb-track` (обложка/название/артист/эквалайзер), `.pb-center` (`.pb-controls`:
  shuffle/repeat/skip; `.pb-local`: play/pause + `.pb-local__label` + `.pb-volume`),
  `.pb-air` (статус эфира + owner-only `OwnerEngineControls`).
- Метка `localLabel()` `:32-55` возвращает «Локально» для `playing` и default `canPlay`;
  `:266` выводит `.pb-local__label`; `:129-143` локальные tooltip/aria длинные;
  `:192` `title="Локальное прослушивание"`.
- CSS `frontend/src/styles/layout.css:216-361`:
  - базовый `.player-bar` grid `minmax(190px,1fr) auto minmax(170px,1fr)`;
  - `.player-bar--admin` (`:341-343`) меняет правую колонку на `max-content`;
  - `.player-bar--owner` (`:351-353`) — на `minmax(300px,1fr)`;
  - `.pb-air` разная раскладка/паддинг/бордер у `.pb-air--status-only` vs `.pb-air--owner`
    (`:307-361`); `.pb-engine__meta`/status-text фиксированы max-width 92px; owner кнопки
    добавляют ширину/перенос;
  - `.pb-center` flex gap 16; `.pb-local` отделён border-left и padding-left 15;
    `.pb-local__label` без фиксированной ширины (`:291-295`);
  - `@media (max-width:1280px)` (`:790-800`) скрывает `.pb-volume` и `.pb-local__label`;
  - `:1080` меняет gap/padding;
  - `@media (max-width:900px)` (`:828-949`) grid areas `'track air' 'center center'`,
    `sidebar` снизу, `.pb-air--owner { flex-wrap: wrap }`, `.pb-local__label` снова
    `display:inline`, volume `inline-flex`; `.player-bar--owner` 2 колонки;
  - `@media (max-width:640px)` (`:960-990`) снова скрывает `.pb-volume`, показывает label,
    owner — 3 строки `track/center/air`, `.pb-air--owner` space-between; `.pb-engine__status-text`
    max-width 80;
  - `max-width:420px` уменьшает nav/padding.

Почему центр смещается/прыгает:
1. **Роль:** для admin/owner разные `grid-template-columns` (`max-content` vs
   `minmax(300px,1fr)`), поэтому центральная колонка не гарантированно симметрична; при
   owner добавляется технический блок справа, меняющий min-content правой колонки; admin
   status-only убирает border/padding.
2. **Кнопки владельца:** `.pb-engine` с мета-статусом и 4 кнопками; на <=900
   `flex-wrap` меняет высоту row и сдвигает центр по вертикали; длинный `stationName`
   и `status`/`detail` меняют ширину.
3. **Длина названия трека/станции:** `showStationName={isGlobalRoute}` (`AdminLayout:498`)
   добавляет имя станции только на глобальных страницах (AllStations/global), поэтому
   содержимое/переносы левой области зависят от раздела; при узких экранах ellipsis не
   спасает от min-content/переносов при смене разметки; длинный title влияет на визуальный
   вес и иногда на высоту строки.
4. **Статус станции и аудио-состояние:** `localLabel()` меняет текст («Локально»,
   «Подключение…», «Буферизация…», «Переподключение…», «Эфир остановлен», «Нажмите Play»,
   «Поток недоступен», «Недоступно») — при видимом label (<=900/<=640) меняется ширина
   `.pb-local` и всего `.pb-center`; кнопки `local` меняют иконку; `.pb-air__text`/status
   detail меняет ширину правой области; transient ошибка/loading не имеет фиксированного
   слота.
5. **Volume/label breakpoints:** volume скрывается на 1280/640, label скрыт на 1280 но
   показан на 900/640 — на границах и при смене состояния состав единого блока и его
   ширина меняются.
6. **Узкие экраны:** при 390px `.pb-center` содержит controls + local + label + volume
   (volume hidden <=640), но длинная label/status и gap могут дать overflow/скролл;
   owner 3-строчная раскладка с wrap меняет высоту и положение.

### 3.2 Предлагаемое решение PlayerBar

- **Единый блок:** `shuffle`, `repeat`, `next`, `play/pause`, `volume` всегда в
  `.pb-center`; убрать постоянную подпись «Локально» полностью (`localLabel` default/idle/
  playing → пустая строка; не рендерить `.pb-local__label` для playing/idle). Временные
  состояния (connecting/buffering/reconnecting/station_off/blocked/unavailable) выводить
  в **фиксированном слоте** `.pb-local__status` с `aria-live="polite"`, `min-width`/
  фиксированной шириной и `overflow:hidden/text-overflow:ellipsis`, либо в абсолютно
  позиционированной/резервированной строке без изменения потока кнопок; для screen reader
  оставить текст/`aria-label`. `title`/`aria-label` кнопок — короткие (см. 3.3).
- **Симметричная сетка desktop/tablet:** убрать role-зависимые `grid-template-columns`:
  ```
  .player-bar, .player-bar--owner, .player-bar--admin {
    grid-template-columns: minmax(0, 1fr) minmax(0, max-content) minmax(0, 1fr);
  }
  ```
  `.pb-track`, `.pb-air { min-width:0; overflow:hidden; }`; `.pb-center { justify-self:center; }
  `.pb-track` — ellipsis, `.pb-air` — `justify-content:flex-end`, tech block owner
  остаётся только в правой области, не влияя на центр (равные `1fr`). Внутри `.pb-center`
  зафиксировать порядок/ширины: `.pb-controls` фиксированный (3 кнопки), `.pb-local` —
  кнопка + фиксированный слот статуса + volume (не `display:none` на 1280/640; на узких
  делать компактный range/поповер, чтобы volume оставался доступен в блоке). Боковые
  track/air обрезаются ellipsis, не меняют высоту.
- **Адаптив:** desktop 1920/1366 — одна строка симметричной сеткой; на ширине, где
  owner-блок не помещается (например <=1080/1180), переключать на 2-строчную сетку:
  первая строка `track`/`air` (`minmax(0,1fr) auto`, фиксированная `min-height`),
  вторая `center` на всю ширину с `justify-content:center`; role-независимо. <=640 —
  3 строки `track` / `center` / `air` только при необходимости (owner), admin — 2 строки;
  задать фиксированные `min-height` строк, `.pb-engine` без wrap или с резервированной
  высотой; убрать горизонтальный overflow (`min-width:0`, `max-width:100%`), volume
  компактный, статус в фиксированном слоте. Проверить 390/320/768/1024/1366/1920;
  `prefers-reduced-motion` не затронуть.
- **Инвариант для тестов:** на фиксированном viewport измерять `getBoundingClientRect()`
  центральной группы (`.pb-center`/`.pb-controls`) при: owner/admin; owner tech block
  present/absent; длинном/коротком title; `on_air/off/error/starting`; Overview vs
  AllStations (showStationName); audio states connecting/playing/reconnecting/station_off/
  blocked/unavailable; transient label; проверить x/y центра и overflow 0, отсутствие
  наложений; tech block `.pb-engine` отсутствует у admin и присутствует только у owner.
- Удалить постоянную подпись «Локально» → обновить существующие тесты, ожидающие её:
  `frontend/tests/admin13-nav.spec.ts:409,429`, `core03-live.spec.ts:57`,
  `usability14-c-ui.spec.ts:131,218`; проверять отсутствие текста «Локально» в idle/playing
  и появление короткого состояния только для transient.

### 3.3 Tooltip / aria-label (короткие названия, причины недоступности)

| Файл:строка | Сейчас | Предлагается (label/title; причина — коротко) |
|---|---|---|
| `PlayerBar.tsx:32-55,266` | «Локально» / «Недоступно» / «Подключение…» … | Постоянную «Локально» убрать; transient статус: «Подключение…», «Переподключение…», «Эфир остановлен», «Нажмите Play», «Поток недоступен»; в `aria-live` фиксированный слот |
| `PlayerBar.tsx:121-143` (`localTitle`) | «Слушать эфир локально (эфир не меняется)», «Остановить локальное прослушивание», «Нажмите Play, чтобы продолжить», «Отменить подключение», «Переподключиться к потоку», «Локальное прослушивание недоступно» | `Слушать эфир` / `Остановить прослушивание`; busy → «Отменить подключение»; blocked → «Продолжить воспроизведение»; failure → «Повторить подключение»; unavailable → короткая причина (`Доступ к станции отозван`, `Станция недоступна`, `Сначала запустите эфир`) или «Поток недоступен» |
| `PlayerBar.tsx:199-218` shuffle | «Включить/Выключить перемешивание «Имя плейлиста»» / причины «Повтор определяется ротацией», «Состояние источника ещё не получено», «Источник эфира не определён», «Загрузка настроек плейлиста…» | «Включить перемешивание» / «Выключить перемешивание»; причины: «Повтор задаёт ротация», «Нет данных об эфире», «Источник не выбран», «Загружаем настройки…» |
| `PlayerBar.tsx:26-30,224-227` repeat | `repeatTooltip` с ««target»» и длинной фразой | «Без повтора» → действие «Включить повтор плейлиста»? Сделать коротко: `Без повтора` / `Повтор плейлиста` / `Повтор трека` как name; title-действие «Включить повтор плейлиста» / «Включить повтор трека» / «Выключить повтор»; убрать имя плейлиста из title |
| `PlayerBar.tsx:150-158,238-239` skip | «Пропустить трек для всех слушателей» / «Эфир ещё не подтверждён» / «Сначала запустите эфир» / «Состояние эфира уточняется» | «Следующий трек»; причины: «Эфир не запущен», «Эфир ещё не подтверждён», «Состояние уточняется» |
| `PlayerBar.tsx:186,192` | `title={track.artist ?? statusView.detail}` / `title="Локальное прослушивание"` | Статус-детали не в длинном title (или короткий `status.shortLabel`); эквалайзер — `title="Играет локально"`/aria-label |
| `PlayerBar.tsx:279` air title | `statusView.detail` (может быть длинным/техническим) | Короткий `statusView.shortLabel` или короткая причина; подробности — в статусе/диалоге, не в hover |
| `OwnerEngineControls.tsx:225-226` start | label «Запустить службы станции «target»»; title «Технический запуск необходимых служб станции «target» (эфир и программа сами не запускаются)» | label/title **«Запустить движок»**; при disabled — коротко «Выполняется другая операция» / «Станция не выбрана» |
| `OwnerEngineControls.tsx:235-236` stop | label «Остановить службы станции «target»»; title длинный | **«Остановить движок»**; последствия — в confirm-диалоге |
| `OwnerEngineControls.tsx:244-245` restart | label «Восстановить службы станции «target»»; title «Перезапустить движок и службы … с сохранением …» | **«Перезапустить движок»**; последствия — в confirm-диалоге |
| `OwnerEngineControls.tsx:252-259` menu | «Меню служб станции «target»» / «Перезапустить радиоплатформу» | **«Управление службами»**; пункт «Перезапустить платформу» (подтверждение в RadioRestartDialog) |
| `OwnerEngineControls.tsx:200-203` status | `title={status.detail}` с «backend … движок …» | Короткий статус «Работает»/«Остановлен»/«Ошибка»/«Обслуживание»; подробности и ID — в доступном тексте/диалоге без длинного title |
| `OwnerEngineControls.tsx:222` group aria | «Техническое управление службами станции» | Оставить короткое «Управление службами станции» |
| `BroadcastAction.tsx:63` | `title={control.hint ?? control.mainLabel}` + hint под кнопкой дублирует | Для title — короткий label («Запустить эфир»/«Остановить эфир»/«Повторить запуск»); hint оставить одним под блоком, не дублировать в title; причины недоступности коротко |
| `VolumeControl.tsx:19-20,34` | «Включить звук»/«Выключить звук», aria «Громкость локального плеера» | Оставить короткие; «Громкость» / `aria-label="Громкость прослушивания"` |
| `PlaylistDetailPage.tsx:770,784,826,835,844` | длинные title («Переключить на этот плейлист после текущего трека, не прерывая эфир», «Изменяет порядок оставшихся треков текущего прохода» и др.) | Короче: «Остановить эфир», «Играть следующим», «Скачать плейлист», «Перемешать остаток», «Сменить повтор»; недоступно → короткая причина (например «В плейлисте нет треков») |
| `AllStationsPage.tsx:390` | title «Число треков недоступно. Обновите страницу или вернитесь на вкладку позже» | «Число треков недоступно» |
| `PlatformPage.tsx:622-626` | длинные title кнопки перезапуска | «Перезапуск уже выполняется» / «Перезапустить платформу» |
| `SettingsPage.tsx`/`PlatformPage.tsx`/`BackupsCard.tsx` основные кнопки | в основном короткие; проверить aria/title с длинными sentence | Имена действий короткие; предупреждения о последствиях — только в confirm-диалогах |

Доступность: сохранять `aria-label`/`title` у IconButton, `role="group"` у tech блоков,
`aria-pressed`/состояния переключателей (Switch/иконки), клавиатурный фокус и видимый
focus-ring, `aria-live` для transient статуса; не полагаться только на `title` (touch).
Диалоги подтверждения сохраняют развёрнутые последствия (OwnerEngineControls stop/restart,
RadioRestartDialog, delete account) — перенести туда текст, убранный из tooltip.

### 3.4 AMEND-1: «Публичный плеер»

Текущие вхождения:
- `frontend/src/admin/AdminLayout.tsx:450-459` — нижняя часть sidebar (desktop, `!isMobile`):
  `<div className="sidebar__footer-links"><Link to={publicHref} className="sidebar__footer-link">
  <Radio/>Публичный плеер</Link></div>`; `publicHref = activeSlug ? /slug/ : '/'` (`:287`).
  Скрыт на <=900 (`sidebar__footer { display:none }`); стили `layout.css:167-187`,
  `network.css:1638-1643,1763`; тест `admin13-nav.spec.ts:91` проверяет именно его.
- `frontend/src/admin/OverviewPage.tsx:621-629,700` — `publicPlayerLink`
  `<Link className="btn btn--ghost btn--md overview-public-link" to={stationSlug ? `/${encodeURIComponent(stationSlug)}/` : '/'}>
  Публичный плеер</Link>` в `PageHeader` actions рядом с `<BroadcastAction/>`
  (также loading/error ветки `:641,671`); стили `components.css:1853-1860,2078-2110`
  (справа, ghost/neutral, на <=560 на всю ширину); тест `usability14-a.spec.ts:80`,
  `network08.spec.ts:759`.
- `frontend/src/components/OverviewOnboarding.tsx:124-136` — кнопка/ссылка «Открыть
  публичный плеер» (`href=/${slug}/`, new tab) в блоке «Первый эфир» на той же странице
  Overview; это ещё один элемент перехода в публичный плеер на Overview.
- `frontend/src/admin/AllStationsPage.tsx:331-337` — пункт меню карточки станции
  «Публичный плеер» (`navigate(/${slug}/)`), отдельная страница/контекстное действие;
  тест `network08.spec.ts:1040`.
- Вне админки/навигации: `App.tsx:33` (NotFound), `InviteAcceptPage.tsx:242,256,279,338`,
  `ResetPasswordPage.tsx:191`, `LoginPage.tsx:96` — back-link «← Публичный плеер», не
  дублируют Overview; оставить (это точки входа для гостей).
- `frontend/src/components/OverviewOnboarding.tsx:127` — текст «Публичный плеер откроется
  в новой вкладке и не изменит текущее вещание.» (текст, не кнопка).

Решение:
1. **Удалить** ссылку «Публичный плеер» из нижней части sidebar (`AdminLayout.tsx:454-459`),
   убрать неиспользуемый `publicHref`/импорт `Radio`, если больше не нужен; удалить/очистить
   мёртвые `.sidebar__footer-links`/`.sidebar__footer-link` (проверить network.css).
2. **Оставить единственную постоянную кнопку перехода** в `OverviewPage` в правой верхней
   части `PageHeader` рядом с `BroadcastAction` (текущий `overview-public-link`, ghost/
   neutral; не менять на accent). Она доступна и owner, и администратору станции на
   `/admin/stations/:slug`; href — канонический mutable slug текущей станции с trailing
   slash, обновляется при переключении (использовать `stationSlug`/route slug, не
   `station.id`; проверить момент переключения, сброс ключей `AdminLayout` по slug).
   Loading/error ветки должны сохранять одну кнопку (или не показывать дубль).
3. **OverviewOnboarding:** чтобы на Overview не было второй кнопки перехода в плеер,
   заменить «Открыть публичный плеер» на действие без дублирования (например оставить
   только «Скопировать ссылку на эфир»/«Готово», а переход выполнять кнопкой в header);
   либо согласовать с владельцем, если onboarding-CTA считается отдельным состоянием —
   не оставлять две кнопки одновременно. Сохранить текст «Плеер откроется в новой
   вкладке…» при необходимости.
4. **AllStationsPage:** контекстный пункт меню «Публичный плеер» не дублирует Overview
   (другая страница, выбор станции), но если владелец требует «единственную кнопку»
   глобально — заменить/убрать по явному решению; по умолчанию оставить как контекстное
   действие строки, зафиксировать в отчёте. Проверить, что на Overview нет других
   «Публичный плеер» (включая mobile/планшет/роли).
5. **Адаптив/доступность:** на desktop/tablet/mobile в sidebar/mobile nav/StationSelector
   нет ссылки «Публичный плеер»; в header Overview ровно одна ссылка/кнопка с доступным
   именем «Публичный плеер» (или «Открыть публичный плеер» по единому словарю), focus-ring,
   клавиатура, touch target >=44px на мобильном, отсутствие overflow/наложений, рядом с
   broadcast action (на <=560 — под ним/в одной колонке, порядок: broadcast затем плеер);
   role owner/admin одинаково; href меняется при переключении станции; ссылка ведёт на
   `/<slug>/` (не `/admin/...`). Обновить тесты: `admin13-nav.spec.ts:91` (теперь
   `toHaveCount(0)` для `.sidebar__footer-link`), `network08.spec.ts:759` (проверять
   header link и href после switch), `usability14-a.spec.ts:80`, добавить mobile/320,
   second owner/admin, switching station; `AllStations` — если меню остаётся, оставить
   `network08.spec.ts:1040`.
- **Write-scope PLAYERBAR:** `frontend/src/admin/PlayerBar.tsx`,
  `frontend/src/admin/OwnerEngineControls.tsx`, `frontend/src/styles/layout.css`,
  `frontend/src/styles/components.css` (только `overview-actions`/публичная кнопка по
  месту), `frontend/src/admin/AdminLayout.tsx` (удаление sidebar-link),
  `frontend/src/admin/OverviewPage.tsx` (кнопка/состояния), `OverviewOnboarding.tsx`
  (убрать дублирующую CTA — координация с TEXT/STATE), `frontend/src/styles/network.css`
  (мёртвые sidebar-стили), тесты `network08.spec.ts`, `admin13-nav.spec.ts`,
  `usability14-a.spec.ts`, `visual15-ui.spec.ts`, новые geometry/tooltip/public-link spec.

## 4. Проверки и риски интеграции

- Реализацию не запускать в этом аудите; ниже перечислены целевые проверки для Builder
  (без полного прогона здесь):
  - backend targeted: `backend/tests/test_platform_auth.py`, `test_platform_proxy.py`,
    `test_platform_invitations.py`, новые migration/FK/revocation тесты (`pytest -q ...`);
  - frontend targeted: `npm run typecheck`, `npm run test:unit`, выборочные Playwright
    account/playerbar/public-link/visual specs на mock-сервере; полный e2e — только
    в штатном этапе приёмки, не в этом аудите;
  - изолированный стенд (loopback, реальные gateway+station, не production): block/delete
    in-flight SSE/upload/export/password-change/direct API, два origin, owner/admin,
    станция продолжает эфир; скриншоты 1920/1366/390 (и 320) в `tests/evidence/polish-16/`;
  - independent Reviewer/Playwright/Browser Use — после реализации по `visual-quality`.
- Риски/пересечения:
  - общие файлы: `accounts.py`/`routes_platform.py`/`api.ts`/`types.ts`/`auth.tsx`
    (ACCOUNTS vs TEXT/STATE), `AdminsPage.tsx` (ACCOUNTS + TEXT), `AdminLayout.tsx`/
    `OverviewPage.tsx` (PLAYERBAR + TEXT + AMEND-1), `OverviewOnboarding.tsx`/`AllStationsPage.tsx`
    (TEXT + STATE + AMEND-1), `InviteAcceptPage.tsx` (TEXT + STATE); назначить владельца
    файла и координировать через Orchestrator.
  - существующие тесты зафиксируют старое поведение: sidebar-ссылка `admin13-nav:91`,
    `Отозвать доступ` `network08:1078,1283`, подпись `Локально` несколько specs;
    обновление оракулов должно следовать новому контракту, не ослаблять проверки.
  - backend-ошибки `engine_last_error`/`str(exc)` требуют согласования ACCOUNTS/TEXT, иначе
    UI-фильтр не гарантирует отсутствие внутренних деталей (нужно санитизировать на границе).
  - `deploy/platform_schema.sql` и `deploy/migrate_v2.py::init_platform_schema()` должны
    оставаться синхронными с `db.py::SCHEMA`; при отказе от смены схемы добавить только
    идемпотентный cleanup и тест parity.
