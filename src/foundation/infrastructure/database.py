"""Connection pool and transactions. A transaction for an organization can only see its own rows:
Postgres compares `app.org_id` with every row through row-level security policies."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import psycopg
from pgvector.psycopg import register_vector_async
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from foundation.domain.errors import InvalidInput, Unavailable

type Connection = psycopg.AsyncConnection[DictRow]
type Row = dict[str, Any]
BROKEN_TEXT = "The text contains a character that cannot be saved."


async def _configure(connection: Connection) -> None:
    await register_vector_async(connection)
    await connection.commit()


class Database:
    def __init__(self, url: str, size: int):
        self._pool: AsyncConnectionPool[Connection] = AsyncConnectionPool(
            url, min_size=1, max_size=size, open=False, timeout=5, max_lifetime=1800, configure=_configure,
            check=AsyncConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "options": "-c statement_timeout=15000"},
        )

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=30)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def transaction(self, org_id: UUID | None = None) -> AsyncIterator[Connection]:
        try:
            async with self._pool.connection() as connection:
                if org_id is not None:
                    await connection.execute("SELECT set_config('app.org_id', %s, true)", (str(org_id),))
                yield connection
        except PoolTimeout as e:
            raise Unavailable("The service is busy. Try again in a moment.") from e
        except (UnicodeEncodeError, psycopg.errors.UntranslatableCharacter) as e:
            raise InvalidInput(BROKEN_TEXT) from e
        except psycopg.DataError as e:
            if "NUL" in str(e):
                raise InvalidInput(BROKEN_TEXT) from e
            raise
        except psycopg.OperationalError as e:
            raise Unavailable("The database is not reachable. Try again in a moment.") from e

    async def ping(self) -> None:
        async with self.transaction() as connection:
            await connection.execute("SELECT 1")
