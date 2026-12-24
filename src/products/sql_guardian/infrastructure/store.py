"""Reviews in Postgres. Row-level security limits every query to one organization, and every query names it."""

from __future__ import annotations

import builtins
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.sql_guardian.domain.reviews import Decision, Migration, PlanStatus, Review, ReviewInfo, Status

INFO = "id, name, status, score, level, decision, created_by, created_at"
DETAILS = """script, version, table_rows AS rows, implicit_transaction, error, analysis, plan_status, plan_run, plan,
    plan_error, comment, decided_by, revision"""


class PostgresReviews(OrganizationStore):
    async def plan_name(self) -> str:
        row = await self._one("SELECT plan FROM organizations WHERE id = %(org)s")
        return row["plan"] if row else "free"

    async def lock_reviews(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('sql_guardian:' || %(org)s::text, 0))")

    async def count(self) -> int:
        row = await self._one("SELECT count(*) AS n FROM sql_guardian_reviews WHERE org_id = %(org)s")
        return row["n"] if row else 0

    async def add(self, migration: Migration, actor: str) -> UUID:
        row = await self._one(
            """INSERT INTO sql_guardian_reviews
                 (org_id, name, script, version, table_rows, implicit_transaction, created_by)
               VALUES (%(org)s, %(name)s, %(script)s, %(version)s, %(rows)s, %(implicit)s, %(actor)s) RETURNING id""",
            name=migration.name, script=migration.script, version=migration.version,
            rows=Jsonb(dict(migration.rows)), implicit=migration.implicit_transaction, actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def get(self, review_id: UUID) -> Review | None:
        row = await self._one(
            f"SELECT {INFO}, {DETAILS} FROM sql_guardian_reviews WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=review_id,
        )
        if row is None:
            return None
        values: Row = _typed(row) | {"plan_status": PlanStatus(row["plan_status"])}
        return Review(**values)

    async def list(self, before: UUID | None, limit: int) -> builtins.list[ReviewInfo]:
        older = " AND id < %(before)s" if before else ""
        cursor = await self._db.execute(
            f"""SELECT {INFO} FROM sql_guardian_reviews WHERE org_id = %(org)s{older}
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            {"org": self._org, "before": before, "limit": limit},
        )
        return [ReviewInfo(**_typed(r)) for r in await cursor.fetchall()]

    async def delete(self, review_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM sql_guardian_reviews WHERE org_id = %(org)s AND id = %(id)s", id=review_id
        )

    async def save_analysis(self, review_id: UUID, analysis: Mapping[str, Any]) -> bool:
        return await self._changed(
            """UPDATE sql_guardian_reviews SET status = 'ready', analysis = %(analysis)s, score = %(score)s,
               level = %(level)s WHERE org_id = %(org)s AND id = %(id)s AND status = 'checking'""",
            id=review_id, analysis=Jsonb(dict(analysis)), score=analysis["score"], level=analysis["level"],
        )

    async def save_failure(self, review_id: UUID, error: str) -> bool:
        return await self._changed(
            """UPDATE sql_guardian_reviews SET status = 'failed', error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'checking'""",
            id=review_id, error=error,
        )

    async def start_plan(self, review_id: UUID) -> int | None:
        row = await self._one(
            """UPDATE sql_guardian_reviews SET plan_status = 'working', plan_run = plan_run + 1, plan_error = NULL
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'ready' AND plan_status <> 'working'
               RETURNING plan_run""",
            id=review_id,
        )
        return row["plan_run"] if row else None

    async def save_plan(self, review_id: UUID, run: int, plan: Mapping[str, Any]) -> bool:
        return await self._changed(
            """UPDATE sql_guardian_reviews SET plan_status = 'ready', plan = %(plan)s
               WHERE org_id = %(org)s AND id = %(id)s AND plan_run = %(run)s AND plan_status = 'working'""",
            id=review_id, run=run, plan=Jsonb(dict(plan)),
        )

    async def save_plan_failure(self, review_id: UUID, run: int, error: str) -> bool:
        return await self._changed(
            """UPDATE sql_guardian_reviews SET plan_status = 'failed', plan_error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND plan_run = %(run)s AND plan_status = 'working'""",
            id=review_id, run=run, error=error,
        )

    async def decide(
        self, review_id: UUID, revision: int, decision: Decision, comment: str, actor: str
    ) -> bool:
        return await self._changed(
            """UPDATE sql_guardian_reviews SET decision = %(decision)s, comment = %(comment)s, decided_by = %(actor)s,
               revision = revision + 1
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'ready' AND revision = %(revision)s""",
            id=review_id, revision=revision, decision=decision.value, comment=comment, actor=actor,
        )


def _typed(row: Row) -> Row:
    return row | {"status": Status(row["status"]), "decision": Decision(row["decision"])}


@dataclass(frozen=True)
class ReviewSession:
    store: PostgresReviews
    jobs: PostgresJobs


class PostgresReviewUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[ReviewSession]:
        async with self._database.transaction(org_id) as connection:
            yield ReviewSession(PostgresReviews(connection, org_id), PostgresJobs(connection))
