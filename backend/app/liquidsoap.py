"""Minimal client for the Liquidsoap command server (UNIX socket only)."""

from __future__ import annotations

import logging
import math
import re
import socket
import time
from pathlib import Path, PurePosixPath

LOGGER = logging.getLogger("vdradio.liquidsoap")

ALLOWED_COMMANDS = frozenset({"vd_sync", "vd_skip", "radio.skip", "vd_status"})
SKIP_COMMANDS = frozenset({"vd_skip", "radio.skip"})
END_MARKER = "END"
MAX_REPLY_BYTES = 65536
# Reconciliation status is a small, bounded reply. Keeping its own cap and
# timeout means a broken or noisy engine cannot stall the internal endpoint.
MAX_STATUS_BYTES = 8192
STATUS_TIMEOUT = 2.0
DONE_REPLIES = frozenset({"DONE", "DONE."})

# Position ids are 32-char lowercase hex (uuid4().hex). Any other value in a
# status reply is treated as an injected/malformed line, not as a real id.
POSITION_ID_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_TEXT_FIELD = 512

_STATUS_TEXT_FIELDS = frozenset({"instance", "current_path", "last_started", "status"})
_STATUS_INT_FIELDS = frozenset({"generation", "prepared", "primary", "engine_length"})
_STATUS_FLOAT_FIELDS = frozenset({"started", "synced_at", "last_started_at"})
_STATUS_FLAG_FIELDS = frozenset({"empty", "consistent"})
_STATUS_ID_FIELDS = frozenset({"current", "id", "primary_id"})
_STATUS_REQUIRED = frozenset(
    {
        "instance",
        "started",
        "generation",
        "current",
        "current_path",
        "last_started",
        "last_started_at",
        "prepared",
        "primary",
        "empty",
        "engine_length",
        "consistent",
        "status",
    }
)


def _safe_text(value: str, limit: int = MAX_TEXT_FIELD) -> str | None:
    if len(value) > limit:
        return None
    if any(ord(char) < 32 for char in value):
        return None
    return value


def _parse_int(value: str) -> int | None:
    try:
        number = int(value, 10)
    except (TypeError, ValueError):
        return None
    if number < 0 or number > 1_000_000:
        return None
    return number


def _parse_float(value: str) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _parse_flag(value: str) -> bool | None:
    if value == "1":
        return True
    if value == "0":
        return False
    return None


def _parse_sync_statuses(reply: str):
    """Parse ``OK / ok <id> / fail <id> / END`` without hiding duplicates."""

    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    if not lines or not lines[0].upper().startswith("OK") or lines[-1] != END_MARKER:
        return None, [], True
    statuses: dict[str, str] = {}
    duplicates: list[str] = []
    for line in lines[1:-1]:
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or parts[0] not in ("ok", "fail"):
            return None, [], True
        identifier = parts[1].strip()
        if not identifier:
            return None, [], True
        if identifier in statuses:
            duplicates.append(identifier)
        statuses[identifier] = parts[0]
    return statuses, duplicates, False


class LiquidsoapClient:
    def __init__(
        self,
        socket_path: Path | str,
        timeout: float = 5.0,
        socket_factory=None,
        status_timeout: float = STATUS_TIMEOUT,
        queue_link_dir: Path | str | None = None,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.timeout = timeout
        self.status_timeout = max(0.1, min(status_timeout, timeout))
        self._socket_factory = socket_factory or self._default_socket
        self._logged_unavailable = False
        # The engine's prepared paths are absolute POSIX paths under the queue
        # link directory. Settings default to <engine_dir>/queue, which is the
        # socket's sibling, so production needs no extra wiring. Tests and
        # custom deployments may pass the exact directory.
        socket_posix = PurePosixPath(str(socket_path).replace("\\", "/"))
        if queue_link_dir is None:
            self.queue_link_dir = socket_posix.parent / "queue"
        else:
            self.queue_link_dir = PurePosixPath(
                str(queue_link_dir).replace("\\", "/")
            )

    @staticmethod
    def _default_socket():
        if not hasattr(socket, "AF_UNIX"):
            raise OSError("AF_UNIX sockets are not supported by this platform")
        return socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    def _validated_current_path(
        self, path_value: str | None, current_id: str | None
    ) -> str | None:
        """Return the path only when it is the queue link for ``current_id``.

        The engine correlates tracks by the symlink path it was given:
        ``<queue_link_dir>/<position_id>.mp3``. A status reply that names a
        different id, a non-link path, or a path outside the queue directory is
        not trusted as the current track path.
        """

        if not isinstance(path_value, str) or path_value in ("", "-"):
            return None
        if not isinstance(current_id, str) or not POSITION_ID_RE.fullmatch(current_id):
            return None
        path = PurePosixPath(path_value)
        if not path.is_absolute() or ".." in path.parts:
            return None
        if path.parent != self.queue_link_dir:
            return None
        name = path.name
        if not name.endswith(".mp3"):
            return None
        derived_id = name[: -len(".mp3")]
        if derived_id != current_id or not POSITION_ID_RE.fullmatch(derived_id):
            return None
        return path_value

    def command(
        self,
        name: str,
        *,
        timeout: float | None = None,
        max_bytes: int = MAX_REPLY_BYTES,
    ) -> tuple[bool, str]:
        """Send one allow-listed command; return (ok, reply text).

        ``timeout`` is a total wall-clock budget for connect + write + all
        reads, not a per-recv timeout. The reply is read only until the first
        ``END`` line and never beyond ``max_bytes``. Anything the engine
        appends afterwards is ignored, so an embedded extra line cannot extend
        the protocol. A reply without ``END`` is never reported as success.
        """

        if name not in ALLOWED_COMMANDS:
            raise ValueError(f"command not allowed: {name}")
        read_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + read_timeout
        timed_out = False
        try:
            with self._socket_factory() as client:
                client.settimeout(read_timeout)
                client.connect(str(self.socket_path))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("liquidsoap command deadline exceeded")
                client.sendall((name + "\n").encode("utf-8"))
                chunks = []
                total = 0
                truncated = False
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    client.settimeout(min(read_timeout, remaining))
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        truncated = True
                        break
                    chunks.append(chunk)
                    text = b"".join(chunks).decode("utf-8", errors="replace")
                    if any(line.strip() == END_MARKER for line in text.splitlines()):
                        break
        except (OSError, ValueError) as exc:
            if not self._logged_unavailable:
                LOGGER.warning("liquidsoap command socket unavailable: %s", exc)
                self._logged_unavailable = True
            return False, ""
        self._logged_unavailable = False
        raw = b"".join(chunks).decode("utf-8", errors="replace")
        lines = []
        for line in raw.splitlines():
            lines.append(line)
            if line.strip() == END_MARKER:
                break
        reply = "\n".join(lines).strip()
        ended = bool(lines) and lines[-1].strip() == END_MARKER
        first_line = reply.splitlines()[0].strip().upper() if reply else ""
        ok = ended and first_line.startswith("OK")
        if not ok and ended and name in SKIP_COMMANDS:
            # Liquidsoap's builtin radio.skip answers "Done." while a registered
            # custom command (vd_skip) answers "OK".
            ok = first_line in DONE_REPLIES
        if truncated:
            LOGGER.warning("liquidsoap %s reply exceeded %d bytes", name, max_bytes)
        if timed_out:
            LOGGER.warning("liquidsoap %s command exceeded %.2fs total budget", name, read_timeout)
        return ok, reply

    def sync(self) -> bool:
        ok, _ = self.command("vd_sync")
        return ok

    def sync_report(self, expected_ids=None) -> dict:
        """Return the raw ``vd_sync`` reply plus legacy count details.

        When ``expected_ids`` is supplied, the reply is additionally checked
        for exactly those ids without duplicates. The raw ``reply`` string is
        never rewritten; the queue contract still parses it.
        """

        ok, reply = self.command("vd_sync")
        resolved: int | None = None
        failed: int | None = None
        if ok and reply:
            parts = reply.splitlines()[0].strip().split()
            if len(parts) >= 3:
                try:
                    resolved = int(parts[1])
                    failed = int(parts[2])
                except (TypeError, ValueError):
                    resolved = failed = None
            elif len(parts) == 2:
                try:
                    resolved = int(parts[1])
                except (TypeError, ValueError):
                    resolved = None
        report = {"ok": ok, "resolved": resolved, "failed": failed, "reply": reply}
        if expected_ids is not None:
            expected = [str(identifier) for identifier in expected_ids]
            statuses, duplicates, malformed = _parse_sync_statuses(reply)
            if malformed or statuses is None:
                report.update(
                    {
                        "statuses": {},
                        "accepted_ids": [],
                        "failed_ids": [],
                        "missing_ids": expected,
                        "duplicate_ids": [],
                        "extra_ids": [],
                        "matches": False,
                    }
                )
            else:
                missing = [identifier for identifier in expected if identifier not in statuses]
                extra = [identifier for identifier in statuses if identifier not in expected]
                report.update(
                    {
                        "statuses": statuses,
                        "accepted_ids": [
                            identifier
                            for identifier in expected
                            if statuses.get(identifier) == "ok"
                        ],
                        "failed_ids": [
                            identifier
                            for identifier in expected
                            if statuses.get(identifier) == "fail"
                        ],
                        "missing_ids": missing,
                        "duplicate_ids": duplicates,
                        "extra_ids": extra,
                        "matches": not missing and not duplicates and not extra,
                    }
                )
        return report

    def _parse_skip_reply(self, reply: str) -> dict:
        lines = [line.strip() for line in reply.splitlines() if line.strip()]
        first = lines[0].upper() if lines else ""
        base = {
            "ok": False,
            "head_id": None,
            "reason": "error",
            "unknown_command": False,
            "reply": reply,
        }
        if not lines or lines[-1] != END_MARKER:
            base["reason"] = "incomplete"
            return base
        if first == "OK" or first in DONE_REPLIES:
            base["ok"] = True
            base["reason"] = "ok"
            head_seen = False
            for line in lines[1:-1]:
                if line.upper().startswith("HEAD "):
                    if head_seen:
                        base["ok"] = False
                        base["head_id"] = None
                        base["reason"] = "malformed_skip"
                        return base
                    head_seen = True
                    value = line.split(" ", 1)[1].strip()
                    if value == "-":
                        base["reason"] = "ok_empty"
                    elif POSITION_ID_RE.fullmatch(value):
                        base["head_id"] = value
                    else:
                        # The skip itself succeeded, but an unverifiable head
                        # must never be reported as a real position id.
                        base["reason"] = "ok_unverified_head"
                else:
                    # A skip reply is exactly OK / head <id> / END. Any extra
                    # line (including a status marker) could inject a different
                    # head or success meaning, so reject the whole reply.
                    base["ok"] = False
                    base["head_id"] = None
                    base["reason"] = "malformed_skip"
                    return base
            return base
        if first == "EMPTY":
            base["reason"] = "empty"
            return base
        if "unknown command" in reply.lower():
            base["unknown_command"] = True
        return base

    def skip_report(self) -> dict:
        """Skip and report the new head when the engine can prove it."""

        parsed = self._parse_skip_reply(self.command("vd_skip")[1])
        if parsed["ok"]:
            return parsed
        if parsed["unknown_command"]:
            # Older engine script without vd_skip. The builtin reply is honest
            # for "skip issued" but carries no head information.
            ok, reply = self.command("radio.skip")
            if ok:
                return {
                    "ok": True,
                    "head_id": None,
                    "reason": "fallback",
                    "unknown_command": False,
                    "reply": reply,
                }
        return parsed

    def skip(self) -> bool:
        return bool(self.skip_report()["ok"])

    def status(self) -> dict:
        """Return a bounded, read-only engine status for reconciliation.

        ``available`` says whether the socket answered at all; ``ok`` says the
        reply matched the documented protocol exactly. A malformed or spoofed
        reply never contributes ids or queue facts. ``instance`` + ``generation``
        identify a sync inside one engine process; ``generation`` resets on an
        engine restart and is not the backend queue revision.
        """

        reply_timeout = min(self.timeout, self.status_timeout)
        ok, reply = self.command(
            "vd_status", timeout=reply_timeout, max_bytes=MAX_STATUS_BYTES
        )
        result: dict = {
            "ok": False,
            "available": False,
            "error": "unavailable",
            "instance": None,
            "started": None,
            "generation": None,
            "current_id": None,
            "current_path": None,
            "last_started": None,
            "last_started_at": None,
            "prepared_count": None,
            "prepared_ids": [],
            "primary_count": None,
            "primary_ids": [],
            "empty": None,
            "engine_length": None,
            "consistent": None,
            "reply": reply,
        }
        if not reply:
            return result

        result["available"] = True
        if not ok:
            result["error"] = "malformed_status"
            return result
        lines = [line.strip() for line in reply.splitlines() if line.strip()]
        if (
            not lines
            or lines[0].upper() != "OK"
            or lines[-1] != END_MARKER
            or len(lines) < 2
        ):
            result["error"] = "malformed_status"
            return result

        seen: set[str] = set()
        prepared_ids: list[str] = []
        primary_ids: list[str] = []
        values: dict[str, object] = {}
        malformed = False
        for line in lines[1:-1]:
            key, separator, value = line.partition(" ")
            value = value.strip()
            if not separator:
                malformed = True
                break
            lowered = key.lower()
            if lowered in _STATUS_ID_FIELDS:
                if lowered == "current":
                    if value != "-" and not POSITION_ID_RE.fullmatch(value):
                        malformed = True
                        break
                    if "current" in seen:
                        malformed = True
                        break
                    seen.add("current")
                    values["current"] = value
                    continue
                if not POSITION_ID_RE.fullmatch(value):
                    malformed = True
                    break
                if lowered == "id":
                    if value in prepared_ids:
                        # A duplicate positional id could otherwise make a
                        # non-prefix primary look consistent.
                        malformed = True
                        break
                    prepared_ids.append(value)
                elif lowered == "primary_id":
                    if value in primary_ids:
                        malformed = True
                        break
                    primary_ids.append(value)
                continue
            if lowered in seen:
                # Duplicate singleton fields are how an extra line could try to
                # replace an earlier fact. Reject the whole reply.
                malformed = True
                break
            seen.add(lowered)
            if lowered in _STATUS_TEXT_FIELDS:
                text = _safe_text(value, 128 if lowered == "instance" else MAX_TEXT_FIELD)
                if text is None:
                    malformed = True
                    break
                values[lowered] = text
            elif lowered in _STATUS_INT_FIELDS:
                number = _parse_int(value)
                if number is None:
                    malformed = True
                    break
                values[lowered] = number
            elif lowered in _STATUS_FLOAT_FIELDS:
                number = _parse_float(value)
                if number is None:
                    malformed = True
                    break
                values[lowered] = number
            elif lowered in _STATUS_FLAG_FIELDS:
                flag = _parse_flag(value)
                if flag is None:
                    malformed = True
                    break
                values[lowered] = flag
            else:
                malformed = True
                break

        missing = _STATUS_REQUIRED - set(values)
        prepared_count = values.get("prepared")
        primary_count = values.get("primary")
        if (
            malformed
            or missing
            or not isinstance(prepared_count, int)
            or not isinstance(primary_count, int)
            or len(prepared_ids) != prepared_count
            or len(primary_ids) != primary_count
        ):
            result["error"] = "malformed_status"
            return result

        engine_length = values.get("engine_length")
        empty = values.get("empty")
        reported_consistent = values.get("consistent")
        if not isinstance(engine_length, int):
            result["error"] = "malformed_status"
            return result
        current_id = values.get("current")
        current_is_none = not isinstance(current_id, str) or current_id == "-"
        # ``empty`` means no current instance AND no prepared queue. A playing
        # track with an empty prepared window is not "empty".
        expected_empty = engine_length == 0 and current_is_none
        consistent = bool(reported_consistent)
        if prepared_count != engine_length:
            consistent = False
        if empty != expected_empty:
            consistent = False
        # The primary (prefetch) queue is an ordered prefix of the prepared
        # projection, not merely a subset.
        if primary_ids != prepared_ids[: len(primary_ids)]:
            consistent = False

        current_path_raw = values.get("current_path")
        last_started = values.get("last_started")
        current_id_value = (
            current_id
            if isinstance(current_id, str) and current_id != "-"
            else None
        )
        valid_current_path = self._validated_current_path(
            current_path_raw, current_id_value
        )
        if current_id_value is None:
            # No current track: the path must be absent too.
            if current_path_raw not in (None, "-"):
                consistent = False
        elif valid_current_path is None:
            # Playing track with a mismatched or non-queue-link path is not
            # trustworthy; never return the raw spoofed path as current.path.
            consistent = False
        result.update(
            {
                "ok": True,
                "error": None,
                "instance": values.get("instance"),
                "started": values.get("started"),
                # Per-process sync counter, reset by an engine restart. It is
                # not the backend queue revision; pair it with ``instance``.
                "generation": values.get("generation"),
                "current_id": current_id_value,
                "current_path": valid_current_path,
                "last_started": (
                    last_started
                    if isinstance(last_started, str) and last_started != "-"
                    else None
                ),
                "last_started_at": values.get("last_started_at"),
                "prepared_count": prepared_count,
                "prepared_ids": prepared_ids,
                "primary_count": primary_count,
                "primary_ids": primary_ids,
                "empty": expected_empty,
                "engine_length": engine_length,
                "consistent": consistent,
            }
        )
        return result
