"""Spending limits for model calls. Budget is reserved before a call and settled after it, so
parallel calls cannot pass a limit together. There is one budget per customer and one for the service."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from foundation.domain.ai import Usage
from foundation.domain.errors import LimitReached
from foundation.domain.plans import DOLLAR, PLANS

from .database import Connection, Database

SERVICE = "service"


def this_month() -> date:
    return datetime.now(UTC).date().replace(day=1)


async def _reserve(db: Connection, scope: str, month: date, amount: int, limit: int) -> bool:
    await db.execute(
        "INSERT INTO ai_budgets (scope, month) VALUES (%s, %s) ON CONFLICT DO NOTHING", (scope, month)
    )
    cursor = await db.execute(
        """UPDATE ai_budgets SET reserved_micros = reserved_micros + %s
           WHERE scope = %s AND month = %s AND spent_micros + reserved_micros + %s <= %s""",
        (amount, scope, month, amount, limit),
    )
    return cursor.rowcount == 1


class AiBudget:
    def __init__(self, database: Database, service_limit_micros: int):
        self._database, self._service_limit = database, service_limit_micros

    async def reserve(self, org_id: UUID, plan: str, product: str, amount: int) -> UUID:
        month, limit = this_month(), PLANS[plan].ai_monthly_micros
        async with self._database.transaction() as db:
            if not await _reserve(db, str(org_id), month, amount, limit):
                raise LimitReached("Your plan's AI allowance for this month is used up.")
            if not await _reserve(db, SERVICE, month, amount, self._service_limit):
                raise LimitReached("AI features are paused: the service reached its monthly limit.")
            cursor = await db.execute(
                """INSERT INTO ai_calls (org_id, product, month, reserved_micros)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (org_id, product, month, amount),
            )
            row = await cursor.fetchone()
        assert row is not None  # noqa: S101
        return row["id"]

    async def settle(self, call_id: UUID, usages: list[Usage]) -> None:
        """Replace the reservation with the real cost. With no usage, the reservation is released."""
        cost = sum(u.cost_micros for u in usages)
        async with self._database.transaction() as db:
            cursor = await db.execute(
                """UPDATE ai_calls SET settled_at = now(), cost_micros = %s, model = %s, input_tokens = %s,
                   output_tokens = %s WHERE id = %s AND settled_at IS NULL RETURNING org_id, month, reserved_micros""",
                (
                    cost, usages[-1].model if usages else None,
                    sum(u.input_tokens + u.cache_read_tokens + u.cache_write_tokens for u in usages),
                    sum(u.output_tokens for u in usages), call_id,
                ),
            )
            row = await cursor.fetchone()
            if row is None:
                return
            for scope in (str(row["org_id"]), SERVICE):  # Same order as reserve, so they cannot deadlock.
                await db.execute(
                    """UPDATE ai_budgets SET reserved_micros = reserved_micros - %s, spent_micros = spent_micros + %s
                       WHERE scope = %s AND month = %s""",
                    (row["reserved_micros"], cost, scope, row["month"]),
                )

    async def settle_abandoned(self) -> int:
        """Calls cut off by a crash may still have been billed, so count them at their reserved cost."""
        async with self._database.transaction() as db:
            cursor = await db.execute(
                """WITH lost AS (UPDATE ai_calls SET settled_at = now(), cost_micros = reserved_micros
                     WHERE settled_at IS NULL AND created_at < now() - interval '1 hour'
                     RETURNING org_id, month, reserved_micros),
                   totals AS (SELECT s.scope, l.month, sum(l.reserved_micros) AS amount FROM lost l
                     CROSS JOIN LATERAL (VALUES (l.org_id::text), (%s)) s(scope) GROUP BY 1, 2)
                   UPDATE ai_budgets b SET reserved_micros = b.reserved_micros - t.amount,
                     spent_micros = b.spent_micros + t.amount FROM totals t
                   WHERE b.scope = t.scope AND b.month = t.month""",
                (SERVICE,),
            )
            return cursor.rowcount

    async def service_spent_usd(self) -> float:
        async with self._database.transaction() as db:
            cursor = await db.execute(
                "SELECT spent_micros FROM ai_budgets WHERE scope = %s AND month = %s", (SERVICE, this_month())
            )
            row = await cursor.fetchone()
        return row["spent_micros"] / DOLLAR if row else 0.0

    async def summary(self, org_id: UUID, plan: str) -> dict[str, float]:
        async with self._database.transaction() as db:
            cursor = await db.execute(
                "SELECT spent_micros FROM ai_budgets WHERE scope = %s AND month = %s", (str(org_id), this_month())
            )
            row = await cursor.fetchone()
        spent = row["spent_micros"] if row else 0
        return {"spent_usd": round(spent / DOLLAR, 4), "limit_usd": PLANS[plan].ai_monthly_micros / DOLLAR}
