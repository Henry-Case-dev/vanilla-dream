"""Accounts, invitations and password reset logic."""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta

from app.auth import hash_password
from app.util import ApiError, Clock, parse_iso, to_iso

from . import db
from .constants import (
    ACCOUNT_ID_PREFIX,
    INVITATION_DEFAULT_TTL_HOURS,
    INVITATION_ID_PREFIX,
    INVITATION_TTL_CHOICES_HOURS,
    PASSWORD_RESET_TTL_HOURS,
    RESET_ID_PREFIX,
)
from .security import (
    hash_token,
    make_password,
    validate_password,
    validate_username,
    verify_password,
)


def now_iso(clock: Clock) -> str:
    return to_iso(clock.now()) or ""


def account_row_by_id(conn, account_id: str):
    return conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()


def account_row_by_username(conn, username: str):
    return conn.execute(
        "SELECT * FROM accounts WHERE username_lower = ?", (username.lower(),)
    ).fetchone()


def _last_active_owner_id(conn) -> str | None:
    rows = conn.execute(
        "SELECT id FROM accounts WHERE role = 'owner' AND revoked_at IS NULL"
    ).fetchall()
    if len(rows) == 1:
        return rows[0]["id"]
    return None


def active_owner_count(conn) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM accounts WHERE role = 'owner' AND revoked_at IS NULL"
        ).fetchone()["c"]
        or 0
    )


def create_account(
    conn,
    clock: Clock,
    *,
    username: str,
    password: str,
    role: str,
    can_create: bool = False,
) -> str:
    if role not in ("owner", "admin"):
        raise ApiError(422, "invalid_role", "Недопустимая роль аккаунта.")
    validated = validate_username(username)
    password_hash, salt = make_password(password)
    stamp = now_iso(clock)
    account_id = ACCOUNT_ID_PREFIX + secrets.token_hex(6)
    with db.transaction(conn):
        if account_row_by_username(conn, validated) is not None:
            raise ApiError(
                409,
                "username_taken",
                "Этот логин уже занят.",
                {"username": "Логин уже используется."},
            )
        conn.execute(
            "INSERT INTO accounts(id, username, username_lower, password_hash, salt, role, "
            "can_create, created_at, updated_at, revision) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                account_id,
                validated,
                validated.lower(),
                password_hash,
                salt,
                role,
                1 if can_create else 0,
                stamp,
                stamp,
            ),
        )
    return account_id


def create_owner_with_hash(
    conn,
    clock: Clock,
    username: str,
    password_hash: str,
    salt: str,
    *,
    can_create: bool = True,
) -> str:
    validated = validate_username(username)
    stamp = now_iso(clock)
    account_id = ACCOUNT_ID_PREFIX + secrets.token_hex(6)
    with db.transaction(conn):
        if account_row_by_username(conn, validated) is not None:
            raise ApiError(409, "username_taken", "Этот логин уже занят.")
        conn.execute(
            "INSERT INTO accounts(id, username, username_lower, password_hash, salt, role, "
            "can_create, created_at, updated_at, revision) VALUES(?, ?, ?, ?, ?, 'owner', ?, ?, ?, 1)",
            (
                account_id,
                validated,
                validated.lower(),
                password_hash,
                salt,
                1 if can_create else 0,
                stamp,
                stamp,
            ),
        )
    return account_id


def create_owner_with_password(
    conn, clock: Clock, username: str, password: str, *, can_create: bool = True
) -> str:
    password_hash, salt = hash_password(validate_password(password))
    return create_owner_with_hash(
        conn, clock, username, password_hash, salt, can_create=can_create
    )


def ensure_owner(
    conn,
    clock: Clock,
    username: str,
    password: str,
    *,
    can_create: bool = True,
) -> str:
    existing = account_row_by_username(conn, username)
    if existing is not None:
        return str(existing["id"])
    if active_owner_count(conn) > 0:
        # Never create a second owner silently on restart; explicit bootstrap
        # with a missing account only runs on an empty registry.
        return ""
    return create_owner_with_password(conn, clock, username, password, can_create=can_create)


def stations_for_account(conn, account_id: str, role: str) -> list[dict]:
    if role == "owner":
        rows = conn.execute(
            "SELECT id, slug, name FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
            "ORDER BY order_index ASC, created_at ASC, id ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT s.id, s.slug, s.name FROM stations s "
            "JOIN station_admins sa ON sa.station_id = s.id "
            "WHERE sa.account_id = ? AND s.deleting = 0 AND s.provision_state = 'ready' "
            "ORDER BY s.order_index ASC, s.created_at ASC, s.id ASC",
            (account_id,),
        ).fetchall()
    return [{"id": r["id"], "slug": r["slug"], "name": r["name"]} for r in rows]


def account_payload(conn, clock: Clock, row) -> dict:
    station_rows = stations_for_account(conn, row["id"], row["role"])
    blocked = row["revoked_at"] is not None
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "can_create": bool(row["can_create"]),
        "status": "blocked" if blocked else "active",
        "active": not blocked,
        "blocked": blocked,
        "blocked_at": row["revoked_at"],
        # Deprecated compatibility alias: block state lives in the existing
        # revoked_at column so legacy registries migrate without table rebuilds.
        "revoked_at": row["revoked_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "revision": int(row["revision"]),
        "stations": station_rows,
        "station_ids": [item["id"] for item in station_rows],
        "is_last_owner": bool(
            not blocked
            and row["role"] == "owner"
            and _last_active_owner_id(conn) == row["id"]
        ),
    }


def list_admins(conn, clock: Clock) -> dict:
    rows = conn.execute(
        "SELECT * FROM accounts ORDER BY CASE role WHEN 'owner' THEN 0 ELSE 1 END, created_at ASC, id ASC"
    ).fetchall()
    invitations = conn.execute(
        "SELECT * FROM invitations ORDER BY created_at DESC, id DESC"
    ).fetchall()
    active_rows = [row for row in rows if row["revoked_at"] is None]
    blocked_rows = [row for row in rows if row["revoked_at"] is not None]
    return {
        "admins": [account_payload(conn, clock, row) for row in active_rows],
        "blocked_admins": [
            account_payload(conn, clock, row) for row in blocked_rows
        ],
        "invitations": [invitation_payload(conn, clock, row) for row in invitations],
        "owner_count": active_owner_count(conn),
        "active_count": len(active_rows),
        "blocked_count": len(blocked_rows),
    }


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


def _invitation_state(row, now: datetime) -> str:
    if row["revoked_at"]:
        return "revoked"
    if row["accepted_at"]:
        return "accepted"
    expires = parse_iso(row["expires_at"])
    if expires is None or expires <= now:
        return "expired"
    return "pending"


def _invitation_station_rows(conn, row) -> list:
    try:
        ids = json.loads(row["station_ids"] or "[]")
    except (TypeError, ValueError):
        ids = []
    if not isinstance(ids, list):
        return []
    existing = []
    for station_id in ids:
        if not isinstance(station_id, str):
            continue
        station = conn.execute(
            "SELECT id, slug, name, visible FROM stations WHERE id = ? AND deleting = 0 AND provision_state = 'ready'",
            (station_id,),
        ).fetchone()
        if station is not None:
            existing.append(
                {
                    "id": station["id"],
                    "slug": station["slug"],
                    "name": station["name"],
                    "visible": bool(station["visible"]),
                }
            )
    return existing


def invitation_payload(conn, clock: Clock, row) -> dict:
    now = clock.now()
    accepted_by = None
    if row["accepted_by"]:
        account = account_row_by_id(conn, row["accepted_by"])
        if account is not None:
            accepted_by = account["username"]
    return {
        "id": row["id"],
        "state": _invitation_state(row, now),
        "stations": _invitation_station_rows(conn, row),
        "station_ids": [
            item["id"] for item in _invitation_station_rows(conn, row)
        ],
        "can_create": bool(row["can_create"]),
        "ttl_hours": int(row["ttl_hours"] or INVITATION_DEFAULT_TTL_HOURS),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "accepted_at": row["accepted_at"],
        "accepted_by": accepted_by,
        "revoked_at": row["revoked_at"],
    }


def create_invitation(
    conn, clock: Clock, created_by: str, body: dict
) -> tuple[dict, str]:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    ttl_raw = body.get("ttl_hours", INVITATION_DEFAULT_TTL_HOURS)
    if isinstance(ttl_raw, bool):
        raise ApiError(422, "invalid_ttl", "Недопустимый срок приглашения.")
    try:
        ttl_hours = int(ttl_raw)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_ttl", "Недопустимый срок приглашения.") from None
    if ttl_hours not in INVITATION_TTL_CHOICES_HOURS:
        raise ApiError(
            422,
            "invalid_ttl",
            "Срок приглашения должен быть 24, 72 или 168 часов.",
            {"ttl_hours": "Выберите 24, 72 или 168 часов."},
        )
    can_create = body.get("can_create", False)
    if not isinstance(can_create, bool):
        raise ApiError(422, "invalid_can_create", "Некорректное значение права создания.")
    if "station_ids" in body:
        station_ids = body.get("station_ids")
    elif "stations" in body:
        station_ids = body.get("stations")
    else:
        station_ids = []
    if not isinstance(station_ids, list) or any(
        not isinstance(item, str) for item in station_ids
    ):
        raise ApiError(422, "invalid_stations", "Некорректный список станций.")
    unique_ids: list[str] = []
    for station_id in station_ids:
        if station_id not in unique_ids:
            unique_ids.append(station_id)
    for station_id in unique_ids:
        row = conn.execute(
            "SELECT 1 FROM stations WHERE id = ? AND deleting = 0 AND provision_state = 'ready'", (station_id,)
        ).fetchone()
        if row is None:
            raise ApiError(
                422,
                "invalid_station",
                "Указана несуществующая станция.",
                {"station_ids": "Станция не найдена."},
            )
    if not unique_ids and not can_create:
        raise ApiError(
            422,
            "empty_invitation",
            "Выберите хотя бы одну станцию или разрешите создание радио.",
        )
    token = secrets.token_urlsafe(32)
    invitation_id = INVITATION_ID_PREFIX + secrets.token_hex(6)
    now = clock.now()
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO invitations(id, token_hash, created_by, station_ids, can_create, "
            "ttl_hours, created_at, expires_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                invitation_id,
                hash_token(token),
                created_by,
                json.dumps(unique_ids),
                1 if can_create else 0,
                ttl_hours,
                to_iso(now),
                to_iso(now + timedelta(hours=ttl_hours)),
            ),
        )
        row = conn.execute(
            "SELECT * FROM invitations WHERE id = ?", (invitation_id,)
        ).fetchone()
    return invitation_payload(conn, clock, row), token


def find_invitation_by_token(conn, token: str):
    if not token:
        return None
    return conn.execute(
        "SELECT * FROM invitations WHERE token_hash = ?", (hash_token(token),)
    ).fetchone()


def invitation_for_public(conn, clock: Clock, token: str) -> dict:
    row = find_invitation_by_token(conn, token)
    if row is None:
        raise ApiError(404, "invitation_not_found", "Приглашение не найдено.")
    state = _invitation_state(row, clock.now())
    if state != "pending":
        raise ApiError(
            410,
            "invitation_invalid",
            "Приглашение недействительно. Запросите новое у владельца.",
            extra={"state": state},
        )
    return {
        "state": "pending",
        "valid": True,
        "stations": _invitation_station_rows(conn, row),
        "can_create": bool(row["can_create"]),
        "expires_at": row["expires_at"],
    }


def accept_invitation(conn, clock: Clock, token: str, body: dict) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    username = validate_username(str(body.get("username") or ""))
    password = validate_password(str(body.get("password") or ""))
    confirmation = None
    for key in ("password_confirm", "password_confirmation", "confirm_password"):
        if key in body:
            confirmation = str(body.get(key) or "")
            break
    if confirmation is not None and confirmation != password:
        raise ApiError(
            422,
            "password_mismatch",
            "Пароли не совпадают.",
            {"password_confirm": "Пароль и подтверждение не совпадают."},
        )
    now = clock.now()
    now_text = to_iso(now) or ""
    account_id = ACCOUNT_ID_PREFIX + secrets.token_hex(6)
    password_hash, salt = make_password(password)
    with db.transaction(conn):
        row = find_invitation_by_token(conn, token)
        if row is None:
            raise ApiError(404, "invitation_not_found", "Приглашение не найдено.")
        state = _invitation_state(row, now)
        if state != "pending":
            raise ApiError(
                410,
                "invitation_invalid",
                "Приглашение недействительно. Запросите новое у владельца.",
                extra={"state": state},
            )
        if account_row_by_username(conn, username) is not None:
            raise ApiError(
                409,
                "username_taken",
                "Этот логин уже занят.",
                {"username": "Логин уже используется."},
            )
        conn.execute(
            "INSERT INTO accounts(id, username, username_lower, password_hash, salt, role, "
            "can_create, created_at, updated_at, revision) VALUES(?, ?, ?, ?, ?, 'admin', ?, ?, ?, 1)",
            (
                account_id,
                username,
                username.lower(),
                password_hash,
                salt,
                1 if row["can_create"] else 0,
                now_text,
                now_text,
            ),
        )
        station_rows = _invitation_station_rows(conn, row)
        for station in station_rows:
            conn.execute(
                "INSERT OR IGNORE INTO station_admins(account_id, station_id, granted_at) "
                "VALUES(?, ?, ?)",
                (account_id, station["id"], now_text),
            )
        cur = conn.execute(
            "UPDATE invitations SET accepted_at = ?, accepted_by = ? "
            "WHERE id = ? AND accepted_at IS NULL AND revoked_at IS NULL",
            (now_text, account_id, row["id"]),
        )
        if int(cur.rowcount or 0) != 1:
            raise ApiError(
                410,
                "invitation_invalid",
                "Приглашение уже использовано или отозвано.",
            )
        db.log_audit(
            conn,
            now_text,
            account_id,
            "account.invitation.accept",
            None,
            {"invitation_id": row["id"], "stations": [s["id"] for s in station_rows]},
        )
    account = account_row_by_id(conn, account_id)
    return {
        "id": account_id,
        "username": account["username"],
        "role": account["role"],
        "can_create": bool(account["can_create"]),
        "stations": stations_for_account(conn, account_id, account["role"]),
    }


def revoke_invitation(conn, clock: Clock, invitation_id: str) -> dict:
    row = conn.execute("SELECT * FROM invitations WHERE id = ?", (invitation_id,)).fetchone()
    if row is None:
        raise ApiError(404, "invitation_not_found", "Приглашение не найдено.")
    state = _invitation_state(row, clock.now())
    if state != "pending":
        raise ApiError(
            409,
            "invitation_not_pending",
            "Отозвать можно только ожидающее приглашение.",
            extra={"state": state},
        )
    stamp = now_iso(clock)
    with db.transaction(conn):
        conn.execute(
            "UPDATE invitations SET revoked_at = ? WHERE id = ? AND accepted_at IS NULL AND revoked_at IS NULL",
            (stamp, invitation_id),
        )
        updated = conn.execute(
            "SELECT * FROM invitations WHERE id = ?", (invitation_id,)
        ).fetchone()
    return invitation_payload(conn, clock, updated)


# ---------------------------------------------------------------------------
# Password reset tokens
# ---------------------------------------------------------------------------


def create_password_reset(
    conn, clock: Clock, account_row, created_by: str
) -> tuple[dict, str]:
    if account_row["revoked_at"]:
        raise ApiError(409, "account_blocked", "Аккаунт заблокирован.")
    token = secrets.token_urlsafe(32)
    reset_id = RESET_ID_PREFIX + secrets.token_hex(6)
    now = clock.now()
    now_text = to_iso(now) or ""
    expires = to_iso(now + timedelta(hours=PASSWORD_RESET_TTL_HOURS)) or ""
    with db.transaction(conn):
        fresh = account_row_by_id(conn, account_row["id"])
        if fresh is None:
            raise ApiError(404, "account_not_found", "Аккаунт не найден.")
        if fresh["revoked_at"]:
            raise ApiError(409, "account_blocked", "Аккаунт заблокирован.")
        conn.execute(
            "UPDATE password_reset_tokens SET revoked_at = ? "
            "WHERE account_id = ? AND used_at IS NULL AND revoked_at IS NULL",
            (now_text, account_row["id"]),
        )
        conn.execute(
            "INSERT INTO password_reset_tokens(id, token_hash, account_id, created_by, "
            "created_at, expires_at) VALUES(?, ?, ?, ?, ?, ?)",
            (reset_id, hash_token(token), account_row["id"], created_by, now_text, expires),
        )
    return (
        {
            "id": reset_id,
            "account_id": account_row["id"],
            "username": account_row["username"],
            "created_at": now_text,
            "expires_at": expires,
        },
        token,
    )


def find_reset_by_token(conn, token: str):
    if not token:
        return None
    return conn.execute(
        "SELECT * FROM password_reset_tokens WHERE token_hash = ?",
        (hash_token(token),),
    ).fetchone()


def _reset_state(row, now: datetime) -> str:
    if row["revoked_at"]:
        return "revoked"
    if row["used_at"]:
        return "used"
    expires = parse_iso(row["expires_at"])
    if expires is None or expires <= now:
        return "expired"
    return "pending"


def password_reset_for_public(conn, clock: Clock, token: str) -> dict:
    row = find_reset_by_token(conn, token)
    if row is None:
        raise ApiError(404, "reset_not_found", "Ссылка восстановления не найдена.")
    state = _reset_state(row, clock.now())
    if state != "pending":
        raise ApiError(
            410,
            "reset_invalid",
            "Ссылка восстановления недействительна. Запросите новую у владельца.",
            extra={"state": state},
        )
    account = account_row_by_id(conn, row["account_id"])
    if account is None or account["revoked_at"]:
        raise ApiError(410, "reset_invalid", "Ссылка восстановления недействительна.")
    return {
        "state": "pending",
        "valid": True,
        "username": account["username"],
        "expires_at": row["expires_at"],
    }


def consume_password_reset(conn, clock: Clock, token: str, body: dict) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    password = validate_password(str(body.get("password") or ""))
    confirmation = None
    for key in ("password_confirm", "password_confirmation", "confirm_password"):
        if key in body:
            confirmation = str(body.get(key) or "")
            break
    if confirmation is not None and confirmation != password:
        raise ApiError(
            422,
            "password_mismatch",
            "Пароли не совпадают.",
            {"password_confirm": "Пароль и подтверждение не совпадают."},
        )
    now = clock.now()
    now_text = to_iso(now) or ""
    password_hash, salt = make_password(password)
    with db.transaction(conn):
        row = find_reset_by_token(conn, token)
        if row is None:
            raise ApiError(404, "reset_not_found", "Ссылка восстановления не найдена.")
        state = _reset_state(row, now)
        if state != "pending":
            raise ApiError(
                410,
                "reset_invalid",
                "Ссылка восстановления недействительна. Запросите новую у владельца.",
                extra={"state": state},
            )
        account = account_row_by_id(conn, row["account_id"])
        if account is None or account["revoked_at"]:
            raise ApiError(410, "reset_invalid", "Ссылка восстановления недействительна.")
        cur = conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? "
            "WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
            (now_text, row["id"]),
        )
        if int(cur.rowcount or 0) != 1:
            raise ApiError(410, "reset_invalid", "Ссылка восстановления уже использована.")
        conn.execute(
            "UPDATE accounts SET password_hash = ?, salt = ?, updated_at = ?, "
            "revision = revision + 1 WHERE id = ?",
            (password_hash, salt, now_text, account["id"]),
        )
        conn.execute("DELETE FROM sessions WHERE account_id = ?", (account["id"],))
        conn.execute(
            "UPDATE password_reset_tokens SET revoked_at = ? "
            "WHERE account_id = ? AND id <> ? AND used_at IS NULL AND revoked_at IS NULL",
            (now_text, account["id"], row["id"]),
        )
        db.log_audit(
            conn,
            now_text,
            account["id"],
            "account.password.reset",
            None,
            {},
        )
    return {"ok": True, "username": account["username"]}


# ---------------------------------------------------------------------------
# Owner account management with revision concurrency
# ---------------------------------------------------------------------------


def update_account(
    conn, clock: Clock, account_id: str, body: dict, actor_id: str
) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    allowed = {"revision", "role", "can_create", "station_ids", "stations"}
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ApiError(
            422,
            "unknown_field",
            "Неизвестный параметр.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    if "revision" not in body or body.get("revision") is None:
        raise ApiError(
            422,
            "revision_required",
            "Для изменения доступа нужна текущая ревизия аккаунта.",
            {"revision": "Обязательное поле."},
        )
    try:
        revision = int(body["revision"])
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия.") from None
    if isinstance(body["revision"], bool):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия.")
    row = account_row_by_id(conn, account_id)
    if row is None:
        raise ApiError(404, "account_not_found", "Аккаунт не найден.")
    if row["revoked_at"]:
        raise ApiError(409, "account_blocked", "Аккаунт заблокирован.")
    if revision != int(row["revision"]):
        raise ApiError(
            409,
            "revision_conflict",
            "Доступ уже изменён. Обновите данные и повторите.",
            extra={"current": account_payload(conn, clock, row)},
        )
    values: dict = {}
    if "role" in body:
        role = body["role"]
        if role not in ("owner", "admin"):
            raise ApiError(422, "invalid_role", "Недопустимая роль.")
        if row["role"] == "owner" and role == "admin" and _last_active_owner_id(conn) == account_id:
            raise ApiError(
                409,
                "last_owner",
                "Нельзя понизить последнего владельца платформы.",
            )
        values["role"] = role
    if "can_create" in body:
        if not isinstance(body["can_create"], bool):
            raise ApiError(422, "invalid_can_create", "Некорректное значение права создания.")
        values["can_create"] = 1 if body["can_create"] else 0
    station_ids = None
    if "station_ids" in body or "stations" in body:
        raw = body["station_ids"] if "station_ids" in body else body["stations"]
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            raise ApiError(422, "invalid_stations", "Некорректный список станций.")
        station_ids = []
        for station_id in raw:
            if station_id not in station_ids:
                station_ids.append(station_id)
        for station_id in station_ids:
            exists = conn.execute(
                "SELECT 1 FROM stations WHERE id = ? AND deleting = 0 AND provision_state = 'ready'", (station_id,)
            ).fetchone()
            if exists is None:
                raise ApiError(
                    422,
                    "invalid_station",
                    "Указана несуществующая станция.",
                    {"station_ids": "Станция не найдена."},
                )
    if not values and station_ids is None:
        raise ApiError(422, "no_changes", "Нет изменений для сохранения.")
    stamp = now_iso(clock)
    with db.transaction(conn):
        fresh = account_row_by_id(conn, account_id)
        if fresh is None:
            raise ApiError(404, "account_not_found", "Аккаунт не найден.")
        if fresh["revoked_at"]:
            raise ApiError(409, "account_blocked", "Аккаунт заблокирован.")
        if int(fresh["revision"]) != revision:
            raise ApiError(
                409,
                "revision_conflict",
                "Доступ уже изменён. Обновите данные и повторите.",
                extra={"current": account_payload(conn, clock, fresh)},
            )
        if (
            "role" in values
            and fresh["role"] == "owner"
            and values["role"] == "admin"
            and _last_active_owner_id(conn) == account_id
        ):
            raise ApiError(409, "last_owner", "Нельзя понизить последнего владельца платформы.")
        if values:
            assignments = ", ".join(f"{key} = ?" for key in values)
            conn.execute(
                f"UPDATE accounts SET {assignments}, revision = revision + 1, updated_at = ? WHERE id = ?",
                (*values.values(), stamp, account_id),
            )
        else:
            conn.execute(
                "UPDATE accounts SET revision = revision + 1, updated_at = ? WHERE id = ?",
                (stamp, account_id),
            )
        if station_ids is not None:
            conn.execute("DELETE FROM station_admins WHERE account_id = ?", (account_id,))
            for station_id in station_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO station_admins(account_id, station_id, granted_at) "
                    "VALUES(?, ?, ?)",
                    (account_id, station_id, stamp),
                )
        updated = account_row_by_id(conn, account_id)
        db.log_audit(
            conn,
            stamp,
            actor_id,
            "account.update",
            None,
            {
                "account_id": account_id,
                "fields": sorted(values.keys()) + (["stations"] if station_ids is not None else []),
            },
        )
    return {"account": account_payload(conn, clock, updated)}


def _parse_account_revision(body) -> int:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    if "revision" not in body or body.get("revision") is None:
        raise ApiError(
            422,
            "revision_required",
            "Нужна текущая ревизия аккаунта.",
            {"revision": "Обязательное поле."},
        )
    if isinstance(body["revision"], bool):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия.")
    try:
        return int(body["revision"])
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия.") from None


def _revision_conflict(conn, clock: Clock, row) -> ApiError:
    return ApiError(
        409,
        "revision_conflict",
        "Доступ уже изменён. Обновите данные и повторите.",
        extra={"current": account_payload(conn, clock, row)},
    )


def block_account(
    conn, clock: Clock, account_id: str, body, actor_id: str
) -> dict:
    revision = _parse_account_revision(body)
    stamp = now_iso(clock)
    with db.transaction(conn):
        fresh = account_row_by_id(conn, account_id)
        if fresh is None:
            raise ApiError(404, "account_not_found", "Аккаунт не найден.")
        if fresh["revoked_at"]:
            # Retried block after a lost response stays idempotent and does not
            # bump revision again.
            return {"ok": True, "account": account_payload(conn, clock, fresh)}
        if int(fresh["revision"]) != revision:
            raise _revision_conflict(conn, clock, fresh)
        if fresh["role"] == "owner" and active_owner_count(conn) <= 1:
            raise ApiError(
                409,
                "last_owner",
                "Нельзя заблокировать последнего владельца платформы.",
            )
        conn.execute(
            "UPDATE accounts SET revoked_at = ?, updated_at = ?, revision = revision + 1 "
            "WHERE id = ? AND revoked_at IS NULL",
            (stamp, stamp, account_id),
        )
        # Blocking keeps role/can_create/station_admins, but removes every
        # usable credential: sessions disappear and pending reset links stop.
        conn.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,))
        conn.execute(
            "UPDATE password_reset_tokens SET revoked_at = ? "
            "WHERE account_id = ? AND used_at IS NULL AND revoked_at IS NULL",
            (stamp, account_id),
        )
        db.log_audit(
            conn,
            stamp,
            actor_id,
            "account.block",
            None,
            {"account_id": account_id, "role": fresh["role"]},
        )
        updated = account_row_by_id(conn, account_id)
    return {"ok": True, "account": account_payload(conn, clock, updated)}


def unblock_account(
    conn, clock: Clock, account_id: str, body, actor_id: str
) -> dict:
    revision = _parse_account_revision(body)
    stamp = now_iso(clock)
    with db.transaction(conn):
        fresh = account_row_by_id(conn, account_id)
        if fresh is None:
            raise ApiError(404, "account_not_found", "Аккаунт не найден.")
        if fresh["revoked_at"] is None:
            raise ApiError(409, "account_not_blocked", "Аккаунт не заблокирован.")
        if int(fresh["revision"]) != revision:
            raise _revision_conflict(conn, clock, fresh)
        conn.execute(
            "UPDATE accounts SET revoked_at = NULL, updated_at = ?, revision = revision + 1 "
            "WHERE id = ? AND revoked_at IS NOT NULL",
            (stamp, account_id),
        )
        # Old sessions/reset tokens are intentionally not restored; the saved
        # assignments become usable again after a fresh login.
        db.log_audit(
            conn,
            stamp,
            actor_id,
            "account.unblock",
            None,
            {"account_id": account_id, "role": fresh["role"]},
        )
        updated = account_row_by_id(conn, account_id)
    return {"ok": True, "account": account_payload(conn, clock, updated)}


def delete_account(
    conn, clock: Clock, account_id: str, body, actor_id: str
) -> dict:
    revision = _parse_account_revision(body)
    stamp = now_iso(clock)
    with db.transaction(conn):
        fresh = account_row_by_id(conn, account_id)
        if fresh is None:
            raise ApiError(404, "account_not_found", "Аккаунт не найден.")
        if int(fresh["revision"]) != revision:
            raise _revision_conflict(conn, clock, fresh)
        if fresh["role"] == "owner":
            active_owners = active_owner_count(conn)
            if active_owners == 0 or (
                fresh["revoked_at"] is None and active_owners <= 1
            ):
                raise ApiError(
                    409,
                    "last_owner",
                    "Нельзя удалить последнего владельца платформы.",
                )
        pending_station = conn.execute(
            "SELECT 1 FROM stations WHERE create_account_id = ? "
            "AND provision_state = 'pending' AND deleting = 0 LIMIT 1",
            (account_id,),
        ).fetchone()
        if pending_station is not None:
            raise ApiError(
                409,
                "account_busy",
                "Аккаунт ещё создаёт радиостанцию. Повторите после завершения.",
            )
        # Explicit cleanup inside the transaction; never rely solely on
        # ON DELETE CASCADE being enabled on this connection.
        conn.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,))
        conn.execute(
            "DELETE FROM password_reset_tokens WHERE account_id = ?", (account_id,)
        )
        conn.execute(
            "UPDATE password_reset_tokens SET revoked_at = ? "
            "WHERE created_by = ? AND account_id <> ? "
            "AND used_at IS NULL AND revoked_at IS NULL",
            (stamp, account_id, account_id),
        )
        conn.execute("DELETE FROM station_admins WHERE account_id = ?", (account_id,))
        conn.execute("DELETE FROM idempotency_keys WHERE account_id = ?", (account_id,))
        conn.execute(
            "UPDATE invitations SET revoked_at = ? "
            "WHERE created_by = ? AND accepted_at IS NULL AND revoked_at IS NULL",
            (stamp, account_id),
        )
        # Detach stations owned for creation without touching station state,
        # music, playlists or on-air lifecycle.
        conn.execute(
            "UPDATE stations SET create_account_id = NULL WHERE create_account_id = ?",
            (account_id,),
        )
        conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        db.log_audit(
            conn,
            stamp,
            actor_id,
            "account.delete",
            None,
            {"account_id": account_id, "role": fresh["role"]},
        )
    return {"ok": True, "deleted_id": account_id}


def verify_login(conn, username: str, password: str):
    row = account_row_by_username(conn, str(username or "").strip())
    if row is None or row["revoked_at"]:
        return None
    if not verify_password(str(password or ""), row["password_hash"], row["salt"]):
        return None
    return row


def change_password(
    conn,
    clock: Clock,
    account_row,
    current: str,
    new: str,
    *,
    keep_session_id: str | None = None,
) -> None:
    if not verify_password(str(current or ""), account_row["password_hash"], account_row["salt"]):
        raise ApiError(
            400,
            "invalid_credentials",
            "Неверный текущий пароль.",
            {"current_password": "Неверный пароль."},
        )
    validated = validate_password(new)
    password_hash, salt = make_password(validated)
    stamp = now_iso(clock)
    with db.transaction(conn):
        conn.execute(
            "UPDATE accounts SET password_hash = ?, salt = ?, updated_at = ?, "
            "revision = revision + 1 WHERE id = ?",
            (password_hash, salt, stamp, account_row["id"]),
        )
        if keep_session_id:
            conn.execute(
                "DELETE FROM sessions WHERE account_id = ? AND id <> ?",
                (account_row["id"], keep_session_id),
            )
        else:
            conn.execute("DELETE FROM sessions WHERE account_id = ?", (account_row["id"],))
        db.log_audit(conn, stamp, account_row["id"], "account.password.change", None, {})
