"""Media library: streaming ingest, mutagen metadata, covers, deletion."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from datetime import datetime, timedelta
from pathlib import Path
from typing import BinaryIO

import mutagen
from mutagen.flac import Picture
from mutagen.id3 import APIC, ID3

from . import db
from .config import Settings
from .util import (
    ApiError,
    LeasedFileResponse,
    is_relative_to,
    parse_iso,
    remove_queue_link,
    to_iso,
    utcnow,
)

LOGGER = logging.getLogger("vdradio.media")

ALLOWED_EXTS = (".mp3", ".flac", ".ogg", ".m4a")
CHUNK_SIZE = 1024 * 1024
MAX_COVER_SIDE = 800
PLAYLIST_COVER_SIDE = 600
PLAYLIST_COVER_MAX_BYTES = 8 * 1024 * 1024
YEAR_MIN = 1900
YEAR_MAX = 2100
# A direct download/Range response must keep the exact file version readable
# until it ends. The lease is renewed by every streamed body chunk, so the TTL
# only bounds a hold whose consumer disappeared without releasing it (crashed
# response, lost object, previous process). It is not the export TTL and never
# shortens a live transfer: a live ``FileLease`` is authoritative in-process.
FILE_HOLD_TTL_SECONDS = 10 * 60
FILE_HOLD_RENEW_INTERVAL_SECONDS = 30.0

# A Mutagen header parse is not proof that the audio actually decodes. The
# import and replacement paths therefore run one bounded ffmpeg decode (to the
# null muxer, never transcoding or storing output). The timeout scales with the
# file size and is only a runaway-process guard: it is not a duration cap, so
# long valid files are not rejected by an arbitrary small limit.
FFMPEG_ENV_VAR = "VD_FFMPEG_PATH"
DECODE_TIMEOUT_BASE_SECONDS = 120.0
DECODE_TIMEOUT_SECONDS_PER_MB = 2.0
DECODE_TIMEOUT_MAX_SECONDS = 900.0
# Decoding is CPU-bound; keep a few concurrent uploads from starving the
# broadcast encoder or Adminbot. Extra requests wait instead of failing.
DECODE_MAX_CONCURRENCY = 2
_DECODE_SLOTS = threading.BoundedSemaphore(DECODE_MAX_CONCURRENCY)

DECODE_UNAVAILABLE_MESSAGE = (
    "Сервер не может проверить аудио: не найден ffmpeg. "
    "Загрузка и замена временно недоступны."
)
DECODE_CORRUPT_MESSAGE = (
    "Аудиофайл повреждён: звуковые данные не декодируются. "
    "Загрузите исправный файл."
)
DECODE_TIMEOUT_MESSAGE = (
    "Проверка аудиофайла заняла слишком много времени. "
    "Попробуйте файл меньшего размера."
)


def _first(value):
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _year_from_text(text: str | None) -> int | None:
    if not text:
        return None
    digits = ""
    for char in str(text):
        if char.isdigit():
            digits += char
            if len(digits) == 4:
                break
        elif digits:
            break
    if len(digits) >= 4:
        try:
            year = int(digits[:4])
        except ValueError:
            return None
        if YEAR_MIN <= year <= YEAR_MAX:
            return year
    return None


def _id3_text(tags, frame_id: str) -> str | None:
    try:
        frame = tags.get(frame_id)
    except Exception:  # noqa: BLE001 - malformed tag frames
        return None
    if frame is None:
        return None
    text = getattr(frame, "text", None)
    value = _first(text)
    return str(value) if value is not None else None


def read_metadata(audio) -> dict:
    """Read a normalised tag dict from any mutagen file object."""

    result: dict = {
        "title": None,
        "artist": None,
        "album": None,
        "genre": None,
        "year": None,
    }
    tags = getattr(audio, "tags", None)
    if tags is None:
        return result
    try:
        if isinstance(tags, ID3):
            result["title"] = _id3_text(tags, "TIT2")
            result["artist"] = _id3_text(tags, "TPE1")
            result["album"] = _id3_text(tags, "TALB")
            result["genre"] = _id3_text(tags, "TCON")
            year_text = _id3_text(tags, "TDRC") or _id3_text(tags, "TYER")
            result["year"] = _year_from_text(year_text)
        else:
            getter = tags.get
            result["title"] = _first(getter("title"))
            result["artist"] = _first(getter("artist"))
            result["album"] = _first(getter("album"))
            result["genre"] = _first(getter("genre"))
            year_value = (
                _first(getter("date"))
                or _first(getter("year"))
                or _first(getter("originaldate"))
            )
            result["year"] = _year_from_text(str(year_value)) if year_value else None
    except Exception:  # noqa: BLE001 - a broken tag must not break upload
        LOGGER.warning("failed to read tags", exc_info=True)
    for key in ("title", "artist", "album", "genre"):
        if result[key] is not None:
            result[key] = str(result[key]).strip() or None
    return result


def ffmpeg_binary() -> str | None:
    """Resolve the local ffmpeg executable without going through a shell."""

    configured = os.environ.get(FFMPEG_ENV_VAR)
    if configured:
        candidate = Path(configured)
        return str(candidate) if candidate.is_file() else None
    return shutil.which("ffmpeg")


def decode_timeout_seconds(path: Path) -> float:
    """Generous, size-scaled bound for one full decode.

    The value grows with the file size so a long valid recording is not rejected
    by an arbitrary duration cap; the hard ceiling only stops a runaway process.
    """

    try:
        size_mb = max(1.0, path.stat().st_size / (1024 * 1024))
    except OSError:
        size_mb = 1.0
    scaled = size_mb * DECODE_TIMEOUT_SECONDS_PER_MB
    return min(DECODE_TIMEOUT_MAX_SECONDS, max(DECODE_TIMEOUT_BASE_SECONDS, scaled))


def validate_audio_decodes(
    path: Path,
    ext: str | None = None,  # noqa: ARG001 - kept for call-site symmetry/logging
    *,
    ffmpeg: str | None = None,
    timeout: float | None = None,
) -> None:
    """Decode the whole file to ``null`` and fail closed when unreadable.

    The stored original is never re-encoded or rewritten. A missing decoder is
    an honest server error rather than a silent acceptance, corrupt payloads
    raise ``corrupt_audio`` and a runaway decode raises ``audio_validation_timeout``.
    """

    binary = ffmpeg if ffmpeg is not None else ffmpeg_binary()
    if not binary:
        LOGGER.error("cannot validate %s: ffmpeg is not available", path)
        raise ApiError(503, "audio_probe_unavailable", DECODE_UNAVAILABLE_MESSAGE)
    effective_timeout = (
        float(timeout) if timeout is not None else decode_timeout_seconds(path)
    )
    command = [
        binary,
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-xerror",
        "-i",
        str(path),
        # Only the first real audio stream is decoded; a mislabelled video,
        # subtitle or data stream can never turn a valid audio file into a
        # rejected one or make ffmpeg write output.
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-f",
        "null",
        "-",
    ]
    with _DECODE_SLOTS:
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            LOGGER.warning(
                "audio decode timed out after %.0fs for %s", effective_timeout, path
            )
            raise ApiError(422, "audio_validation_timeout", DECODE_TIMEOUT_MESSAGE) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            LOGGER.error("failed to run ffmpeg for %s: %s", path, exc)
            raise ApiError(
                503, "audio_probe_unavailable", DECODE_UNAVAILABLE_MESSAGE
            ) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()
        LOGGER.warning(
            "audio decode failed rc=%s for %s: %s",
            completed.returncode,
            path,
            detail[-500:],
        )
        raise ApiError(422, "corrupt_audio", DECODE_CORRUPT_MESSAGE)


def probe_audio(path: Path, ext: str) -> dict:
    """Validate a readable audio file and return normalised technical metadata."""

    try:
        audio = mutagen.File(str(path))
    except Exception as exc:  # noqa: BLE001 - mutagen raises many parser errors
        raise ApiError(
            422,
            "corrupt_audio",
            "Файл не является читаемым аудио или повреждён.",
        ) from exc
    if audio is None or getattr(audio, "info", None) is None:
        raise ApiError(422, "corrupt_audio", "Файл не является читаемым аудио или повреждён.")
    info = audio.info
    try:
        duration = float(getattr(info, "length", 0) or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ApiError(422, "corrupt_audio", "Файл не является читаемым аудио или повреждён.")
    bitrate = getattr(info, "bitrate", None)
    try:
        bitrate_kbps = int(round(float(bitrate) / 1000.0)) if bitrate else None
    except (TypeError, ValueError):
        bitrate_kbps = None
    if not bitrate_kbps:
        size = path.stat().st_size
        bitrate_kbps = int(round(size * 8 / duration / 1000.0)) or None
    metadata = read_metadata(audio)
    # Readable tags are not proof of decodability: a file can keep valid frame
    # headers while its payload is corrupt. Validate the real audio stream
    # before the upload can be committed.
    validate_audio_decodes(path, ext)
    return {
        "duration": round(duration, 3),
        "bitrate": bitrate_kbps,
        "tags": metadata,
        "audio": audio,
    }


def extract_cover_bytes(audio, ext: str) -> bytes | None:
    try:
        if ext == ".mp3":
            tags = getattr(audio, "tags", None)
            if isinstance(tags, ID3):
                frames = tags.getall("APIC")
                for frame in frames:
                    if getattr(frame, "data", None):
                        return frame.data
        elif ext == ".flac":
            pictures = getattr(audio, "pictures", None) or []
            if pictures:
                return pictures[0].data
        elif ext == ".m4a":
            tags = getattr(audio, "tags", None)
            covers = tags.get("covr") if tags else None
            if covers:
                return bytes(covers[0])
        elif ext == ".ogg":
            tags = getattr(audio, "tags", None)
            encoded = tags.get("metadata_block_picture") if tags else None
            if encoded:
                picture = Picture(base64.b64decode(_first(encoded)))
                return picture.data
    except Exception:  # noqa: BLE001 - cover extraction is best effort
        LOGGER.warning("cover extraction failed", exc_info=True)
    return None


def cover_path_for(settings: Settings, track_id: str) -> Path:
    return settings.cover_dir / f"{track_id}.jpg"


def effective_cover_path(settings: Settings, row) -> Path | None:
    """Return the effective cover file: custom first, then the extracted one."""

    custom = row["custom_cover_path"] if "custom_cover_path" in row.keys() else None
    if custom:
        candidate = settings.cover_dir / str(custom)
        if is_relative_to(candidate, settings.cover_dir) and candidate.exists():
            return candidate
    extracted = row["cover_path"] if "cover_path" in row.keys() else None
    if extracted:
        candidate = settings.cover_dir / str(extracted)
        if is_relative_to(candidate, settings.cover_dir) and candidate.exists():
            return candidate
    return None


def effective_cover_name(row) -> str | None:
    custom = row["custom_cover_path"] if "custom_cover_path" in row.keys() else None
    if custom:
        return str(custom)
    extracted = row["cover_path"] if "cover_path" in row.keys() else None
    return str(extracted) if extracted else None


def _render_square_cover(stream: BinaryIO) -> bytes:
    from PIL import Image

    data = stream.read(PLAYLIST_COVER_MAX_BYTES + 1)
    if len(data) > PLAYLIST_COVER_MAX_BYTES:
        raise ApiError(
            413,
            "cover_too_large",
            "Обложка больше 8 МБ. Выберите файл меньшего размера.",
        )
    if not data:
        raise ApiError(422, "invalid_cover", "Файл обложки пустой.")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        if image.format not in ("JPEG", "PNG", "WEBP"):
            raise ValueError("unsupported image format")
    except Exception as exc:  # noqa: BLE001 - Pillow raises many formats
        raise ApiError(
            422,
            "invalid_cover",
            "Не удалось прочитать изображение. Поддерживаются JPEG, PNG и WebP.",
        ) from exc
    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    image = image.crop((left, top, left + side, top + side))
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    image = image.resize((PLAYLIST_COVER_SIDE, PLAYLIST_COVER_SIDE), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88, optimize=True)
    return buffer.getvalue()


def prepare_custom_cover(
    settings: Settings, track_id: str, stream: BinaryIO
) -> tuple[Path, str]:
    """Validate and write a new custom cover to a temporary file."""

    rendered = _render_square_cover(stream)
    digest = hashlib.sha256(rendered).hexdigest()[:8]
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(track_id))[:64] or "track"
    custom_dir = settings.cover_dir / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)
    with reserve_space(
        custom_dir,
        floor_bytes=max(0, int(settings.min_free_bytes or 0)),
        code="not_enough_space",
        message="Недостаточно свободного места на диске для сохранения обложки.",
        settings=settings,
    ) as space:
        space.ensure(len(rendered))
        fd, temp_name = tempfile.mkstemp(prefix=".cover-", suffix=".jpg", dir=str(custom_dir))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
                space.note_written(len(rendered))
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    return Path(temp_name), f"custom/{safe_id}-{digest}.jpg"


def save_custom_cover(settings: Settings, track_id: str, stream: BinaryIO) -> str:
    """Validate, crop and store a custom square 600x600 JPEG cover."""

    temp_path, relative = prepare_custom_cover(settings, track_id, stream)
    destination = settings.cover_dir / relative
    try:
        os.replace(temp_path, destination)
    except BaseException:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return relative


def remove_custom_cover(settings: Settings, relative: str | None) -> None:
    if not relative:
        return
    candidate = settings.cover_dir / str(relative)
    if not is_relative_to(candidate, settings.cover_dir / "custom"):
        return
    try:
        candidate.unlink(missing_ok=True)
    except OSError:
        LOGGER.warning("failed to delete custom cover %s", candidate, exc_info=True)


def write_cover(settings: Settings, track_id: str, data: bytes) -> str | None:
    """Re-encode an embedded picture to JPEG (max 800x800) and store it."""

    from PIL import Image

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.thumbnail((MAX_COVER_SIDE, MAX_COVER_SIDE))
        settings.cover_dir.mkdir(parents=True, exist_ok=True)
        destination = cover_path_for(settings, track_id)
        temp = destination.with_suffix(".tmp")
        image.save(temp, format="JPEG", quality=85, optimize=True)
        os.replace(temp, destination)
        return destination.name
    except Exception:  # noqa: BLE001 - invalid picture data must not fail ingest
        LOGGER.warning("failed to re-encode cover for %s", track_id, exc_info=True)
        return None


def save_playlist_cover(
    settings: Settings, playlist_id: str, stream: BinaryIO
) -> str:
    """Validate, crop, resize and store a custom playlist cover as JPEG."""

    from PIL import Image

    data = stream.read(PLAYLIST_COVER_MAX_BYTES + 1)
    if len(data) > PLAYLIST_COVER_MAX_BYTES:
        raise ApiError(
            413,
            "cover_too_large",
            "Обложка больше 8 МБ. Выберите файл меньшего размера.",
        )
    if not data:
        raise ApiError(422, "invalid_cover", "Файл обложки пустой.")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        if image.format not in ("JPEG", "PNG", "WEBP"):
            raise ValueError("unsupported image format")
    except Exception as exc:  # noqa: BLE001 - Pillow raises many formats
        raise ApiError(
            422,
            "invalid_cover",
            "Не удалось прочитать изображение. Поддерживаются JPEG, PNG и WebP.",
        ) from exc
    settings.playlist_cover_dir.mkdir(parents=True, exist_ok=True)
    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    image = image.crop((left, top, left + side, top + side))
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    image = image.resize((PLAYLIST_COVER_SIDE, PLAYLIST_COVER_SIDE), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88, optimize=True)
    rendered = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()[:8]
    destination = settings.playlist_cover_dir / f"{playlist_id}-{digest}.jpg"
    with reserve_space(
        settings.playlist_cover_dir,
        floor_bytes=max(0, int(settings.min_free_bytes or 0)),
        code="not_enough_space",
        message="Недостаточно свободного места на диске для сохранения обложки.",
        settings=settings,
    ) as space:
        space.ensure(len(rendered))
        fd, temp_name = tempfile.mkstemp(
            prefix=".cover-", suffix=".jpg", dir=str(settings.playlist_cover_dir)
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
                space.note_written(len(rendered))
            os.replace(temp_name, destination)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    return destination.name


def resolve_track_path(settings: Settings, row: sqlite3.Row) -> Path:
    stored = str(row["path"] or "")
    path = Path(stored)
    if not path.is_absolute():
        path = settings.music_dir / path
    if not is_relative_to(path, settings.music_dir):
        raise ApiError(404, "not_found", "Файл трека не найден.")
    return path


def disk_free_bytes(directory: Path | str) -> int:
    """Free bytes of the filesystem that holds ``directory``.

    This is the single probe for the local space ledger. Tests replace it to
    simulate a controlled filesystem instead of filling a real disk.
    """

    return shutil.disk_usage(str(directory)).free


def _space_key(directory: Path | str) -> str:
    """Identify the filesystem a reservation belongs to (device, not path)."""

    try:
        return f"dev:{os.stat(str(directory)).st_dev}"
    except OSError:
        return f"root:{Path(directory).resolve().anchor}"


# In-process accounting of bytes promised to running operations but not yet on
# disk. The backend runs one worker process (deploy/systemd unit), so this is
# the authoritative view for concurrent uploads, replacements and exports; a
# restart drops every claim together with the operations that owned them.
#
# Scope: audio bytes and archives take claims (ingest temp, library/staging
# copy, tagged download, ZIP job). Re-encoded metadata files stay outside on
# purpose: extracted/replacement covers (MAX_COVER_SIDE at quality 85),
# playlist covers (<= PLAYLIST_COVER_MAX_BYTES input, 600x600 output) and the
# export cover snapshots are single small files per operation (tens of KB,
# hard-capped by the encoder) and cannot consume the multi-gigabyte
# operational reserve that the ledger protects.
SPACE_RESERVATION_LOCK = threading.Lock()
_SPACE_RESERVATIONS: dict[str, tuple[str, int]] = {}
_LIVE_SPACE_RESERVATIONS: "weakref.WeakValueDictionary[str, SpaceReservation]" = (
    weakref.WeakValueDictionary()
)
PLATFORM_DISK_TIMEOUT = 5.0


def _platform_disk_base(settings: Settings | None) -> str | None:
    if settings is None or not bool(getattr(settings, "platform_mode", False)):
        return None
    base = str(getattr(settings, "platform_disk_url", "") or "").strip().rstrip("/")
    if not base:
        platform_base = str(getattr(settings, "platform_base_url", "") or "").strip().rstrip("/")
        if platform_base:
            base = f"{platform_base}/internal/platform/disk"
    if not base:
        return None
    for suffix in ("/reserve", "/release", "/status", "/reset"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base.rstrip("/") or None


def _platform_disk_endpoints(settings: Settings | None) -> tuple[str, str] | None:
    """Resolve the platform shared disk ledger reserve/release endpoints.

    Standalone (non-platform) installs and direct media calls without settings
    keep the local in-process ledger only. Platform mode with a configured
    platform base/disk URL uses the gateway ledger as the cross-process source
    of truth and fails closed when it is unreachable or rejects the claim.
    """

    base = _platform_disk_base(settings)
    if base is None:
        return None
    return f"{base}/reserve", f"{base}/release"


def _platform_disk_url(settings: Settings | None, action: str) -> str | None:
    base = _platform_disk_base(settings)
    if base is None:
        return None
    return f"{base}/{action}"


def _platform_urlopen(request, timeout):
    """Indirection kept patchable for isolated platform-ledger tests."""

    return urllib.request.urlopen(request, timeout=timeout)


def _platform_response_status(response) -> int | None:
    try:
        return int(response.status)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            try:
                return int(getcode())
            except (TypeError, ValueError):
                return None
    return None


def _format_space_bytes(value: int | None) -> str:
    if value is None:
        return ""
    size = max(0, int(value))
    if size < 1024:
        return f"{size} Б"
    units = ("КБ", "МБ", "ГБ", "ТБ")
    amount = size / 1024
    unit = 0
    while amount >= 1024 and unit < len(units) - 1:
        amount /= 1024
        unit += 1
    if amount >= 100:
        text = f"{amount:.0f}"
    elif amount >= 10:
        text = f"{amount:.1f}"
    else:
        text = f"{amount:.2f}"
    return f"{text.replace('.', ',')} {units[unit]}"


def _space_message_with_available(message: str, available) -> str:
    if not isinstance(available, (int, float)) or isinstance(available, bool):
        return message
    if "Доступно для загрузки" in message:
        return message
    base = message.rstrip()
    if base and not base.endswith("."):
        base += "."
    return f"{base} Доступно для загрузки: {_format_space_bytes(int(available))}."


def _platform_detail_extra(detail: dict | None, amount: int | None = None) -> dict:
    source = detail if isinstance(detail, dict) else {}
    extra: dict = {}
    for key in (
        "available_bytes",
        "free_bytes",
        "total_bytes",
        "reserved_bytes",
        "total_reserved_bytes",
        "floor_bytes",
        "min_free_bytes",
        "required_bytes",
    ):
        value = source.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            extra[key] = int(value)
    if amount is not None and "requested_bytes" not in extra:
        extra["requested_bytes"] = int(amount)
    elif "requested_bytes" in source and isinstance(source["requested_bytes"], int):
        extra["requested_bytes"] = int(source["requested_bytes"])
    if "floor_bytes" in extra and "min_free_bytes" not in extra:
        extra["min_free_bytes"] = extra["floor_bytes"]
    if "min_free_bytes" in extra and "floor_bytes" not in extra:
        extra["floor_bytes"] = extra["min_free_bytes"]
    if "total_reserved_bytes" in extra and "reserved_bytes" not in extra:
        extra["reserved_bytes"] = extra["total_reserved_bytes"]
    if "reserved_bytes" in extra and "total_reserved_bytes" not in extra:
        extra["total_reserved_bytes"] = extra["reserved_bytes"]
    return extra


def _parse_platform_json(body: bytes):
    if not body:
        return None
    try:
        return json.loads(body)
    except (TypeError, ValueError, UnicodeDecodeError):
        return None


def _platform_disk_call(
    settings: Settings | None,
    action: str,
    amount: int = 0,
    *,
    code: str,
    message: str,
) -> dict | None:
    endpoints = _platform_disk_endpoints(settings)
    if endpoints is None:
        return None
    unavailable_message = (
        "Не удалось подтвердить свободное место на платформе. Повторите попытку."
    )
    token = str(getattr(settings, "platform_internal_token", "") or "")
    station_id = str(getattr(settings, "station_id", "") or "")
    if not token or not station_id:
        if action == "status":
            raise ApiError(503, code, message)
        raise ApiError(507, "platform_disk_unavailable", unavailable_message)
    url = _platform_disk_url(settings, action)
    if url is None:
        return None
    release_failed_message = "Не удалось освободить резерв места на платформе."
    denial_statuses = (400, 402, 409, 413, 507)
    headers = {
        "X-VD-Platform-Token": token,
        "X-VD-Station-Id": station_id,
        "Accept": "application/json",
    }
    data = None
    method = "POST"
    if action in ("reserve", "release"):
        payload = {"station_id": station_id, "bytes": max(0, int(amount))}
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif action == "reset":
        payload = {"station_id": station_id, "bytes": 0}
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif action == "status":
        method = "GET"
        url = f"{url}?station_id={urllib.parse.quote(station_id)}"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)

    def failure(status_code: int | None, detail: dict | None = None) -> ApiError:
        if action == "reserve" and status_code in denial_statuses:
            extra = _platform_detail_extra(detail, int(amount))
            available = extra.get("available_bytes")
            text = _space_message_with_available(message, available)
            return ApiError(507, code, text, extra=extra)
        if action == "status":
            return ApiError(503, code, message)
        if action == "release":
            return ApiError(507, "platform_disk_unavailable", release_failed_message)
        if action == "reset":
            return ApiError(
                503, "platform_disk_unavailable", unavailable_message
            )
        return ApiError(507, "platform_disk_unavailable", unavailable_message)

    try:
        with _platform_urlopen(request, PLATFORM_DISK_TIMEOUT) as response:
            status = _platform_response_status(response)
            if not hasattr(response, "read"):
                body = b""
            else:
                try:
                    body = response.read(65536)
                except TypeError:
                    body = response.read()
    except urllib.error.HTTPError as exc:
        status_code = int(getattr(exc, "code", 0) or 0)
        detail: dict | None = None
        try:
            raw = exc.read(65536)
            parsed_err = _parse_platform_json(raw)
            if isinstance(parsed_err, dict):
                nested = parsed_err.get("detail")
                detail = nested if isinstance(nested, dict) else parsed_err
        except Exception:  # noqa: BLE001 - best effort error detail parsing
            detail = None
        LOGGER.warning(
            "platform disk %s failed: HTTP %s", action, status_code or "unknown"
        )
        raise failure(status_code, detail) from exc
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on platform outage
        LOGGER.warning("platform disk %s failed: %s", action, type(exc).__name__)
        raise failure(None) from exc
    parsed = _parse_platform_json(body)
    if status is not None and status not in (200, 201, 202, 204):
        detail = None
        if isinstance(parsed, dict):
            nested = parsed.get("detail")
            detail = nested if isinstance(nested, dict) else parsed
        LOGGER.warning("platform disk %s returned HTTP %s", action, status)
        raise failure(status, detail)
    if isinstance(parsed, dict) and (
        parsed.get("ok") is False
        or parsed.get("available") is False
        or parsed.get("sufficient") is False
    ):
        nested = parsed.get("detail")
        detail = nested if isinstance(nested, dict) else parsed
        raise failure(507 if action == "reserve" else None, detail)
    if action == "status":
        if not isinstance(parsed, dict):
            raise failure(None)
        required = (
            "total_bytes",
            "used_bytes",
            "free_bytes",
            "reserved_bytes",
            "system_reserve_bytes",
            "available_bytes",
        )
        result: dict = {"ok": True, "available": True}
        try:
            for key in required:
                result[key] = int(parsed[key])
        except (KeyError, TypeError, ValueError):
            raise failure(None) from None
        return result
    if isinstance(parsed, dict):
        return parsed
    return {"ok": True}


def platform_disk_status(settings: Settings) -> dict | None:
    """Fetch aggregate shared disk status from the platform gateway."""

    if _platform_disk_endpoints(settings) is None:
        return None
    result = _platform_disk_call(
        settings,
        "status",
        0,
        code="disk_status_unavailable",
        message="Не удалось получить данные о месте на диске.",
    )
    if not isinstance(result, dict):
        raise ApiError(
            503,
            "disk_status_unavailable",
            "Не удалось получить данные о месте на диске.",
        )
    return result


def reset_platform_disk_claims(settings: Settings) -> dict | None:
    """Release stale station-kind reservations after a backend restart."""

    if _platform_disk_endpoints(settings) is None:
        return None
    return _platform_disk_call(
        settings,
        "reset",
        0,
        code="platform_disk_unavailable",
        message="Не удалось освободить резерв места на платформе.",
    )


def reserved_bytes(directory: Path | str) -> int:
    key = _space_key(directory)
    with SPACE_RESERVATION_LOCK:
        return sum(size for owner, size in _SPACE_RESERVATIONS.values() if owner == key)


def available_bytes(directory: Path | str, floor_bytes: int = 0) -> int:
    """Free bytes minus operational floor and every live reservation."""

    reserved = reserved_bytes(directory)
    return disk_free_bytes(directory) - int(floor_bytes or 0) - reserved


def release_all_space_reservations() -> int:
    """Drop every in-process claim (process restart semantics, test isolation)."""

    with SPACE_RESERVATION_LOCK:
        count = len(_SPACE_RESERVATIONS)
        live = list(_LIVE_SPACE_RESERVATIONS.values())
    for reservation in live:
        try:
            reservation.release()
        except Exception:  # noqa: BLE001 - cleanup must not hide the original error
            LOGGER.warning("failed to release a space reservation cleanly")
    with SPACE_RESERVATION_LOCK:
        _SPACE_RESERVATIONS.clear()
        _LIVE_SPACE_RESERVATIONS.clear()
    return count


class SpaceReservation:
    """One operation's claim on filesystem space.

    ``ensure(n)`` asks for ``n`` more bytes that are not on disk yet and raises
    a 507 ``ApiError`` when the filesystem cannot hold them above the
    operational floor and every other live claim. ``note_written(n)`` gives the
    claim back for bytes that actually reached the disk, so a growing temporary
    file is never counted twice: real free space already reflects them.

    The claim lives only in this process and is released by ``release()`` (or
    by garbage collection if a caller forgot it), so an aborted operation can
    never leave permanent pressure behind.
    """

    def __init__(
        self,
        directory: Path | str,
        floor_bytes: int = 0,
        *,
        code: str = "not_enough_space",
        message: str = "Недостаточно свободного места на диске.",
        settings: Settings | None = None,
    ) -> None:
        self.directory = Path(directory)
        self.floor_bytes = max(0, int(floor_bytes or 0))
        self.code = code
        self.message = message
        self.settings = settings
        self._platform_enabled = _platform_disk_endpoints(settings) is not None
        self._platform_reserved = 0
        self.id = os.urandom(16).hex()
        self._key = _space_key(self.directory)
        self._claim = 0
        self._released = False
        self._lock = threading.Lock()
        with SPACE_RESERVATION_LOCK:
            _SPACE_RESERVATIONS[self.id] = (self._key, 0)
            _LIVE_SPACE_RESERVATIONS[self.id] = self

    @property
    def reserved(self) -> int:
        with self._lock:
            return 0 if self._released else self._claim

    def ensure(self, needed: int) -> None:
        """Verify that this claim is backed by real free space right now.

        ``needed`` is how many bytes the operation still has to write. The
        claim grows to ``needed`` and the availability check ALWAYS runs, even
        when the claim does not grow: ``ensure(0)`` therefore validates the
        operational floor (and every other live claim) while claiming nothing.
        A claim that stops being backed - another operation consumed the
        reserve after this one was granted - raises here instead of silently
        overcommitting. In platform mode the gateway ledger is authoritative:
        its current persisted floor is applied instead of the station's stale
        env floor and the local free-space probe is not applied a second time.
        """

        needed = max(0, int(needed))
        with self._lock:
            if self._released:
                raise RuntimeError("space reservation already released")
            target = max(needed, self._claim)
            platform_delta = 0
            if self._platform_enabled:
                delta = target - self._platform_reserved
                try:
                    response = _platform_disk_call(
                        self.settings,
                        "reserve",
                        delta if delta > 0 else 0,
                        code=self.code,
                        message=self.message,
                    )
                except ApiError as exc:
                    floor_value = exc.extra.get("floor_bytes") if exc.extra else None
                    if isinstance(floor_value, int) and not isinstance(floor_value, bool):
                        self.floor_bytes = max(0, int(floor_value))
                    raise
                if isinstance(response, dict):
                    response_floor = response.get("floor_bytes")
                    if isinstance(response_floor, int) and not isinstance(response_floor, bool):
                        self.floor_bytes = max(0, int(response_floor))
                if delta > 0:
                    self._platform_reserved = target
                    platform_delta = delta
                try:
                    with SPACE_RESERVATION_LOCK:
                        self._claim = target
                        _SPACE_RESERVATIONS[self.id] = (self._key, target)
                except BaseException:
                    if platform_delta > 0:
                        try:
                            _platform_disk_call(
                                self.settings,
                                "release",
                                platform_delta,
                                code=self.code,
                                message=self.message,
                            )
                        except ApiError:
                            LOGGER.warning("platform disk rollback release failed")
                        else:
                            self._platform_reserved -= platform_delta
                    raise
                return
            with SPACE_RESERVATION_LOCK:
                others = sum(
                    size
                    for reservation_id, (owner, size) in _SPACE_RESERVATIONS.items()
                    if owner == self._key and reservation_id != self.id
                )
                free = disk_free_bytes(self.directory)
                available = free - self.floor_bytes - others
                if available < target:
                    available = max(0, available)
                    extra = {
                        "available_bytes": available,
                        "requested_bytes": target,
                        "free_bytes": free,
                        "reserved_bytes": others,
                        "total_reserved_bytes": others,
                        "floor_bytes": self.floor_bytes,
                        "min_free_bytes": self.floor_bytes,
                    }
                    text = _space_message_with_available(self.message, available)
                    raise ApiError(507, self.code, text, extra=extra)
                self._claim = target
                _SPACE_RESERVATIONS[self.id] = (self._key, target)

    def note_written(self, written: int) -> None:
        """Hand the claim back for bytes that are now really on disk."""

        written = max(0, int(written))
        if not written:
            return
        with self._lock:
            if self._released:
                return
            claim = max(0, self._claim - written)
            self._claim = claim
            with SPACE_RESERVATION_LOCK:
                if self.id in _SPACE_RESERVATIONS:
                    _SPACE_RESERVATIONS[self.id] = (self._key, claim)
            if self._platform_enabled and self._platform_reserved > claim:
                delta = self._platform_reserved - claim
                try:
                    response = _platform_disk_call(
                        self.settings,
                        "release",
                        delta,
                        code=self.code,
                        message=self.message,
                    )
                except ApiError:
                    LOGGER.warning("platform disk release after write failed")
                else:
                    self._platform_reserved -= delta
                    if isinstance(response, dict):
                        response_floor = response.get("floor_bytes")
                        if isinstance(response_floor, int) and not isinstance(
                            response_floor, bool
                        ):
                            self.floor_bytes = max(0, int(response_floor))

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            if self._platform_enabled and self._platform_reserved > 0:
                try:
                    _platform_disk_call(
                        self.settings,
                        "release",
                        self._platform_reserved,
                        code=self.code,
                        message=self.message,
                    )
                except ApiError:
                    LOGGER.warning("platform disk release failed")
                self._platform_reserved = 0
            self._released = True
            self._claim = 0
            with SPACE_RESERVATION_LOCK:
                _SPACE_RESERVATIONS.pop(self.id, None)
                _LIVE_SPACE_RESERVATIONS.pop(self.id, None)

    def __enter__(self) -> "SpaceReservation":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()

    def __del__(self) -> None:  # pragma: no cover - safety net for lost owners
        try:
            self.release()
        except Exception:  # noqa: BLE001 - destructors must not raise
            pass


class AccountedWriter:
    """File-like wrapper that hands the reservation claim back per write."""

    def __init__(self, handle, space: "SpaceReservation | None" = None) -> None:
        self.handle = handle
        self.space = space

    def write(self, data) -> int:
        written = self.handle.write(data)
        count = len(data) if written is None else int(written)
        if self.space is not None and count:
            self.space.note_written(count)
        return written if written is not None else count

    def flush(self) -> None:
        self.handle.flush()

    def __getattr__(self, name):
        return getattr(self.handle, name)


def reserve_space(
    directory: Path | str,
    floor_bytes: int = 0,
    *,
    code: str = "not_enough_space",
    message: str = "Недостаточно свободного места на диске.",
    settings: Settings | None = None,
) -> SpaceReservation:
    return SpaceReservation(
        directory, floor_bytes, code=code, message=message, settings=settings
    )


def check_space(
    directory: Path | str,
    needed: int,
    floor_bytes: int = 0,
    *,
    code: str = "not_enough_space",
    message: str = "Недостаточно свободного места на диске.",
    settings: Settings | None = None,
) -> None:
    """One-shot ledger-aware availability check (no lasting claim)."""

    reservation = reserve_space(
        directory, floor_bytes, code=code, message=message, settings=settings
    )
    try:
        reservation.ensure(needed)
    finally:
        reservation.release()


def disk_state(settings: Settings) -> dict:
    usage_fn = getattr(settings, "disk_usage", None) or shutil.disk_usage
    usage = usage_fn(settings.music_dir)
    reserved = reserved_bytes(settings.music_dir)
    floor = max(0, int(settings.min_free_bytes or 0))
    free = int(usage.free)
    total = int(usage.total)
    used = max(0, total - free)
    return {
        "ok": True,
        "available": True,
        "free_bytes": free,
        "total_bytes": total,
        "used_bytes": used,
        "reserved_bytes": reserved,
        "system_reserve_bytes": floor,
        "floor_bytes": floor,
        "min_free_bytes": floor,
        "available_bytes": max(0, free - floor - reserved),
    }


def _check_upload_limits(
    conn: sqlite3.Connection,
    settings: Settings,
    incoming: int,
    *,
    already_written: bool = False,
) -> None:
    # ``incoming`` counts bytes that will additionally be written. When the
    # caller already stored them (the ingest temp file), real free space covers
    # them, so only the operational floor is required.
    check_space(
        settings.music_dir,
        0 if already_written else int(incoming),
        floor_bytes=int(settings.min_free_bytes or 0),
        code="not_enough_space",
        message="Недостаточно свободного места на диске для загрузки файла.",
        settings=settings,
    )
    limit_gb = db.get_float_setting(conn, "max_library_gb", 0.0)
    if limit_gb > 0:
        limit_bytes = int(limit_gb * 1024**3)
        used = db.library_totals(conn)["bytes"]
        if used + incoming > limit_bytes:
            raise ApiError(
                507,
                "library_limit",
                "Достигнут настроенный лимит размера медиатеки.",
            )


def _normalise_filename(filename: str | None) -> tuple[str, str]:
    raw = (filename or "").replace("\\", "/")
    base = raw.rsplit("/", 1)[-1]
    base = base.strip()
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise ApiError(
            415,
            "unsupported_format",
            "Поддерживаются только файлы MP3, FLAC, OGG и M4A.",
        )
    return base, ext


def ingest_upload(
    conn: sqlite3.Connection,
    settings: Settings,
    stream: BinaryIO,
    filename: str | None,
    now: datetime,
    batch_id: str | None = None,
) -> dict:
    """Compatibility shim: the two-phase pipeline lives in :mod:`app.uploads`."""

    from . import uploads

    return uploads.receive_upload(conn, settings, stream, filename, now, batch_id=batch_id)


def _export_protects_track(conn: sqlite3.Connection, track_id: str) -> bool:
    try:
        from . import exports

        return exports.track_is_exported(conn, track_id)
    except Exception:  # noqa: BLE001 - protection is best effort, never destructive
        LOGGER.warning("failed to check export protection for %s", track_id, exc_info=True)
        # Unknown state must block deletion, not allow it.
        return True


def _export_protects_path(conn: sqlite3.Connection, path: Path) -> bool:
    try:
        from . import exports

        return exports.path_is_exported(conn, path)
    except Exception:  # noqa: BLE001 - protection is best effort, never destructive
        LOGGER.warning("failed to check export path protection for %s", path, exc_info=True)
        return True


def retained_path(settings: Settings, stored) -> Path | None:
    if not stored:
        return None
    path = Path(str(stored))
    if not path.is_absolute():
        path = settings.music_dir / path
    return path


def _path_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


# Live leases owned by this process. A weak reference means the registry never
# keeps a finished response alive: once the response object is collected the
# hold is no longer "active" and its expired row is ordinary cleanup. While the
# object exists the consumer is real - even if a slow client stalls the stream
# longer than the TTL - so its hold must survive any TTL sweep.
_ACTIVE_LEASES: "weakref.WeakValueDictionary[str, FileLease]" = weakref.WeakValueDictionary()
_ACTIVE_LEASES_LOCK = threading.Lock()


def active_file_hold_ids() -> set[str]:
    with _ACTIVE_LEASES_LOCK:
        return set(_ACTIVE_LEASES.keys())


def hold_file(
    conn: sqlite3.Connection,
    path: Path,
    kind: str,
    now: datetime,
    ttl_seconds: float = FILE_HOLD_TTL_SECONDS,
) -> str:
    """Protect one concrete file version from retained-file cleanup.

    The caller releases the hold with :func:`release_file_hold` after the last
    consumer finished (or after a failed response). A hold always names the
    absolute resolved path, never only a track ID. The TTL is a safety net for
    a hold whose owner vanished; a live :class:`FileLease` renews it.
    """

    hold_id = os.urandom(16).hex()
    expires = now + timedelta(seconds=max(1.0, float(ttl_seconds)))
    conn.execute(
        "INSERT INTO file_holds(id, path, kind, created_at, expires_at) "
        "VALUES(?, ?, ?, ?, ?)",
        (hold_id, _path_key(Path(path)), kind, to_iso(now), to_iso(expires)),
    )
    conn.commit()
    return hold_id


class FileLease:
    """Releasable hold for one concrete file version.

    The object is safe to pass to ``util.LeasedFileResponse``: release is
    idempotent and opens its own short-lived DB connection, so it works after
    the request dependency closed its connection. ``unlink`` is kept as a
    Path-compatible alias for older call sites/background tasks.

    ``renew`` extends the DB deadline while a consumer still reads the file. It
    is rate limited to one write per renew interval, so per-chunk calls from a
    streaming response are cheap, and a failed renewal never raises: the
    in-process registry already marks this hold as active.
    """

    def __init__(
        self,
        settings: Settings,
        hold_id: str,
        ttl_seconds: float = FILE_HOLD_TTL_SECONDS,
    ) -> None:
        self.settings = settings
        self.hold_id = hold_id
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self._released = False
        self._lock = threading.Lock()
        self._last_renew = time.monotonic()
        with _ACTIVE_LEASES_LOCK:
            _ACTIVE_LEASES[hold_id] = self

    def renew(self, now: datetime | None = None, *, force: bool = False) -> bool:
        """Extend the hold deadline; returns True when the row was updated."""

        with self._lock:
            if self._released:
                return False
            moment = time.monotonic()
            if not force and moment - self._last_renew < FILE_HOLD_RENEW_INTERVAL_SECONDS:
                return False
            self._last_renew = moment
        conn = None
        try:
            conn = db.open_db(self.settings)
            expires = (now or utcnow()) + timedelta(seconds=self.ttl_seconds)
            conn.execute(
                "UPDATE file_holds SET expires_at = ? WHERE id = ?",
                (to_iso(expires), self.hold_id),
            )
            conn.commit()
            return True
        except sqlite3.Error:
            LOGGER.warning("failed to renew file hold %s", self.hold_id, exc_info=True)
            return False
        finally:
            if conn is not None:
                conn.close()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        with _ACTIVE_LEASES_LOCK:
            _ACTIVE_LEASES.pop(self.hold_id, None)
        conn = None
        try:
            conn = db.open_db(self.settings)
            release_file_hold(conn, self.hold_id)
        except sqlite3.Error:
            LOGGER.warning("failed to release file hold %s", self.hold_id, exc_info=True)
        finally:
            if conn is not None:
                conn.close()

    def unlink(self, *args, **kwargs) -> None:  # noqa: ARG002 - Path-compatible API
        self.release()

    def __enter__(self) -> "FileLease":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


def hold_version(
    conn: sqlite3.Connection,
    settings: Settings,
    path: Path,
    kind: str,
    now: datetime,
    ttl_seconds: float = FILE_HOLD_TTL_SECONDS,
) -> FileLease:
    """Acquire a concrete-version lease for a download/preview consumer.

    Recommended api_admin preview wiring (follow-up lane, api_admin.py is
    outside this write scope)::

        return media.leased_file_response(
            conn, settings, path, "preview", now,
            media_type=AUDIO_TYPES.get(ext, "application/octet-stream"),
            headers={"Accept-Ranges": "bytes"},
        )

    The lease names this exact resolved version. Cross-request Range retries
    after a replacement should use a versioned URL/ETag contract; a fresh URL
    resolves the new catalog version, which is intentional.
    """

    hold_id = hold_file(conn, path, kind, now, ttl_seconds=ttl_seconds)
    return FileLease(settings, hold_id, ttl_seconds=ttl_seconds)


def leased_file_response(
    conn: sqlite3.Connection,
    settings: Settings,
    path: Path,
    kind: str,
    now: datetime,
    **response_kwargs,
) -> LeasedFileResponse:
    """Build a preview/download response with a guaranteed version lease.

    Minimal api_admin preview call site::

        return media.leased_file_response(
            conn, settings, path, "preview", now,
            media_type=AUDIO_TYPES.get(ext, "application/octet-stream"),
            headers={"Accept-Ranges": "bytes"},
        )
    """

    lease = hold_version(conn, settings, path, kind, now)
    try:
        return LeasedFileResponse(path, lease=lease, **response_kwargs)
    except BaseException:
        lease.release()
        raise


def release_file_hold(conn: sqlite3.Connection, hold_id: str | None) -> None:
    if not hold_id:
        return
    conn.execute("DELETE FROM file_holds WHERE id = ?", (hold_id,))
    conn.commit()


def cleanup_file_holds(
    conn: sqlite3.Connection,
    now: datetime | None = None,
    *,
    active_hold_ids: set[str] | None = None,
) -> int:
    """Drop only holds that expired AND have no live owner in this process.

    An expired row alone is not proof of an orphan: a client can stall a
    transfer for longer than the TTL, and the response object still reads that
    exact version. A hold whose ``FileLease`` is alive is therefore kept no
    matter how old it looks; rows without a live owner (crash, lost response,
    previous process) are removed once the deadline passed. ``active_hold_ids``
    lets a caller freeze the snapshot for one sweep.
    """

    now = now or utcnow()
    active = active_hold_ids if active_hold_ids is not None else active_file_hold_ids()
    removed = 0
    for row in conn.execute("SELECT id, expires_at FROM file_holds").fetchall():
        if str(row["id"]) in active:
            continue
        expires = parse_iso(row["expires_at"])
        if expires is not None and expires <= now:
            conn.execute("DELETE FROM file_holds WHERE id = ?", (row["id"],))
            removed += 1
    if removed:
        conn.commit()
    return removed


def clear_file_holds(conn: sqlite3.Connection) -> int:
    """Drop all leases after a process restart (no response can survive it)."""

    count = conn.execute("SELECT COUNT(*) AS count FROM file_holds").fetchone()["count"]
    conn.execute("DELETE FROM file_holds")
    conn.commit()
    return int(count or 0)


def path_is_held(conn: sqlite3.Connection, path: Path) -> bool:
    """True while an active direct download/preview owns this exact version.

    A failure to read the lease table is treated as held: media must never be
    deleted from an unknown state.
    """

    key = _path_key(Path(path))
    try:
        for row in conn.execute("SELECT path FROM file_holds").fetchall():
            if _path_key(Path(str(row["path"]))) == key:
                return True
    except sqlite3.Error:
        LOGGER.warning("failed to check file holds for %s", path, exc_info=True)
        return True
    return False


def _retained_version_in_use(conn: sqlite3.Connection, row, path: Path) -> bool:
    """Protect the concrete retained version referenced by a consumer.

    The queue symlink may already point at a newer file after a replacement, so
    the current symlink target alone is not proof that the old request was
    released. The playback start snapshot carries the time boundary that
    identifies whether the running instance still uses this concrete version.
    """

    if path_is_held(conn, path):
        return True
    if _export_protects_path(conn, path):
        return True
    try:
        created = parse_iso(row["created_at"]) if row["created_at"] else None
        playback = conn.execute(
            "SELECT track_id, started_at FROM playback_state WHERE singleton = 1"
        ).fetchone()
        started = parse_iso(playback["started_at"]) if playback is not None else None
        if playback is not None and playback["track_id"] == row["track_id"]:
            if started is None or created is None or created >= started:
                # The replacement happened while this instance was already
                # playing or the start time is unknown: keep the old bytes.
                return True
        if playback is None:
            position = conn.execute(
                "SELECT 1 FROM queue_positions WHERE track_id = ? "
                "AND state = 'current' LIMIT 1",
                (row["track_id"],),
            ).fetchone()
            if position is not None:
                # Defensive: a current engine position without its playback
                # row is still an active consumer of the concrete version.
                return True
    except sqlite3.Error:
        LOGGER.warning("failed to resolve retained version state for %s", path, exc_info=True)
        return True
    # Prepared positions are intentionally not enough on their own: a
    # successful sync re-creates their requests against the current symlink,
    # which is the confirmed release of the old version. A failed sync blocks
    # all retained-file cleanup before this function is reached.
    return False


def _queue_link_targets(settings: Settings) -> set[Path]:
    """Absolute targets still referenced by the engine queue symlinks."""

    targets: set[Path] = set()
    link_dir = Path(settings.queue_link_dir)
    try:
        entries = list(link_dir.glob("*.mp3"))
    except OSError:
        return targets
    for entry in entries:
        try:
            if entry.is_symlink():
                targets.add(Path(os.readlink(entry)).resolve())
        except OSError:
            continue
    return targets


def cleanup_retained_files(conn: sqlite3.Connection, settings: Settings) -> int:
    """Delete replaced files once every consumer released them.

    Safe by construction: a failed unlink keeps the row for the next pass, the
    row is removed only after the file is gone, and an unresolved engine sync
    or an active export snapshot blocks deletion entirely.
    """

    rows = conn.execute(
        "SELECT * FROM retained_files ORDER BY id ASC"
    ).fetchall()
    if not rows:
        return 0
    if queue_sync_unresolved(conn):
        return 0
    links = _queue_link_targets(settings)
    removed = 0
    for row in rows:
        path = retained_path(settings, row["path"])
        if path is None:
            conn.execute("DELETE FROM retained_files WHERE id = ?", (row["id"],))
            continue
        if not is_relative_to(path, settings.music_dir):
            # Never delete outside the library; drop only the bookkeeping row.
            LOGGER.warning("retained file outside the library: %s", path)
            conn.execute("DELETE FROM retained_files WHERE id = ?", (row["id"],))
            continue
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in links:
            continue
        if conn.execute(
            "SELECT 1 FROM tracks WHERE path = ? LIMIT 1", (str(row["path"]),)
        ).fetchone() is not None:
            # Defensive: a retained path that some track still uses is never
            # deleted, even if the bookkeeping row is wrong.
            continue
        if _retained_version_in_use(conn, row, path):
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("failed to delete retained file %s", path, exc_info=True)
            continue
        conn.execute("DELETE FROM retained_files WHERE id = ?", (row["id"],))
        removed += 1
    conn.commit()
    return removed


PENDING_REASON_MESSAGES = {
    "current_track": "Трек ещё звучит в эфире — файл будет удалён после завершения или переключения.",
    "future_queue": "Трек ещё находится в будущих позициях очереди — файл будет удалён после освобождения очереди.",
    "queue_sync_failed": "Движок ещё не подтвердил новую очередь — удаление повторится автоматически.",
    "file_in_use": "Файл ещё используется для прослушивания или скачивания — удаление повторится автоматически.",
    "retained_in_use": "Заменённая версия файла ещё используется — удаление повторится автоматически.",
    "export_active": "Файл включён в незавершённый экспорт — удаление повторится автоматически.",
    "unlink_failed": "Не удалось удалить файл с диска — попытка будет повторена автоматически.",
    "cover_cleanup_failed": "Не удалось удалить обложку трека — попытка будет повторена автоматически.",
    "skip_failed": "Не удалось переключить движок с текущего трека — повторите удаление.",
    "path_outside_library": "Файл находится вне каталога медиатеки — автоматическое удаление файла невозможно.",
    "cleanup_pending": "Ожидается завершение очистки файла.",
}
PENDING_REASON_FALLBACK = "Удаление ожидает завершения очистки файла."
ERROR_REASONS = frozenset(
    {"unlink_failed", "cover_cleanup_failed", "path_outside_library"}
)


def pending_reason_text(code: str | None) -> str | None:
    """Human-readable explanation for a durable pending-delete reason."""

    if not code:
        return None
    text = str(code)
    return PENDING_REASON_MESSAGES.get(text, PENDING_REASON_FALLBACK)


def _track_path(settings: Settings, row) -> Path:
    stored = str(row["path"] or "")
    path = Path(stored)
    if not path.is_absolute():
        path = settings.music_dir / path
    return path


def _path_missing(path: Path) -> bool:
    """True only when lstat confirms the path does not exist.

    An unreadable path is not proof of deletion, so it is reported as present
    (and therefore not removed/confirmed). Broken symlinks count as present
    until explicitly removed.
    """

    try:
        os.lstat(path)
        return False
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _other_track_uses_path(
    conn: sqlite3.Connection, track_id: str, stored, path: Path
) -> bool:
    candidates = {str(stored or ""), str(path)}
    candidates.discard("")
    if not candidates:
        return False
    placeholders = ",".join("?" for _ in candidates)
    row = conn.execute(
        f"SELECT 1 FROM tracks WHERE id <> ? AND path IN ({placeholders}) LIMIT 1",
        (track_id, *sorted(candidates)),
    ).fetchone()
    return row is not None


def _other_track_uses_cover(
    conn: sqlite3.Connection, track_id: str, name: str
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM tracks WHERE id <> ? AND "
        "(cover_path = ? OR custom_cover_path = ?) LIMIT 1",
        (track_id, name, name),
    ).fetchone()
    return row is not None


def _set_pending_reason(
    conn: sqlite3.Connection,
    track_id: str,
    reason: str | None,
    *,
    now: datetime | None = None,
    detail: dict | None = None,
) -> None:
    """Persist the current real blocker for one pending deletion."""

    code = str(reason or "").strip()
    if not code:
        return
    row = conn.execute(
        "SELECT pending_delete, pending_delete_reason FROM tracks WHERE id = ?",
        (track_id,),
    ).fetchone()
    if row is None or not int(row["pending_delete"] or 0):
        return
    previous = row["pending_delete_reason"]
    conn.execute(
        "UPDATE tracks SET pending_delete_reason = ? WHERE id = ? AND pending_delete = 1",
        (code, track_id),
    )
    if previous == code:
        return
    payload = {"track_id": track_id, "reason": code}
    if detail:
        payload.update(detail)
    level = "error" if code in ERROR_REASONS else "info"
    db.log_event(
        conn,
        level,
        "media",
        pending_reason_text(code) or PENDING_REASON_FALLBACK,
        payload,
        at=to_iso(now),
    )


def mark_pending_reason(
    conn: sqlite3.Connection,
    track_id: str,
    reason: str | None,
    now: datetime | None = None,
) -> None:
    """Public helper for API/lifecycle code to persist a real blocker."""

    _set_pending_reason(conn, track_id, reason, now=now)


def _pending_block_reason(
    conn: sqlite3.Connection, settings: Settings, row
) -> str | None:
    """Return the real reason the engine still references this track."""

    track_id = str(row["id"])
    if is_track_current(conn, track_id):
        return "current_track"
    if track_has_future_positions(conn, track_id):
        return "future_queue"
    if queue_sync_unresolved(conn):
        return "queue_sync_failed"
    return None


def _purge_track_detailed(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    *,
    now: datetime | None = None,
) -> dict:
    """Delete every file owned by a track, then the row, or report the blocker.

    The function is deliberately two-phase: every shared reference, hold,
    export snapshot, engine reference and retained version is checked before
    any unlink. On a partial unlink failure the row stays pending with a
    durable reason so a later pass retries safely; the last DB step removes the
    track row only after all owned files were actually removed or confirmed
    absent (a shared file is preserved by reference integrity).
    """

    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        return {
            "deleted": True,
            "reason": None,
            "file_removed": True,
            "shared_file": False,
        }
    pending = bool(int(row["pending_delete"] or 0))
    path = _track_path(settings, row)
    missing_initial = _path_missing(path)
    shared = _other_track_uses_path(conn, track_id, row["path"], path)
    shared_initial = shared and not missing_initial

    def blocked(reason: str, *, detail: dict | None = None) -> dict:
        if pending:
            _set_pending_reason(conn, track_id, reason, now=now, detail=detail)
        return {
            "deleted": False,
            "reason": reason,
            "file_removed": _path_missing(path),
            "shared_file": shared_initial,
        }

    if not is_relative_to(path, settings.music_dir):
        if pending:
            warning_key = f"_warn:path-outside:{track_id}"
            if db.get_setting(conn, warning_key) != "1":
                db.set_setting(conn, warning_key, "1")
                db.log_event(
                    conn,
                    "error",
                    "media",
                    "Удаление трека отложено: путь вне медиатеки",
                    {"track_id": track_id, "path": str(row["path"] or "")},
                    at=to_iso(now),
                )
        return blocked("path_outside_library", detail={"path": str(row["path"] or "")})

    # Active audio version: never delete while a consumer still references it.
    if not missing_initial and not shared:
        if path_is_held(conn, path):
            return blocked("file_in_use", detail={"kind": "hold"})
        if _export_protects_path(conn, path) or _export_protects_track(conn, track_id):
            return blocked("export_active", detail={"kind": "audio"})

    # Replaced/retained versions owned by this track.
    retained_rows = conn.execute(
        "SELECT * FROM retained_files WHERE track_id = ? ORDER BY id ASC",
        (track_id,),
    ).fetchall()
    retained_delete: list[tuple[str, Path]] = []
    retained_drop: list[int] = []
    for retained in retained_rows:
        retained_file = retained_path(settings, retained["path"])
        if retained_file is None or not is_relative_to(
            retained_file, settings.music_dir
        ):
            # Never delete outside the library; drop only the bookkeeping row.
            if retained_file is not None:
                LOGGER.warning("retained file outside the library: %s", retained_file)
            retained_drop.append(int(retained["id"]))
            continue
        if _other_track_uses_path(
            conn, track_id, retained["path"], retained_file
        ) or _path_missing(retained_file):
            retained_drop.append(int(retained["id"]))
            continue
        if _export_protects_path(conn, retained_file):
            return blocked(
                "export_active",
                detail={"kind": "retained", "retained_id": int(retained["id"])},
            )
        if path_is_held(conn, retained_file) or _retained_version_in_use(
            conn, retained, retained_file
        ):
            return blocked(
                "retained_in_use",
                detail={"kind": "retained", "retained_id": int(retained["id"])},
            )
        retained_delete.append((int(retained["id"]), retained_file))

    # Covers that belong only to this track (shared covers are preserved).
    cover_targets: list[Path] = []
    for field in ("cover_path", "custom_cover_path"):
        raw_cover = row[field] if field in row.keys() else None
        if not raw_cover:
            continue
        name = str(raw_cover)
        if _other_track_uses_cover(conn, track_id, name):
            continue
        candidate = settings.cover_dir / name
        if not is_relative_to(candidate, settings.cover_dir):
            continue
        if _path_missing(candidate):
            continue
        cover_targets.append(candidate)

    # All preflight checks passed: perform the physical cleanup.
    if not missing_initial and not shared:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("failed to delete audio file %s", path, exc_info=True)
            return blocked("unlink_failed", detail={"kind": "audio", "path": str(path)})

    for cover_file in cover_targets:
        try:
            cover_file.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("failed to delete cover %s", cover_file, exc_info=True)
            return blocked(
                "cover_cleanup_failed",
                detail={"kind": "cover", "path": str(cover_file)},
            )

    for retained_id, retained_file in retained_delete:
        try:
            retained_file.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning(
                "failed to delete retained file %s", retained_file, exc_info=True
            )
            return blocked(
                "unlink_failed",
                detail={"kind": "retained", "retained_id": retained_id},
            )
        conn.execute("DELETE FROM retained_files WHERE id = ?", (retained_id,))
    for retained_id in retained_drop:
        conn.execute("DELETE FROM retained_files WHERE id = ?", (retained_id,))

    # Remove runtime symlinks for positions that are being discarded.
    for position in conn.execute(
        "SELECT id FROM queue_positions WHERE track_id = ?", (track_id,)
    ).fetchall():
        remove_queue_link(settings, str(position["id"]))
    conn.execute("DELETE FROM playlist_tracks WHERE track_id = ?", (track_id,))
    removed_positions = conn.execute(
        "DELETE FROM queue_positions WHERE track_id = ?", (track_id,)
    ).rowcount
    if removed_positions:
        from . import queue_engine

        queue_engine.bump_queue_revision(conn)
    from .enrichment import store as enrichment_store

    enrichment_store.cancel_track(conn, settings, track_id, now or utcnow())
    conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
    conn.execute(
        "DELETE FROM settings WHERE key = ?",
        (f"_warn:path-outside:{track_id}",),
    )
    return {
        "deleted": True,
        "reason": None,
        "file_removed": _path_missing(path),
        "shared_file": shared_initial,
    }


def purge_track(conn: sqlite3.Connection, settings: Settings, track_id: str) -> bool:
    """Delete the physical files first; keep the row when cleanup fails."""

    return bool(_purge_track_detailed(conn, settings, track_id)["deleted"])


def playlists_with_track(conn: sqlite3.Connection, track_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS count FROM playlist_tracks WHERE track_id = ?", (track_id,)
    ).fetchone()
    return int(row["count"] or 0)


def is_track_current(conn: sqlite3.Connection, track_id: str) -> bool:
    state = conn.execute("SELECT track_id FROM playback_state WHERE singleton = 1").fetchone()
    if state is not None and state["track_id"] == track_id:
        return True
    row = conn.execute(
        "SELECT 1 FROM queue_positions WHERE state = 'current' AND track_id = ? LIMIT 1",
        (track_id,),
    ).fetchone()
    return row is not None


def track_has_future_positions(conn: sqlite3.Connection, track_id: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM queue_positions WHERE track_id = ? "
            "AND state IN ('pending', 'prepared') LIMIT 1",
            (track_id,),
        ).fetchone()
        is not None
    )


def queue_sync_unresolved(conn: sqlite3.Connection) -> bool:
    """A failed sync means the engine may still reference the old queue."""

    return bool(db.get_setting(conn, "_engine_sync_error"))


def purge_confirmed(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    now: datetime | None = None,
) -> bool:
    """Purge a pending deletion only when every reference released the file."""

    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ?", (track_id,)
    ).fetchone()
    if row is None or not int(row["pending_delete"] or 0):
        return False
    reason = _pending_block_reason(conn, settings, row)
    if reason:
        _set_pending_reason(conn, track_id, reason, now=now)
        return False
    result = _purge_track_detailed(conn, settings, track_id, now=now)
    if not result["deleted"]:
        _set_pending_reason(conn, track_id, result["reason"], now=now)
        return False
    return True


def track_delete_status(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    *,
    path_hint: str | Path | None = None,
) -> dict:
    """Observable deletion state for API responses (pending/file_removed)."""

    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        file_removed = True
        shared_file = False
        if path_hint:
            hint = Path(str(path_hint))
            if not hint.is_absolute():
                hint = settings.music_dir / hint
            file_removed = _path_missing(hint)
            shared_file = not file_removed
        return {
            "deleted": True,
            "pending": False,
            "pending_delete": False,
            "pending_reason": None,
            "pending_reason_code": None,
            "file_removed": file_removed,
            "shared_file": shared_file,
        }
    pending = bool(int(row["pending_delete"] or 0))
    code = str(row["pending_delete_reason"] or "") if pending else ""
    if pending and not code:
        code = "cleanup_pending"
    path = _track_path(settings, row)
    file_removed = _path_missing(path)
    shared_file = (
        (not file_removed)
        and _other_track_uses_path(conn, track_id, row["path"], path)
    )
    return {
        "deleted": False,
        "pending": pending,
        "pending_delete": pending,
        "pending_reason": pending_reason_text(code) if pending else None,
        "pending_reason_code": code if pending else None,
        "file_removed": file_removed,
        "shared_file": shared_file,
    }


def _rearm_pending_after_track_delete(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    track_ids: set[str],
) -> None:
    """Let the queue replace a prepared transition head from a deleted row.

    A track-row deletion is not an explicit cancellation of the A -> B switch.
    Once the prepared head position is gone, ``ensure_queue`` selects the next
    playable track of the same target and cancels the switch only when the
    target playlist is deleted or has no track left.
    """

    from . import queue_engine

    head_id = queue_engine.pending_head_position_id(conn)
    if not head_id:
        return
    row = conn.execute(
        "SELECT track_id FROM queue_positions WHERE id = ?", (head_id,)
    ).fetchone()
    if row is not None and str(row["track_id"]) not in track_ids:
        return
    queue_engine.ensure_queue(conn, settings, now)


def delete_track(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    now: datetime,
    mode: str = "after",
) -> dict:
    if mode not in ("after", "now"):
        raise ApiError(422, "invalid_delete_mode", "Режим удаления должен быть after или now.")
    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    playlists_count = playlists_with_track(conn, track_id)
    was_current = is_track_current(conn, track_id)
    already_pending = bool(int(row["pending_delete"] or 0))
    initial_reason = "current_track" if was_current else "cleanup_pending"
    stamp = to_iso(now)
    conn.execute(
        "UPDATE tracks SET pending_delete = 1, "
        "pending_delete_reason = CASE "
        "WHEN pending_delete = 1 AND pending_delete_reason IS NOT NULL "
        "AND pending_delete_reason <> '' THEN pending_delete_reason ELSE ? END, "
        "pending_delete_at = COALESCE(pending_delete_at, ?), "
        "pending_delete_mode = CASE "
        "WHEN pending_delete = 1 AND pending_delete_mode = 'now' THEN 'now' ELSE ? END, "
        "updated_at = ? WHERE id = ?",
        (initial_reason, stamp, mode, stamp, track_id),
    )
    if conn.execute(
        "DELETE FROM queue_positions WHERE track_id = ? AND state IN ('pending', 'prepared')",
        (track_id,),
    ).rowcount:
        from . import queue_engine

        queue_engine.bump_queue_revision(conn)
    # Only after the row is unavailable may the queue choose B's next track.
    _rearm_pending_after_track_delete(conn, settings, now, {track_id})
    db.log_event(
        conn,
        "info",
        "media",
        "Трек исключён из медиатеки",
        {
            "track_id": track_id,
            "mode": mode,
            "current": was_current,
            "already_pending": already_pending,
        },
        at=stamp,
    )
    from .enrichment import store as enrichment_store

    enrichment_store.cancel_track(conn, settings, track_id, now)
    conn.commit()
    # The physical purge happens only after the rebuilt queue is confirmed by
    # the engine (or immediately when the station is stopped).
    return {
        "deleted": False,
        "pending": True,
        "playlists_count": playlists_count,
        "mode": mode,
        "current": was_current,
    }


def bulk_delete(
    conn: sqlite3.Connection,
    settings: Settings,
    track_ids: list[str],
    now: datetime,
    mode: str = "after",
) -> dict:
    if mode not in ("after", "now"):
        raise ApiError(422, "invalid_delete_mode", "Режим удаления должен быть after или now.")
    marked: list[str] = []
    not_found: list[str] = []
    current: list[str] = []
    stamp = to_iso(now)
    for raw in track_ids:
        track_id = str(raw or "")
        row = conn.execute("SELECT id FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            not_found.append(track_id)
            continue
        was_current = is_track_current(conn, track_id)
        initial_reason = "current_track" if was_current else "cleanup_pending"
        conn.execute(
            "UPDATE tracks SET pending_delete = 1, "
            "pending_delete_reason = CASE "
            "WHEN pending_delete = 1 AND pending_delete_reason IS NOT NULL "
            "AND pending_delete_reason <> '' THEN pending_delete_reason ELSE ? END, "
            "pending_delete_at = COALESCE(pending_delete_at, ?), "
            "pending_delete_mode = CASE "
            "WHEN pending_delete = 1 AND pending_delete_mode = 'now' THEN 'now' ELSE ? END, "
            "updated_at = ? WHERE id = ?",
            (initial_reason, stamp, mode, stamp, track_id),
        )
        if conn.execute(
            "DELETE FROM queue_positions WHERE track_id = ? "
            "AND state IN ('pending', 'prepared')",
            (track_id,),
        ).rowcount:
            from . import queue_engine

            queue_engine.bump_queue_revision(conn)
        marked.append(track_id)
        if was_current:
            current.append(track_id)
    _rearm_pending_after_track_delete(conn, settings, now, set(marked))
    db.log_event(
        conn,
        "info",
        "media",
        "Медиатека: удаление выбранных треков",
        {"marked": marked, "current": current},
        at=stamp,
    )
    from .enrichment import store as enrichment_store

    for track_id in marked:
        enrichment_store.cancel_track(conn, settings, track_id, now)
    conn.commit()
    return {
        "marked": marked,
        "deleted": [],
        "purged": [],
        "pending": [],
        "not_found": not_found,
        "current": current,
    }


def delete_pending_after_change(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime | None = None,
) -> list[str]:
    """Purge tracks whose removal was deferred until the engine moved on.

    Reasons are refreshed on every pass so a blocked track never remains an
    unexplained pending row. The pass commits its own durable changes: startup,
    stop, track-start callback and scheduler calls all rely on the cleanup
    surviving a later connection close.
    """

    rows = conn.execute(
        "SELECT * FROM tracks WHERE pending_delete = 1 ORDER BY rowid ASC"
    ).fetchall()
    if not rows:
        return []
    removed: list[str] = []
    for row in rows:
        track_id = str(row["id"])
        reason = _pending_block_reason(conn, settings, row)
        if reason:
            _set_pending_reason(conn, track_id, reason, now=now)
            continue
        result = _purge_track_detailed(conn, settings, track_id, now=now)
        if result["deleted"]:
            removed.append(track_id)
        else:
            _set_pending_reason(conn, track_id, result["reason"], now=now)
    conn.commit()
    return removed


def _validated_track_updates(fields: dict) -> dict:
    allowed = {"title", "artist", "album", "genre", "year"}
    updates: dict = {}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key == "year":
            if value in (None, ""):
                updates["year"] = None
            else:
                try:
                    year = int(value)
                except (TypeError, ValueError):
                    raise ApiError(
                        422, "invalid_field", "Год должен быть числом.", {"year": "Некорректный год."}
                    )
                if not (YEAR_MIN <= year <= YEAR_MAX):
                    raise ApiError(
                        422,
                        "invalid_field",
                        f"Год должен быть между {YEAR_MIN} и {YEAR_MAX}.",
                        {"year": "Некорректный год."},
                    )
                updates["year"] = year
        elif key == "title":
            title = str(value or "").strip()
            if not title:
                raise ApiError(
                    422, "invalid_field", "Название не может быть пустым.", {"title": "Укажите название."}
                )
            updates["title"] = title[:300]
        else:
            text = str(value or "").strip()
            updates[key] = text[:300] if text else None
    return updates


def update_metadata(
    conn: sqlite3.Connection,
    track_id: str,
    fields: dict,
    now: datetime,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    updates = _validated_track_updates(fields)
    if not updates:
        return row
    updates["updated_at"] = to_iso(now)
    assignments = ", ".join(f"{key} = ?" for key in updates)
    conn.execute(
        f"UPDATE tracks SET {assignments} WHERE id = ?",
        (*updates.values(), track_id),
    )
    conn.commit()
    return conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()


def update_track_atomic(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    fields: dict,
    cover_stream: BinaryIO | None,
    cover_action: str,
    now: datetime,
) -> sqlite3.Row:
    """Apply metadata and cover in one validated, all-or-nothing operation."""

    if cover_action not in ("keep", "replace", "revert"):
        raise ApiError(422, "invalid_cover_action", "cover_action должен быть keep, replace или revert.")
    if cover_action == "replace" and cover_stream is None:
        raise ApiError(422, "cover_required", "Для замены обложки передайте файл.")
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    updates = _validated_track_updates(fields)

    old_custom = row["custom_cover_path"]
    temp_path: Path | None = None
    new_relative: str | None = None
    new_final: Path | None = None
    if cover_action == "replace":
        temp_path, new_relative = prepare_custom_cover(settings, track_id, cover_stream)
        new_final = settings.cover_dir / new_relative
        try:
            os.replace(temp_path, new_final)
        except BaseException:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        temp_path = None
        updates["custom_cover_path"] = new_relative
    elif cover_action == "revert":
        updates["custom_cover_path"] = None

    updates["updated_at"] = to_iso(now)
    assignments = ", ".join(f"{key} = ?" for key in updates)
    started = not conn.in_transaction
    try:
        if started:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            f"UPDATE tracks SET {assignments} WHERE id = ?",
            (*updates.values(), track_id),
        )
        if started:
            conn.commit()
    except BaseException:
        if started:
            conn.rollback()
        if new_final is not None and old_custom != new_relative:
            try:
                new_final.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    if cover_action == "replace" and old_custom and old_custom != new_relative:
        remove_custom_cover(settings, old_custom)
    elif cover_action == "revert" and old_custom:
        remove_custom_cover(settings, old_custom)
    return conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
