"""Users, organizations, sessions and keys in Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from foundation.domain.identity import ApiKey, Invitation, Member, Principal, Role, User

from .database import Connection, Database, Row
from .jobs import PostgresJobs

USER = "id, email, name, password_hash, verified_at IS NOT NULL AS verified, disabled_at IS NOT NULL AS disabled"


class PostgresIdentity:
    def __init__(self, connection: Connection):
        self._db = connection

    async def _one(self, sql: str, *values: object) -> Row | None:
        return await (await self._db.execute(sql, values)).fetchone()

    async def _all(self, sql: str, *values: object) -> list[Row]:
        return await (await self._db.execute(sql, values)).fetchall()

    # Users

    async def add_user(self, email: str, name: str, password_hash: str, verified: bool) -> UUID | None:
        row = await self._one(
            """INSERT INTO users (email, name, password_hash, verified_at)
               VALUES (%s, %s, %s, CASE WHEN %s THEN now() END) ON CONFLICT (email) DO NOTHING RETURNING id""",
            email, name, password_hash, verified,
        )
        return row["id"] if row else None

    async def user_by_email(self, email: str) -> User | None:
        row = await self._one(f"SELECT {USER} FROM users WHERE email = %s", email)  # noqa: S608
        return User(**row) if row else None

    async def user_by_id(self, user_id: UUID) -> User | None:
        row = await self._one(f"SELECT {USER} FROM users WHERE id = %s", user_id)  # noqa: S608
        return User(**row) if row else None

    async def mark_verified(self, user_id: UUID) -> None:
        await self._db.execute("UPDATE users SET verified_at = coalesce(verified_at, now()) WHERE id = %s", (user_id,))

    async def set_password(self, user_id: UUID, password_hash: str) -> None:
        await self._db.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))

    # Organizations

    async def add_organization(self, name: str) -> UUID:
        row = await self._one("INSERT INTO organizations (name) VALUES (%s) RETURNING id", name)
        assert row is not None  # noqa: S101
        return row["id"]

    async def lock_organization(self, org_id: UUID) -> None:
        await self._db.execute("SELECT 1 FROM organizations WHERE id = %s FOR UPDATE", (org_id,))

    async def set_plan(self, org_id: UUID, plan: str) -> bool:
        cursor = await self._db.execute("UPDATE organizations SET plan = %s WHERE id = %s", (plan, org_id))
        return cursor.rowcount == 1

    async def add_member(self, org_id: UUID, user_id: UUID, role: Role) -> None:
        await self._db.execute(
            "INSERT INTO memberships (org_id, user_id, role) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (org_id, user_id, role.value),
        )

    async def remove_member(self, org_id: UUID, user_id: UUID) -> None:
        await self._db.execute("DELETE FROM memberships WHERE org_id = %s AND user_id = %s", (org_id, user_id))

    async def members(self, org_id: UUID) -> list[Member]:
        rows = await self._all(
            """SELECT u.id AS user_id, u.email, u.name, m.role FROM memberships m JOIN users u ON u.id = m.user_id
               WHERE m.org_id = %s ORDER BY m.created_at""",
            org_id,
        )
        return [Member(r["user_id"], r["email"], r["name"], Role(r["role"])) for r in rows]

    async def first_organization(self, user_id: UUID) -> UUID | None:
        row = await self._one(
            "SELECT org_id FROM memberships WHERE user_id = %s ORDER BY created_at DESC LIMIT 1", user_id
        )
        return row["org_id"] if row else None

    # Sessions and one-time links

    async def add_session(self, token_hash: str, user_id: UUID, org_id: UUID, expires: datetime) -> None:
        await self._db.execute(
            "INSERT INTO sessions (token_hash, user_id, org_id, expires_at) VALUES (%s, %s, %s, %s)",
            (token_hash, user_id, org_id, expires),
        )

    async def session_principal(self, token_hash: str) -> Principal | None:
        row = await self._one(
            """SELECT o.id AS org_id, o.name AS org_name, o.plan, m.role, u.id AS user_id, u.email, u.name
               FROM sessions s JOIN users u ON u.id = s.user_id
               JOIN memberships m ON m.user_id = s.user_id AND m.org_id = s.org_id
               JOIN organizations o ON o.id = s.org_id
               WHERE s.token_hash = %s AND s.expires_at > now() AND u.disabled_at IS NULL""",
            token_hash,
        )
        return Principal(**{**row, "role": Role(row["role"])}) if row else None

    async def delete_session(self, token_hash: str) -> None:
        await self._db.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))

    async def delete_user_sessions(self, user_id: UUID) -> None:
        await self._db.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))

    async def add_email_token(self, token_hash: str, user_id: UUID, purpose: str, expires: datetime) -> None:
        await self._db.execute("DELETE FROM email_tokens WHERE user_id = %s AND purpose = %s", (user_id, purpose))
        await self._db.execute(
            "INSERT INTO email_tokens (token_hash, user_id, purpose, expires_at) VALUES (%s, %s, %s, %s)",
            (token_hash, user_id, purpose, expires),
        )

    async def take_email_token(self, token_hash: str, purpose: str) -> UUID | None:
        row = await self._one(
            """DELETE FROM email_tokens WHERE token_hash = %s AND purpose = %s
               RETURNING user_id, expires_at > now() AS valid""",
            token_hash, purpose,
        )
        return row["user_id"] if row and row["valid"] else None

    async def add_invitation(self, token_hash: str, invitation: Invitation, expires: datetime) -> None:
        await self._db.execute(
            "DELETE FROM invitations WHERE org_id = %s AND email = %s", (invitation.org_id, invitation.email)
        )
        await self._db.execute(
            "INSERT INTO invitations (token_hash, org_id, email, role, expires_at) VALUES (%s, %s, %s, %s, %s)",
            (token_hash, invitation.org_id, invitation.email, invitation.role.value, expires),
        )

    async def pending_invitations(self, org_id: UUID) -> int:
        row = await self._one(
            "SELECT count(*) AS n FROM invitations WHERE org_id = %s AND expires_at > now()", org_id
        )
        return row["n"] if row else 0

    async def take_invitation(self, token_hash: str) -> Invitation | None:
        row = await self._one(
            "DELETE FROM invitations WHERE token_hash = %s AND expires_at > now() RETURNING org_id, email, role",
            token_hash,
        )
        return Invitation(row["org_id"], row["email"], Role(row["role"])) if row else None

    # API keys

    async def add_api_key(self, org_id: UUID, name: str, prefix: str, key_hash: str, user_id: UUID) -> UUID:
        row = await self._one(
            """INSERT INTO api_keys (org_id, name, prefix, key_hash, created_by)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            org_id, name, prefix, key_hash, user_id,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def api_keys(self, org_id: UUID) -> list[ApiKey]:
        rows = await self._all(
            """SELECT id, name, prefix, created_at, last_used_at FROM api_keys
               WHERE org_id = %s AND revoked_at IS NULL ORDER BY created_at""",
            org_id,
        )
        return [ApiKey(**r) for r in rows]

    async def revoke_api_key(self, org_id: UUID, key_id: UUID) -> bool:
        cursor = await self._db.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE org_id = %s AND id = %s AND revoked_at IS NULL",
            (org_id, key_id),
        )
        return cursor.rowcount == 1

    async def api_key_principal(self, key_hash: str) -> Principal | None:
        """Keys act as members. Use is recorded at most once a minute to avoid a write per request."""
        row = await self._one(
            """SELECT o.id AS org_id, o.name AS org_name, o.plan, k.id AS key_id,
                      (k.last_used_at IS NULL OR k.last_used_at < now() - interval '1 minute') AS stale
               FROM api_keys k JOIN organizations o ON o.id = k.org_id
               WHERE k.key_hash = %s AND k.revoked_at IS NULL""",
            key_hash,
        )
        if row is None:
            return None
        if row["stale"]:
            await self._db.execute("UPDATE api_keys SET last_used_at = now() WHERE id = %s", (row["key_id"],))
        return Principal(row["org_id"], row["org_name"], row["plan"], Role.MEMBER)

    # History

    async def audit(self, org_id: UUID, actor: str, action: str, detail: str = "") -> None:
        await self._db.execute(
            "INSERT INTO audit_log (org_id, actor, action, detail) VALUES (%s, %s, %s, %s)",
            (org_id, actor, action, detail),
        )

    async def audit_entries(self, org_id: UUID, limit: int) -> list[dict[str, Any]]:
        return await self._all(
            "SELECT at, actor, action, detail FROM audit_log WHERE org_id = %s ORDER BY id DESC LIMIT %s",
            org_id, limit,
        )


@dataclass(frozen=True)
class IdentitySession:
    identity: PostgresIdentity
    jobs: PostgresJobs


class PostgresIdentityUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[IdentitySession]:
        async with self._database.transaction() as connection:
            yield IdentitySession(PostgresIdentity(connection), PostgresJobs(connection))
