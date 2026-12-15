"""Periodic platform domains monitor (same collector as the manual check)."""

from __future__ import annotations

import asyncio
import sys

from app.util import ApiError, utcnow

from . import domains
from .config import PlatformSettings


def main() -> int:
    settings = PlatformSettings.from_env()
    try:
        asyncio.run(domains.collect(settings, utcnow()))
    except ApiError as exc:
        # A periodic tick that overlaps an in-flight manual/periodic check has
        # nothing to do; the running check already owns the snapshot update.
        if exc.status_code == 409 and exc.code == "check_in_progress":
            return 0
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
