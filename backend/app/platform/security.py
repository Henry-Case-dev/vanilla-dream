"""Platform session cookies, CSRF, password/username rules and role guards."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Iterator

from fastapi import Depends, Request, Response

from app.auth import COOKIE_NAME, CSRF_HEADER, hash_password, verify_password
from app.util import ApiError, Clock, parse_iso, to_iso

from . import db
from .constants import (
    LOGIN_MAX_FAILURES,
    LOGIN_WINDOW_SECONDS,
    MIN_PASSWORD_LENGTH,
    SESSION_TTL_DAYS,
    USERNAME_MAX_LENGTH,
    USERNAME_PATTERN,
)

SESSION_COOKIE = COOKIE_NAME
SESSION_TTL = timedelta(days=SESSION_TTL_DAYS)
_USERNAME_RE = re.compile(USERNAME_PATTERN)
_RATE_LOCK = threading.Lock()


def now_iso(clock: Clock) -> str:
    return to_iso(clock.now()) or ""


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.open_db(request.app.state.settings)
    try:
        yield conn
    finally:
        conn.close()


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def validate_username(username: str) -> str:
    value = str(username or "").strip()
    if not _USERNAME_RE.fullmatch(value) or len(value) > USERNAME_MAX_LENGTH:
        raise ApiError(
            422,
            "invalid_username",
            "Логин должен быть от 3 до 32 символов: латинские буквы, цифры, точка, дефис или подчёркивание.",
            {"username": "Недопустимый логин."},
        )
    return value


def validate_password(password: str) -> str:
    value = str(password or "")
    if len(value) < MIN_PASSWORD_LENGTH:
        raise ApiError(
            422,
            "weak_password",
            f"Пароль должен содержать не менее {MIN_PASSWORD_LENGTH} символов.",
            {"password": f"Минимум {MIN_PASSWORD_LENGTH} символов."},
        )
    if len(value) > 512:
        raise ApiError(
            422,
            "invalid_password",
            "Пароль слишком длинный.",
            {"password": "Слишком длинный пароль."},
        )
    return value


def make_password(password: str) -> tuple[str, str]:
    validated = validate_password(password)
    return hash_password(validated)


def csrf_token_for(conn: sqlite3.Connection, token: str, clock: Clock) -> str:
    pepper = db.ensure_csrf_pepper(conn, now_iso(clock))
    return hmac.new(
        pepper.encode("ascii"), hash_token(token).encode("ascii"), hashlib.sha256
    ).hexdigest()


def create_session(conn: sqlite3.Connection, account_id: str, clock: Clock) -> str:
    token = secrets.token_urlsafe(32)
    session_id = "ses_" + secrets.token_hex(12)
    now = clock.now()
    conn.execute(
        "INSERT INTO sessions(id, account_id, token_hash, created_at, expires_at, last_seen) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (
            session_id,
            account_id,
            hash_token(token),
            to_iso(now),
            to_iso(now + SESSION_TTL),
            to_iso(now),
        ),
    )
    return token


def find_session(
    conn: sqlite3.Connection, token: str | None, clock: Clock
) -> dict | None:
    if not token:
        return None
    row = conn.execute(
        "SELECT s.id AS session_id, s.account_id, s.token_hash, s.expires_at, s.last_seen, "
        "a.username, a.role, a.can_create, a.revoked_at, a.updated_at, a.revision, "
        "a.created_at AS account_created_at "
        "FROM sessions s JOIN accounts a ON a.id = s.account_id "
        "WHERE s.token_hash = ?",
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    now = clock.now()
    expires_at = parse_iso(row["expires_at"])
    if expires_at is None or expires_at <= now or row["revoked_at"]:
        conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
        conn.commit()
        return None
    last_seen = parse_iso(row["last_seen"])
    if last_seen is None or (now - last_seen).total_seconds() > 60:
        conn.execute(
            "UPDATE sessions SET last_seen = ? WHERE id = ?",
            (to_iso(now), row["session_id"]),
        )
        conn.commit()
    account = {
        "id": row["account_id"],
        "username": row["username"],
        "role": row["role"],
        "can_create": bool(row["can_create"]),
        "created_at": row["account_created_at"],
        "updated_at": row["updated_at"],
        "revision": int(row["revision"]),
    }
    return {
        "session_id": row["session_id"],
        "account_id": row["account_id"],
        "token": token,
        "account": account,
        "role": row["role"],
    }


def delete_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))


def revoke_account_sessions(conn: sqlite3.Connection, account_id: str) -> int:
    cur = conn.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,))
    return int(cur.rowcount or 0)


def purge_expired_sessions(conn: sqlite3.Connection, clock: Clock) -> None:
    conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (to_iso(clock.now()),))


def set_session_cookie(response: Response, settings, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=bool(settings.secure_cookies),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def optional_session(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
) -> dict | None:
    token = request.cookies.get(SESSION_COOKIE)
    return find_session(conn, token, clock)


def require_account(session: dict | None = Depends(optional_session)) -> dict:
    if session is None:
        raise ApiError(401, "unauthorized", "Требуется авторизация.")
    return session


def require_csrf_account(
    request: Request,
    session: dict = Depends(require_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
) -> dict:
    provided = request.headers.get(CSRF_HEADER) or request.headers.get("x-csrf-token") or ""
    expected = csrf_token_for(conn, session["token"], clock)
    if not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен.")
    return session


def require_owner_read(session: dict = Depends(require_account)) -> dict:
    if session.get("role") != "owner":
        raise ApiError(403, "forbidden", "Действие доступно только владельцу платформы.")
    return session


def require_owner(session: dict = Depends(require_csrf_account)) -> dict:
    if session.get("role") != "owner":
        raise ApiError(403, "forbidden", "Действие доступно только владельцу платформы.")
    return session


def client_ip(request: Request) -> str:
    client = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("X-Forwarded-For")
    if client in ("127.0.0.1", "::1", "localhost", "testclient") and forwarded:
        return forwarded.split(",")[-1].strip() or client
    return client


def check_login_rate_limit(request: Request) -> None:
    attempts = getattr(request.app.state, "login_attempts", None)
    if attempts is None:
        attempts = {}
        request.app.state.login_attempts = attempts
    ip = client_ip(request)
    now_ts = request.app.state.clock.now().timestamp()
    with _RATE_LOCK:
        bucket = [
            stamp for stamp in attempts.get(ip, []) if now_ts - stamp < LOGIN_WINDOW_SECONDS
        ]
        attempts[ip] = bucket
        if len(bucket) >= LOGIN_MAX_FAILURES:
            raise ApiError(
                429,
                "too_many_attempts",
                "Слишком много попыток входа. Попробуйте через минуту.",
            )


def record_login_failure(request: Request) -> None:
    attempts = getattr(request.app.state, "login_attempts", None)
    if attempts is None:
        attempts = {}
        request.app.state.login_attempts = attempts
    ip = client_ip(request)
    now_ts = request.app.state.clock.now().timestamp()
    with _RATE_LOCK:
        attempts.setdefault(ip, []).append(now_ts)


def clear_login_failures(request: Request) -> None:
    attempts = getattr(request.app.state, "login_attempts", None)
    if attempts is not None:
        with _RATE_LOCK:
            attempts.pop(client_ip(request), None)


def account_user_payload(session_or_account: dict) -> dict:
    account = session_or_account.get("account", session_or_account)
    return {
        "id": account["id"],
        "username": account["username"],
        "role": account["role"],
        "can_create": bool(account.get("can_create")),
    }


__all__ = [
    "SESSION_COOKIE",
    "CSRF_HEADER",
    "clear_login_failures",
    "clear_session_cookie",
    "client_ip",
    "create_session",
    "csrf_token_for",
    "delete_session",
    "find_session",
    "get_clock",
    "get_conn",
    "hash_password",
    "hash_token",
    "make_password",
    "optional_session",
    "record_login_failure",
    "require_account",
    "require_csrf_account",
    "require_owner",
    "require_owner_read",
    "revoke_account_sessions",
    "set_session_cookie",
    "validate_password",
    "validate_username",
    "verify_password",
]
