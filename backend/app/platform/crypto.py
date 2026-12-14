"""Small authenticated at-rest encryption for stored provider keys.

Uses only the standard library: a per-installation 0600 secret file supplies a
key; values are encrypted with HMAC-SHA256 counter-mode keystream and an
encrypt-then-MAC tag. The plaintext key is never logged or returned by the API.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

SECRET_FILE_NAME = "platform.secret"
_PREFIX = "v1:"


def _secret_path(db_path: Path) -> Path:
    return Path(db_path).parent / SECRET_FILE_NAME


def _load_or_create_at(path: Path) -> bytes:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Import/create must stay safe on a read-only or unavailable path; the
        # caller keeps a process-local secret instead of crashing startup.
        return secrets.token_bytes(32)
    try:
        raw = path.read_bytes()
        if len(raw) >= 32:
            return raw[:32]
    except OSError:
        pass
    secret = secrets.token_bytes(32)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, secret)
            os.fsync(fd)
        finally:
            os.close(fd)
    except FileExistsError:
        try:
            raw = path.read_bytes()
            if len(raw) >= 32:
                return raw[:32]
        except OSError:
            pass
    except OSError:
        # Tests may provide a read-only parent; keep the secret in memory for
        # this process only rather than crashing startup.
        return secret
    return secret


def load_or_create_secret(db_path: Path) -> bytes:
    return _load_or_create_at(_secret_path(db_path))


def load_platform_secret(settings) -> bytes:
    override = getattr(settings, "platform_secret_file", None)
    if override:
        return _load_or_create_at(Path(override))
    return load_or_create_secret(Path(settings.db_path))


def _subkey(secret: bytes, label: bytes) -> bytes:
    return hmac.new(secret, label, hashlib.sha256).digest()


def encrypt_secret(secret: bytes, value: str) -> str:
    if not value:
        return ""
    nonce = os.urandom(16)
    enc_key = _subkey(secret, b"vd-platform-enc")
    mac_key = _subkey(secret, b"vd-platform-mac")
    plaintext = value.encode("utf-8")
    stream = bytearray()
    counter = 0
    while len(stream) < len(plaintext):
        stream.extend(
            hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        )
        counter += 1
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return _PREFIX + base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")


def decrypt_secret(secret: bytes, token: str | None) -> str:
    if not token:
        return ""
    if not token.startswith(_PREFIX):
        return ""
    try:
        raw = base64.urlsafe_b64decode(token[len(_PREFIX):].encode("ascii"))
    except (ValueError, TypeError):
        return ""
    if len(raw) < 48:
        return ""
    nonce, tag, ciphertext = raw[:16], raw[16:48], raw[48:]
    enc_key = _subkey(secret, b"vd-platform-enc")
    mac_key = _subkey(secret, b"vd-platform-mac")
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return ""
    stream = bytearray()
    counter = 0
    while len(stream) < len(ciphertext):
        stream.extend(
            hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        )
        counter += 1
    try:
        return bytes(a ^ b for a, b in zip(ciphertext, stream)).decode("utf-8")
    except UnicodeDecodeError:
        return ""


def key_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def key_identifier(secret: str | bytes | None, value: str) -> str:
    """Return a non-reversible, secret-keyed opaque identifier for an ANU key.

    The raw SHA-256 digest of a provider key must never leave the platform or
    be persisted as a station marker. This HMAC is stable for the same key and
    platform secret, differs for every key, and cannot be computed without the
    platform secret.
    """

    if not value or secret is None:
        return ""
    key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if not key:
        return ""
    message = b"anu-key-id:" + key_digest(value).encode("ascii")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def derive_station_token(secret: str | bytes | None, station_id: str) -> str:
    """Derive the per-station platform service token.

    Formula: HMAC-SHA256(key = platform secret bytes (raw 32-byte
    ``platform.secret`` file, or string key material), message = station_id
    UTF-8 bytes) encoded as lowercase hex. Matches
    deploy/station_provision.py ``platform_station_token``.
    """

    if secret is None:
        return ""
    key = (
        secret.encode("utf-8")
        if isinstance(secret, str)
        else bytes(secret)
    )
    if not key or not station_id:
        return ""
    return hmac.new(key, str(station_id).encode("utf-8"), hashlib.sha256).hexdigest()


def station_token_for_settings(settings, station_id: str) -> str:
    """Per-station service token from ``platform.secret`` + station id.

    Matches deploy/station_provision.py ``platform_station_token``:
    HMAC-SHA256(secret_file[:32], station_id UTF-8) hex.
    """

    return derive_station_token(load_platform_secret(settings), station_id)
