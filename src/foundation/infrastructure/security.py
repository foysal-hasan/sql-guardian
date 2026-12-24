"""Password hashing and rate limits."""

from __future__ import annotations

import asyncio
import os

import structlog
from argon2 import PasswordHasher as Argon2
from argon2.exceptions import InvalidHashError, VerificationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from foundation.domain.errors import TooManyRequests, Unavailable

log = structlog.get_logger()

# Increase and set the expiry in one step, so a counter can never stay without an expiry.
WINDOW = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {n, redis.call('TTL', KEYS[1])}
"""


class Argon2Hasher:
    """Hashing uses 64 MiB and a full core for tens of milliseconds, so few run at once."""

    def __init__(self) -> None:
        self._argon2 = Argon2()
        self._slots = asyncio.Semaphore(max(1, min(4, (os.cpu_count() or 2) // 2)))
        self._decoy = self._argon2.hash("decoy")

    async def hash(self, password: str) -> str:
        async with self._slots:
            return await asyncio.to_thread(self._argon2.hash, password)

    async def verify(self, password_hash: str, password: str) -> bool:
        async with self._slots:
            return await asyncio.to_thread(self._verify, password_hash, password)

    def _verify(self, password_hash: str, password: str) -> bool:
        try:
            self._argon2.verify(password_hash or self._decoy, password)
        except (VerificationError, InvalidHashError):
            return False
        return bool(password_hash)


class RedisRateLimiter:
    def __init__(self, redis: Redis, prefix: str):
        self._prefix = prefix
        self._window = redis.register_script(WINDOW)

    async def check(self, key: str, limit: int, seconds: int, *, required: bool = False) -> None:
        try:
            count, left = await self._window(keys=[f"{self._prefix}:rate:{key}"], args=[seconds])
        except RedisError as e:
            log.error("rate_limiter_down", error=str(e))
            if required:
                raise Unavailable("Sign-in is paused for a moment. Try again shortly.") from e
            return
        if count > limit:
            raise TooManyRequests("Too many requests. Wait a moment and try again.", max(1, left))
