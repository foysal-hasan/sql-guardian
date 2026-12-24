"""Storage the reviews need. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.sql_guardian.domain.reviews import Decision, Migration, Review, ReviewInfo


class ReviewStore(Protocol):
    async def plan_name(self) -> str: ...
    async def lock_reviews(self) -> None: ...
    async def count(self) -> int: ...
    async def add(self, migration: Migration, actor: str) -> UUID: ...
    async def get(self, review_id: UUID) -> Review | None: ...
    async def list(self, before: UUID | None, limit: int) -> list[ReviewInfo]: ...
    async def delete(self, review_id: UUID) -> bool: ...

    async def save_analysis(self, review_id: UUID, analysis: Mapping[str, Any]) -> bool:
        """Only while the review is being checked."""

    async def save_failure(self, review_id: UUID, error: str) -> bool:
        """Only while the review is being checked."""

    async def start_plan(self, review_id: UUID) -> int | None:
        """Return the new run number, or None if a plan is being written already."""

    async def save_plan(self, review_id: UUID, run: int, plan: Mapping[str, Any]) -> bool:
        """Only if this run is still the current one."""

    async def save_plan_failure(self, review_id: UUID, run: int, error: str) -> bool:
        """Only if this run is still the current one. An earlier plan stays."""

    async def decide(
        self, review_id: UUID, revision: int, decision: Decision, comment: str, actor: str
    ) -> bool:
        """Only if nobody decided since this revision."""


class ReviewUnit(Protocol):
    @property
    def store(self) -> ReviewStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class ReviewUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[ReviewUnit]: ...
