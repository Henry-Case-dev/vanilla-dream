"""Read-only status of shared platform and per-station services."""

from __future__ import annotations

from . import db


def _unit_status(inspector, unit: str) -> str:
    try:
        if hasattr(inspector, "unit_active"):
            result = inspector.unit_active(unit)
        else:
            result = inspector(unit)
    except Exception:  # noqa: BLE001 - status probe must not break the page
        return "unknown"
    if isinstance(result, bool):
        return "active" if result else "inactive"
    value = str(result or "").strip().lower()
    if value in {"active", "activating", "deactivating", "inactive", "failed", "unknown"}:
        return value
    return "unknown"


def services_payload(settings, inspector) -> dict:
    conn = db.open_db(settings)
    try:
        rows = conn.execute(
            "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
            "ORDER BY order_index ASC, created_at ASC, id ASC"
        ).fetchall()
    finally:
        conn.close()
    icecast_unit = getattr(settings, "icecast_unit", "vanilla-dream-radio-icecast.service")
    platform_unit = getattr(settings, "platform_unit", "vanilla-dream-radio-api.service")
    icecast_status = _unit_status(inspector, icecast_unit)
    services = [
        {
            "id": "gateway",
            "label": "Управляющий API",
            "unit": platform_unit,
            "status": "active",
            "state": "active",
            "state_label": "Работает",
            "unit_status": _unit_status(inspector, platform_unit),
            "detail": "Gateway обслуживает текущие запросы.",
        },
        {
            "id": "icecast",
            "label": "Icecast",
            "unit": icecast_unit,
            "status": icecast_status,
            "state": icecast_status,
            "state_label": {
                "active": "Работает",
                "inactive": "Остановлена",
                "failed": "Ошибка",
            }.get(icecast_status, "Неизвестно"),
            "scope": "shared",
        },
    ]
    stations = []
    for row in rows:
        station_unit = f"vanilla-dream-radio-station@{row['id']}.service"
        engine_unit = f"vanilla-dream-radio-liquidsoap@{row['id']}.service"
        stations.append(
            {
                "id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                "desired_state": row["desired_state"],
                "observed_state": row["observed_state"],
                "backend": {
                    "unit": station_unit,
                    "status": _unit_status(inspector, station_unit),
                },
                "engine": {
                    "unit": engine_unit,
                    "status": _unit_status(inspector, engine_unit),
                },
            }
        )
    return {
        "services": services,
        "stations": stations,
        "station_count": len(stations),
    }
