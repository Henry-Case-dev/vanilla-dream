"""Public invitation and password-reset endpoints."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.util import ApiError, Clock

from . import accounts, db
from .security import (
    create_session,
    csrf_token_for,
    get_clock,
    get_conn,
    set_session_cookie,
)

router = APIRouter(tags=["invitations"])


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


@router.get("/api/invitations/{token}")
def invitation_info(
    token: str,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return accounts.invitation_for_public(conn, clock, token)


async def _accept_invitation(
    request: Request,
    token: str,
    conn: sqlite3.Connection,
    clock: Clock,
):
    body = await _json_body(request)
    account = accounts.accept_invitation(conn, clock, token, body)
    session_token = create_session(conn, account["id"], clock)
    csrf = csrf_token_for(conn, session_token, clock)
    conn.commit()
    response = JSONResponse(
        {
            "ok": True,
            "user": {
                "id": account["id"],
                "username": account["username"],
                "role": account["role"],
                "can_create": account["can_create"],
            },
            "stations": account["stations"],
            "csrf_token": csrf,
        },
        status_code=201,
    )
    set_session_cookie(response, request.app.state.settings, session_token)
    return response


@router.post("/api/invitations/{token}/accept")
async def accept_invitation_route(
    token: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _accept_invitation(request, token, conn, clock)


@router.post("/api/invitations/{token}")
async def accept_invitation_short_route(
    token: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _accept_invitation(request, token, conn, clock)


@router.get("/api/password-reset/{token}")
def password_reset_info(
    token: str,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return accounts.password_reset_for_public(conn, clock, token)


@router.post("/api/password-reset/{token}")
async def consume_password_reset_route(
    token: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    return accounts.consume_password_reset(conn, clock, token, body)
