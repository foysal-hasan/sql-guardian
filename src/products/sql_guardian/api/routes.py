"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from foundation.api.dependencies import PrincipalDep
from products.sql_guardian.application.planning import Planning
from products.sql_guardian.application.reviews import Reviews

from .schemas import DecisionIn, ReviewIn, ReviewInfoOut, ReviewOut

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return reviews older than this id")]


def build_router(reviews: Reviews, planning: Planning, example: str) -> APIRouter:
    router = APIRouter(tags=["SQL guardian"])

    @router.post("/reviews", status_code=202)
    async def add_review(body: ReviewIn, who: PrincipalDep) -> ReviewOut:
        """The check runs in the background. Read the review until its status is no longer `checking`.
        Your SQL is read, never run."""
        return ReviewOut.model_validate(await reviews.add(who.org_id, body.migration(), who.actor))

    @router.get("/reviews")
    async def list_reviews(who: PrincipalDep, before: Before = None, limit: Limit = 50) -> list[ReviewInfoOut]:
        """Your organization's reviews with their score and decision, newest first."""
        return [ReviewInfoOut.model_validate(r) for r in await reviews.list(who.org_id, before, limit)]

    @router.get("/reviews/{review_id}")
    async def get_review(review_id: UUID, who: PrincipalDep) -> ReviewOut:
        """One review with its SQL, the findings, the AI plan and the decision."""
        return ReviewOut.model_validate(await reviews.get(who.org_id, review_id))

    @router.post("/reviews/{review_id}/plan", status_code=202)
    async def write_plan(review_id: UUID, who: PrincipalDep) -> ReviewOut:
        """Sends the migration to the AI. Read the review until `plan_status` is no longer `working`."""
        return ReviewOut.model_validate(await planning.start(who.org_id, review_id))

    @router.put("/reviews/{review_id}/decision")
    async def decide(review_id: UUID, body: DecisionIn, who: PrincipalDep) -> ReviewOut:
        """Records the team's decision. 409 when somebody changed it since the revision you send."""
        return ReviewOut.model_validate(
            await reviews.decide(who.org_id, review_id, body.revision, body.decision, body.comment, who.actor)
        )

    @router.delete("/reviews/{review_id}", status_code=204)
    async def delete_review(review_id: UUID, who: PrincipalDep) -> None:
        """Deletes the review with its SQL, plan and decision."""
        await reviews.delete(who.org_id, review_id)

    @router.get("/example")
    async def example_migration(_: PrincipalDep) -> str:
        """A risky migration for an invented shop, to try the product with."""
        return example

    return router
