"""Builds the shared services from settings. The API and the worker both start here."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from fastapi import APIRouter
from redis.asyncio import Redis

from foundation.application.accounts import Accounts
from foundation.application.ports import Embedder, LanguageModel, Mailer, RateLimiter
from foundation.config import Settings
from foundation.infrastructure.ai_budget import AiBudget
from foundation.infrastructure.claude import Claude
from foundation.infrastructure.database import Database
from foundation.infrastructure.embeddings import LocalEmbedder
from foundation.infrastructure.identity_store import PostgresIdentityUnits
from foundation.infrastructure.jobs import Job, JobRunnerStore
from foundation.infrastructure.mail import SmtpMailer
from foundation.infrastructure.security import Argon2Hasher, RedisRateLimiter

type JobHandler = Callable[[Job], Awaitable[None]]


@dataclass(frozen=True)
class Services:
    settings: Settings
    database: Database
    redis: Redis
    limiter: RateLimiter
    accounts: Accounts
    budget: AiBudget
    model: LanguageModel
    embedder: Embedder
    mailer: Mailer
    jobs: JobRunnerStore

    async def open(self) -> None:
        await self.database.open()

    async def close(self) -> None:
        await self.database.close()
        await self.redis.aclose()


@dataclass(frozen=True)
class ProductModule:
    """What a product adds to the service: routes and background jobs."""

    slug: str
    name: str
    summary: str  # One sentence for the home page.
    router: APIRouter
    jobs: Mapping[str, JobHandler] = field(default_factory=dict)
    needs_review: str = ""  # Who must approve it before customers can use it, such as "a lawyer".
    failed_jobs: Mapping[str, JobHandler] = field(default_factory=dict)  # Called after the last attempt.


type ProductFactory = Callable[[Services], ProductModule]


def build_services(
    settings: Settings, model: LanguageModel | None = None, embedder: Embedder | None = None
) -> Services:
    database = Database(settings.database_url, settings.db_pool_size)
    redis = Redis.from_url(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)
    budget = AiBudget(database, settings.ai_monthly_limit_micros)
    return Services(
        settings=settings,
        database=database,
        redis=redis,
        limiter=RedisRateLimiter(redis, settings.redis_prefix),
        accounts=Accounts(
            PostgresIdentityUnits(database), Argon2Hasher(), settings.public_url, settings.signups_open
        ),
        budget=budget,
        model=model or Claude(settings, budget),
        embedder=embedder or LocalEmbedder(),
        mailer=SmtpMailer(settings),
        jobs=JobRunnerStore(database),
    )
