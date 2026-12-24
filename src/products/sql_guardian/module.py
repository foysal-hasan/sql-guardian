"""Connects the parts of SQL guardian and hands them to the service."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.planning import PLAN_JOB, PRODUCT, Planning
from .application.reviews import CHECK_JOB, Reviews
from .domain.rules import RuleBook
from .infrastructure.store import PostgresReviewUnits

DATA = Path(__file__).parent / "data"


def load_rules() -> RuleBook:
    return RuleBook(json.loads((DATA / "rules.json").read_text(encoding="utf-8")))


def create(services: Services) -> ProductModule:
    units, rules = PostgresReviewUnits(services.database), load_rules()
    reviews, planning = Reviews(units, rules), Planning(units, services.model, rules)

    async def check(job: Job) -> None:
        await reviews.check(*_target(job))

    async def check_failed(job: Job) -> None:
        await reviews.give_up(*_target(job))

    async def plan(job: Job) -> None:
        await planning.write(*_target(job), job.payload["run"])

    async def plan_failed(job: Job) -> None:
        await planning.give_up(*_target(job), job.payload["run"])

    return ProductModule(
        slug=PRODUCT,
        name="SQL guardian",
        summary="Find the locks, rewrites and data loss in a PostgreSQL migration before you run it.",
        router=build_router(reviews, planning, (DATA / "example.sql").read_text(encoding="utf-8")),
        jobs={CHECK_JOB: check, PLAN_JOB: plan},
        failed_jobs={CHECK_JOB: check_failed, PLAN_JOB: plan_failed},
    )


def _target(job: Job) -> tuple[UUID, UUID]:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id, UUID(job.payload["review_id"])
