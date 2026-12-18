"""Deploy-tool loader for the canonical backend SQLite snapshot helper.

Deploy scripts run without importing the FastAPI app, so load the pure-stdlib
module file directly from the same release checkout. This keeps one snapshot
implementation for gateway previews, backups, recovery and provisioning.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_CANONICAL = (
    Path(__file__).resolve().parents[1] / "backend" / "app" / "sqlite_snapshot.py"
)
_spec = importlib.util.spec_from_file_location("_vd_sqlite_snapshot", _CANONICAL)
if _spec is None or _spec.loader is None:
    raise ImportError(f"SQLite snapshot helper is unavailable: {_CANONICAL}")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
snapshot_connection = _module.snapshot_connection
