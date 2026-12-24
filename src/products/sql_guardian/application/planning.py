"""The background job that asks the AI for a staged plan and checks what comes back."""

from __future__ import annotations

import asyncio
from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound, Unavailable
from products.sql_guardian.domain.planning import INSTRUCTIONS, Plan, build_prompt, verify
from products.sql_guardian.domain.reviews import PlanStatus, Review, Status
from products.sql_guardian.domain.rules import RuleBook

from .ports import ReviewUnits
from .reviews import NOT_FOUND

PRODUCT = "sql-guardian"
PLAN_JOB = "sql_guardian.plan"
MAX_SCRIPT = 40_000  # A plan for a longer migration would not fit in one answer.


class Planning:
    def __init__(self, units: ReviewUnits, model: LanguageModel, rules: RuleBook):
        self._units, self._model, self._rules = units, model, rules

    async def start(self, org_id: UUID, review_id: UUID) -> Review:
        async with self._units(org_id) as unit:
            review = await unit.store.get(review_id)
            if review is None:
                raise NotFound(NOT_FOUND)
            if review.status is not Status.READY:
                raise Conflict("This migration has no finished check to plan from.")
            if len(review.script) > MAX_SCRIPT:
                raise InvalidInput(f"The AI plans migrations of up to {MAX_SCRIPT:,} characters. Split this one.")
            run = await unit.store.start_plan(review_id)
            if run is None:
                raise Conflict("A plan for this migration is being written already.")
            await unit.jobs.add(PLAN_JOB, {"review_id": str(review_id), "run": run}, org_id)
            started = await unit.store.get(review_id)
        if started is None:
            raise NotFound(NOT_FOUND)
        return started

    async def write(self, org_id: UUID, review_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            review, plan_name = await unit.store.get(review_id), await unit.store.plan_name()
        if review is None or review.analysis is None or not _is_current(review, run):
            return
        try:
            plan = await self._model.structured(
                org_id=org_id, plan=plan_name, product=PRODUCT, system=INSTRUCTIONS,
                prompt=build_prompt(review.script, review.analysis, review.rows), schema=Plan,
            )
        except (LimitReached, Unavailable) as e:
            await self._fail(org_id, review_id, run, e.message)
            return
        checked = await asyncio.to_thread(verify, plan, review.script, self._rules, review.version, review.rows)
        async with self._units(org_id) as unit:
            await unit.store.save_plan(review_id, run, checked)

    async def give_up(self, org_id: UUID, review_id: UUID, run: int) -> None:
        await self._fail(org_id, review_id, run, "The app failed while writing this plan. Ask again.")

    async def _fail(self, org_id: UUID, review_id: UUID, run: int, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.save_plan_failure(review_id, run, error)


def _is_current(review: Review, run: int) -> bool:
    return review.plan_status is PlanStatus.WORKING and review.plan_run == run
