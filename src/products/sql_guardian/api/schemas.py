"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from foundation.api.text import Text
from products.sql_guardian.domain.planning import Step
from products.sql_guardian.domain.reviews import Decision, Migration, PlanStatus, Status

MAX_SCRIPT = 200_000


TableName = Annotated[Text, Field(min_length=1, max_length=200)]
RowCount = Annotated[int, Field(ge=0, le=10**15)]


class ReviewIn(BaseModel):
    name: Text = Field(default="", max_length=200)
    script: Text = Field(
        min_length=1, max_length=MAX_SCRIPT, examples=["CREATE INDEX orders_created_idx ON orders (created_at);"]
    )
    version: int = Field(default=16, ge=9, le=30, description="Major PostgreSQL version")
    rows: dict[TableName, RowCount] = Field(
        default={}, max_length=500, description="Table name to approximate row count"
    )
    implicit_transaction: bool = Field(default=False, description="Your migration tool wraps it in a transaction")

    def migration(self) -> Migration:
        name = self.name.strip() or "Untitled migration"
        return Migration(name, self.script, self.version, self.rows, self.implicit_transaction)


class StatementOut(BaseModel):
    index: int
    line: int
    text: str


class FindingOut(BaseModel):
    rule: str
    statement: int
    line: int
    table: str | None
    title: str
    why: str
    kind: str
    lock: str | None
    points: int
    severity: str
    safer: list[str] = Field(description="SQL with less risk; empty when there is no direct replacement")
    advice: str


class AnalysisOut(BaseModel):
    score: int = Field(description="0 to 100; the worst finding decides most of it")
    level: str
    version: int
    statements: list[StatementOut]
    findings: list[FindingOut]
    unused_sizes: list[str] = Field(default=[], description="Table sizes for tables that the script does not name")


class CheckedStep(Step):
    problems: list[str] = Field(description="Why this step cannot be trusted as written")
    risks: list[FindingOut] = Field(description="What the rules still find in this step")


class PlanOut(BaseModel):
    summary: str
    steps: list[CheckedStep]
    open_questions: list[str]
    worst_points: int
    problem_count: int


class ReviewInfoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    status: Status
    score: int | None
    level: str | None
    decision: Decision
    created_by: str
    created_at: datetime


class ReviewOut(ReviewInfoOut):
    script: str
    version: int
    rows: dict[str, int]
    implicit_transaction: bool
    error: str | None = Field(description="Why the migration could not be checked")
    analysis: AnalysisOut | None
    plan_status: PlanStatus
    plan: PlanOut | None
    plan_error: str | None = Field(description="Why the last attempt gave no AI plan")
    comment: str
    decided_by: str | None
    revision: int = Field(description="Send this back with a decision")


class DecisionIn(BaseModel):
    decision: Decision
    comment: Text = Field(default="", max_length=10_000)
    revision: int = Field(ge=0, le=2**31 - 1, description="The revision you saw. A newer one gives a conflict")
