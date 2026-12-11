"""Compose the prototype deployment for the tests, without serving it."""

from typing import Any

from httk.serve.http import ServeApp
from startup_prototype import prototype_deployment

from mc_server import create_app


def create_prototype_app(public_base_url: str = "https://localhost:8000", **options: Any) -> ServeApp:
    """Return the prototype's application, with test options such as ``limits`` or ``sessions``."""
    return create_app(prototype_deployment(public_base_url), **options)
