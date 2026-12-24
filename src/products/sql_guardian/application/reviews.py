"""Adding migrations, checking them in the background, and recording decisions."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import Any
from uuid import UUID

from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound
from foundation.domain.plans import PLANS
from products.sql_guardian.domain.analysis import analyse
from products.sql_guardian.domain.reviews import Decision, Migration, Review, ReviewInfo, Status
from products.sql_guardian.domain.rules import RuleBook
from products.sql_guardian.domain.sql import SQLError

from .ports import ReviewUnits

CHECK_JOB = "sql_guardian.check"
MAX_ANALYSIS = 2_000_000  # characters of JSON
NOT_FOUND = "There is no such review."


class Reviews:
    def __init__(self, units: ReviewUnits, rules: RuleBook):
        self._units, self._rules = units, rules

    async def add(self, org_id: UUID, migration: Migration, actor: str) -> Review:
        if not migration.script.strip():
            raise InvalidInput("Paste the migration's SQL first.")
        async with self._units(org_id) as unit:
            await unit.store.lock_reviews()
            limit = PLANS[await unit.store.plan_name()].storage_items
            if await unit.store.count() >= limit:
                raise LimitReached(f"Your plan keeps {limit} reviews. Delete one or upgrade.")
            review_id = await unit.store.add(migration, actor)
            await unit.jobs.add(CHECK_JOB, {"review_id": str(review_id)}, org_id)
        return await self.get(org_id, review_id)

    async def check(self, org_id: UUID, review_id: UUID) -> None:
        async with self._units(org_id) as unit:
            review = await unit.store.get(review_id)
        if review is None or review.status is not Status.CHECKING:
            return
        try:
            analysis = await asyncio.to_thread(_analyse, review, self._rules)
        except SQLError as e:
            await self._fail(org_id, review_id, str(e))
            return
        async with self._units(org_id) as unit:
            await unit.store.save_analysis(review_id, analysis)

    async def give_up(self, org_id: UUID, review_id: UUID) -> None:
        await self._fail(org_id, review_id, "The app failed while checking this migration. Add it again.")

    async def get(self, org_id: UUID, review_id: UUID) -> Review:
        async with self._units(org_id) as unit:
            review = await unit.store.get(review_id)
        if review is None:
            raise NotFound(NOT_FOUND)
        return review

    async def list(self, org_id: UUID, before: UUID | None, limit: int) -> list[ReviewInfo]:
        async with self._units(org_id) as unit:
            return await unit.store.list(before, limit)

    async def decide(
        self, org_id: UUID, review_id: UUID, revision: int, decision: Decision, comment: str, actor: str
    ) -> Review:
        review = await self.get(org_id, review_id)
        if review.status is not Status.READY:
            raise Conflict("This migration has no finished check to decide on.")
        async with self._units(org_id) as unit:
            if not await unit.store.decide(review_id, revision, decision, comment.strip(), actor):
                raise Conflict("Someone else changed this decision. Open the review again to see it.")
        return await self.get(org_id, review_id)

    async def delete(self, org_id: UUID, review_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete(review_id):
                raise NotFound(NOT_FOUND)

    async def _fail(self, org_id: UUID, review_id: UUID, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.save_failure(review_id, error)


def _analyse(review: Review, rules: RuleBook) -> dict[str, Any]:
    analysis = asdict(analyse(review.script, rules, review.version, review.rows, review.implicit_transaction))
    if not analysis["statements"]:
        raise SQLError("There are no SQL statements in this text.")
    if len(json.dumps(analysis)) > MAX_ANALYSIS:
        raise SQLError("This migration has too many findings for one review. Split it into smaller files.")
    return analysis
