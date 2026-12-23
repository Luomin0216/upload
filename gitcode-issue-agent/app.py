"""Stable ASGI target for existing uvicorn app:app deployments."""
from forge.server import app, db

__all__ = ["app", "db"]
