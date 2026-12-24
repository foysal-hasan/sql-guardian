"""Assembles the HTTP service from the foundation and the installed products."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, generate_latest, multiprocess
from redis.exceptions import RedisError

from foundation.domain.errors import (
    AppError,
    Conflict,
    Forbidden,
    InvalidInput,
    LimitReached,
    NotFound,
    TooManyRequests,
    Unauthenticated,
    Unavailable,
)
from foundation.services import ProductFactory, Services

from .accounts import account, auth
from .middleware import RequestMiddleware

log = structlog.get_logger()
WEB = Path(__file__).parent.parent / "web"
STATUS: dict[type[AppError], int] = {
    InvalidInput: 422, Unauthenticated: 401, Forbidden: 403, NotFound: 404, Conflict: 409,
    LimitReached: 402, TooManyRequests: 429, Unavailable: 503,
}


async def show_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, AppError)  # noqa: S101
    headers = {"Retry-After": str(error.retry_after)} if isinstance(error, TooManyRequests) else None
    body = {"code": error.code, "message": error.message}
    return JSONResponse(body, STATUS.get(type(error), 400), headers=headers)


async def show_validation_error(_: Request, error: Exception) -> Response:
    """Leaves the input out of the reply: it can be large, private or impossible to encode."""
    assert isinstance(error, RequestValidationError)  # noqa: S101
    detail = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in error.errors()]
    return Response(json.dumps({"detail": detail}), 422, media_type="application/json")


health = APIRouter(include_in_schema=False)


@health.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@health.get("/health/ready")
async def ready(request: Request) -> JSONResponse:
    services: Services = request.app.state.services
    try:
        async with asyncio.timeout(4):
            await services.database.ping()
            await services.redis.ping()
    except (TimeoutError, AppError, RedisError) as e:
        log.warning("not_ready", error=str(e))
        return JSONResponse({"status": "not ready"}, 503)
    return JSONResponse({"status": "ok"})


@health.get("/metrics")
def metrics() -> Response:
    """Not public: the proxy refuses this path."""
    registry = REGISTRY
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:  # Several server processes: add their numbers up.
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


def create_app(services: Services, factories: Sequence[ProductFactory]) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await services.open()
        yield
        await services.close()

    app = FastAPI(title="AI products", version="1.0.0", lifespan=lifespan, redoc_url=None)
    app.state.services = services
    app.add_exception_handler(AppError, show_error)
    app.add_exception_handler(RequestValidationError, show_validation_error)
    app.add_middleware(RequestMiddleware)
    app.include_router(health)
    app.include_router(auth, prefix="/api/v1")
    app.include_router(account, prefix="/api/v1")
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    installed = [factory(services) for factory in factories]
    products = [p for p in installed if services.settings.offers(p.slug, p.needs_review)]
    for product in products:
        app.include_router(product.router, prefix=f"/api/v1/{product.slug}")

    @app.get("/api/v1/products", tags=["Account"])
    def list_products() -> list[dict[str, str]]:
        """The products of this service."""
        return [{"slug": p.slug, "name": p.name, "summary": p.summary} for p in products]

    @app.get("/login", include_in_schema=False)
    def login_page() -> FileResponse:
        return FileResponse(WEB / "login.html")

    @app.get("/account", include_in_schema=False)
    def account_page() -> FileResponse:
        return FileResponse(WEB / "account.html")

    @app.get("/", include_in_schema=False)
    def home_page() -> FileResponse:
        return FileResponse(WEB / "home.html")

    for product in products:
        pages = Path(WEB.parent.parent / "products" / product.slug.replace("-", "_") / "web")
        app.mount(f"/{product.slug}", StaticFiles(directory=pages, html=True), name=product.slug)
    return app
