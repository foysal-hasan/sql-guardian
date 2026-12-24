"""JSON logs in production, readable logs in development."""

import logging
from typing import Any

import structlog
from structlog.tracebacks import ExceptionDictTransformer


class _TypesAndPlaces(ExceptionDictTransformer):
    """Leaves local variables and messages out, because they can hold what customers wrote."""

    def __init__(self) -> None:
        super().__init__(show_locals=False)

    def __call__(self, exc_info: structlog.typing.ExcInfo) -> list[dict[str, Any]]:
        found = super().__call__(exc_info)
        _clear(found)
        return found


def _clear(parts: list[dict[str, Any]]) -> None:
    for part in parts:
        part["exc_value"], part["exc_notes"] = "", []
        for inner in part["exceptions"]:
            _clear(inner)


TRACEBACKS = structlog.processors.ExceptionRenderer(_TypesAndPlaces())


def configure_logs(production: bool) -> None:
    renderer = structlog.processors.JSONRenderer() if production else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            TRACEBACKS if production else structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        cache_logger_on_first_use=True,
    )
