"""Keeps what people wrote out of logs and of the job table, which both keep the text of an error."""

from __future__ import annotations

import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .errors import AppError


class HiddenError(Exception):
    """An unexpected error without its message, which can quote a row or a text."""


def describe(error: BaseException) -> str:
    """The type of an error and where it happened."""
    if isinstance(error, HiddenError):
        return str(error)  # It already says what happened, and where.
    frames = traceback.extract_tb(error.__traceback__)
    place = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    return f"{type(error).__name__}{place}"


@contextmanager
def hidden_details() -> Iterator[None]:
    """For work on private data. Only the type and the place of an unexpected error leave this block."""
    try:
        yield
    except (AppError, HiddenError):
        raise
    except Exception as e:
        raise HiddenError(describe(e)) from None
