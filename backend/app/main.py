"""ASGI entry point retained for existing launchers and deployments."""

from backend.app.factory import create_app

__all__ = ["app", "create_app"]

app = create_app()
