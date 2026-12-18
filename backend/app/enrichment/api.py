"""Station admin enrichment API: proposal read/apply/reject/search/undo/preview."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse, JSONResponse

from .. import db, media
from ..auth import get_conn, require_csrf
from ..models import track_payload
from ..util import ApiError, is_relative_to, to_iso
from . import eligibility as elig
from . import service, store
from .labels import (
    ALLOWED_TAG_FIELDS,
    REASON_LABELS,
    REASON_ORDER,
    SOURCE_LABEL_MB,
)

router = APIRouter()

REASON_FIELD_MAP = {
    "version_mismatch": "title",
    "artist_mismatch": "artist",
    "duration_mismatch": "duration",
    "multiple_editions": "cover",
}


def _now(request: Request) -> datetime:
    return request.app.state.clock.now()


def _settings(request: Request):
    return request.app.state.settings


def _manager(request: Request):
    return request.app.state.enrichment


def _json_obj(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_list(raw) -> list:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _reason_labels(codes) -> list[str]:
    labels: list[str] = []
    for code in REASON_ORDER:
        if code in set(codes or []):
            labels.append(REASON_LABELS[code])
    for code in codes or []:
        if code not in REASON_LABELS:
            continue
        label = REASON_LABELS[code]
        if label not in labels:
            labels.append(label)
    return labels


def _conflict_fields(codes) -> list[str]:
    fields: list[str] = []
    for code in codes or []:
        if code == "multiple_editions":
            for field in ("cover", "album"):
                if field not in fields:
                    fields.append(field)
            continue
        field = REASON_FIELD_MAP.get(code)
        if field and field not in fields:
            fields.append(field)
    return fields


def _staged_cover_exists(settings, rel_path: str | None) -> bool:
    if not rel_path:
        return False
    root = store.staging_root(settings)
    candidate = root / str(rel_path)
    if not is_relative_to(candidate, root):
        return False
    return candidate.is_file()


def _open_proposal_row(conn: sqlite3.Connection, track_id: str):
    return conn.execute(
        "SELECT * FROM enrichment_proposals WHERE track_id = ? AND state = 'open' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (track_id,),
    ).fetchone()


def proposal_payload(
    conn: sqlite3.Connection,
    settings,
    proposal_row,
    *,
    version: str | None = None,
) -> dict | None:
    if proposal_row is None or proposal_row["state"] != "open":
        return None
    proposal_id = str(proposal_row["id"])
    track_id = str(proposal_row["track_id"])
    actions_all = _json_list(proposal_row["actions"])
    rejected_parts = set(_json_list(proposal_row["rejected_parts"]))
    if "tags" in rejected_parts:
        actions_all = [a for a in actions_all if a != "tags"]
    if "cover" in rejected_parts:
        actions_all = [a for a in actions_all if a != "cover"]
    rows = conn.execute(
        "SELECT * FROM enrichment_candidates WHERE proposal_id = ? ORDER BY position ASC, rowid ASC",
        (proposal_id,),
    ).fetchall()
    candidates = []
    actions_present: set[str] = set()
    fields_union: set[str] = set()
    conflicts_union: set[str] = set()
    reasons_codes: set[str] = set(_json_list(proposal_row["reasons"]))
    for row in rows:
        data = _json_obj(row["data"])
        changes = _json_obj(data.get("changes"))
        if "tags" in rejected_parts:
            changes = {}
        clean_changes = {
            field: info
            for field, info in changes.items()
            if field in ALLOWED_TAG_FIELDS and isinstance(info, dict)
        }
        if clean_changes:
            actions_present.add("tags")
            fields_union.update(clean_changes.keys())
        cover_available = bool(int(row["cover_available"] or 0))
        if "cover" in rejected_parts:
            cover_available = False
        cover_kind = row["cover_kind"] if cover_available else None
        if cover_available and not _staged_cover_exists(settings, row["cover_rel_path"]):
            cover_available = False
            cover_kind = None
        if cover_available:
            actions_present.add("cover")
        candidate_conflicts = list(data.get("conflicts") or [])
        candidate_reasons_codes = list(data.get("reasons") or [])
        conflicts_union.update(candidate_conflicts)
        reasons_codes.update(candidate_reasons_codes)
        preview_url = (
            f"/api/admin/tracks/{track_id}/enrichment/candidates/{row['id']}/cover"
            if cover_available
            else None
        )
        candidates.append(
            {
                "id": row["id"],
                "tags": {
                    "title": row["title"],
                    "artist": row["artist"],
                    "album": row["album"],
                    "year": row["year"],
                    "genre": row["genre"],
                },
                "duration": row["duration"],
                "version_label": row["version_label"],
                "release_title": row["release_title"],
                "release_year": row["release_year"],
                "cover": {
                    "preview_url": preview_url,
                    "available": bool(cover_available),
                    "kind": cover_kind,
                },
                "changes": clean_changes,
                "conflicts": candidate_conflicts,
                "conflict_fields": _conflict_fields(candidate_conflicts),
                "reasons": _reason_labels(candidate_conflicts or candidate_reasons_codes),
                "release_confirmed": bool(data.get("release_confirmed")),
                "release_group_only": bool(data.get("release_group_only")),
            }
        )
    actions = [action for action in ("tags", "cover") if action in actions_present and action in actions_all]
    if not actions:
        return None
    reasons_codes.update(conflicts_union)
    if len(candidates) > 1:
        reasons_codes.add("multiple_editions")
    top_conflicts = sorted(set(_json_list(proposal_row["conflicts"])) | conflicts_union)
    payload = {
        "id": proposal_id,
        "track_id": track_id,
        "reasons": _reason_labels(reasons_codes),
        "source_label": proposal_row["source_label"],
        "release_url": proposal_row["release_url"],
        "actions": actions,
        "candidates": candidates,
        "changes": sorted(fields_union, key=lambda f: (ALLOWED_TAG_FIELDS.index(f) if f in ALLOWED_TAG_FIELDS else 99)),
        "conflicts": top_conflicts,
        "conflict_fields": _conflict_fields(top_conflicts),
    }
    if version is not None:
        payload["version"] = version
        payload["expected_version"] = version
    return payload


def proposal_map(
    conn: sqlite3.Connection,
    rows: list,
    *,
    settings=None,
    current_epoch: str | None = None,
) -> dict[str, dict]:
    """Compact proposal map for GET /tracks, checking version/epoch/actions."""

    ids = [str(row["id"]) for row in rows]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    proposals = conn.execute(
        f"SELECT * FROM enrichment_proposals WHERE state = 'open' AND track_id IN ({placeholders}) "
        "ORDER BY created_at DESC, rowid DESC",
        ids,
    ).fetchall()
    by_track: dict[str, dict] = {}
    row_by_id = {str(row["id"]): row for row in rows}
    if current_epoch is None:
        current_epoch = store.current_config_epoch(conn, settings) if settings is not None else None
    for proposal in proposals:
        track_id = str(proposal["track_id"])
        if track_id in by_track:
            continue
        track = row_by_id.get(track_id)
        if track is None:
            continue
        if current_epoch is not None and str(proposal["config_epoch"] or "") != str(current_epoch):
            continue
        state = elig.get_state(conn, track_id)
        if elig.compute_version(track, state) != str(proposal["input_version"] or ""):
            continue
        actions = _json_list(proposal["actions"])
        rejected = set(_json_list(proposal["rejected_parts"]))
        actions = [a for a in actions if a in ("tags", "cover") and a not in rejected]
        candidates = conn.execute(
            "SELECT data, cover_available, cover_rel_path FROM enrichment_candidates "
            "WHERE proposal_id = ?",
            (proposal["id"],),
        ).fetchall()
        if "tags" in actions:
            has_tags = any(
                bool(_json_obj(candidate["data"]).get("changes"))
                for candidate in candidates
            )
            if not has_tags:
                actions.remove("tags")
        if "cover" in actions:
            has_cover = any(
                bool(int(candidate["cover_available"] or 0))
                and (settings is None or _staged_cover_exists(settings, candidate["cover_rel_path"]))
                for candidate in candidates
            )
            if not has_cover:
                actions.remove("cover")
        if not actions:
            continue
        by_track[track_id] = {"id": proposal["id"], "actions": actions}
    return by_track


def valid_proposal_track_ids(conn: sqlite3.Connection, settings) -> set[str]:
    """Track ids whose open proposals pass the same checks as proposal_map."""

    epoch = store.current_config_epoch(conn, settings)
    rows = conn.execute(
        "SELECT t.* FROM tracks t JOIN enrichment_proposals p ON p.track_id = t.id "
        "WHERE p.state = 'open' AND t.pending_delete = 0 GROUP BY t.id"
    ).fetchall()
    return set(
        proposal_map(conn, rows, settings=settings, current_epoch=epoch).keys()
    )


def _track_and_state(conn: sqlite3.Connection, track_id: str):
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    state = elig.get_state(conn, track_id)
    version = elig.compute_version(row, state)
    return row, state, version


def _invalidate_stale_open_proposals(
    conn: sqlite3.Connection,
    settings,
    track_id: str,
    now: datetime,
    *,
    state: str = "stale",
) -> None:
    rows = conn.execute(
        "SELECT id FROM enrichment_proposals WHERE track_id = ? AND state = 'open'",
        (track_id,),
    ).fetchall()
    for row in rows:
        store.mark_proposal_stale(conn, settings, str(row["id"]), now, state=state)


@router.get("/tracks/{track_id}/enrichment")
def get_track_enrichment(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = _settings(request)
    manager = _manager(request)
    now = _now(request)
    row, state, version = _track_and_state(conn, track_id)
    verdict = elig.evaluate(settings, row, state)
    public_config = manager.public_config_view(conn, settings)
    proposal_row = _open_proposal_row(conn, track_id)
    proposal = None
    if proposal_row is not None:
        stale = False
        if verdict.complete:
            stale = True
        elif str(proposal_row["input_version"] or "") != version:
            stale = True
        elif str(proposal_row["config_epoch"] or "") != str(public_config.get("config_epoch") or ""):
            stale = True
        if stale:
            store.mark_proposal_stale(conn, settings, str(proposal_row["id"]), now, state="stale")
            conn.commit()
        else:
            proposal = proposal_payload(conn, settings, proposal_row, version=version)
            if proposal is None:
                store.mark_proposal_stale(conn, settings, str(proposal_row["id"]), now, state="stale")
                conn.commit()
    undo = store.get_undo(conn, track_id)
    return {
        "track": track_payload(row, settings, include_source=True),
        "proposal": proposal,
        "version": version,
        "config_epoch": public_config.get("config_epoch"),
        "enrichment": {
            "version": version,
            "complete": verdict.complete,
            "missing": verdict.missing,
            "protected": verdict.protected,
            "actionable": verdict.actionable,
            "damaged_cover": verdict.damaged_cover,
            "status": (state or {}).get("processing") or "idle",
            "can_search": bool(not verdict.complete and public_config.get("global_auto_enabled", True)),
            "search_available": bool(not verdict.complete and public_config.get("global_auto_enabled", True)),
            "can_undo": bool(service.can_undo(conn, track_id)),
            "audio_available": bool(public_config.get("audio_available", False)),
            "config_epoch": public_config.get("config_epoch"),
            "last_search_at": (state or {}).get("last_search_at"),
            "key_status": public_config.get("key_status") or "not_connected",
            "config": {
                "auto_enabled": bool(public_config.get("auto_enabled", False)),
                "audio_recognition_enabled": bool(public_config.get("audio_recognition_enabled", False)),
                "audio_available": bool(public_config.get("audio_available", False)),
                "inheritance_effective": bool(public_config.get("inheritance_effective", False)),
                "inheritance_confirmed": True,
                "inheritance_status": public_config.get("inheritance_status"),
                "inheritance_key_available": bool(
                    public_config.get("inheritance_key_available", False)
                ),
                "global_user_key_configured": bool(public_config.get("global_user_key_configured", False)),
                "own_key_configured": bool(public_config.get("own_key_configured", False)),
                "app_key_configured": bool(public_config.get("app_key_configured", False)),
                "key_source": public_config.get("key_source") or "none",
                "acoustid_status": public_config.get("acoustid_status"),
            },
        },
    }


def _parse_refinement(body: dict) -> tuple[dict, bool]:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    allowed = {"title", "artist", "album", "unprotect", "resume"}
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр поиска.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    refinement: dict[str, str] = {}
    for key in ("title", "artist", "album"):
        if key in body and body[key] is not None:
            value = str(body[key]).strip()
            if value:
                if len(value) > 300:
                    raise ApiError(422, "invalid_change", "Слишком длинное значение поиска.")
                refinement[key] = value
    unprotect = bool(body.get("unprotect") or body.get("resume"))
    return refinement, unprotect


@router.post("/tracks/{track_id}/enrichment/search")
def search_track_enrichment(
    track_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    manager = _manager(request)
    now = _now(request)
    row, state, version = _track_and_state(conn, track_id)
    verdict = elig.evaluate(settings, row, state)
    if verdict.complete:
        _invalidate_stale_open_proposals(conn, settings, track_id, now)
        conn.commit()
        raise ApiError(
            409,
            "not_available",
            "Трек уже полностью заполнен. Поиск не требуется.",
        )
    config = manager.resolve_config(
        conn, settings, force_credentials=bool(manager.platform_managed())
    )
    if not config.manual_allowed:
        raise ApiError(
            409,
            "enrichment_disabled",
            "Поиск тегов и обложек отключён в настройках.",
        )
    refinement, _unprotect = _parse_refinement(body or {})
    if not refinement:
        existing = _open_proposal_row(conn, track_id)
        if existing is not None and str(existing["input_version"] or "") == version and str(
            existing["config_epoch"] or ""
        ) == config.config_epoch:
            proposal = proposal_payload(conn, settings, existing, version=version)
            if proposal is not None:
                return {
                    "state": "open",
                    "proposal": proposal,
                    "track": track_payload(row, settings, include_source=True),
                    "version": version,
                    "config_epoch": config.config_epoch,
                }
    # Explicit manual search clears previous unprotect/suppression decisions so
    # the user can reconsider deliberately cleared or unselected fields.
    protected_remove = set((state or {}).get("protected_fields") or [])
    suppressed_remove = {"tags", "cover"}
    store.update_state(
        conn,
        track_id,
        now,
        protected_remove=protected_remove,
        suppressed_remove=suppressed_remove,
        processing="queued",
    )
    state = elig.get_state(conn, track_id)
    version = elig.compute_version(row, state)
    _invalidate_stale_open_proposals(conn, settings, track_id, now)
    job = store.enqueue_job(
        conn,
        station_id=str(getattr(settings, "station_id", "") or "local"),
        track_id=track_id,
        input_version=version,
        kind="manual",
        priority=store.AUTO_PRIORITY_MANUAL,
        now=now,
        config_epoch=config.config_epoch,
        refinement=refinement,
    )
    conn.commit()
    manager.wake()
    return JSONResponse(
        {
            "state": "searching",
            "proposal": None,
            "track": track_payload(row, settings, include_source=True),
            "version": version,
            "config_epoch": config.config_epoch,
            "job_state": job.get("state"),
        },
        status_code=202,
    )


def _stale_extra(conn, settings, track_id: str):
    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None or int(row["pending_delete"] or 0):
        return {"track": None, "version": None, "proposal": None}
    state = elig.get_state(conn, track_id)
    version = elig.compute_version(row, state)
    proposal_row = _open_proposal_row(conn, track_id)
    proposal = proposal_payload(conn, settings, proposal_row, version=version) if proposal_row is not None else None
    return {
        "track": track_payload(row, settings, include_source=True),
        "version": version,
        "proposal": proposal,
    }


@router.post("/tracks/{track_id}/enrichment/apply")
def apply_track_enrichment(
    track_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    with service.track_lock(track_id):
        return _apply_track_enrichment_impl(
            track_id, request, body=body, conn=conn, session=session
        )


def _apply_track_enrichment_impl(
    track_id: str,
    request: Request,
    *,
    body: dict,
    conn: sqlite3.Connection,
    session: dict,
):
    settings = _settings(request)
    manager = _manager(request)
    now = _now(request)
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    idempotency_key = (
        request.headers.get("Idempotency-Key")
        or (body.get("idempotency_key") if isinstance(body.get("idempotency_key"), str) else None)
    )
    proposal_id = str(body.get("proposal_id") or "").strip()
    candidate_id = str(body.get("candidate_id") or "").strip()
    expected_version = str(
        body.get("expected_version") or body.get("version") or ""
    ).strip()
    actions = body.get("actions")
    if not proposal_id or not candidate_id or not expected_version or not isinstance(actions, dict):
        raise ApiError(422, "invalid_body", "Укажите вариант, обложку или теги и версию трека.")
    if idempotency_key:
        previous = store.decision_by_idempotency(conn, str(idempotency_key))
        if previous is not None:
            detail = _json_obj(previous["detail"])
            if (
                previous["action"] != "apply"
                or previous["track_id"] != track_id
                or previous["proposal_id"] != proposal_id
                or previous["candidate_id"] != candidate_id
            ):
                raise ApiError(409, "idempotency_conflict", "Ключ запроса уже использован.")
            row, state, version = _track_and_state(conn, track_id)
            return {
                "track": track_payload(row, settings, include_source=True),
                "proposal": None,
                "version": version,
                "applied": detail,
                "idempotent": True,
            }
    row, state, version = _track_and_state(conn, track_id)
    verdict = elig.evaluate(settings, row, state)
    proposal_row = conn.execute(
        "SELECT * FROM enrichment_proposals WHERE id = ? AND track_id = ?",
        (proposal_id, track_id),
    ).fetchone()
    if expected_version != version:
        if proposal_row is not None and proposal_row["state"] == "open":
            store.mark_proposal_stale(conn, settings, proposal_id, now, state="stale")
            conn.commit()
        raise ApiError(
            409,
            "stale_conflict",
            "Данные трека уже изменились. Обновите окно.",
            extra=_stale_extra(conn, settings, track_id),
        )
    if proposal_row is None or proposal_row["state"] != "open":
        raise ApiError(
            409,
            "proposal_stale",
            "Предложение уже изменилось. Обновите данные.",
            extra=_stale_extra(conn, settings, track_id),
        )
    if verdict.complete:
        store.mark_proposal_stale(conn, settings, proposal_id, now, state="stale")
        conn.commit()
        raise ApiError(
            409,
            "proposal_stale",
            "Трек уже заполнен. Предложение закрыто.",
            extra=_stale_extra(conn, settings, track_id),
        )
    if str(proposal_row["input_version"] or "") != version:
        store.mark_proposal_stale(conn, settings, proposal_id, now, state="stale")
        conn.commit()
        raise ApiError(
            409,
            "proposal_stale",
            "Трек изменился. Предложение закрыто.",
            extra=_stale_extra(conn, settings, track_id),
        )
    config = manager.resolve_config(
        conn, settings, force_credentials=bool(manager.platform_managed())
    )
    if (
        not config.manual_allowed
        or str(proposal_row["config_epoch"] or "") != config.config_epoch
    ):
        store.mark_proposal_stale(conn, settings, proposal_id, now, state="stale")
        conn.commit()
        raise ApiError(
            409,
            "proposal_stale",
            "Настройки поиска изменились. Повторите поиск.",
            extra=_stale_extra(conn, settings, track_id),
        )
    rejected_parts = set(_json_list(proposal_row["rejected_parts"]))
    candidate = conn.execute(
        "SELECT * FROM enrichment_candidates WHERE id = ? AND proposal_id = ? AND track_id = ?",
        (candidate_id, proposal_id, track_id),
    ).fetchone()
    if candidate is None:
        raise ApiError(404, "candidate_not_found", "Вариант не найден.")
    data = _json_obj(candidate["data"])
    changes = _json_obj(data.get("changes"))
    selected: dict = {}
    cover_requested = False
    tags_action = actions.get("tags")
    cover_action = actions.get("cover")
    if tags_action not in (None, False):
        if "tags" in rejected_parts:
            raise ApiError(422, "invalid_change", "Теги этого предложения отклонены.")
        if tags_action is True:
            requested_fields = [
                field
                for field, info in changes.items()
                if isinstance(info, dict) and info.get("missing")
            ]
        elif isinstance(tags_action, dict):
            fields = tags_action.get("fields")
            if not isinstance(fields, list):
                raise ApiError(422, "invalid_change", "Выберите поля тегов.")
            requested_fields = [str(field) for field in fields]
            values = tags_action.get("values")
            if values is not None:
                if not isinstance(values, dict):
                    raise ApiError(422, "invalid_change", "Некорректные значения тегов.")
                for field in requested_fields:
                    if field not in changes:
                        continue
                    if field in values:
                        expected_value = changes[field].get("to")
                        supplied = values[field]
                        if field == "year":
                            try:
                                equal = expected_value is not None and int(supplied) == int(expected_value)
                            except (TypeError, ValueError):
                                equal = False
                        else:
                            equal = str(supplied or "").strip() == str(expected_value or "").strip()
                        if not equal:
                            raise ApiError(
                                422,
                                "invalid_change",
                                "Значение не совпадает с найденным вариантом.",
                            )
        else:
            raise ApiError(422, "invalid_change", "Некорректный выбор тегов.")
        for field in requested_fields:
            if field not in ALLOWED_TAG_FIELDS:
                raise ApiError(422, "invalid_change", "Недопустимое поле тега.")
            info = changes.get(field)
            if not isinstance(info, dict):
                raise ApiError(422, "invalid_change", "Поле не предлагается этим вариантом.")
            value = info.get("to")
            if field in ("title", "artist", "album", "genre") and not str(value or "").strip():
                continue
            selected[field] = value
    if cover_action not in (None, False):
        if cover_action is not True:
            raise ApiError(422, "invalid_change", "Некорректный выбор обложки.")
        if "cover" in rejected_parts:
            raise ApiError(422, "invalid_change", "Обложка этого предложения отклонена.")
        cover_requested = True
        if not int(candidate["cover_available"] or 0) or not _staged_cover_exists(
            settings, candidate["cover_rel_path"]
        ):
            raise ApiError(409, "cover_unavailable", "Обложка варианта недоступна.")
    if not selected and not cover_requested:
        raise ApiError(409, "no_changes", "Нет изменений для применения.")
    scope = "all" if (selected and cover_requested) else ("tags" if selected else "cover")
    try:
        result = service.apply_changes(
            conn,
            settings,
            track_id,
            fields=selected,
            cover_rel_path=candidate["cover_rel_path"] if cover_requested else None,
            source="manual",
            expected_version=version,
            now=now,
            proposal_id=proposal_id,
            candidate_id=candidate_id,
            idempotency_key=str(idempotency_key) if idempotency_key else None,
            epoch_check=lambda: (
                manager.current_epoch(conn, settings) == config.config_epoch
                and config.manual_allowed
            ),
            proposal_scope=scope,
            last_release_mbid=candidate["release_mbid"],
        )
    except service.StaleConflict as exc:
        current_epoch = manager.current_epoch(conn, settings)
        proposal_after = conn.execute(
            "SELECT state FROM enrichment_proposals WHERE id = ?", (proposal_id,)
        ).fetchone()
        if proposal_after and proposal_after["state"] == "open" and (
            exc.code == "stale_conflict"
            or exc.reason in ("version_changed", "config_changed", "track_missing")
        ):
            store.mark_proposal_stale(conn, settings, proposal_id, now, state="stale")
            conn.commit()
        if exc.code == "stale_conflict" or exc.reason == "version_changed":
            raise ApiError(
                409,
                "stale_conflict",
                "Данные трека уже изменились. Обновите окно.",
                extra={**_stale_extra(conn, settings, track_id), "config_epoch": current_epoch},
            ) from exc
        raise ApiError(
            409,
            "proposal_stale",
            "Предложение уже изменилось. Обновите данные.",
            extra=_stale_extra(conn, settings, track_id),
        ) from exc
    # Persist explicit decisions for unselected top-level parts AND individual
    # tag fields so the same version is not auto-searched/filled again.
    proposal_actions = set(_json_list(proposal_row["actions"]))
    remaining_parts = set()
    if scope in ("tags", "cover") and len(proposal_actions) > 1:
        remaining = proposal_actions - ({scope} if scope in proposal_actions else set())
        remaining_parts.update(part for part in remaining if part in ("tags", "cover"))
    offered_fields = set(changes.keys())
    selected_fields = set(selected.keys())
    unselected_fields = sorted(offered_fields - selected_fields)
    residual = bool(remaining_parts or unselected_fields)
    if residual:
        row_after = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        protected_add = set(unselected_fields)
        if "tags" in remaining_parts:
            for field in ("title", "artist"):
                value = row_after[field]
                if value is None or str(value).strip() == "":
                    protected_add.add(field)
        store.update_state(
            conn,
            track_id,
            now,
            suppressed_add=remaining_parts,
            protected_add=protected_add,
            processing="rejected",
        )
        state_after = elig.get_state(conn, track_id)
        new_version = elig.compute_version(row_after, state_after)
        recorded_tags = False
        for part in sorted(remaining_parts):
            detail = {"unselected": True}
            if part == "tags":
                detail["fields"] = unselected_fields
                recorded_tags = True
            store.record_decision(
                conn,
                track_id=track_id,
                proposal_id=proposal_id,
                candidate_id=candidate_id,
                input_version=new_version,
                action="reject",
                scope=part,
                detail=detail,
                idempotency_key=None,
                now=now,
            )
        if unselected_fields and not recorded_tags:
            store.record_decision(
                conn,
                track_id=track_id,
                proposal_id=proposal_id,
                candidate_id=candidate_id,
                input_version=new_version,
                action="reject",
                scope="tags",
                detail={"unselected": True, "fields": unselected_fields},
                idempotency_key=None,
                now=now,
            )
        conn.commit()
    store.delete_staged_files(settings, proposal_id=proposal_id)
    updated = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    updated_state = elig.get_state(conn, track_id)
    new_version = elig.compute_version(updated, updated_state)
    return {
        "track": track_payload(updated, settings, include_source=True),
        "proposal": None,
        "version": new_version,
        "applied": {
            "fields": result["applied_fields"],
            "cover": bool(result["cover_relative"]),
            "scope": scope,
        },
    }


@router.post("/tracks/{track_id}/enrichment/reject")
def reject_track_enrichment(
    track_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    proposal_id = str(body.get("proposal_id") or "").strip()
    expected_version = str(
        body.get("expected_version") or body.get("version") or ""
    ).strip()
    scope = str(body.get("scope") or "all")
    if scope not in ("all", "tags", "cover"):
        raise ApiError(422, "invalid_scope", "Некорректная область отказа.")
    if not proposal_id or not expected_version:
        raise ApiError(422, "invalid_body", "Укажите предложение и версию трека.")
    row, state, version = _track_and_state(conn, track_id)
    proposal_row = conn.execute(
        "SELECT * FROM enrichment_proposals WHERE id = ? AND track_id = ?",
        (proposal_id, track_id),
    ).fetchone()
    if proposal_row is None or proposal_row["state"] != "open":
        raise ApiError(
            409,
            "proposal_stale",
            "Предложение уже изменилось. Обновите данные.",
            extra=_stale_extra(conn, settings, track_id),
        )
    if expected_version != version or str(proposal_row["input_version"] or "") != version:
        raise ApiError(
            409,
            "stale_conflict",
            "Данные трека уже изменились. Обновите окно.",
            extra=_stale_extra(conn, settings, track_id),
        )
    proposal_actions = set(_json_list(proposal_row["actions"]))
    rejected_parts = set(_json_list(proposal_row["rejected_parts"]))
    if scope == "all":
        rejected_parts.update({"tags", "cover"})
        remaining_actions: set[str] = set()
    else:
        rejected_parts.add(scope)
        remaining_actions = proposal_actions - rejected_parts
    stamp = to_iso(now)
    if scope == "cover" or scope == "all":
        paths = store.proposal_stage_paths(conn, proposal_id)
        conn.execute(
            "UPDATE enrichment_candidates SET cover_available = 0, cover_kind = NULL, "
            "cover_rel_path = NULL WHERE proposal_id = ?",
            (proposal_id,),
        )
    else:
        paths = []
    if not remaining_actions:
        conn.execute(
            "UPDATE enrichment_proposals SET state = 'rejected', rejected_parts = ?, "
            "actions = ?, updated_at = ?, decided_at = ? WHERE id = ?",
            (
                json.dumps(sorted(rejected_parts)),
                json.dumps(sorted(remaining_actions)),
                stamp,
                stamp,
                proposal_id,
            ),
        )
        store.update_state(
            conn,
            track_id,
            now,
            suppressed_add={"tags", "cover"} if scope == "all" else rejected_parts,
            processing="rejected",
        )
    else:
        conn.execute(
            "UPDATE enrichment_proposals SET rejected_parts = ?, actions = ?, updated_at = ? "
            "WHERE id = ?",
            (
                json.dumps(sorted(rejected_parts)),
                json.dumps(sorted(remaining_actions)),
                stamp,
                proposal_id,
            ),
        )
        store.update_state(
            conn,
            track_id,
            now,
            suppressed_add=rejected_parts,
            processing="proposal",
        )
    store.record_decision(
        conn,
        track_id=track_id,
        proposal_id=proposal_id,
        candidate_id=None,
        input_version=version,
        action="reject",
        scope=scope,
        detail={"scope": scope},
        idempotency_key=None,
        now=now,
    )
    new_version = elig.compute_version(row, elig.get_state(conn, track_id))
    if remaining_actions and new_version != version:
        conn.execute(
            "UPDATE enrichment_proposals SET input_version = ? WHERE id = ?",
            (new_version, proposal_id),
        )
    conn.commit()
    if paths:
        store.delete_staged_files(settings, rel_paths=paths)
    store.delete_staged_files(settings, proposal_id=proposal_id)
    updated_proposal = conn.execute(
        "SELECT * FROM enrichment_proposals WHERE id = ?", (proposal_id,)
    ).fetchone()
    proposal = (
        proposal_payload(conn, settings, updated_proposal, version=new_version)
        if updated_proposal is not None and updated_proposal["state"] == "open"
        else None
    )
    return {
        "track": track_payload(row, settings, include_source=True),
        "proposal": proposal,
        "version": new_version,
    }


@router.post("/tracks/{track_id}/enrichment/undo")
def undo_track_enrichment(
    track_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _track_and_state(conn, track_id)
    result = service.undo_auto(conn, settings, track_id, now)
    return {
        "track": track_payload(result["track"], settings, include_source=True),
        "proposal": None,
        "version": result["version"],
    }


@router.get("/tracks/{track_id}/enrichment/candidates/{candidate_id}/cover")
def candidate_cover(
    track_id: str,
    candidate_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = _settings(request)
    row = conn.execute(
        "SELECT c.cover_rel_path, p.state FROM enrichment_candidates c "
        "JOIN enrichment_proposals p ON p.id = c.proposal_id "
        "WHERE c.id = ? AND c.track_id = ? AND c.proposal_id = p.id AND p.track_id = ?",
        (candidate_id, track_id, track_id),
    ).fetchone()
    if row is None or row["state"] != "open":
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    rel_path = row["cover_rel_path"]
    if not rel_path:
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    root = store.staging_root(settings)
    path = root / str(rel_path)
    if not is_relative_to(path, root) or not path.is_file():
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=0, no-store"},
    )


@router.get("/enrichment/status")
def enrichment_status(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = _settings(request)
    manager = _manager(request)
    config = manager.public_config_view(conn, settings)
    valid_ids = sorted(valid_proposal_track_ids(conn, settings))
    if valid_ids:
        placeholders = ",".join("?" for _ in valid_ids)
        proposal_rows = conn.execute(
            "SELECT COUNT(*) AS c FROM enrichment_proposals "
            f"WHERE state = 'open' AND track_id IN ({placeholders})",
            valid_ids,
        ).fetchone()
        proposal_tracks = {"c": len(valid_ids)}
    else:
        proposal_rows = {"c": 0}
        proposal_tracks = {"c": 0}
    job_rows = conn.execute(
        "SELECT state, COUNT(*) AS c FROM enrichment_jobs GROUP BY state"
    ).fetchall()
    jobs = {str(row["state"]): int(row["c"]) for row in job_rows}
    last_row = conn.execute(
        "SELECT MAX(last_search_at) AS at FROM enrichment_state "
        "WHERE last_search_at IS NOT NULL AND last_search_at != ''"
    ).fetchone()
    epoch = str(config.get("config_epoch") or "")
    providers = manager.provider_status_snapshot(epoch)
    for provider in ("musicbrainz", "coverart"):
        providers.setdefault(
            provider,
            {
                "provider": provider,
                "epoch": epoch,
                "state": "idle",
                "code": None,
                "category": None,
                "updated_at": None,
                "last_success_at": None,
            },
        )
    if "acoustid" not in providers:
        if not config.get("audio_recognition_enabled"):
            state, code = "disabled", "audio_disabled"
        elif not config.get("app_key_configured"):
            state, code = "unavailable", "app_key_missing"
        elif config.get("key_status") in ("own", "inherited"):
            state, code = "idle", None
        elif not config.get("inherit_global") or not config.get("station_inherit_key"):
            state, code = "disabled", None
        else:
            state, code = "no_key", "user_key_required"
        providers["acoustid"] = {
            "provider": "acoustid",
            "epoch": epoch,
            "state": state,
            "code": code,
            "category": "config" if code else None,
            "updated_at": None,
            "last_success_at": None,
        }
    return {
        "proposals_open": int(proposal_rows["c"] or 0),
        "proposal_tracks_total": int(proposal_tracks["c"] or 0),
        "jobs": {
            "queued": jobs.get("queued", 0),
            "processing": jobs.get("processing", 0) + jobs.get("leased", 0) + jobs.get("staging", 0),
            "proposal": jobs.get("proposal", 0),
            "no_match": jobs.get("no_match", 0),
            "complete": jobs.get("complete", 0),
            "deferred": jobs.get("deferred", 0),
            "error": jobs.get("error", 0),
            "cancelled": jobs.get("cancelled", 0),
        },
        "last_search_at": last_row["at"] if last_row is not None else None,
        "audio_available": bool(config.get("audio_available", False)),
        "providers": providers,
        "config": config,
        "worker_running": bool(
            getattr(manager, "_thread", None) is not None
            and getattr(manager._thread, "is_alive", lambda: False)()
        ),
    }


# ---------------------------------------------------------------------------
# Local/standalone enrichment settings (platform mode is managed by gateway)
# ---------------------------------------------------------------------------


@router.get("/enrichment/settings")
def get_local_enrichment_settings(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = _settings(request)
    manager = _manager(request)
    return {"enrichment": manager.public_config_view(conn, settings)}


@router.put("/enrichment/settings")
def put_local_enrichment_settings(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    manager = _manager(request)
    now = _now(request)
    if manager.platform_managed():
        raise ApiError(
            409,
            "managed_by_platform",
            "Настройки станции изменяются через настройки платформы.",
        )
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    allowed = {
        "auto_enabled",
        "audio_recognition_enabled",
        "inherit_user_key",
        "acoustid_user_key",
        "user_key",
        "acoustid_user_key_action",
        "unprotect",
    }
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр настроек.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    updates: dict[str, str] = {}
    if "auto_enabled" in body:
        updates["enrichment_auto_enabled"] = "1" if bool(body["auto_enabled"]) else "0"
    if "audio_recognition_enabled" in body:
        updates["enrichment_audio_enabled"] = "1" if bool(body["audio_recognition_enabled"]) else "0"
    if "inherit_user_key" in body:
        updates["enrichment_inherit_key"] = "1" if bool(body["inherit_user_key"]) else "0"
    action = str(body.get("acoustid_user_key_action") or "").strip().lower()
    key_value = body.get("acoustid_user_key", body.get("user_key"))
    if action in ("delete", "clear", "remove", "inherit"):
        updates["enrichment_own_key_encrypted"] = ""
        if action == "inherit":
            updates["enrichment_inherit_key"] = "1"
    elif key_value is not None:
        text = str(key_value).strip()
        if not text:
            raise ApiError(
                422,
                "acoustid_key_missing",
                "Введите ключ AcoustID или очистите его явным действием.",
                {"acoustid_user_key": "Обязательное поле."},
            )
        if len(text) > 256:
            raise ApiError(422, "invalid_acoustid_key", "Ключ AcoustID слишком длинный.")
        from ..platform.crypto import encrypt_secret, load_platform_secret

        token = encrypt_secret(load_platform_secret(settings), text)
        updates["enrichment_own_key_encrypted"] = token
    if not updates:
        return {"enrichment": manager.public_config_view(conn, settings), "no_changes": True}
    with db.transaction(conn):
        for key, value in updates.items():
            db.set_setting(conn, key, value)
        manager.bump_local_epoch(conn, now)
    manager.wake()
    return {
        "ok": True,
        "enrichment": manager.resolve_config(conn, settings).public(),
    }
