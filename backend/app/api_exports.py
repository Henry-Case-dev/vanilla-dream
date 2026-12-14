"""Admin export endpoints: create, inspect, download, cancel and retry."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Request
from fastapi.responses import JSONResponse

from . import exports
from .auth import get_conn, require_csrf

# Mounted by api_admin.router so /api/admin, the admin tag and require_session
# remain owned by the single admin composition point.
router = APIRouter()


@router.post("/exports")
def create_export(
    request: Request,
    background: BackgroundTasks,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = request.app.state.settings
    now = request.app.state.clock.now()
    status, payload = exports.create_export(conn, settings, body or {}, now)
    if status == 202:
        background.add_task(exports.process_job, settings, payload["job"]["id"], now)
    return JSONResponse(payload, status_code=status)


@router.get("/exports/{job_id}")
def get_export(
    job_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return {"job": exports.get_job(conn, job_id)}


@router.get("/exports/{job_id}/archive")
def get_export_archive(
    job_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = request.app.state.settings
    path, name = exports.archive_file(conn, settings, job_id)
    return exports.leased_archive_response(
        settings, job_id, request.app.state.clock.now(), path, name
    )


@router.post("/exports/{job_id}/cancel")
def cancel_export(
    job_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    return exports.cancel_job(
        conn, request.app.state.settings, job_id, request.app.state.clock.now()
    )


@router.post("/exports/{job_id}/retry")
def retry_export(
    job_id: str,
    request: Request,
    background: BackgroundTasks,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = request.app.state.settings
    now = request.app.state.clock.now()
    result = exports.retry_job(conn, settings, job_id, now)
    background.add_task(exports.process_job, settings, job_id, now)
    return result
