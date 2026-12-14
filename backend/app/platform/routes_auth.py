"""Platform auth routes: login, logout, me, change-password."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.util import ApiError, Clock

from . import accounts, db
from .security import (
    clear_login_failures,
    clear_session_cookie,
    check_login_rate_limit,
    create_session,
    csrf_token_for,
    delete_session,
    get_clock,
    get_conn,
    optional_session,
    record_login_failure,
    require_csrf_account,
    set_session_cookie,
)

router = APIRouter(tags=["auth"])


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


@router.post("/api/auth/login")
async def login(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        raise ApiError(
            400,
            "invalid_body",
            "Укажите логин и пароль.",
            {
                key: "Обязательное поле."
                for key, value in (("username", username), ("password", password))
                if not value
            },
        )
    check_login_rate_limit(request)
    row = accounts.verify_login(conn, username, password)
    if row is None:
        record_login_failure(request)
        raise ApiError(401, "invalid_credentials", "Неверный логин или пароль.")
    clear_login_failures(request)
    token = create_session(conn, row["id"], clock)
    csrf = csrf_token_for(conn, token, clock)
    conn.commit()
    account = {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "can_create": bool(row["can_create"]),
    }
    response = JSONResponse(
        {
            "ok": True,
            "user": account,
            "csrf_token": csrf,
            "stations": accounts.stations_for_account(conn, row["id"], row["role"]),
        }
    )
    set_session_cookie(response, request.app.state.settings, token)
    return response


@router.post("/api/auth/logout")
def logout(
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    delete_session(conn, session["token"])
    conn.commit()
    response = JSONResponse({"ok": True})
    clear_session_cookie(response)
    return response


@router.get("/api/auth/me")
def me(
    request: Request,
    session: dict | None = Depends(optional_session),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    if session is None:
        return {"authenticated": False}
    account = session["account"]
    row = accounts.account_row_by_id(conn, account["id"])
    if row is None or row["revoked_at"]:
        return {"authenticated": False}
    payload = accounts.account_payload(conn, clock, row)
    return {
        "authenticated": True,
        "user": {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
            "can_create": bool(row["can_create"]),
        },
        "csrf_token": csrf_token_for(conn, session["token"], clock),
        "stations": payload["stations"],
    }


@router.post("/api/auth/change-password")
async def change_password(
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    current = str(body.get("current_password") or body.get("current") or "")
    new = str(body.get("new_password") or body.get("new") or "")
    confirmation = None
    for key in ("password_confirm", "password_confirmation", "confirm_password"):
        if key in body:
            confirmation = str(body.get(key) or "")
            break
    if confirmation is not None and confirmation != new:
        raise ApiError(
            422,
            "password_mismatch",
            "Пароли не совпадают.",
            {"password_confirm": "Пароль и подтверждение не совпадают."},
        )
    if not current:
        raise ApiError(
            400,
            "invalid_credentials",
            "Введите текущий пароль.",
            {"current_password": "Обязательное поле."},
        )
    row = accounts.account_row_by_id(conn, session["account_id"])
    if row is None or row["revoked_at"]:
        raise ApiError(401, "unauthorized", "Требуется авторизация.")
    accounts.change_password(
        conn,
        clock,
        row,
        current,
        new,
        keep_session_id=session["session_id"],
    )
    # The current tab keeps its existing session/CSRF token; every other
    # session of this account is invalidated. Password resets performed through
    # a one-time token still invalidate every session.
    token = session["token"]
    csrf = csrf_token_for(conn, token, clock)
    conn.commit()
    fresh = accounts.account_row_by_id(conn, row["id"])
    response = JSONResponse(
        {
            "ok": True,
            "user": {
                "id": fresh["id"],
                "username": fresh["username"],
                "role": fresh["role"],
                "can_create": bool(fresh["can_create"]),
            },
            "csrf_token": csrf,
        }
    )
    set_session_cookie(response, request.app.state.settings, token)
    return response
