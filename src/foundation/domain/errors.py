"""Failures every layer can raise. Messages are safe to show to users."""


class AppError(Exception):
    code = "error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class InvalidInput(AppError):
    code = "invalid_input"


class Unauthenticated(AppError):
    code = "unauthenticated"


class Forbidden(AppError):
    code = "forbidden"


class NotFound(AppError):
    code = "not_found"


class Conflict(AppError):
    code = "conflict"


class LimitReached(AppError):
    """A plan or spending limit. Waiting a few seconds does not help."""

    code = "limit_reached"


class TooManyRequests(AppError):
    code = "too_many_requests"

    def __init__(self, message: str, retry_after: int):
        super().__init__(message)
        self.retry_after = retry_after


class Unavailable(AppError):
    """A dependency is temporarily down. Trying again later can work."""

    code = "unavailable"
