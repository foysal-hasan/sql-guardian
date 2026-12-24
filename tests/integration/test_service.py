import asyncio
import re
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from foundation.config import get_settings
from foundation.domain.ai import Image, Usage
from foundation.domain.errors import LimitReached, Unavailable
from foundation.domain.plans import DOLLAR
from foundation.infrastructure.ai_budget import SERVICE, AiBudget
from foundation.infrastructure.claude import Claude
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
ORG = UUID(int=7)


class Answer(BaseModel):
    text: str


def reply(text: str = '{"text": "hi"}', stop: str = "end_turn", iterations: Any = None) -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=1000, output_tokens=100, iterations=iterations)
    return SimpleNamespace(
        stop_reason=stop, model="claude-opus-5-6", usage=usage, content=[SimpleNamespace(type="text", text=text)]
    )


def claude(world: World, result: Any) -> Claude:
    async def create(**_: Any) -> Any:
        if isinstance(result, Exception):
            raise result
        return result

    client: Any = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    return Claude(get_settings(), world.services.budget, client)


async def call(model: Claude) -> Answer:
    return await model.structured(org_id=ORG, plan="free", product="test", system="s", prompt="p", schema=Answer)


async def budget(world: World, scope: str = str(ORG)) -> tuple[int, int]:
    async with world.services.database.transaction() as db:
        cursor = await db.execute("SELECT * FROM ai_budgets WHERE scope = %s", (scope,))
        row = await cursor.fetchone()
    return row["spent_micros"], row["reserved_micros"]


async def test_a_call_is_charged_at_its_real_cost(world: World) -> None:
    assert (await call(claude(world, reply()))).text == "hi"
    assert await budget(world) == await budget(world, SERVICE) == (1000 * 4 + 100 * 20, 0)


@pytest.mark.parametrize("result", [reply(stop="refusal"), reply(stop="max_tokens"), reply(text="{}")])
async def test_unusable_answers_are_errors_but_still_charged(world: World, result: Any) -> None:
    with pytest.raises(Unavailable):
        await call(claude(world, result))
    assert await budget(world) == (6000, 0)


async def test_every_model_that_ran_is_charged(world: World) -> None:
    tries = [
        SimpleNamespace(type="message", model="claude-opus-5-6", input_tokens=1000, output_tokens=0),
        SimpleNamespace(type="fallback_message", model="claude-opus-4-8", input_tokens=1000, output_tokens=100),
    ]
    await call(claude(world, reply(iterations=tries)))
    assert await budget(world) == (4000 + 5000 + 2500, 0)


async def test_errors_release_the_budget(world: World) -> None:
    request = httpx2.Request("POST", "http://x")
    with pytest.raises(Unavailable):
        await call(claude(world, anthropic.APIConnectionError(request=request)))
    assert await budget(world) == (0, 0)
    bad_key = anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=request), body=None)
    with pytest.raises(LimitReached):
        await call(claude(world, bad_key))


async def test_parallel_calls_cannot_pass_a_limit(world: World) -> None:
    limited = world.services.budget
    results = await asyncio.gather(
        *(limited.reserve(ORG, "free", "test", DOLLAR // 4) for _ in range(12)), return_exceptions=True
    )
    granted = [r for r in results if isinstance(r, UUID)]
    assert len(granted) == 4 and all(isinstance(r, UUID | LimitReached) for r in results)
    await limited.settle(granted[0], [])
    await limited.settle(granted[0], [Usage("claude-opus-5-6", 10**6, 0)])  # Settling twice changes nothing.
    assert await budget(world) == (0, 3 * DOLLAR // 4)


async def test_the_whole_service_has_a_limit_too(world: World) -> None:
    small = AiBudget(world.services.database, DOLLAR)
    await small.reserve(UUID(int=1), "free", "test", DOLLAR)
    with pytest.raises(LimitReached, match="paused"):
        await small.reserve(UUID(int=2), "free", "test", 1)
    async with world.services.database.transaction() as db:
        await db.execute("UPDATE ai_calls SET created_at = now() - interval '2 hours'")
    await world.worker.clean_up()
    assert await budget(world, SERVICE) == (DOLLAR, 0)


async def test_two_workers_never_take_the_same_job(world: World) -> None:
    async with world.services.database.transaction() as db:
        await db.execute("INSERT INTO jobs (kind, payload) SELECT 'x', '{}' FROM generate_series(1, 20)")
    taken = await asyncio.gather(*(world.services.jobs.take() for _ in range(30)))
    ids = [job.id for job in taken if job]
    assert len(ids) == len(set(ids)) == 20


async def test_health_headers_and_limits(world: World) -> None:
    client = world.new_client()
    assert (await client.get("/health/ready")).json() == {"status": "ok"}
    page = await client.get("/login")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-request-id"]
    script = await client.get("/static/common.js")
    assert script.headers["cache-control"] == "no-cache" and script.headers["etag"]
    again = await client.get("/static/common.js", headers={"if-none-match": script.headers["etag"]})
    assert again.status_code == 304
    big = await client.post("/api/v1/auth/login", content=b"x" * (6 * 1024 * 1024))
    assert big.status_code == 413
    assert (await client.get("/api/v1/account/me")).json()["code"] == "unauthenticated"
    await client.delete(f"/api/v1/account/api-keys/{ORG}")
    assert 'route="/api/v1/account/api-keys/{key_id}"' in (await client.get("/metrics")).text


async def test_requests_are_limited_per_organization(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    responses = await asyncio.gather(*(client.get("/api/v1/account/me") for _ in range(125)))
    codes = [r.status_code for r in responses]
    assert codes.count(429) == 5 and codes.count(200) == 120


async def test_every_customer_table_is_protected(world: World) -> None:
    """A new table with org_id must have row-level security, or be listed here with a reason."""
    without = {
        "memberships", "sessions", "invitations", "api_keys",  # read before the organization is known
        "audit_log", "jobs", "ai_calls",  # used by the worker and the operator across organizations
    }
    async with world.services.database.transaction() as db:
        cursor = await db.execute(
            """SELECT c.relname AS name, c.relrowsecurity AND EXISTS
                 (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid AND p.polwithcheck IS NOT NULL) AS protected
               FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id'
               WHERE c.relkind IN ('r', 'p') AND c.relnamespace = 'public'::regnamespace"""
        )
        tables = {row["name"]: row["protected"] for row in await cursor.fetchall()}
    # Public links are read before the organization is known. They hold a token's hash, the organization and one id.
    links = {"quiz_from_lecture_links", "adaptive_tutor_links", "pothole_reporter_links"} & tables.keys()
    assert {name for name, protected in tables.items() if not protected} == without | links


BROKEN = [b'{"name": "a\\ud800"}', b'{"name": "a\\u0000"}', b'{"name": "a", "x\\ud800": 1, "name": 5}']


@pytest.mark.parametrize("body", BROKEN)
async def test_broken_text_is_the_callers_mistake(world: World, body: bytes) -> None:
    client = await world.sign_up("sam@example.com")
    headers = {"content-type": "application/json"}
    response = await client.post("/api/v1/account/api-keys", content=body, headers=headers)
    assert response.status_code == 422, response.text


def test_products_that_need_a_review_are_off_in_production() -> None:
    settings = get_settings().model_copy(update={"environment": "production", "reviewed_products": "a, b"})
    assert settings.offers("a", "a lawyer") and settings.offers("b", "a lawyer") and settings.offers("c", "")
    assert not settings.offers("c", "a lawyer")
    assert get_settings().offers("c", "a lawyer")


# Routes for students and residents, who have no account. Without a working link they answer 404, whatever is sent.
PUBLIC_ROUTES = {
    ("get", "/api/v1/quiz-from-lecture/public/quiz"),
    ("post", "/api/v1/quiz-from-lecture/public/students"),
    ("post", "/api/v1/quiz-from-lecture/public/attempts"),
    ("post", "/api/v1/quiz-from-lecture/public/answers"),
    ("get", "/api/v1/adaptive-tutor/public/class"),
    ("post", "/api/v1/adaptive-tutor/public/students"),
    ("post", "/api/v1/adaptive-tutor/public/next"),
    ("post", "/api/v1/adaptive-tutor/public/answers"),
    ("post", "/api/v1/adaptive-tutor/public/hints"),
    ("get", "/api/v1/pothole-reporter/public/page"),
    ("post", "/api/v1/pothole-reporter/public/check"),
    ("post", "/api/v1/pothole-reporter/public/reports"),
}


async def test_every_product_route_needs_a_signed_in_customer(world: World) -> None:
    """A new route must answer 401 without a sign-in, or be listed in PUBLIC_ROUTES and need a link."""
    client = world.new_client()
    paths = (await client.get("/openapi.json")).json()["paths"]
    slugs = {p["slug"] for p in (await (await world.sign_up("sam@example.com")).get("/api/v1/products")).json()}
    checked, public = set(), set()
    for path, methods in paths.items():
        slug = path.split("/")[3]
        if slug in slugs:
            for method in methods:
                url = re.sub(r"{\w+}", str(ORG), path)
                response = await client.request(method, url, json={} if method != "get" else None)
                if (method, path) in PUBLIC_ROUTES:
                    assert response.status_code == 404, f"{method} {path} gives {response.status_code}"
                    public.add((method, path))
                else:
                    assert response.status_code == 401, f"{method} {path} gives {response.status_code}"
                checked.add(slug)
    assert checked == slugs and public == {(m, p) for m, p in PUBLIC_ROUTES if p.split("/")[3] in slugs}


async def test_images_go_before_the_text_and_are_part_of_the_reserved_cost(world: World) -> None:
    sent: dict[str, Any] = {}
    reserved: list[int] = []

    async def create(**request: Any) -> Any:
        sent.update(request)
        reserved.append((await budget(world))[1])
        return reply()

    client: Any = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    model = Claude(get_settings(), world.services.budget, client)
    await call(model)
    await model.structured(
        org_id=ORG, plan="free", product="test", system="s", prompt="p", schema=Answer,
        images=[Image("image/png", b"ABC"), Image("image/jpeg", b"D")],
    )
    first, second, text = sent["messages"][0]["content"]
    assert first["source"] == {"type": "base64", "media_type": "image/png", "data": "QUJD"}
    assert second["type"] == "image" and text == {"type": "text", "text": "p"}
    assert reserved[1] - reserved[0] >= 2 * Usage("claude-opus-5-6", 4784, 0).cost_micros
