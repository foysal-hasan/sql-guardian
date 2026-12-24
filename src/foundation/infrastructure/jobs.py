"""A job queue in Postgres. A job is saved in the same transaction as the change that needs it,
so neither can exist without the other. Workers take jobs with SKIP LOCKED and hold a lease."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from .database import Connection, Database

LEASE_SECONDS = 600
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class Job:
    id: UUID
    kind: str
    payload: dict[str, Any]
    org_id: UUID | None
    attempts: int

    @property
    def last_attempt(self) -> bool:
        return self.attempts >= MAX_ATTEMPTS


class PostgresJobs:
    """Adds jobs inside a caller's transaction."""

    def __init__(self, connection: Connection):
        self._db = connection

    async def add(
        self, kind: str, payload: dict[str, Any], org_id: UUID | None = None, delay_seconds: int = 0
    ) -> None:
        await self._db.execute(
            """INSERT INTO jobs (kind, payload, org_id, run_at)
               VALUES (%s, %s, %s, now() + make_interval(secs => %s))""",
            (kind, Jsonb(payload), org_id, delay_seconds),
        )


class JobRunnerStore:
    """What the worker needs: take, finish and postpone jobs."""

    def __init__(self, database: Database):
        self._database = database

    async def take(self) -> Job | None:
        async with self._database.transaction() as db:
            cursor = await db.execute(
                """UPDATE jobs SET attempts = attempts + 1, run_at = now() + make_interval(secs => %s)
                   WHERE id = (SELECT id FROM jobs WHERE failed_at IS NULL AND run_at <= now()
                               ORDER BY run_at FOR UPDATE SKIP LOCKED LIMIT 1)
                   RETURNING id, kind, payload, org_id, attempts""",
                (LEASE_SECONDS,),
            )
            row = await cursor.fetchone()
        return Job(**row) if row else None

    async def finish(self, job: Job) -> None:
        """Finished jobs are deleted, because payloads can hold personal data."""
        async with self._database.transaction() as db:
            await db.execute("DELETE FROM jobs WHERE id = %s", (job.id,))

    async def postpone(self, job: Job, error: str) -> None:
        async with self._database.transaction() as db:
            await db.execute(
                """UPDATE jobs SET last_error = %s, run_at = now() + make_interval(secs => %s),
                   failed_at = CASE WHEN %s THEN now() END WHERE id = %s""",
                (error[:1000], 5 * 4 ** (job.attempts - 1), job.last_attempt, job.id),
            )

    async def waiting(self) -> tuple[int, float, int]:
        """Jobs that are due, the age of the oldest in seconds, and failed jobs."""
        async with self._database.transaction() as db:
            cursor = await db.execute(
                """SELECT count(*) FILTER (WHERE failed_at IS NULL AND run_at <= now()) AS due,
                   coalesce(extract(epoch FROM now() - min(run_at) FILTER
                            (WHERE failed_at IS NULL AND run_at <= now())), 0)::float AS age,
                   count(*) FILTER (WHERE failed_at IS NOT NULL) AS failed FROM jobs"""
            )
            row = await cursor.fetchone()
        return (row["due"], row["age"], row["failed"]) if row else (0, 0.0, 0)
