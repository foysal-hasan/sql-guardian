from __future__ import annotations

import hashlib
import re
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql

from entrypoints.worker import Worker
from foundation.api.app import create_app
from foundation.config import get_settings
from foundation.domain.ai import Image
from foundation.domain.errors import LimitReached
from foundation.services import Services, build_services
from products import PRODUCTS
from tests import DATABASE
from tests.words import terms

PASSWORD = "correct horse battery"
ORIGIN = {"origin": "http://test"}


class WordEmbedder:
    """Texts that share words get similar vectors. Real embeddings are covered by the retrieval test."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.001] * 384
            for word in terms(text):
                vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 384] += 1.0
            vectors.append(vector)
        return vectors


@dataclass
class FakeModel:
    """Answers with the queued drafts. An exception in the queue is raised."""

    answers: list[Any] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    images: list[Sequence[Image]] = field(default_factory=list)

    async def structured(self, *, prompt: str, schema: Any, images: Sequence[Image] = (), **_: Any) -> Any:
        self.prompts.append(prompt)
        self.images.append(images)
        if not self.answers:
            raise LimitReached("AI drafting is not switched on for this service yet.")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return schema.model_validate(answer)


class Outbox:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, str]] = []

    async def send(self, to: str, subject: str, text: str) -> None:
        self.messages.append((to, subject, text))

    def token(self, to: str) -> str:
        text = next(m[2] for m in reversed(self.messages) if m[0] == to)
        match = re.search(r"#\w+=([\w-]+)", text)
        assert match
        return match[1]


@dataclass
class World:
    services: Services
    worker: Worker
    model: FakeModel
    outbox: Outbox
    new_client: Callable[[], httpx.AsyncClient]

    async def work(self) -> None:
        """Run every job that is due."""
        while await self.worker.run_one():
            pass

    async def sign_up(self, email: str, organization: str = "Acme") -> httpx.AsyncClient:
        client = self.new_client()
        body = {"email": email, "password": PASSWORD, "name": "Sam", "organization": organization}
        assert (await client.post("/api/v1/auth/register", json=body)).status_code == 202
        await self.work()
        token = self.outbox.token(email)
        assert (await client.post("/api/v1/auth/verify", json={"token": token})).status_code == 204
        response = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert response.status_code == 204, response.text
        return client


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def migrated() -> None:
    settings = get_settings()
    owner = settings.owner_database_url.replace("+psycopg", "").replace(f"/{DATABASE}", "/postgres")
    with psycopg.connect(owner, autocommit=True) as db:
        name = sql.Identifier(DATABASE)
        db.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        for attempt in range(5):
            try:
                db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE platform_template").format(name))
                break
            except psycopg.errors.ObjectInUse:  # Postgres itself may be cleaning the template up.
                if attempt == 4:
                    raise
                time.sleep(2)
    config = Config("alembic.ini")
    for run, target in ((command.upgrade, "head"), (command.downgrade, "base"), (command.upgrade, "head")):
        run(config, target)  # Every migration can be undone.


@pytest.fixture(scope="session")
async def running(migrated: None, anyio_backend: str) -> AsyncIterator[World]:
    """The whole service, built once. Building every product's routes takes longer than most tests."""
    built = build_services(get_settings(), model=FakeModel(), embedder=WordEmbedder())
    services = Services(**{**vars(built), "mailer": Outbox()})
    await services.open()
    app = create_app(services, PRODUCTS)

    def new_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=ORIGIN)

    yield World(services, Worker(services, PRODUCTS), services.model, services.mailer, new_client)
    await services.close()


@pytest.fixture
async def world(running: World) -> AsyncIterator[World]:
    """The running service without any data. Every test starts from here."""
    services, clients = running.services, []
    running.model.answers, running.model.prompts, running.model.images = [], [], []
    running.outbox.messages = []
    if old := [key async for key in services.redis.scan_iter(f"{DATABASE}:*")]:
        await services.redis.delete(*old)
    async with services.database.transaction() as db:
        for table in ("users", "organizations", "jobs", "ai_budgets", "ai_calls"):
            await db.execute(f"DELETE FROM {table}")

    def new_client() -> httpx.AsyncClient:
        clients.append(running.new_client())
        return clients[-1]

    yield World(services, running.worker, running.model, running.outbox, new_client)
    for client in clients:
        await client.aclose()
