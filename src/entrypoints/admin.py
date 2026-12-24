"""`platform-admin` holds the operator's commands. There is no admin website to attack."""

from __future__ import annotations

import argparse
import asyncio
from uuid import UUID

from foundation.config import get_settings
from foundation.domain.plans import DOLLAR, PLANS
from foundation.infrastructure.ai_budget import SERVICE, this_month
from foundation.infrastructure.database import Database
from foundation.infrastructure.identity_store import PostgresIdentity


async def run(args: argparse.Namespace) -> None:
    settings = get_settings()
    database = Database(settings.database_url, 1)
    await database.open()
    try:
        async with database.transaction() as db:
            identity = PostgresIdentity(db)
            if args.command == "set-plan":
                if not await identity.set_plan(args.organization, args.plan):
                    raise SystemExit("There is no such organization.")
                await identity.audit(args.organization, "operator", "plan.changed", args.plan)
                print(f"Plan is now {args.plan}.")
            elif args.command == "disable-user":
                user = await identity.user_by_email(args.email.lower())
                if user is None:
                    raise SystemExit("There is no such user.")
                await db.execute("UPDATE users SET disabled_at = now() WHERE id = %s", (user.id,))
                await identity.delete_user_sessions(user.id)
                print("User disabled and signed out.")
            else:
                cursor = await db.execute(
                    """SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM organizations) AS orgs,
                       (SELECT count(*) FROM jobs WHERE failed_at IS NOT NULL) AS failed_jobs,
                       coalesce((SELECT spent_micros FROM ai_budgets WHERE scope = %s AND month = %s), 0) AS spent""",
                    (SERVICE, this_month()),
                )
                row = await cursor.fetchone() or {}
                print(f"Users: {row['users']}\nOrganizations: {row['orgs']}\nFailed jobs: {row['failed_jobs']}")
                print(f"AI cost this month: ${row['spent'] / DOLLAR:.2f} of ${settings.ai_monthly_limit_usd:.2f}")
    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="platform-admin")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show totals and this month's AI cost")
    plan = commands.add_parser("set-plan", help="change an organization's plan")
    plan.add_argument("organization", type=UUID)
    plan.add_argument("plan", choices=PLANS)
    disable = commands.add_parser("disable-user", help="block a user and end their sessions")
    disable.add_argument("email")
    asyncio.run(run(parser.parse_args()))
