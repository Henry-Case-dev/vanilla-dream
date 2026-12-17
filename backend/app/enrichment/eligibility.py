"""Track completeness, provenance and conservative protection rules."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Settings
from ..util import is_relative_to


def _json_obj(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_list(raw: Any) -> list:
    if isinstance(raw, list):
        return list(raw)
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def get_state(conn: sqlite3.Connection, track_id: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT * FROM enrichment_state WHERE track_id = ?", (track_id,)
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    data = dict(row)
    data["provenance"] = _json_obj(data.get("provenance"))
    data["protected_fields"] = _json_list(data.get("protected_fields"))
    data["suppressed_parts"] = _json_list(data.get("suppressed_parts"))
    return data


def _effective_cover_ref(row) -> tuple[str | None, str | None]:
    custom = row["custom_cover_path"] if "custom_cover_path" in row.keys() else None
    extracted = row["cover_path"] if "cover_path" in row.keys() else None
    if custom:
        return "custom", str(custom)
    if extracted:
        return "file", str(extracted)
    return None, None


def cover_status(settings: Settings, row) -> str:
    """Return ``present``, ``absent`` or ``damaged`` for the effective cover.

    A referenced file that is missing, outside the cover directory, empty or
    not decodable as JPEG/PNG/WebP is ``damaged`` (never silently treated as a
    normal absence that background search may overwrite).
    """

    _kind, ref = _effective_cover_ref(row)
    if not ref:
        return "absent"
    try:
        candidate = settings.cover_dir / ref
        if not is_relative_to(candidate, settings.cover_dir):
            return "damaged"
        if not candidate.is_file():
            return "damaged"
        if candidate.stat().st_size <= 0:
            return "damaged"
        from PIL import Image

        with Image.open(candidate) as image:
            if image.format not in ("JPEG", "PNG", "WEBP"):
                return "damaged"
            image.verify()
    except Exception:  # noqa: BLE001 - unreadable cover means damaged, not absent
        return "damaged"
    return "present"


@dataclass
class Eligibility:
    complete: bool
    missing: list[str] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)
    actionable: list[str] = field(default_factory=list)
    damaged_cover: bool = False
    provenance: dict = field(default_factory=dict)
    protected_fields: list[str] = field(default_factory=list)
    suppressed_parts: list[str] = field(default_factory=list)
    title_fallback_missing: bool = False

    @property
    def missing_title(self) -> bool:
        return "title" in self.missing

    @property
    def missing_artist(self) -> bool:
        return "artist" in self.missing

    @property
    def missing_cover(self) -> bool:
        return "cover" in self.missing

    def as_dict(self) -> dict:
        return {
            "complete": self.complete,
            "missing": list(self.missing),
            "protected": list(self.protected),
            "actionable": list(self.actionable),
            "damaged_cover": self.damaged_cover,
        }


def compute_version(row, state: dict | None = None) -> str:
    """Deterministic input version covering file version and display inputs."""

    payload = {
        "sha256": str(row["sha256"] or ""),
        "path": str(row["path"] or ""),
        "title": row["title"],
        "artist": row["artist"],
        "album": row["album"],
        "genre": row["genre"],
        "year": row["year"],
        "duration": row["duration"],
        "cover_path": row["cover_path"],
        "custom_cover_path": row["custom_cover_path"],
        "provenance": sorted((state or {}).get("provenance", {}).items()),
        "protected": sorted((state or {}).get("protected_fields", [])),
        "suppressed": sorted((state or {}).get("suppressed_parts", [])),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def current_version(conn: sqlite3.Connection, track_id: str) -> str | None:
    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        return None
    return compute_version(row, get_state(conn, track_id))


def evaluate(settings: Settings, row, state: dict | None = None) -> Eligibility:
    """Classify effective completeness/protection for one track.

    Never writes anything; legacy rows without provenance treat any non-empty
    title conservatively as present. Only a proven filename fallback title is
    considered missing. Album/year/genre never trigger eligibility.
    """

    state = state if state is not None else {}
    provenance = dict(state.get("provenance") or {})
    protected_fields = set(state.get("protected_fields") or [])
    suppressed_parts = set(state.get("suppressed_parts") or [])

    title = str(row["title"] or "").strip()
    title_fallback_missing = (
        provenance.get("title") == "filename"
        and "title" not in protected_fields
        and title != ""
    )
    missing: list[str] = []
    protected: list[str] = []
    actionable: list[str] = []

    if not title or title_fallback_missing:
        missing.append("title")
        if "title" in protected_fields:
            protected.append("title")
        else:
            actionable.append("title")
    artist = str(row["artist"] or "").strip()
    if not artist:
        missing.append("artist")
        if "artist" in protected_fields:
            protected.append("artist")
        else:
            actionable.append("artist")

    cover = cover_status(settings, row)
    damaged = cover == "damaged"
    if cover != "present":
        missing.append("cover")
        if damaged:
            protected.append("cover")
        elif "cover" in protected_fields or "cover" in suppressed_parts:
            protected.append("cover")
        else:
            actionable.append("cover")

    complete = not missing
    return Eligibility(
        complete=complete,
        missing=missing,
        protected=protected,
        actionable=actionable,
        damaged_cover=damaged,
        provenance=provenance,
        protected_fields=sorted(protected_fields),
        suppressed_parts=sorted(suppressed_parts),
        title_fallback_missing=title_fallback_missing,
    )


def load_eligibility(conn: sqlite3.Connection, settings: Settings, row) -> Eligibility:
    return evaluate(settings, row, get_state(conn, str(row["id"])))


def cover_is_real(settings: Settings, row) -> bool:
    return cover_status(settings, row) == "present"
