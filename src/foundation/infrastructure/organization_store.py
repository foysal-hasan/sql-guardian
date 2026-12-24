"""Bases for product stores. Every statement gets the organization as `%(org)s`."""

from __future__ import annotations

from uuid import UUID

from foundation.domain.identity import Owner

from .database import Connection, Row


class OrganizationStore:
    def __init__(self, connection: Connection, org_id: UUID):
        self._db, self._org = connection, org_id
        self._ids: Row = {"org": org_id}

    async def _all(self, sql: str, **values: object) -> list[Row]:
        return await (await self._db.execute(sql, {**self._ids, **values})).fetchall()

    async def _one(self, sql: str, **values: object) -> Row | None:
        return await (await self._db.execute(sql, {**self._ids, **values})).fetchone()

    async def _changed(self, sql: str, **values: object) -> bool:
        return (await self._db.execute(sql, {**self._ids, **values})).rowcount > 0

    async def plan(self) -> str:
        row = await self._one("SELECT plan FROM organizations WHERE id = %(org)s")
        return row["plan"] if row else "free"


class OwnerStore(OrganizationStore):
    """For data that is private to one person, who is `%(user)s` in every statement."""

    def __init__(self, connection: Connection, owner: Owner):
        super().__init__(connection, owner.org_id)
        self._ids["user"] = owner.user_id
