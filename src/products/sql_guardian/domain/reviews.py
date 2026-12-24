"""A review of one migration: its text, what the rules found, the AI plan and the team's decision."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID


class Status(StrEnum):
    CHECKING = "checking"
    READY = "ready"
    FAILED = "failed"


class PlanStatus(StrEnum):
    NONE = "none"
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


class Decision(StrEnum):
    OPEN = "open"
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes requested"


@dataclass(frozen=True)
class Migration:
    name: str
    script: str
    version: int
    rows: Mapping[str, int]
    implicit_transaction: bool


@dataclass(frozen=True)
class ReviewInfo:
    id: UUID
    name: str
    status: Status
    score: int | None
    level: str | None
    decision: Decision
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Review(ReviewInfo):
    script: str
    version: int
    rows: Mapping[str, int]
    implicit_transaction: bool
    error: str | None
    analysis: Mapping[str, Any] | None
    plan_status: PlanStatus
    plan_run: int
    plan: Mapping[str, Any] | None
    plan_error: str | None
    comment: str
    decided_by: str | None
    revision: int  # Grows with each decision, so an answer to an older one is noticed.
