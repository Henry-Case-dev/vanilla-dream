"""Regression tests for portable temporary paths in hosted CI."""

from __future__ import annotations

import shutil
import socket
from pathlib import Path

from tests.helpers import short_temp_dir

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN_FRAGMENTS = (
    "/tmp/" + "opencode",
    "Temp\\" + "opencode",
    "/workspace/" + "vanilla-dream",
)


def test_short_temp_dir_is_af_unix_suitable_and_cleanable() -> None:
    directory = short_temp_dir("vd-reg-")
    socket_path = directory / "provision.sock"
    try:
        assert directory.is_dir()
        assert len(str(socket_path).encode("utf-8")) < 108
        if hasattr(socket, "AF_UNIX"):
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(str(socket_path))
            finally:
                server.close()
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert not directory.exists()


def test_test_sources_do_not_reference_harness_specific_temp_roots() -> None:
    roots = (
        ROOT / "backend" / "tests",
        ROOT / "frontend" / "tests",
        ROOT / "tests" / "e2e",
    )
    suffixes = {".py", ".ts", ".tsx", ".js", ".cjs", ".mjs"}
    offenders: list[str] = []
    for root in roots:
        for path in root.rglob("*"):
            if path.suffix not in suffixes or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for fragment in FORBIDDEN_FRAGMENTS:
                if fragment in text:
                    offenders.append(f"{path.relative_to(ROOT)}: {fragment!r}")
    assert offenders == []
