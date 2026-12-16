"""User-facing error text sanitization at the station API boundary.

Raw systemctl output, tracebacks, exception strings and filesystem paths are
diagnostic details: they belong in the protected service log, never in an API
response or the persisted ``engine_last_error`` value. Known failures use short
Russian messages with a separate ``error_id``/``correlation_id``.
"""

from __future__ import annotations

MAX_USER_ERROR_LENGTH = 240

DEFAULT_ENGINE_ERROR = (
    "Не удалось выполнить действие с движком. Проверьте службу и журнал."
)
DEFAULT_OPERATION_ERROR = "Не удалось выполнить операцию эфира."

_RAW_MARKERS = (
    "traceback",
    "exception",
    "stdout",
    "stderr",
    "systemctl",
    "liquidsoap command socket",
    "errno",
    "no such file or directory",
    "permission denied",
    "connection refused",
    "connection reset",
    "timed out",
    "timeout expired",
    "failed to",
    "filenotfounderror",
    "urlerror",
    "runtimeerror",
    "oserror",
    "jsondecodeerror",
)
_RAW_SYMBOLS = ("/", "\\", "`", '"', "'", "=", "{", "}")


def sanitize_log_detail(value: object, limit: int = 500) -> str:
    """Sanitize raw transport detail for the protected service log only."""

    text = str(value or "")
    text = "".join(
        ch if (ch in "\t" or ord(ch) >= 0x20) and ch != "\x7f" else " " for ch in text
    )
    return " ".join(text.split())[:limit]


def sanitize_user_error(
    value: object,
    *,
    fallback: str | None = None,
) -> str | None:
    """Return a short user-safe message, or ``fallback`` for raw/internal text."""

    raw = str(value or "")
    if not raw.strip():
        return None
    if "\n" in raw or "\r" in raw:
        return fallback
    text = " ".join(raw.split())
    if len(text) > MAX_USER_ERROR_LENGTH:
        return fallback
    lowered = text.lower()
    if any(marker in lowered for marker in _RAW_MARKERS):
        return fallback
    if any(symbol in raw for symbol in _RAW_SYMBOLS):
        return fallback
    return text
