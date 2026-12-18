"""Conservative recording/release matching for media enrichment.

The matcher is deterministic and never treats a raw search score, filename or
first result as proof. Recording and release evidence are evaluated separately;
semantic version words are preserved in Unicode-aware normalization.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .labels import ALLOWED_TAG_FIELDS

# Multi-word/phrase markers first, then single tokens. Canonical names are kept
# in the version signature so different editions never collapse together.
_VERSION_PHRASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("sped", "up"), "sped_up"),
    (("speed", "up"), "sped_up"),
    (("slowed", "reverb"), "slowed"),
    (("slowed", "and", "reverb"), "slowed"),
    (("slowed", "+", "reverb"), "slowed"),
    (("radio", "edit"), "radio_edit"),
    (("radio", "version"), "radio_edit"),
    (("radio", "mix"), "radio_edit"),
    (("радио", "версия"), "radio_edit"),
    (("радио", "редакция"), "radio_edit"),
    (("extended", "mix"), "extended"),
    (("extended", "version"), "extended"),
    (("original", "mix"), "original_mix"),
    (("club", "mix"), "club_mix"),
    (("dub", "mix"), "dub_mix"),
    (("instrumental", "version"), "instrumental"),
    (("acoustic", "version"), "acoustic"),
    (("акустическая", "версия"), "acoustic"),
    (("акустическая", "версия"), "acoustic"),
    (("при", "участии"), "feat"),
    (("совместно", "с"), "feat"),
    (("radio", "edit"), "radio_edit"),
    (("лайв", "версия"), "live"),
)

_VERSION_TOKENS = {
    "slowed": "slowed",
    "reverb": "reverb",
    "reverbed": "reverb",
    "spedup": "sped_up",
    "speedup": "sped_up",
    "nightcore": "nightcore",
    "remix": "remix",
    "ремix": "remix",
    "ремикс": "remix",
    "edit": "edit",
    "extended": "extended",
    "live": "live",
    "лайв": "live",
    "концерт": "live",
    "concert": "live",
    "acoustic": "acoustic",
    "акустика": "acoustic",
    "акустик": "acoustic",
    "акустическая": "acoustic",
    "instrumental": "instrumental",
    "инструментал": "instrumental",
    "инструментальная": "instrumental",
    "inst": "instrumental",
    "cover": "cover",
    "кавер": "cover",
    "remaster": "remaster",
    "remastered": "remaster",
    "ремастер": "remaster",
    "feat": "feat",
    "featuring": "feat",
    "ft": "feat",
    "демо": "demo",
    "demo": "demo",
    "deluxe": "deluxe",
    "bonus": "bonus",
    # Japanese loanwords commonly used as version markers
    "リミックス": "remix",
    "ライブ": "live",
    "アコースティック": "acoustic",
    "インスト": "instrumental",
    "インストゥルメンタル": "instrumental",
    "カバー": "cover",
    "リマスター": "remaster",
    "スロウ": "slowed",
    "リバーブ": "reverb",
    "ナイトコア": "nightcore",
}

_PUNCT_RE = re.compile(r"[^\w\u3040-\u30ff\u3400-\u9fff]+", re.UNICODE)


def normalize_text(value: Any) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = text.replace("’", "'").replace("`", "'")
    # Punctuation and separators become spaces; Unicode letters/digits remain.
    text = _PUNCT_RE.sub(" ", text)
    return " ".join(text.split())


def _raw_tokens(value: Any) -> list[str]:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    # Punctuation becomes a separator so "(Slowed + Reverb)" yields clean
    # tokens and phrase markers match across brackets.
    return _PUNCT_RE.sub(" ", text).split()


def title_parts(value: Any) -> tuple[str, frozenset[str]]:
    """Return (core normalized title, semantic version signature)."""

    tokens = _raw_tokens(value)
    cleaned: list[str] = []
    versions: set[str] = set()
    i = 0
    while i < len(tokens):
        matched = False
        for phrase, canonical in _VERSION_PHRASES:
            length = len(phrase)
            if tuple(tokens[i : i + length]) == phrase:
                versions.add(canonical)
                if canonical == "slowed" and "reverb" in phrase:
                    versions.add("reverb")
                i += length
                matched = True
                break
        if matched:
            continue
        token = tokens[i]
        # Strip surrounding brackets/punctuation for token recognition, but
        # keep the token's remaining text for the core comparison.
        bare = re.sub(r"^[^\w\u3040-\u30ff\u3400-\u9fff]+|[^\w\u3040-\u30ff\u3400-\u9fff]+$", "", token)
        for part in re.split(r"[/,;+&()\[\]{}]", bare):
            part = part.strip()
            if not part:
                continue
            if part in _VERSION_TOKENS:
                versions.add(_VERSION_TOKENS[part])
                matched = True
            elif part in ("rmx", "remix", "version", "версия", "mix"):
                if part in ("rmx",):
                    versions.add("remix")
                    matched = True
                elif part in ("version", "версия"):
                    versions.add("alt_version")
                    matched = True
        if matched:
            # Remove only recognised version fragments from this token.
            remainder = bare
            for part in re.split(r"[/,;+&()\[\]{}]", bare):
                if part.strip() in _VERSION_TOKENS or part.strip() in ("rmx", "version", "версия"):
                    remainder = remainder.replace(part, " ")
            rest = normalize_text(remainder)
            if rest:
                cleaned.extend(rest.split())
            i += 1
            continue
        cleaned.extend(normalize_text(token).split())
        i += 1
    core = " ".join(cleaned).strip()
    if not core:
        core = normalize_text(value)
    return core, frozenset(versions)


def normalize_artist(value: Any) -> str:
    return normalize_text(value)


def normalize_album(value: Any) -> str:
    return normalize_text(value)


def normalize_isrc(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def duration_compatible(track_duration: float | None, candidate_duration: float | None) -> bool:
    if not track_duration or not candidate_duration:
        return True
    track = float(track_duration)
    cand = float(candidate_duration)
    if track <= 0 or cand <= 0:
        return True
    tolerance = max(3.0, 0.03 * max(track, cand))
    return abs(track - cand) <= tolerance


def _split_artists(value: str) -> list[str]:
    text = normalize_artist(value)
    if not text:
        return []
    parts = re.split(r"\s*(?:,|&|/|;|\bfeat\b|\bft\b|\bfeaturing\b|\bпри участии\b|\bи\b|\bx\b)\s*", text)
    return [part.strip() for part in parts if part.strip()]


def artists_match(track_artist: str, candidate_artist: str) -> bool:
    left = normalize_artist(track_artist)
    right = normalize_artist(candidate_artist)
    if not left or not right:
        return True
    if left == right:
        return True
    left_parts = _split_artists(track_artist)
    right_parts = _split_artists(candidate_artist)
    if left_parts and right_parts and set(left_parts) == set(right_parts):
        return True
    return False


@dataclass
class TrackInfo:
    title: str
    artist: str
    album: str
    genre: str
    year: int | None
    duration: float | None
    missing: set[str] = field(default_factory=set)
    protected: set[str] = field(default_factory=set)
    isrcs: list[str] = field(default_factory=list)
    recording_mbid: str = ""
    release_mbid: str = ""
    title_missing: bool = False


@dataclass
class CandidateMatch:
    recording_mbid: str
    release_mbid: str | None
    release_group_mbid: str | None
    title: str
    artist: str
    album: str | None
    genre: str | None
    year: int | None
    duration: float | None
    version_label: str | None
    release_title: str | None
    release_year: int | None
    conflicts: set[str] = field(default_factory=set)
    reasons: set[str] = field(default_factory=set)
    release_confirmed: bool = False
    release_group_only: bool = False
    recording_confirmed: bool = False
    cover_available: bool = False
    cover_kind: str | None = None
    cover_rel_path: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "recording_mbid": self.recording_mbid,
            "release_mbid": self.release_mbid,
            "release_group_mbid": self.release_group_mbid,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "genre": self.genre,
            "year": self.year,
            "duration": self.duration,
            "version_label": self.version_label,
            "release_title": self.release_title,
            "release_year": self.release_year,
            "conflicts": sorted(self.conflicts),
            "reasons": sorted(self.reasons),
            "release_confirmed": self.release_confirmed,
            "release_group_only": self.release_group_only,
            "recording_confirmed": self.recording_confirmed,
            "cover_available": self.cover_available,
            "cover_kind": self.cover_kind,
            "cover_rel_path": self.cover_rel_path,
            "extra": dict(self.extra),
        }


@dataclass
class MatchResult:
    outcome: str  # confirmed | ambiguous | none
    recording_confirmed: bool
    release_confirmed: bool
    candidates: list[CandidateMatch] = field(default_factory=list)
    reasons: set[str] = field(default_factory=set)
    conflicts: set[str] = field(default_factory=set)
    conflict_fields: set[str] = field(default_factory=set)


def _recording_duration(recording: dict) -> float | None:
    value = recording.get("duration")
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _release_year(release: dict) -> int | None:
    if release.get("year") is not None:
        try:
            return int(release["year"])
        except (TypeError, ValueError):
            pass
    date = str(release.get("date") or release.get("first_release_date") or "")
    match = re.search(r"(19|20)\d{2}", date)
    return int(match.group(0)) if match else None


def _format_version_label(versions: frozenset[str]) -> str | None:
    if not versions:
        return None
    order = sorted(versions)
    labels = {
        "slowed": "Slowed",
        "reverb": "Reverb",
        "sped_up": "Sped Up",
        "nightcore": "Nightcore",
        "remix": "Remix",
        "edit": "Edit",
        "radio_edit": "Radio Edit",
        "extended": "Extended",
        "live": "Live",
        "acoustic": "Acoustic",
        "instrumental": "Instrumental",
        "cover": "Cover",
        "remaster": "Remaster",
        "feat": "feat.",
        "original_mix": "Original Mix",
        "club_mix": "Club Mix",
        "dub_mix": "Dub Mix",
        "demo": "Demo",
        "deluxe": "Deluxe",
        "bonus": "Bonus",
        "alt_version": "Version",
    }
    return ", ".join(labels.get(item, item) for item in order)


def _merge_recordings(raw_recordings: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    for raw in raw_recordings:
        if not isinstance(raw, dict):
            continue
        mbid = str(raw.get("recording_mbid") or raw.get("id") or "").strip()
        key = mbid or f"{normalize_text(raw.get('title'))}|{normalize_artist(raw.get('artist'))}"
        if key not in merged:
            merged[key] = {
                "recording_mbid": mbid,
                "title": str(raw.get("title") or "").strip(),
                "artist": str(raw.get("artist") or "").strip(),
                "artists": list(raw.get("artists") or []),
                "isrcs": [normalize_isrc(x) for x in (raw.get("isrcs") or []) if x],
                "duration": _recording_duration(raw),
                "releases": [],
                "score": raw.get("score"),
                "fingerprint": bool(raw.get("fingerprint")),
            }
        target = merged[key]
        if not target["title"] and raw.get("title"):
            target["title"] = str(raw["title"]).strip()
        if not target["artist"] and raw.get("artist"):
            target["artist"] = str(raw["artist"]).strip()
        for isrc in raw.get("isrcs") or []:
            norm = normalize_isrc(isrc)
            if norm and norm not in target["isrcs"]:
                target["isrcs"].append(norm)
        if target["duration"] is None:
            target["duration"] = _recording_duration(raw)
        if raw.get("fingerprint"):
            target["fingerprint"] = True
        for release in raw.get("releases") or []:
            if not isinstance(release, dict):
                continue
            rel_id = str(release.get("release_mbid") or release.get("id") or "").strip()
            rel_key = rel_id or (
                f"{normalize_text(release.get('title'))}|{release.get('year') or ''}"
            )
            existing_rel = next(
                (
                    rel
                    for rel in target["releases"]
                    if (
                        str(rel.get("release_mbid") or rel.get("id") or "").strip()
                        or f"{normalize_text(rel.get('title'))}|{rel.get('year') or ''}"
                    )
                    == rel_key
                ),
                None,
            )
            if existing_rel is None:
                target["releases"].append(dict(release))
                continue
            existing_incomplete = bool(
                existing_rel.get("placeholder")
                or not str(existing_rel.get("title") or "").strip()
                or not str(existing_rel.get("release_group_mbid") or "").strip()
            )
            new_complete = bool(
                not release.get("placeholder")
                and str(release.get("title") or "").strip()
                and str(release.get("release_group_mbid") or "").strip()
            )
            if existing_incomplete and new_complete:
                existing_rel.update(release)
            else:
                for key, value in release.items():
                    if existing_rel.get(key) in (None, "") and value not in (None, ""):
                        existing_rel[key] = value
    return list(merged.values())


def _conflict_fields(conflicts: set[str]) -> set[str]:
    fields: set[str] = set()
    if "version_mismatch" in conflicts:
        fields.add("title")
    if "artist_mismatch" in conflicts:
        fields.add("artist")
    if "duration_mismatch" in conflicts:
        fields.add("duration")
    if "multiple_editions" in conflicts:
        fields.update({"cover", "album"})
    return fields


def _rec_key(raw: dict) -> str:
    mbid = str(raw.get("recording_mbid") or raw.get("id") or "").strip()
    if mbid:
        return mbid
    return f"{normalize_text(raw.get('title'))}|{normalize_artist(raw.get('artist'))}"


def _candidate_conflicts(track: TrackInfo, recording: dict, *, release_ambiguous: bool = False) -> tuple[set[str], list[dict]]:
    conflicts: set[str] = set()
    title_text = "" if track.title_missing else track.title
    t_core, t_versions = title_parts(title_text)
    c_core, c_versions = title_parts(recording.get("title") or "")
    title_relatable = bool(t_core and c_core and t_core == c_core)
    if title_text and recording.get("title"):
        if not title_relatable or t_versions != c_versions:
            conflicts.add("version_mismatch")
    if track.artist and recording.get("artist"):
        if not artists_match(track.artist, recording.get("artist") or ""):
            conflicts.add("artist_mismatch")
    if track.duration and recording.get("duration"):
        if not duration_compatible(track.duration, _recording_duration(recording)):
            conflicts.add("duration_mismatch")
    if release_ambiguous:
        conflicts.add("multiple_editions")
    return conflicts, list(recording.get("releases") or [])


def match(
    track: TrackInfo,
    raw_recordings: list[dict],
    *,
    fingerprint_recordings: list[dict] | None = None,
    fingerprint_score: float | None = None,
    fingerprint_duration: float | None = None,
    release_group_fronts: dict[str, dict] | None = None,
) -> MatchResult:
    """Evaluate normalized provider recordings into confirmed/ambiguous/none."""

    recordings = _merge_recordings(raw_recordings or [])
    fp_raw = [item for item in (fingerprint_recordings or []) if isinstance(item, dict)]
    fp_recordings = _merge_recordings(fp_raw)
    # AcoustID scores belong to individual results/recordings. Never let a
    # high score on one result promote unrelated weak recordings.
    fp_scores: dict[str, float] = {}
    has_individual_scores = False
    for item in fp_raw:
        key = _rec_key(item)
        if not key:
            continue
        score = item.get("score")
        try:
            score_value = float(score) if score is not None else None
        except (TypeError, ValueError):
            score_value = None
        if score_value is not None:
            has_individual_scores = True
            fp_scores[key] = max(fp_scores.get(key, -1.0), score_value)
    if fingerprint_score is not None:
        try:
            global_score = float(fingerprint_score)
        except (TypeError, ValueError):
            global_score = None
        if global_score is not None:
            # Backward-compatible fallback for callers that only pass one
            # aggregate score; individual scores always take precedence.
            if not has_individual_scores:
                for item in fp_raw:
                    key = _rec_key(item)
                    if key:
                        fp_scores[key] = max(fp_scores.get(key, -1.0), global_score)
            else:
                for item in fp_raw:
                    key = _rec_key(item)
                    if key and key not in fp_scores:
                        fp_scores[key] = global_score
    strong_fp_keys = {key for key, score in fp_scores.items() if score >= 0.85}

    # Fingerprint IDs are high-value hints, but weak fingerprint-only results
    # must never enter matching as proof. Strong results (or recordings already
    # returned by MusicBrainz text search) are merged as candidates.
    raw_keys = {_rec_key(item) for item in (raw_recordings or []) if isinstance(item, dict)}
    by_id = {str(item.get("recording_mbid") or ""): item for item in recordings}
    for item in fp_recordings:
        mid = str(item.get("recording_mbid") or "")
        key = _rec_key(item)
        if key not in strong_fp_keys and key not in raw_keys:
            continue
        if mid and mid not in by_id:
            by_id[mid] = item
            recordings.append(item)
    for item in recordings:
        key = _rec_key(item)
        if key in strong_fp_keys:
            item["fingerprint"] = True

    title_text = "" if track.title_missing else track.title
    track_core, track_versions = title_parts(title_text)
    track_isrcs = {normalize_isrc(x) for x in track.isrcs if x}
    plausible: list[tuple[dict, set[str], set[str]]] = []
    for recording in recordings:
        rec_id = str(recording.get("recording_mbid") or "")
        rec_key = _rec_key(recording)
        rec_core, rec_versions = title_parts(recording.get("title") or "")
        rec_isrcs = {normalize_isrc(x) for x in recording.get("isrcs") or []}
        isrc_hit = bool(track_isrcs and rec_isrcs and track_isrcs & rec_isrcs)
        fp_hit = bool(rec_key and rec_key in strong_fp_keys)
        mbid_hit = bool(
            track.recording_mbid
            and rec_id
            and track.recording_mbid == rec_id
        )
        title_hit = bool(track_core and rec_core and track_core == rec_core)
        if not (isrc_hit or fp_hit or mbid_hit or title_hit):
            continue
        conflicts: set[str] = set()
        if title_text and recording.get("title"):
            if not title_hit or track_versions != rec_versions:
                conflicts.add("version_mismatch")
        if track.artist and recording.get("artist"):
            if not artists_match(track.artist, recording.get("artist") or ""):
                conflicts.add("artist_mismatch")
        if track.duration and recording.get("duration"):
            if not duration_compatible(track.duration, _recording_duration(recording)):
                conflicts.add("duration_mismatch")
        if fingerprint_duration and recording.get("duration"):
            if not duration_compatible(fingerprint_duration, _recording_duration(recording)):
                conflicts.add("duration_mismatch")
        reasons = set(conflicts)
        plausible.append((recording, conflicts, reasons))

    if not plausible:
        return MatchResult(
            outcome="none",
            recording_confirmed=False,
            release_confirmed=False,
            reasons=set(),
            conflicts=set(),
            conflict_fields=set(),
        )

    clean = [
        item for item in plausible
        if not (item[1] & {"version_mismatch", "artist_mismatch", "duration_mismatch"})
    ]
    if strong_fp_keys:
        # A strong per-recording fingerprint is direct evidence of the
        # recording itself. Keep only clean strong-fingerprint candidates so
        # same-title text search results without artist evidence cannot create
        # a false ambiguity or, conversely, auto-confirm a different recording.
        strong_clean = [
            item for item in clean if _rec_key(item[0]) in strong_fp_keys
        ]
        clean = strong_clean
    confirmed_recording: dict | None = None
    recording_confirmed = False
    ambiguous_recording = False
    if len(clean) == 1:
        candidate_recording, conflicts, _ = clean[0]
        rec_id = str(candidate_recording.get("recording_mbid") or "")
        rec_key = _rec_key(candidate_recording)
        rec_isrcs = {normalize_isrc(x) for x in candidate_recording.get("isrcs") or []}
        isrc_hit = bool(track_isrcs and rec_isrcs and track_isrcs & rec_isrcs)
        fp_hit = bool(rec_key and rec_key in strong_fp_keys)
        mbid_hit = bool(track.recording_mbid and rec_id and track.recording_mbid == rec_id)
        title_ok = bool(
            track_core
            and title_parts(candidate_recording.get("title") or "")[0] == track_core
        )
        artist_ok = bool(track.artist) and artists_match(
            track.artist, candidate_recording.get("artist") or ""
        )
        duration_ok = bool(
            track.duration
            and candidate_recording.get("duration")
            and duration_compatible(track.duration, _recording_duration(candidate_recording))
        )
        if isrc_hit or mbid_hit or fp_hit:
            confirmed_recording = candidate_recording
            recording_confirmed = True
        elif title_ok and artist_ok:
            if track.duration and candidate_recording.get("duration") and not duration_ok:
                recording_confirmed = False
            else:
                confirmed_recording = candidate_recording
                recording_confirmed = True
        # Missing artist/title-only tracks must never be auto-confirmed from a
        # single text search result, duration match or album match: that needs
        # strong evidence (fingerprint/ISRC/MBID/title+artist) handled above.
    elif len(clean) > 1:
        ambiguous_recording = True

    if recording_confirmed and confirmed_recording is not None:
        rec = confirmed_recording
        releases = [rel for rel in (rec.get("releases") or []) if isinstance(rel, dict)]
        album_norm = normalize_album(track.album)
        matching_releases: list[dict] = []
        if album_norm:
            matching_releases = [
                rel for rel in releases
                if normalize_album(rel.get("title") or "") == album_norm
            ]
        release_confirmed = False
        selected_releases: list[dict] = []
        release_reasons: set[str] = set()
        if track.album:
            if len(matching_releases) == 1:
                selected_releases = matching_releases
                release_confirmed = True
            elif len(matching_releases) > 1:
                selected_releases = matching_releases
                release_reasons.add("multiple_editions")
            else:
                selected_releases = releases[:5]
                release_reasons.add("multiple_editions")
                release_reasons.add("version_mismatch")
        else:
            if len(releases) == 1:
                selected_releases = releases
                release_confirmed = True
            elif len(releases) > 1:
                selected_releases = releases[:5]
                release_reasons.add("multiple_editions")
        if not selected_releases:
            selected_releases = [{}]
        rec_core, rec_versions = title_parts(rec.get("title") or "")
        version_label = _format_version_label(rec_versions)
        candidates: list[CandidateMatch] = []
        album_value = track.album
        for rel in selected_releases:
            release_mbid = str(rel.get("release_mbid") or rel.get("id") or "").strip() or None
            rg_mbid = str(rel.get("release_group_mbid") or "").strip() or None
            rel_title = str(rel.get("title") or "").strip() or None
            rel_year = _release_year(rel)
            release_confirmed_this = bool(release_confirmed and release_mbid)
            conflicts = set(release_reasons)
            if rel.get("artist") and track.artist and not artists_match(track.artist, rel.get("artist")):
                conflicts.add("artist_mismatch")
            candidate_album = album_value or rel_title
            fallback_title = "" if track.title_missing else (track.title or "")
            candidate = CandidateMatch(
                recording_mbid=str(rec.get("recording_mbid") or ""),
                release_mbid=release_mbid,
                release_group_mbid=rg_mbid,
                title=str(rec.get("title") or fallback_title or "").strip(),
                artist=str(rec.get("artist") or track.artist or "").strip(),
                album=str(candidate_album).strip() if candidate_album else None,
                genre=None,
                year=track.year or rel_year,
                duration=_recording_duration(rec),
                version_label=version_label,
                release_title=rel_title,
                release_year=rel_year,
                conflicts=conflicts,
                reasons=set(conflicts),
                release_confirmed=release_confirmed_this,
                release_group_only=False,
                recording_confirmed=True,
            )
            candidates.append(candidate)
        if release_group_fronts:
            for candidate in list(candidates):
                rg = candidate.release_group_mbid
                front = release_group_fronts.get(rg or "")
                if front and candidate.release_mbid and not front.get("release_mbid"):
                    group_candidate = CandidateMatch(
                        recording_mbid=candidate.recording_mbid,
                        release_mbid=None,
                        release_group_mbid=rg,
                        title=candidate.title,
                        artist=candidate.artist,
                        album=candidate.album,
                        genre=candidate.genre,
                        year=candidate.year,
                        duration=candidate.duration,
                        version_label=candidate.version_label,
                        release_title=front.get("release_group_title") or candidate.release_title,
                        release_year=candidate.release_year,
                        conflicts=set(candidate.conflicts) | {"multiple_editions"},
                        reasons=set(candidate.reasons) | {"multiple_editions"},
                        release_confirmed=False,
                        release_group_only=True,
                        recording_confirmed=True,
                    )
                    group_candidate.cover_available = True
                    group_candidate.cover_kind = "release_group"
                    group_candidate.extra.update(
                        {"group_front": True, "release_group_mbid": rg}
                    )
                    if len(candidates) < 5:
                        candidates.append(group_candidate)
        reasons_all: set[str] = set()
        for candidate in candidates:
            reasons_all.update(candidate.reasons)
        conflicts_all: set[str] = set()
        for candidate in candidates:
            conflicts_all.update(candidate.conflicts)
        outcome = "confirmed" if release_confirmed and not release_reasons else "ambiguous"
        return MatchResult(
            outcome=outcome,
            recording_confirmed=True,
            release_confirmed=release_confirmed,
            candidates=candidates[:5],
            reasons=reasons_all,
            conflicts=conflicts_all,
            conflict_fields=_conflict_fields(conflicts_all),
        )

    candidates = []
    for recording, conflicts, reasons in plausible[:5]:
        rec_versions = title_parts(recording.get("title") or "")[1]
        releases = [rel for rel in (recording.get("releases") or []) if isinstance(rel, dict)]
        if len(releases) > 1:
            conflicts.add("multiple_editions")
            reasons.add("multiple_editions")
        if not releases:
            releases = [{}]
        fallback_title = "" if track.title_missing else (track.title or "")
        for rel in releases[: max(1, 5 - len(candidates))]:
            release_mbid = str(rel.get("release_mbid") or rel.get("id") or "").strip() or None
            rel_title = str(rel.get("title") or "").strip() or None
            candidates.append(
                CandidateMatch(
                    recording_mbid=str(recording.get("recording_mbid") or ""),
                    release_mbid=release_mbid,
                    release_group_mbid=str(rel.get("release_group_mbid") or "").strip() or None,
                    title=str(recording.get("title") or fallback_title or "").strip(),
                    artist=str(recording.get("artist") or "").strip(),
                    album=str(rel.get("title") or track.album or "").strip() or None,
                    genre=None,
                    year=_release_year(rel) or track.year,
                    duration=_recording_duration(recording),
                    version_label=_format_version_label(rec_versions),
                    release_title=rel_title,
                    release_year=_release_year(rel),
                    conflicts=set(conflicts),
                    reasons=set(reasons),
                    release_confirmed=False,
                    recording_confirmed=False,
                )
            )
            if len(candidates) >= 5:
                break
        if len(candidates) >= 5:
            break
    reasons_all: set[str] = set()
    conflicts_all: set[str] = set()
    for item in plausible:
        reasons_all.update(item[2])
        conflicts_all.update(item[1])
    if len(plausible) > 1 or ambiguous_recording:
        reasons_all.add("multiple_editions")
        conflicts_all.add("multiple_editions")
    return MatchResult(
        outcome="ambiguous",
        recording_confirmed=False,
        release_confirmed=False,
        candidates=candidates[:5],
        reasons=reasons_all,
        conflicts=conflicts_all,
        conflict_fields=_conflict_fields(conflicts_all),
    )

def offered_changes(track_row, candidate: CandidateMatch, *, allowed_fields=ALLOWED_TAG_FIELDS) -> dict:
    """Offer only non-empty candidate fields that are missing or differ."""

    changes: dict[str, dict] = {}
    for field in allowed_fields:
        target = getattr(candidate, field, None)
        if field == "year":
            if target is None:
                continue
            current = track_row["year"]
            if current is not None and int(current) == int(target):
                continue
            changes["year"] = {
                "from": current,
                "to": int(target),
                "missing": current is None,
                "kind": "missing" if current is None else "replace",
            }
            continue
        text = str(target or "").strip()
        if not text:
            continue
        current_raw = track_row[field]
        current = str(current_raw or "").strip()
        if current == text:
            continue
        missing = not current
        changes[field] = {
            "from": current_raw,
            "to": text,
            "missing": missing,
            "kind": "missing" if missing else "replace",
        }
    return changes
