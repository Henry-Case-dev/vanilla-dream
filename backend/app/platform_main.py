"""ASGI entry point for the platform gateway (``uvicorn app.platform_main:app``)."""

from __future__ import annotations

from .platform.app import create_platform_app

app = create_platform_app()
