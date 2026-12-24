"""`uvicorn --factory entrypoints.api:create` starts the HTTP service."""

from fastapi import FastAPI

from foundation.api.app import create_app
from foundation.config import get_settings
from foundation.infrastructure.logs import configure_logs
from foundation.services import build_services
from products import PRODUCTS


def create() -> FastAPI:
    settings = get_settings()
    configure_logs(settings.environment == "production")
    return create_app(build_services(settings), PRODUCTS)
