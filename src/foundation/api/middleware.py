"""Request ids, access logs, metrics, size limits and security headers."""

from __future__ import annotations

import re
import time
from uuid import uuid4

import structlog
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from foundation.infrastructure.metrics import REQUESTS

log = structlog.get_logger()
MAX_BODY = 5 * 1024 * 1024
REQUEST_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}
PAGE_POLICY = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


def route_pattern(scope: Scope) -> str:
    """The pattern, not the path, keeps the number of metric series small. A router only knows the end
    of its pattern, so the start (such as the product) comes from the path."""
    pattern = getattr(scope.get("route"), "path", None)
    if pattern is None:
        return "unmatched"
    start = scope["path"].split("/")[: -pattern.count("/")]
    return "/".join(start) + pattern


class TooLarge(Exception):
    pass


class RequestMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        given = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = given if REQUEST_ID.fullmatch(given) else uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started, status, received, responded = time.perf_counter(), 500, 0, False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY:
                raise TooLarge
            return message

        async def send_with_headers(message: Message) -> None:
            nonlocal status, responded
            if message["type"] == "http.response.start":
                status, responded = message["status"], True
                out = MutableHeaders(scope=message)
                out["x-request-id"] = request_id
                for name, value in HEADERS.items():
                    out[name] = value
                if out.get("content-type", "").startswith("text/html") and scope["path"] != "/docs":
                    out["content-security-policy"] = PAGE_POLICY
                # Pages and scripts are checked for a newer version each time, so an update shows at once.
                out["cache-control"] = "no-store" if scope["path"].startswith("/api/") else "no-cache"
            await send(message)

        try:
            length = headers.get(b"content-length", b"0")
            if length.isdigit() and int(length) > MAX_BODY:
                raise TooLarge
            await self.app(scope, limited_receive, send_with_headers)
        except TooLarge:
            if not responded:
                error = {"code": "too_large", "message": "The request is larger than 5 MB."}
                await JSONResponse(error, 413)(scope, receive, send_with_headers)
        except Exception:
            log.exception("request_failed", method=scope["method"], path=scope["path"])
            if not responded:
                error = {"code": "internal", "message": f"Something went wrong. Reference: {request_id}"}
                await JSONResponse(error, 500)(scope, receive, send_with_headers)
        finally:
            seconds = time.perf_counter() - started
            REQUESTS.labels(scope["method"], route_pattern(scope), status).observe(seconds)
            if not scope["path"].startswith(("/health", "/metrics")):
                log.info("request", method=scope["method"], path=scope["path"], status=status, ms=round(seconds * 1000))
