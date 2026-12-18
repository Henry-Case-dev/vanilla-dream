"""Durable background enrichment worker (per-station, lease/cursor/backoff)."""

from __future__ import annotations

import io
import json
import logging
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .. import db, media
from ..config import Settings
from ..util import ApiError, to_iso
from . import matching, providers, service, store
from .eligibility import compute_version, evaluate, get_state
from .matching import TrackInfo
from .labels import (
    ALLOWED_TAG_FIELDS,
    ERROR_AUTH,
    ERROR_CONFIG,
    ERROR_PERMANENT,
    ERROR_TRANSIENT,
    MUSICBRAINZ_BASE,
    REASON_ORDER,
)
from .runtime import EnrichmentConfig, EnrichmentManager

LOGGER = logging.getLogger("vdradio.enrichment.worker")
BACKFILL_BATCH = 20
LEASE_SECONDS = 120.0
RECONCILE_PROPOSALS_BATCH = 25
DEFAULT_RETRY_CYCLE_SECONDS = 300.0


def _retry_cycle_seconds(manager: EnrichmentManager) -> float:
    try:
        value = float(
            getattr(
                manager.settings,
                "enrichment_retry_cycle_seconds",
                DEFAULT_RETRY_CYCLE_SECONDS,
            )
            or DEFAULT_RETRY_CYCLE_SECONDS
        )
    except (TypeError, ValueError):
        value = DEFAULT_RETRY_CYCLE_SECONDS
    return max(1.0, value)


class RateLimited(Exception):
    def __init__(self, wait_seconds: float):
        super().__init__(f"rate limit wait {wait_seconds}")
        self.wait_seconds = max(0.05, float(wait_seconds))


class ConfigChanged(Exception):
    pass


class JobRetired(Exception):
    """The job or its track disappeared/changed while external work ran."""


def _job_still_owned(
    conn: sqlite3.Connection, manager: EnrichmentManager, job_id: int
) -> bool:
    row = conn.execute(
        "SELECT state, lease_owner FROM enrichment_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    return bool(
        row is not None
        and str(row["state"]) in ("processing", "staging")
        and str(row["lease_owner"] or "") == manager.instance_id
    )


def _set_owned_job(
    conn: sqlite3.Connection,
    manager: EnrichmentManager,
    job_id: int,
    now: datetime,
    **kwargs,
) -> bool:
    changed = _set_job(
        conn,
        job_id,
        now,
        expect_owner=manager.instance_id,
        **kwargs,
    )
    return changed > 0


def _provider_error(
    code: str, category: str, provider: str, config_epoch: str
) -> providers.ProviderError:
    exc = providers.ProviderError(code, category)
    exc.provider = provider
    exc.config_epoch = config_epoch
    return exc


def _provider_call(
    manager: EnrichmentManager,
    config: EnrichmentConfig,
    provider: str,
    fn,
    *args,
    **kwargs,
):
    state = manager.provider_unavailable_state(provider, config.config_epoch)
    if state:
        raise _provider_error(
            str(state.get("code") or "provider_auth"),
            str(state.get("category") or ERROR_AUTH),
            provider,
            config.config_epoch,
        )
    try:
        result = fn(*args, **kwargs)
    except providers.ProviderError as exc:
        if not getattr(exc, "provider", None):
            exc.provider = provider
        if not getattr(exc, "config_epoch", None):
            exc.config_epoch = config.config_epoch
        manager.record_provider_error(
            provider, config.config_epoch, exc.code, exc.category
        )
        raise
    else:
        manager.record_provider_ok(provider, config.config_epoch)
        return result


def _assert_job_live(
    conn: sqlite3.Connection,
    manager: EnrichmentManager,
    settings: Settings,
    job_id: int,
    track_id: str,
    expected_version: str,
) -> None:
    job = conn.execute(
        "SELECT state, lease_owner FROM enrichment_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    if (
        job is None
        or str(job["state"]) not in ("processing", "staging")
        or str(job["lease_owner"] or "") != manager.instance_id
    ):
        raise JobRetired("job")
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise JobRetired("track_deleted")
    state = get_state(conn, track_id)
    if compute_version(row, state) != str(expected_version or ""):
        raise JobRetired("track_changed")


def fetch_credentials_cached(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    epoch: str,
    raw: dict,
    settings: Settings,
    *,
    force: bool = False,
) -> dict:
    if not force:
        cached = manager.cached_credentials(str(epoch), force=False)
        if cached is not None:
            return cached
    provisional = EnrichmentConfig(
        station_id=str(getattr(settings, "station_id", "") or "local"),
        config_epoch=str(epoch),
        platform_managed=True,
        raw=raw,
    )
    result = manager._fetch_remote_credentials(provisional)
    if not isinstance(result, dict):
        result = {"error": "invalid_response"}
    if "config_epoch" not in result and "error" not in result:
        result["config_epoch"] = str(epoch)
    if result.get("error"):
        # Never cache transient platform/credential errors indefinitely.
        manager.clear_credentials(str(epoch))
        return dict(result)
    manager.cache_credentials(str(epoch), result)
    return dict(result)


def _now_iso(now: datetime) -> str:
    return to_iso(now) or ""


def _add_seconds(now: datetime, seconds: float) -> str:
    return to_iso(now + timedelta(seconds=max(0.0, float(seconds)))) or ""


def _set_job(
    conn: sqlite3.Connection,
    job_id: int,
    now: datetime,
    *,
    state: str,
    error_code: str | None = None,
    error_class: str | None = None,
    next_run_at: str | None = None,
    attempts: int | None = None,
    config_epoch: str | None = None,
    finished: bool = False,
    expect_owner: str | None = None,
    expect_states: tuple[str, ...] | None = None,
) -> int:
    stamp = _now_iso(now)
    assignments = [
        "state = ?",
        "lease_owner = NULL",
        "lease_expires_at = NULL",
        "updated_at = ?",
    ]
    values: list = [state, stamp]
    if error_code is not None:
        assignments.append("error_code = ?")
        values.append(error_code)
    if error_class is not None or error_code is not None:
        assignments.append("error_class = ?")
        values.append(error_class)
    if next_run_at is not None:
        assignments.append("next_run_at = ?")
        values.append(next_run_at)
    if attempts is not None:
        assignments.append("attempts = ?")
        values.append(attempts)
    if config_epoch is not None:
        assignments.append("config_epoch = ?")
        values.append(config_epoch)
    if finished:
        assignments.append("finished_at = ?")
        values.append(stamp)
    elif state in ("queued", "leased", "processing", "staging"):
        assignments.append("finished_at = NULL")
    where = "id = ?"
    where_values: list = [job_id]
    if expect_owner is not None:
        where += " AND lease_owner = ? AND state IN ('processing', 'staging')"
        where_values.append(str(expect_owner))
    elif expect_states:
        where += " AND state IN (" + ",".join("?" for _ in expect_states) + ")"
        where_values.extend(expect_states)
    cursor = conn.execute(
        f"UPDATE enrichment_jobs SET {', '.join(assignments)} WHERE {where}",
        (*values, *where_values),
    )
    return int(cursor.rowcount or 0)


def _finish_track_state(
    conn: sqlite3.Connection,
    track_id: str,
    now: datetime,
    processing: str,
    *,
    error: str | None = None,
    error_class: str | None = None,
) -> None:
    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        return
    try:
        store.update_state(
            conn,
            track_id,
            now,
            processing=processing,
            last_error=error if error is not None else "",
            error_class=(error_class or "") if error is not None else "",
            last_search_at=_now_iso(now),
        )
    except sqlite3.Error:
        pass


def _schedule_provider_failure(
    conn: sqlite3.Connection,
    manager: EnrichmentManager,
    job,
    now: datetime,
    exc: ProviderError,
    *,
    code: str | None = None,
    error_class: str | None = None,
    provider: str | None = None,
    config_epoch: str | None = None,
) -> None:
    error_code = code or exc.code
    category = error_class or exc.category
    job_id = int(job["id"])
    provider_name = provider or getattr(exc, "provider", None)
    epoch = (
        config_epoch
        or getattr(exc, "config_epoch", None)
        or str(job["config_epoch"] or "")
    )
    if category in (ERROR_AUTH, ERROR_CONFIG) and provider_name:
        manager.mark_provider_unavailable(
            str(provider_name), str(epoch), error_code, category
        )
    if category == ERROR_AUTH:
        _finish_track_state(conn, str(job["track_id"]), now, "deferred", error=error_code, error_class=category)
        _set_job(
            conn,
            job_id,
            now,
            state="deferred",
            error_code=error_code,
            error_class=category,
            next_run_at="",
            finished=True,
        )
        return
    if category == ERROR_CONFIG:
        _finish_track_state(conn, str(job["track_id"]), now, "deferred", error=error_code, error_class=category)
        _set_job(
            conn,
            job_id,
            now,
            state="deferred",
            error_code=error_code,
            error_class=category,
            next_run_at="",
            finished=True,
        )
        return
    if category == ERROR_PERMANENT:
        _finish_track_state(conn, str(job["track_id"]), now, "error", error=error_code, error_class=category)
        _set_job(
            conn,
            job_id,
            now,
            state="error",
            error_code=error_code,
            error_class=category,
            next_run_at="",
            finished=True,
        )
        return
    attempts_before = int(job["attempts"] or 0)
    attempts = attempts_before + 1
    max_attempts = int(job["max_attempts"] or 3)
    if exc.retry_after is not None:
        delay = max(1.0, float(exc.retry_after))
    else:
        jitter = (int(job_id) * 37) % 5
        delay = min(300.0, 5.0 * (2 ** min(attempts_before, 6)) + jitter)
    if attempts >= max_attempts:
        # Transient provider outage/rate-limit: keep the diagnosis but start a
        # new bounded delayed retry cycle instead of parking the job forever.
        # Cooldown is conservative (default 300s), respects a larger
        # Retry-After, never retries before due and resets attempts so every
        # cycle is bounded. Auth/config/permanent failures stay terminal until
        # config/settings change or explicit repair.
        cooldown = _retry_cycle_seconds(manager)
        if exc.retry_after is not None:
            cooldown = max(cooldown, max(1.0, float(exc.retry_after)))
        _finish_track_state(
            conn,
            str(job["track_id"]),
            now,
            "deferred",
            error=error_code,
            error_class=ERROR_TRANSIENT,
        )
        _set_job(
            conn,
            job_id,
            now,
            state="deferred",
            error_code=error_code,
            error_class=ERROR_TRANSIENT,
            next_run_at=_add_seconds(now, cooldown),
            attempts=0,
            finished=False,
        )
    else:
        _set_job(
            conn,
            job_id,
            now,
            state="queued",
            error_code=error_code,
            error_class=ERROR_TRANSIENT,
            next_run_at=_add_seconds(now, delay),
            attempts=attempts,
        )


def _ensure_epoch(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    settings: Settings,
    config: EnrichmentConfig,
    *,
    kind: str = "auto",
) -> None:
    if manager.current_epoch(conn, settings) != config.config_epoch:
        raise ConfigChanged()
    if manager.platform_managed():
        _revalidate_config(manager, conn, settings, config, kind)
        if manager.current_epoch(conn, settings) != config.config_epoch:
            raise ConfigChanged()


def _revalidate_config(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    settings: Settings,
    config: EnrichmentConfig,
    kind: str,
) -> None:
    if not manager.platform_managed():
        return
    try:
        resolved = manager.resolve_config(conn, settings, force_credentials=True)
    except Exception as exc:  # noqa: BLE001 - config recheck failure is transient
        raise _provider_error(
            "credentials_unavailable", ERROR_TRANSIENT, "platform", config.config_epoch
        ) from exc
    if resolved.credentials_error == "config_changed":
        raise ConfigChanged()
    if resolved.credentials_error in ("unavailable", "invalid_response"):
        raise _provider_error(
            "credentials_unavailable", ERROR_TRANSIENT, "platform", config.config_epoch
        )
    if (
        resolved.config_epoch != config.config_epoch
        or resolved.auto_enabled != config.auto_enabled
        or resolved.manual_allowed != config.manual_allowed
        or resolved.audio_recognition_enabled != config.audio_recognition_enabled
        or resolved.app_key != config.app_key
        or resolved.user_key != config.user_key
        or resolved.key_source != config.key_source
    ):
        raise ConfigChanged()
    if kind == "manual":
        if not resolved.manual_allowed:
            raise ConfigChanged()
    elif not resolved.auto_enabled:
        raise ConfigChanged()


def _rate_gate(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    settings: Settings,
    config: EnrichmentConfig,
    provider: str,
    *,
    kind: str = "auto",
) -> None:
    _ensure_epoch(manager, conn, settings, config, kind=kind)
    if provider == "acoustid" and (
        not config.audio_recognition_enabled
        or not config.app_key
        or not config.user_key
    ):
        raise ConfigChanged()
    wait = manager.rate_limiter.wait_seconds(provider)
    if wait > 0:
        if wait <= 2.5:
            time.sleep(wait)
            _ensure_epoch(manager, conn, settings, config, kind=kind)
            wait = manager.rate_limiter.wait_seconds(provider)
        if wait > 0:
            raise RateLimited(wait)
    if config.platform_managed:
        base = str(getattr(settings, "platform_base_url", "") or "").rstrip("/")
        token = str(getattr(settings, "platform_internal_token", "") or "")
        station_id = str(getattr(settings, "station_id", "") or "")
        if base and token and station_id:
            import urllib.request

            body = json.dumps({"station_id": station_id, "provider": provider}).encode("utf-8")

            def _permit() -> dict:
                request = urllib.request.Request(
                    f"{base}/api/internal/platform/enrichment/permit",
                    data=body,
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "X-VD-Platform-Token": token,
                        "X-VD-Station-Id": station_id,
                    },
                )
                try:
                    with urllib.request.urlopen(request, timeout=5.0) as response:
                        parsed = json.loads(response.read(65536).decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    raise providers.ProviderError(
                        "provider_unavailable", ERROR_TRANSIENT
                    ) from exc
                return parsed if isinstance(parsed, dict) else {}

            parsed = _permit()
            try:
                remote_wait = float(parsed.get("wait_seconds") or 0.0)
            except (TypeError, ValueError):
                remote_wait = 0.0
            if remote_wait > 0:
                if remote_wait <= 2.5:
                    time.sleep(remote_wait)
                    _ensure_epoch(manager, conn, settings, config, kind=kind)
                    parsed = _permit()
                    try:
                        remote_wait = float(parsed.get("wait_seconds") or 0.0)
                    except (TypeError, ValueError):
                        remote_wait = 0.0
                if remote_wait > 0:
                    raise RateLimited(remote_wait)

def _needs_mb_details(recording: dict) -> bool:
    if not str(recording.get("title") or "").strip() or not str(recording.get("artist") or "").strip():
        return True
    releases = [rel for rel in (recording.get("releases") or []) if isinstance(rel, dict)]
    if not releases:
        return True
    for rel in releases:
        if rel.get("placeholder"):
            return True
        if not str(rel.get("title") or "").strip():
            return True
        if not str(rel.get("release_mbid") or rel.get("id") or "").strip():
            return True
        if not str(rel.get("release_group_mbid") or "").strip():
            return True
    return False


def _identifiers(settings: Settings, row) -> dict:
    result = {"isrcs": [], "recording_mbid": "", "release_mbid": ""}
    try:
        path = media.resolve_track_path(settings, row)
        if not path.is_file():
            return result
        import mutagen

        audio = mutagen.File(str(path))
        if audio is None:
            return result
        tags = getattr(audio, "tags", None)
        if tags is None:
            return result
        isrcs: list[str] = []
        recording_mbid = ""
        release_mbid = ""

        def consume(name: str, value) -> None:
            nonlocal recording_mbid, release_mbid
            low = str(name or "").lower()
            if isinstance(value, bytes):
                try:
                    value = value.decode("utf-8", "ignore")
                except Exception:  # noqa: BLE001
                    return
            text = str(value or "").strip()
            if not text:
                return
            if "isrc" in low or low == "tsrc":
                isrcs.append(text)
            elif "musicbrainz" in low and "releasetrack" not in low and (
                "trackid" in low or "recordingid" in low
            ):
                recording_mbid = recording_mbid or text
            elif "musicbrainz" in low and (
                "albumid" in low or "releaseid" in low
            ) and "releasegroup" not in low:
                release_mbid = release_mbid or text

        keys = getattr(tags, "keys", lambda: [])()
        for key in list(keys):
            try:
                value = tags.get(key)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(value, list) and value:
                value = value[0]
            if hasattr(value, "text"):
                text_values = getattr(value, "text")
                if isinstance(text_values, list) and text_values:
                    value = text_values[0]
                else:
                    value = text_values
            elif hasattr(value, "url"):
                value = getattr(value, "url")
            consume(key, value)
    except Exception:  # noqa: BLE001 - identifier extraction is best effort
        return result
    result["isrcs"] = [x for x in dict.fromkeys(isrcs) if x][:3]
    return result


def _recordings_from_release(payload: dict) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    release = providers._normalize_release(payload)
    recordings: list[dict] = []
    for medium in payload.get("media") or []:
        if not isinstance(medium, dict):
            continue
        for track in medium.get("tracks") or []:
            if not isinstance(track, dict):
                continue
            rec = track.get("recording")
            if not isinstance(rec, dict):
                continue
            parsed = providers.parse_mb_recording(rec)
            parsed.setdefault("releases", []).append(release)
            parsed["releases"] = [release]
            if not parsed.get("title"):
                parsed["title"] = str(track.get("title") or "")
            recordings.append(parsed)
    return recordings


def _local_release_cover(
    settings: Settings,
    conn: sqlite3.Connection,
    track_id: str,
    release_mbid: str,
) -> bytes | None:
    if not release_mbid:
        return None
    try:
        rows = conn.execute(
            "SELECT track_id, last_release_mbid FROM enrichment_state "
            "WHERE last_release_mbid = ? AND track_id <> ? LIMIT 5",
            (release_mbid, track_id),
        ).fetchall()
    except sqlite3.Error:
        return None
    for state_row in rows:
        other = conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0",
            (state_row["track_id"],),
        ).fetchone()
        if other is None:
            continue
        path = media.effective_cover_path(settings, other)
        if path is None or path.stat().st_size > providers.MAX_COVER_BYTES:
            continue
        try:
            return path.read_bytes()
        except OSError:
            continue
    return None


def _cleanup_staged(settings: Settings, rel_paths: list[str], proposal_id: str | None = None) -> None:
    if rel_paths:
        store.delete_staged_files(settings, rel_paths=list(dict.fromkeys(rel_paths)))
    if proposal_id:
        store.delete_staged_files(settings, proposal_id=proposal_id)


def _reconcile_proposals(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    epoch: str,
) -> int:
    rows = conn.execute(
        "SELECT * FROM enrichment_proposals WHERE state = 'open' ORDER BY created_at ASC LIMIT ?",
        (RECONCILE_PROPOSALS_BATCH,),
    ).fetchall()
    changed = 0
    for proposal in rows:
        track_id = str(proposal["track_id"])
        track = conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
        ).fetchone()
        stale_reason = None
        if track is None:
            stale_reason = "deleted"
        elif str(proposal["config_epoch"] or "") != str(epoch):
            stale_reason = "config_changed"
        else:
            state = get_state(conn, track_id)
            if compute_version(track, state) != str(proposal["input_version"] or ""):
                stale_reason = "version_changed"
            else:
                verdict = evaluate(settings, track, state)
                if verdict.complete:
                    stale_reason = "became_complete"
        if stale_reason:
            store.mark_proposal_stale(conn, settings, str(proposal["id"]), now, state="stale")
            changed += 1
    return changed


def _backfill_batch(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    config: EnrichmentConfig,
) -> int:
    if not config.auto_enabled:
        return 0
    try:
        cursor = int(db.get_setting(conn, "_enrichment_cursor_rowid", "0") or 0)
    except ValueError:
        cursor = 0
    rows = conn.execute(
        "SELECT rowid AS _vd_rowid, * FROM tracks WHERE pending_delete = 0 AND rowid > ? "
        "ORDER BY rowid ASC LIMIT ?",
        (cursor, BACKFILL_BATCH),
    ).fetchall()
    enqueued = 0
    if rows:
        for row in rows:
            track_id = str(row["id"])
            state = get_state(conn, track_id)
            verdict = evaluate(settings, row, state)
            if verdict.complete or not verdict.actionable:
                continue
            if state and state.get("processing") in (
                "no_match",
                "rejected",
                "proposal",
                "error",
                "complete",
                "deferred",
            ):
                continue
            version = compute_version(row, state)
            existing = conn.execute(
                "SELECT state FROM enrichment_jobs WHERE track_id = ? AND input_version = ?",
                (track_id, version),
            ).fetchone()
            if existing is not None:
                continue
            store.on_track_saved(
                conn,
                settings,
                track_id,
                now,
                kind="backfill",
                priority=store.AUTO_PRIORITY_BACKFILL,
                config_epoch=config.config_epoch,
            )
            enqueued += 1
        last_rowid = int(rows[-1]["_vd_rowid"])
        db.set_setting(conn, "_enrichment_cursor_rowid", str(last_rowid))
    else:
        last_reconcile = db.get_setting(conn, "_enrichment_last_reconcile", "")
        interval = float(getattr(settings, "enrichment_reconcile_seconds", 60.0) or 60.0)
        reset = False
        if not last_reconcile:
            reset = True
        else:
            from ..util import parse_iso

            parsed = parse_iso(last_reconcile)
            if parsed is None or (now - parsed).total_seconds() >= interval:
                reset = True
        if reset:
            db.set_setting(conn, "_enrichment_cursor_rowid", "0")
            db.set_setting(conn, "_enrichment_last_reconcile", _now_iso(now))
    return enqueued


def worker_tick(manager: EnrichmentManager, *, limit: int = 1) -> bool:
    settings = manager.settings
    handled = False
    conn = db.open_db(settings)
    try:
        now = manager.clock.now()
        store.recover_leases(conn, now, manager.instance_id)
        epoch = manager.current_epoch(conn, settings)
        last_epoch = db.get_setting(conn, "_enrichment_last_epoch", "")
        if last_epoch != epoch:
            store.invalidate_config_epoch(conn, settings, now, epoch)
            db.set_setting(conn, "_enrichment_last_epoch", epoch)
            conn.commit()
        _reconcile_proposals(manager, conn, settings, now, epoch)
        store.cleanup_staging(settings, now, conn=conn)
        conn.commit()
        try:
            config = manager.resolve_config(conn, settings)
        except Exception:  # noqa: BLE001 - config resolution must not stop cleanup
            config = EnrichmentConfig(config_epoch=epoch)
        if config.platform_managed and not config.credentials_error:
            # Platform recovered: resume work deferred only by missing
            # credentials without waiting for a config-epoch change.
            conn.execute(
                "UPDATE enrichment_jobs SET state = 'queued', next_run_at = NULL, "
                "error_code = NULL, error_class = NULL, config_epoch = ?, updated_at = ? "
                "WHERE state IN ('queued', 'deferred') "
                "AND error_code = 'credentials_unavailable'",
                (config.config_epoch, _now_iso(now)),
            )
            conn.execute(
                "UPDATE enrichment_state SET processing = 'queued', updated_at = ? "
                "WHERE processing = 'deferred' AND track_id IN ("
                "SELECT track_id FROM enrichment_jobs WHERE state = 'queued')",
                (_now_iso(now),),
            )
        _backfill_batch(manager, conn, settings, now, config)
        conn.commit()
    finally:
        conn.close()

    for _ in range(max(1, limit)):
        job_processed = _claim_and_process(manager)
        handled = handled or job_processed
        if not job_processed:
            break
    return handled


def _select_job(conn: sqlite3.Connection, now: datetime):
    stamp = _now_iso(now)
    return conn.execute(
        "SELECT * FROM enrichment_jobs WHERE state = 'queued' "
        "AND (next_run_at IS NULL OR next_run_at = '' OR next_run_at <= ?) "
        "UNION ALL "
        "SELECT * FROM enrichment_jobs WHERE state = 'deferred' "
        "AND next_run_at IS NOT NULL AND next_run_at != '' AND next_run_at <= ? "
        "ORDER BY priority DESC, id ASC LIMIT 1",
        (stamp, stamp),
    ).fetchone()


def _claim_and_process(manager: EnrichmentManager) -> bool:
    settings = manager.settings
    conn = db.open_db(settings)
    try:
        now = manager.clock.now()
        job = _select_job(conn, now)
        if job is None:
            return False
        stamp = _now_iso(now)
        lease = _add_seconds(now, LEASE_SECONDS)
        cursor = conn.execute(
            "UPDATE enrichment_jobs SET state = 'processing', lease_owner = ?, "
            "lease_expires_at = ?, started_at = COALESCE(started_at, ?), updated_at = ? "
            "WHERE id = ? AND state IN ('queued', 'deferred')",
            (manager.instance_id, lease, stamp, stamp, job["id"]),
        )
        if cursor.rowcount == 0:
            conn.rollback()
            return False
        conn.commit()
        claimed = conn.execute(
            "SELECT * FROM enrichment_jobs WHERE id = ?", (job["id"],)
        ).fetchone()
        job_id = int(claimed["id"])
        try:
            _process_job(manager, conn, settings, claimed, now)
        except ConfigChanged:
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            if _job_still_owned(conn, manager, job_id):
                current_epoch = manager.current_epoch(conn, settings)
                _set_owned_job(
                    conn, manager, job_id, now,
                    state="queued", config_epoch=current_epoch,
                )
                conn.commit()
        except JobRetired as exc:
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            # Optimistic cancellation: never touch a job re-leased/reassigned
            # to another worker or already closed.
            if _job_still_owned(conn, manager, job_id):
                _set_owned_job(
                    conn, manager, job_id, now,
                    state="cancelled", error_code=str(exc), finished=True,
                )
                conn.commit()
        except RateLimited as exc:
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            if _job_still_owned(conn, manager, job_id):
                _set_owned_job(
                    conn, manager, job_id, now,
                    state="queued", next_run_at=_add_seconds(now, exc.wait_seconds),
                )
                conn.commit()
        except providers.ProviderError as exc:
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            if _job_still_owned(conn, manager, job_id):
                _schedule_provider_failure(
                    conn,
                    manager,
                    claimed,
                    now,
                    exc,
                    provider=getattr(exc, "provider", None),
                    config_epoch=(
                        getattr(exc, "config_epoch", None)
                        or getattr(manager, "_current_job_epoch", None)
                    ),
                )
                conn.commit()
        except ApiError as exc:
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            if _job_still_owned(conn, manager, job_id):
                code = exc.code or "enrichment_error"
                category = ERROR_TRANSIENT if exc.status_code == 507 else ERROR_PERMANENT
                _finish_track_state(
                    conn, str(claimed["track_id"]), now,
                    "error" if category == ERROR_PERMANENT else "deferred",
                    error=code, error_class=category,
                )
                _set_owned_job(
                    conn,
                    manager,
                    job_id,
                    now,
                    state="error" if category == ERROR_PERMANENT else "deferred",
                    error_code=code,
                    error_class=category,
                    next_run_at="" if category == ERROR_PERMANENT else _add_seconds(now, 60),
                    finished=True,
                )
                conn.commit()
        except sqlite3.Error:
            LOGGER.warning("enrichment job failed with sqlite error", exc_info=False)
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            if _job_still_owned(conn, manager, job_id):
                _set_owned_job(
                    conn, manager, job_id, now,
                    state="queued", next_run_at=_add_seconds(now, 10),
                )
                conn.commit()
        except Exception as exc:  # noqa: BLE001 - never leave a job processing forever
            LOGGER.error(
                "enrichment job failed unexpectedly: %s", type(exc).__name__
            )
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            _cleanup_staged(
                settings,
                list(getattr(manager, "_current_staged_paths", []) or []),
                getattr(manager, "_current_proposal_id", None),
            )
            if _job_still_owned(conn, manager, job_id):
                failure = providers.ProviderError("worker_error", ERROR_TRANSIENT)
                failure.provider = None
                failure.config_epoch = getattr(manager, "_current_job_epoch", "")
                _schedule_provider_failure(
                    conn, manager, claimed, now, failure,
                    provider=None,
                    config_epoch=failure.config_epoch,
                )
                conn.commit()
        return True
    finally:
        conn.close()


def _process_job(
    manager: EnrichmentManager,
    conn: sqlite3.Connection,
    settings: Settings,
    job,
    now: datetime,
) -> None:
    job_id = int(job["id"])
    track_id = str(job["track_id"])
    staged_paths: list[str] = []
    proposal_id = "ep_" + uuid.uuid4().hex
    manager._current_staged_paths = staged_paths
    manager._current_proposal_id = proposal_id
    config = manager.resolve_config(
        conn, settings, force_credentials=bool(manager.platform_managed())
    )
    manager._current_job_epoch = config.config_epoch
    if config.platform_managed and config.credentials_error == "config_changed":
        raise ConfigChanged()
    if config.platform_managed and config.credentials_error in ("unavailable", "invalid_response"):
        failure = providers.ProviderError("credentials_unavailable", ERROR_TRANSIENT)
        failure.provider = None
        failure.config_epoch = config.config_epoch
        _schedule_provider_failure(
            conn,
            manager,
            job,
            now,
            failure,
            provider=None,
            config_epoch=config.config_epoch,
        )
        conn.commit()
        return
    if job["config_epoch"] and str(job["config_epoch"]) != config.config_epoch:
        _set_job(
            conn, job_id, now, state="queued", config_epoch=config.config_epoch
        )
        conn.commit()
        return
    if not job["config_epoch"]:
        _set_job(conn, job_id, now, state="processing", config_epoch=config.config_epoch)
    # Re-write lease owner/state after setting epoch (set_job clears lease, so
    # keep the job claimed for this pass with a short re-lease).
    stamp = _now_iso(now)
    conn.execute(
        "UPDATE enrichment_jobs SET state = 'processing', lease_owner = ?, "
        "lease_expires_at = ?, config_epoch = ?, updated_at = ? WHERE id = ?",
        (manager.instance_id, _add_seconds(now, LEASE_SECONDS), config.config_epoch, stamp, job_id),
    )
    conn.commit()

    kind = str(job["kind"] or "auto")
    if kind == "manual":
        if not config.manual_allowed:
            _finish_track_state(conn, track_id, now, "deferred", error="auto_disabled", error_class=ERROR_CONFIG)
            _set_job(
                conn, job_id, now, state="deferred", error_code="auto_disabled",
                error_class=ERROR_CONFIG, next_run_at="", finished=True,
            )
            conn.commit()
            return
    else:
        if not config.auto_enabled:
            _finish_track_state(conn, track_id, now, "deferred", error="auto_disabled", error_class=ERROR_CONFIG)
            _set_job(
                conn, job_id, now, state="deferred", error_code="auto_disabled",
                error_class=ERROR_CONFIG, next_run_at="", finished=True,
            )
            conn.commit()
            return

    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        _set_job(conn, job_id, now, state="cancelled", error_code="track_not_found", finished=True)
        conn.commit()
        return
    state = get_state(conn, track_id)
    current_version = compute_version(row, state)
    if current_version != str(job["input_version"] or ""):
        _set_job(conn, job_id, now, state="cancelled", error_code="track_changed", finished=True)
        conn.commit()
        return
    verdict = evaluate(settings, row, state)
    if verdict.complete:
        _finish_track_state(conn, track_id, now, "complete")
        _set_job(conn, job_id, now, state="complete", finished=True)
        store.invalidate_track_work(conn, settings, track_id, now, proposal_state="stale", cancel_active=False)
        conn.commit()
        return
    if not verdict.actionable and kind != "manual":
        _finish_track_state(conn, track_id, now, "no_match")
        _set_job(conn, job_id, now, state="complete", finished=True)
        conn.commit()
        return
    try:
        refinement = json.loads(job["search_refinement"] or "{}")
    except (TypeError, ValueError):
        refinement = {}
    if not isinstance(refinement, dict):
        refinement = {}
    refinement = {
        key: str(refinement.get(key) or "").strip()
        for key in ("title", "artist", "album")
        if str(refinement.get(key) or "").strip()
    }

    identifiers = _identifiers(settings, row)
    title_missing = bool(
        (verdict.title_fallback_missing or "title" in verdict.missing)
        and not refinement.get("title")
    )
    search_title = refinement.get("title") or str(row["title"] or "").strip()
    search_artist = refinement.get("artist") or str(row["artist"] or "").strip()
    search_album = refinement.get("album") or str(row["album"] or "").strip()
    track_info = TrackInfo(
        title=search_title,
        artist=search_artist,
        album=search_album,
        genre=str(row["genre"] or ""),
        year=row["year"],
        duration=row["duration"],
        missing=set(verdict.missing),
        protected=set(verdict.protected),
        isrcs=list(identifiers.get("isrcs") or []),
        recording_mbid=str(identifiers.get("recording_mbid") or ""),
        release_mbid=str(identifiers.get("release_mbid") or ""),
        title_missing=title_missing,
    )
    client = providers.ProviderClient(
        settings,
        transport=manager.transport,
        app_key=config.app_key,
        user_key=config.user_key,
        key_source=config.key_source,
    )
    recordings: list[dict] = []
    mb_state = manager.provider_unavailable_state("musicbrainz", config.config_epoch)
    if mb_state:
        raise _provider_error(
            str(mb_state.get("code") or "provider_auth"),
            str(mb_state.get("category") or ERROR_AUTH),
            "musicbrainz",
            config.config_epoch,
        )
    _rate_gate(manager, conn, settings, config, "musicbrainz", kind=kind)
    if track_info.recording_mbid:
        rec = _provider_call(
            manager, config, "musicbrainz", client.lookup_recording, track_info.recording_mbid
        )
        if rec:
            recordings.append(rec)
    if not recordings and track_info.isrcs:
        for isrc in track_info.isrcs[:2]:
            _rate_gate(manager, conn, settings, config, "musicbrainz", kind=kind)
            recordings.extend(
                _provider_call(
                    manager, config, "musicbrainz", client.lookup_isrc, isrc
                )
            )
            if recordings:
                break
    if not recordings and track_info.release_mbid:
        _rate_gate(manager, conn, settings, config, "musicbrainz", kind=kind)
        release_payload = _provider_call(
            manager, config, "musicbrainz", client.lookup_release, track_info.release_mbid
        )
        if release_payload:
            recordings.extend(_recordings_from_release(release_payload))
    if not recordings:
        if search_title or (search_artist and search_album):
            _rate_gate(manager, conn, settings, config, "musicbrainz", kind=kind)
            recordings = _provider_call(
                manager,
                config,
                "musicbrainz",
                client.search_recordings,
                title=search_title,
                artist=search_artist,
                album=search_album,
                limit=5,
            )
    _ensure_epoch(manager, conn, settings, config, kind=kind)
    match_result = matching.match(track_info, recordings)

    fingerprint_used = False
    fingerprint_error: str | None = None
    fingerprint_error_class: str | None = None
    fingerprint_error_exc: providers.ProviderError | None = None
    fp_recordings: list[dict] = []
    fp_duration: float | None = None
    # Fingerprint only helps establish/refine the recording; release-only
    # ambiguity (e.g. multiple editions) is not resolved by Chromaprint.
    need_fp = not match_result.recording_confirmed
    if need_fp and config.audio_recognition_enabled:
        unavailable = manager.provider_unavailable_state("acoustid", config.config_epoch)
        if unavailable:
            fingerprint_error = str(unavailable.get("code") or "provider_auth")
            fingerprint_error_class = str(unavailable.get("category") or ERROR_AUTH)
        elif not config.app_key:
            fingerprint_error = "app_key_missing"
            fingerprint_error_class = ERROR_CONFIG
            manager.mark_provider_unavailable(
                "acoustid", config.config_epoch, fingerprint_error, ERROR_CONFIG
            )
        elif not config.user_key:
            fingerprint_error = "user_key_required"
            fingerprint_error_class = ERROR_AUTH
            manager.mark_provider_unavailable(
                "acoustid", config.config_epoch, fingerprint_error, ERROR_AUTH
            )
        else:
            runner = manager.fpcalc_runner
            binary = providers.fpcalc_binary(settings)
            if runner is None and not binary:
                fingerprint_error = "fpcalc_unavailable"
                fingerprint_error_class = ERROR_CONFIG
                manager.mark_provider_unavailable(
                    "acoustid", config.config_epoch, fingerprint_error, ERROR_CONFIG
                )
            else:
                try:
                    audio_path = media.resolve_track_path(settings, row)
                    if not audio_path.is_file():
                        raise providers.ProviderError("fpcalc_failed", ERROR_PERMANENT)
                    _rate_gate(manager, conn, settings, config, "acoustid", kind=kind)
                    _ensure_epoch(manager, conn, settings, config, kind=kind)
                    slot = manager.fingerprint_slot or providers.fingerprint_slot
                    with slot(settings):
                        if runner is not None:
                            try:
                                result = runner(audio_path, binary)
                            except TypeError:
                                result = runner(audio_path)
                        else:
                            result = providers.run_fpcalc_default(audio_path, binary)
                    if isinstance(result, dict):
                        fingerprint = str(result.get("fingerprint") or "")
                        duration_value = float(result.get("duration") or 0.0)
                    else:
                        fingerprint = str(result[0] or "")
                        duration_value = float(result[1] or 0.0)
                    if not fingerprint:
                        raise providers.ProviderError("fpcalc_failed", ERROR_PERMANENT)
                    # fpcalc may run for up to FPCALC_TIMEOUT seconds. Re-check
                    # the effective config/epoch (platform force-revalidates
                    # credentials) immediately before spending the AcoustID
                    # request so a disabled/revoked key, global auto, station
                    # opt-out or new config epoch never triggers a lookup.
                    _ensure_epoch(manager, conn, settings, config, kind=kind)
                    fp_recordings = _provider_call(
                        manager,
                        config,
                        "acoustid",
                        client.lookup_fingerprint,
                        fingerprint,
                        duration_value,
                    )
                    fingerprint_used = True
                    fp_duration = duration_value
                except RateLimited:
                    raise
                except providers.ProviderError as exc:
                    if getattr(exc, "provider", None) in ("musicbrainz", "platform"):
                        raise
                    fingerprint_error = exc.code
                    fingerprint_error_class = exc.category
                    fingerprint_error_exc = exc
                    if exc.code in ("provider_auth", "user_key_required", "invalid_key") or exc.category == ERROR_AUTH:
                        fingerprint_error_class = ERROR_AUTH
                        manager.mark_provider_unavailable(
                            "acoustid", config.config_epoch, exc.code, ERROR_AUTH
                        )
                    elif exc.code in ("fpcalc_unavailable", "app_key_missing") or exc.category == ERROR_CONFIG:
                        fingerprint_error_class = ERROR_CONFIG
                        manager.mark_provider_unavailable(
                            "acoustid", config.config_epoch, exc.code, ERROR_CONFIG
                        )
                    elif exc.code != "fpcalc_failed":
                        manager.record_provider_error(
                            "acoustid", config.config_epoch, exc.code, exc.category
                        )
    if fp_recordings:
        by_id = {
            str(item.get("recording_mbid") or ""): item
            for item in recordings
            if str(item.get("recording_mbid") or "")
        }
        enriched_fp: list[dict] = []
        for rec in list(fp_recordings):
            if not isinstance(rec, dict):
                continue
            updated = dict(rec)
            rid = str(updated.get("recording_mbid") or "")
            existing = by_id.get(rid)
            try:
                fp_value = float(updated.get("score"))
            except (TypeError, ValueError):
                fp_value = 0.0
            details = None
            if existing is not None and not _needs_mb_details(existing):
                details = existing
            if details is None and rid and (existing is not None or fp_value >= 0.85):
                _rate_gate(manager, conn, settings, config, "musicbrainz", kind=kind)
                details = _provider_call(
                    manager, config, "musicbrainz", client.lookup_recording, rid
                )
            if details:
                merged = dict(updated)
                merged.update(
                    {
                        key: value
                        for key, value in details.items()
                        if key not in ("score", "fingerprint")
                        and value not in (None, "", [])
                    }
                )
                merged["score"] = updated.get("score")
                merged["fingerprint"] = True
                updated = merged
                if existing is not None:
                    detailed_existing = {**existing, **{k: v for k, v in details.items() if v not in (None, "", [])}}
                    detailed_existing["fingerprint"] = True
                    for index, item in enumerate(recordings):
                        if str(item.get("recording_mbid") or "") == rid:
                            recordings[index] = detailed_existing
                            break
                    by_id[rid] = detailed_existing
                else:
                    if fp_value >= 0.85:
                        recordings.append(updated)
                        if rid:
                            by_id[rid] = updated
            enriched_fp.append(updated)
        fp_recordings = enriched_fp
        match_result = matching.match(
            track_info,
            recordings,
            fingerprint_recordings=fp_recordings,
            fingerprint_score=None,
            fingerprint_duration=fp_duration,
        )
    _ensure_epoch(manager, conn, settings, config, kind=kind)

    # If fingerprint was required config/auth/transient and text produced no
    # confirmed recording or plausible candidate, defer without touching data.
    _assert_job_live(conn, manager, settings, job_id, track_id, current_version)
    if (
        fingerprint_error
        and match_result.outcome == "none"
        and fingerprint_error_class in (ERROR_CONFIG, ERROR_AUTH, ERROR_TRANSIENT)
    ):
        exc = fingerprint_error_exc or providers.ProviderError(
            fingerprint_error,
            fingerprint_error_class or ERROR_CONFIG,
        )
        if fingerprint_error_class == ERROR_TRANSIENT:
            # transient retry with bounded attempts/back-off (preserve
            # provider Retry-After when available)
            _schedule_provider_failure(
                conn, manager, job, now, exc,
                provider="acoustid", config_epoch=config.config_epoch,
            )
        else:
            _finish_track_state(conn, track_id, now, "deferred", error=fingerprint_error, error_class=fingerprint_error_class)
            _set_job(conn, job_id, now, state="deferred", error_code=fingerprint_error,
                     error_class=fingerprint_error_class, next_run_at="",
                     config_epoch=config.config_epoch, finished=True)
        conn.commit()
        return

    _assert_job_live(conn, manager, settings, job_id, track_id, current_version)
    cover_offer_allowed = (
        "cover" in verdict.missing
        and (
            "cover" not in verdict.protected
            or (kind == "manual" and ("cover" not in verdict.suppressed_parts))
        )
    )
    # Background auto/proposal never targets deliberately cleared/protected cover.
    if kind != "manual" and ("cover" in verdict.protected):
        cover_offer_allowed = False
    cover_transient_error = False
    cover_provider_error: providers.ProviderError | None = None
    enriched: list[dict] = []
    candidates_raw = list(match_result.candidates or [])[:5]
    for index, candidate in enumerate(candidates_raw):
        offered = _offered_for(row, verdict, candidate, kind)
        cover_available = False
        cover_rel = None
        cover_kind = candidate.cover_kind
        if cover_offer_allowed and (candidate.release_mbid or candidate.release_group_mbid):
            if candidate.release_group_only and not candidate.cover_available:
                pass
            else:
                rel = f"{proposal_id}/{index}-{uuid.uuid4().hex[:8]}.jpg"
                try:
                    raw_bytes = None
                    cover_state = manager.provider_unavailable_state(
                        "coverart", config.config_epoch
                    )
                    if cover_state:
                        cover_provider_error = _provider_error(
                            str(cover_state.get("code") or "provider_auth"),
                            str(cover_state.get("category") or ERROR_AUTH),
                            "coverart",
                            config.config_epoch,
                        )
                    elif candidate.release_group_only:
                        _rate_gate(manager, conn, settings, config, "coverart", kind=kind)
                        raw_bytes = _provider_call(
                            manager,
                            config,
                            "coverart",
                            client.fetch_cover,
                            "release-group",
                            candidate.release_group_mbid or "",
                        )
                    elif candidate.release_mbid:
                        _rate_gate(manager, conn, settings, config, "coverart", kind=kind)
                        raw_bytes = _provider_call(
                            manager,
                            config,
                            "coverart",
                            client.fetch_cover,
                            "release",
                            candidate.release_mbid,
                        )
                    if raw_bytes is None and candidate.release_mbid:
                        local_bytes = _local_release_cover(
                            settings, conn, track_id, candidate.release_mbid
                        )
                        if local_bytes is not None:
                            raw_bytes = local_bytes
                            cover_kind = "local"
                    if raw_bytes:
                        _ensure_epoch(manager, conn, settings, config, kind=kind)
                        providers.stage_cover_bytes(settings, raw_bytes, rel)
                        staged_paths.append(rel)
                        cover_available = True
                        cover_rel = rel
                        if cover_kind is None:
                            cover_kind = "release"
                    else:
                        cover_kind = None
                except RateLimited:
                    _cleanup_staged(settings, staged_paths, proposal_id)
                    raise
                except providers.ProviderError as exc:
                    if getattr(exc, "provider", None) == "platform":
                        raise
                    if exc.category == ERROR_TRANSIENT:
                        cover_transient_error = True
                        cover_kind = None
                    elif exc.category in (ERROR_AUTH, ERROR_CONFIG):
                        manager.mark_provider_unavailable(
                            "coverart", config.config_epoch, exc.code, exc.category
                        )
                        cover_provider_error = exc
                        cover_kind = None
                    else:
                        cover_kind = None
                except ApiError as exc:
                    _cleanup_staged(settings, staged_paths, proposal_id)
                    if exc.status_code == 507:
                        _finish_track_state(conn, track_id, now, "deferred", error="disk_full", error_class=ERROR_TRANSIENT)
                        _set_job(
                            conn, job_id, now, state="deferred", error_code="disk_full",
                            error_class=ERROR_TRANSIENT, next_run_at=_add_seconds(now, 60),
                            finished=True,
                        )
                        conn.commit()
                        return
                    raise
        if not offered and not cover_available:
            if cover_rel:
                staged_paths.remove(cover_rel)
                store.delete_staged_files(settings, rel_paths=[cover_rel])
            continue
        enriched.append(
            {
                "id": None,
                "candidate": candidate,
                "changes": offered,
                "cover_rel_path": cover_rel,
                "cover_available": cover_available,
                "cover_kind": cover_kind if cover_available else None,
                "conflicts": sorted(set(candidate.conflicts)),
                "reasons": sorted(set(candidate.reasons)),
                "title": candidate.title,
                "artist": candidate.artist,
                "album": candidate.album,
                "genre": candidate.genre,
                "year": candidate.year,
                "duration": candidate.duration,
                "version_label": candidate.version_label,
                "release_title": candidate.release_title,
                "release_year": candidate.release_year,
                "recording_mbid": candidate.recording_mbid,
                "release_mbid": candidate.release_mbid,
                "release_group_mbid": candidate.release_group_mbid,
            }
        )
        if len(enriched) >= 5:
            break

    # Release-group front art is offered only as a separate, non-automatic
    # candidate when the specific release cover is unavailable.
    if cover_offer_allowed and not cover_provider_error:
        seen_groups = {
            str(item.get("release_group_mbid") or "")
            for item in enriched
            if item.get("cover_kind") == "release_group"
        }
        for item in list(enriched):
            if len(enriched) >= 5:
                break
            cand = item["candidate"]
            if item["cover_available"] or not cand.release_group_mbid or not cand.release_mbid:
                continue
            group_id = str(cand.release_group_mbid)
            if group_id in seen_groups:
                continue
            rel = f"{proposal_id}/rg-{uuid.uuid4().hex[:8]}.jpg"
            try:
                _rate_gate(manager, conn, settings, config, "coverart", kind=kind)
                raw_bytes = _provider_call(
                    manager,
                    config,
                    "coverart",
                    client.fetch_cover,
                    "release-group",
                    group_id,
                )
                if not raw_bytes:
                    continue
                _ensure_epoch(manager, conn, settings, config, kind=kind)
                providers.stage_cover_bytes(settings, raw_bytes, rel)
                staged_paths.append(rel)
                seen_groups.add(group_id)
                group_candidate = matching.CandidateMatch(
                    recording_mbid=cand.recording_mbid,
                    release_mbid=None,
                    release_group_mbid=group_id,
                    title=cand.title,
                    artist=cand.artist,
                    album=cand.album,
                    genre=cand.genre,
                    year=cand.year,
                    duration=cand.duration,
                    version_label=cand.version_label,
                    release_title=cand.release_title,
                    release_year=cand.release_year,
                    conflicts=set(cand.conflicts) | {"multiple_editions"},
                    reasons=set(cand.reasons) | {"multiple_editions"},
                    release_confirmed=False,
                    release_group_only=True,
                    recording_confirmed=False,
                )
                enriched.append(
                    {
                        "id": None,
                        "candidate": group_candidate,
                        "changes": {},
                        "cover_rel_path": rel,
                        "cover_available": True,
                        "cover_kind": "release_group",
                        "conflicts": sorted(group_candidate.conflicts),
                        "reasons": sorted(group_candidate.reasons),
                        "title": group_candidate.title,
                        "artist": group_candidate.artist,
                        "album": group_candidate.album,
                        "genre": group_candidate.genre,
                        "year": group_candidate.year,
                        "duration": group_candidate.duration,
                        "version_label": group_candidate.version_label,
                        "release_title": group_candidate.release_title,
                        "release_year": group_candidate.release_year,
                        "recording_mbid": group_candidate.recording_mbid,
                        "release_mbid": None,
                        "release_group_mbid": group_id,
                    }
                )
            except RateLimited:
                _cleanup_staged(settings, staged_paths, proposal_id)
                raise
            except providers.ProviderError as exc:
                if getattr(exc, "provider", None) == "platform":
                    raise
                if exc.category == ERROR_TRANSIENT:
                    cover_transient_error = True
                elif exc.category in (ERROR_AUTH, ERROR_CONFIG):
                    manager.mark_provider_unavailable(
                        "coverart", config.config_epoch, exc.code, exc.category
                    )
                    cover_provider_error = exc
                continue
            except ApiError:
                _cleanup_staged(settings, staged_paths, proposal_id)
                raise

    # Cover fetches are also long network operations: re-check config/epoch
    # after the last CAA request before staging leftovers, provider failures
    # or automatic/proposal decisions.
    if cover_offer_allowed:
        _ensure_epoch(manager, conn, settings, config, kind=kind)

    if (
        cover_offer_allowed
        and cover_provider_error is not None
        and not any(item["cover_available"] for item in enriched)
    ):
        _cleanup_staged(settings, staged_paths, proposal_id)
        _schedule_provider_failure(
            conn,
            manager,
            job,
            now,
            cover_provider_error,
            provider="coverart",
            config_epoch=config.config_epoch,
        )
        conn.commit()
        return

    if cover_offer_allowed and cover_transient_error and not any(
        item["cover_available"] for item in enriched
    ):
        # Retry cover staging later instead of applying only half the result.
        _cleanup_staged(settings, staged_paths, proposal_id)
        _schedule_provider_failure(
            conn,
            manager,
            job,
            now,
            providers.ProviderError("provider_unavailable", ERROR_TRANSIENT),
        )
        conn.commit()
        return

    auto_allowed = (
        not refinement
        and match_result.recording_confirmed
        and not (match_result.conflicts & {"version_mismatch", "artist_mismatch", "duration_mismatch"})
    )
    auto_fields: dict = {}
    auto_cover = None
    auto_release_mbid = None
    if auto_allowed:
        missing_tags_trigger = verdict.missing_title or verdict.missing_artist
        allowed_fields: set[str] = set()
        if missing_tags_trigger:
            if verdict.missing_title:
                allowed_fields.add("title")
            if verdict.missing_artist:
                allowed_fields.add("artist")
            if match_result.release_confirmed and not (match_result.conflicts & {"multiple_editions", "version_mismatch"}):
                for optional in ("album", "genre", "year"):
                    if row[optional] in (None, "") and optional not in verdict.protected_fields:
                        allowed_fields.add(optional)
            allowed_fields -= set(verdict.protected_fields)
        for item in enriched:
            if item["cover_rel_path"] and item["candidate"].release_group_only:
                continue
            for field in list(allowed_fields):
                if field in auto_fields:
                    continue
                change = (item["changes"] or {}).get(field)
                if not change or not change.get("missing"):
                    continue
                if field == "title" and str(change.get("to") or "").strip() == "":
                    continue
                if field in ("title", "artist", "album", "genre") and not str(change.get("to") or "").strip():
                    continue
                auto_fields[field] = change.get("to")
        if (
            cover_offer_allowed
            and match_result.release_confirmed
            and not (match_result.conflicts & {"multiple_editions", "version_mismatch", "artist_mismatch", "duration_mismatch"})
        ):
            confirmed_cover_items = [
                item for item in enriched
                if item["cover_available"]
                and item["candidate"].release_confirmed
                and not item["candidate"].release_group_only
                and item["cover_kind"] in ("release", "local")
                and not item["conflicts"]
            ]
            release_ids = {
                str(item.get("release_mbid") or "")
                for item in confirmed_cover_items
                if item.get("release_mbid")
            }
            if len(confirmed_cover_items) == 1 or len(release_ids) == 1:
                chosen = confirmed_cover_items[0]
                auto_cover = chosen["cover_rel_path"]
                auto_release_mbid = chosen.get("release_mbid")

    _assert_job_live(conn, manager, settings, job_id, track_id, current_version)
    if auto_fields or auto_cover:
        epoch_check = lambda: (
            manager.current_epoch(conn, settings) == config.config_epoch
        )
        try:
            result = service.apply_changes(
                conn,
                settings,
                track_id,
                fields=auto_fields,
                cover_rel_path=auto_cover,
                source="auto",
                expected_version=current_version,
                now=now,
                proposal_id=None,
                candidate_id=None,
                epoch_check=epoch_check,
                last_release_mbid=auto_release_mbid,
            )
        except service.StaleConflict:
            _cleanup_staged(settings, staged_paths, proposal_id)
            _set_job(conn, job_id, now, state="cancelled", error_code="track_changed", finished=True)
            conn.commit()
            return
        except ApiError as exc:
            _cleanup_staged(settings, staged_paths, proposal_id)
            if exc.status_code == 507:
                _finish_track_state(conn, track_id, now, "deferred", error=exc.code, error_class=ERROR_TRANSIENT)
                _set_job(
                    conn, job_id, now, state="deferred", error_code=exc.code,
                    error_class=ERROR_TRANSIENT, next_run_at=_add_seconds(now, 60), finished=True,
                )
            else:
                _finish_track_state(conn, track_id, now, "error", error=exc.code, error_class=ERROR_PERMANENT)
                _set_job(
                    conn, job_id, now, state="error", error_code=exc.code,
                    error_class=ERROR_PERMANENT, finished=True,
                )
            conn.commit()
            return
        # Auto applied: clean staging paths not needed by a remaining proposal.
        new_row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        new_state = get_state(conn, track_id)
        new_verdict = evaluate(settings, new_row, new_state)
        new_version = compute_version(new_row, new_state)
        # Rebuild remaining proposal offers against the updated row.
        remaining: list[dict] = []
        new_cover_allowed = "cover" in new_verdict.missing and "cover" not in new_verdict.protected
        for item in enriched:
            candidate = item["candidate"]
            changes = _offered_for(new_row, new_verdict, candidate, kind)
            cover_avail = bool(item["cover_rel_path"] and new_cover_allowed and item["cover_rel_path"] not in (
                [auto_cover] if auto_cover else []
            ))
            # A cover used for auto promotion was already moved/removed.
            if item["cover_rel_path"] == auto_cover:
                cover_avail = False
            if not changes and not cover_avail:
                if item["cover_rel_path"] and item["cover_rel_path"] in staged_paths:
                    staged_paths.remove(item["cover_rel_path"])
                    store.delete_staged_files(settings, rel_paths=[item["cover_rel_path"]])
                continue
            remaining.append({**item, "changes": changes, "cover_available": cover_avail,
                              "cover_kind": item["cover_kind"] if cover_avail else None})
        if remaining and (new_verdict.actionable or any(r["cover_available"] for r in remaining) or any(r["changes"] for r in remaining)):
            reasons = set(match_result.reasons)
            conflicts = set(match_result.conflicts)
            actions = set()
            for item in remaining:
                if item["changes"]:
                    actions.add("tags")
                if item["cover_available"]:
                    actions.add("cover")
                reasons.update(item["reasons"])
                conflicts.update(item["conflicts"])
            if len({r["recording_mbid"] for r in remaining if r["recording_mbid"]}) > 1 or len({
                r["release_mbid"] for r in remaining if r["release_mbid"]
            }) > 1:
                reasons.add("multiple_editions")
                conflicts.add("multiple_editions")
            if actions:
                _assert_job_live(conn, manager, settings, job_id, track_id, current_version)
                source_label = _source_label(match_result, fingerprint_used, any(r["cover_available"] for r in remaining))
                release_url = _release_url(remaining)
                proposal_id = store.create_proposal(
                    conn,
                    track_id=track_id,
                    input_version=new_version,
                    config_epoch=config.config_epoch,
                    reasons=sorted(reasons, key=_reason_sort),
                    source_label=source_label,
                    release_url=release_url,
                    actions=sorted(actions, key=lambda x: (x != "tags", x != "cover")),
                    conflicts=sorted(conflicts),
                    candidates=[_candidate_db_dict(item) for item in remaining],
                    now=now,
                    proposal_id=proposal_id,
                )
                _finish_track_state(conn, track_id, now, "proposal")
                _set_job(conn, job_id, now, state="proposal", finished=True)
                conn.commit()
                return
        _cleanup_staged(settings, staged_paths, proposal_id)
        if new_verdict.complete:
            _finish_track_state(conn, track_id, now, "complete")
            _set_job(conn, job_id, now, state="complete", finished=True)
        else:
            _finish_track_state(conn, track_id, now, "no_match")
            _set_job(conn, job_id, now, state="no_match", finished=True)
        conn.commit()
        return

    # No auto changes: create proposal from actionable candidates, otherwise no_match.
    actionable: list[dict] = []
    for item in enriched:
        if item["changes"] or item["cover_available"]:
            actionable.append(item)
    if actionable:
        _assert_job_live(conn, manager, settings, job_id, track_id, current_version)
        reasons = set(match_result.reasons)
        conflicts = set(match_result.conflicts)
        actions = set()
        for item in actionable:
            if item["changes"]:
                actions.add("tags")
            if item["cover_available"]:
                actions.add("cover")
            reasons.update(item["reasons"])
            conflicts.update(item["conflicts"])
        if len(actionable) > 1:
            reasons.add("multiple_editions")
            conflicts.add("multiple_editions")
        source_label = _source_label(
            match_result, fingerprint_used, any(item["cover_available"] for item in actionable)
        )
        release_url = _release_url(actionable)
        # Candidate reasons should use labels later; codes stored here while
        # internal matching lives in matching module.
        store.create_proposal(
            conn,
            track_id=track_id,
            input_version=current_version,
            config_epoch=config.config_epoch,
            reasons=sorted(reasons, key=_reason_sort),
            source_label=source_label,
            release_url=release_url,
            actions=sorted(actions, key=lambda x: (x != "tags", x != "cover")),
            conflicts=sorted(conflicts),
            candidates=[_candidate_db_dict(item) for item in actionable],
            now=now,
            proposal_id=proposal_id,
        )
        _finish_track_state(conn, track_id, now, "proposal")
        _set_job(conn, job_id, now, state="proposal", finished=True)
    else:
        _cleanup_staged(settings, staged_paths, proposal_id)
        _finish_track_state(conn, track_id, now, "no_match")
        _set_job(conn, job_id, now, state="no_match", finished=True)
    conn.commit()


def _offered_for(row, verdict, candidate, kind: str) -> dict:
    offered = matching.offered_changes(row, candidate)
    if verdict.title_fallback_missing and str(candidate.title or "").strip():
        offered["title"] = {
            "from": row["title"],
            "to": str(candidate.title).strip(),
            "missing": True,
            "kind": "missing",
        }
    essential_missing = bool(
        verdict.missing_title or verdict.missing_artist or verdict.title_fallback_missing
    )
    for field in ("album", "genre", "year"):
        if field in offered and not essential_missing and offered[field].get("missing"):
            offered.pop(field, None)
    protected_tags = set(verdict.protected_fields)
    if "tags" in verdict.suppressed_parts and kind != "manual":
        protected_tags.update(ALLOWED_TAG_FIELDS)
    for field in list(offered):
        if field in protected_tags:
            offered.pop(field, None)
    if candidate.release_group_only:
        offered = {}
    return offered


def _reason_sort(code: str) -> tuple:
    order = {code: index for index, code in enumerate(REASON_ORDER)}
    return (order.get(code, 99), code)


def _source_label(match_result, fingerprint_used: bool, cover_used: bool) -> str:
    parts = ["MusicBrainz"]
    if fingerprint_used:
        parts.insert(0, "AcoustID")
    if cover_used:
        parts.append("Cover Art Archive")
    return " · ".join(parts)


def _release_url(candidates: list[dict]) -> str | None:
    release_ids = [str(item.get("release_mbid") or "") for item in candidates if item.get("release_mbid")]
    unique = list(dict.fromkeys(release_ids))
    if len(unique) == 1:
        return f"https://musicbrainz.org/release/{unique[0]}"
    rec_ids = [
        str(item.get("recording_mbid") or "")
        for item in candidates
        if item.get("recording_mbid")
    ]
    unique_rec = list(dict.fromkeys(rec_ids))
    if len(unique_rec) == 1:
        return f"https://musicbrainz.org/recording/{unique_rec[0]}"
    return None


def _candidate_db_dict(item: dict) -> dict:
    candidate = item["candidate"]
    return {
        "title": item.get("title"),
        "artist": item.get("artist"),
        "album": item.get("album"),
        "genre": item.get("genre"),
        "year": item.get("year"),
        "duration": item.get("duration"),
        "version_label": item.get("version_label"),
        "release_title": item.get("release_title"),
        "release_year": item.get("release_year"),
        "recording_mbid": item.get("recording_mbid"),
        "release_mbid": item.get("release_mbid"),
        "release_group_mbid": item.get("release_group_mbid"),
        "cover_rel_path": item.get("cover_rel_path"),
        "cover_kind": item.get("cover_kind"),
        "cover_available": bool(item.get("cover_available")),
        "changes": item.get("changes") or {},
        "conflicts": list(item.get("conflicts") or []),
        "reasons": list(item.get("reasons") or []),
        "release_confirmed": bool(candidate.release_confirmed),
        "release_group_only": bool(candidate.release_group_only),
        "recording_confirmed": bool(candidate.recording_confirmed),
    }
