"""ASGI entry point for ``uvicorn app.main:app``."""

from .application import app

__all__ = ["app"]
