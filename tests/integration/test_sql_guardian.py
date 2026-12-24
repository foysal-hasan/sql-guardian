import asyncio
from typing import Any

import httpx
import psycopg
import pytest

from foundation.config import get_settings
from foundation.domain.errors import Unavailable
from foundation.domain.plans import PLANS
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.sql_guardian.domain.analysis import analyse
from products.sql_guardian.module import load_rules
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/sql-guardian"
RISKY = {"name": "0042", "script": "ALTER TABLE orders ALTER COLUMN b SET NOT NULL;", "rows": {"orders": 80_000_000}}


def plan(sql: str) -> dict[str, Any]:
    step = {"title": "One", "sql": sql, "in_transaction": False, "explanation": "e", "rollback": "r"}
    return {"summary": "Small steps", "steps": [step], "open_questions": ["How large is it?"]}


async def review(world: World, client: httpx.AsyncClient, body: dict[str, Any] = RISKY) -> dict[str, Any]:
    response = await client.post(f"{BASE}/reviews", json=body)
    assert response.status_code == 202 and response.json()["status"] == "checking", response.text
    await world.work()
    return (await client.get(f"{BASE}/reviews/{response.json()['id']}")).json()


async def test_from_migration_to_decision(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    saved = await review(world, client)
    assert (saved["status"], saved["level"]) == ("ready", "critical")
    assert saved["analysis"]["findings"][0]["rule"] == "set-not-null"
    url = f"{BASE}/reviews/{saved['id']}"
    world.model.answers = [plan("ALTER TABLE orders ADD CONSTRAINT c CHECK (b IS NOT NULL) NOT VALID")]
    assert (await client.post(f"{url}/plan")).json()["plan_status"] == "working"
    assert (await client.post(f"{url}/plan")).status_code == 409
    await world.work()
    assert (await client.get(url)).json()["plan"]["problem_count"] == 0
    assert "80000000" in world.model.prompts[0]
    body = {"decision": "approved", "comment": "ok", "revision": saved["revision"]}
    done = (await client.put(f"{url}/decision", json=body)).json()
    assert (done["decision"], done["decided_by"]) == ("approved", "sam@example.com")
    assert (await client.get(f"{BASE}/reviews")).json()[0]["decision"] == "approved"
    assert (await client.delete(url)).status_code == 204 and (await client.get(url)).status_code == 404


async def test_a_wrong_plan_is_shown_with_its_problems(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = f"{BASE}/reviews/{(await review(world, client))['id']}"
    world.model.answers = [plan("DELETE FROM customers")]
    await client.post(f"{url}/plan")
    await world.work()
    step = (await client.get(url)).json()["plan"]["steps"][0]
    assert "customers" in step["problems"][0] and step["risks"][0]["rule"] == "delete-all"


async def test_without_ai_the_rules_still_work_and_an_old_plan_stays(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = f"{BASE}/reviews/{(await review(world, client))['id']}"
    for answers, message in (([], "not switched on"), ([Unavailable("The AI service is busy.")], "busy")):
        world.model.answers = list(answers)
        await client.post(f"{url}/plan")
        await world.work()
        after = (await client.get(url)).json()
        assert after["plan_status"] == "failed" and message in after["plan_error"] and after["plan"] is None
    world.model.answers = [plan("SELECT 1"), Unavailable("The AI service is busy.")]
    for _ in range(2):
        await client.post(f"{url}/plan")
        await world.work()
    after = (await client.get(url)).json()
    assert after["plan_status"] == "failed" and after["plan"]["summary"] == "Small steps"


async def test_unreadable_and_invalid_input(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    unreadable = (("SELECT 'x", "never closed"), ("-- nothing", "no SQL statements"), ("a;" * 99_000, "Split"))
    for script, reason in unreadable:
        saved = await review(world, client, {"script": script})
        assert saved["status"] == "failed" and reason in saved["error"]
    decision = {"decision": "approved", "revision": 0}
    assert (await client.put(f"{BASE}/reviews/{saved['id']}/decision", json=decision)).status_code == 409
    assert (await client.post(f"{BASE}/reviews/{saved['id']}/plan")).status_code == 409
    bad: list[dict[str, Any]] = [
        {"script": ""}, {"script": " "}, {"script": "x" * 200_001}, {"script": "a\x00"},
        {"script": "SELECT 1", "version": 3}, {"script": "SELECT 1", "rows": {"a": -1}},
        {"script": "SELECT 1", "rows": {str(i): 1 for i in range(501)}},
    ]
    for body in bad:
        assert (await client.post(f"{BASE}/reviews", json=body)).status_code == 422, str(body)[:80]
    long = await review(world, client, {"script": "SELECT 1; " * 4_500})
    assert (await client.post(f"{BASE}/reviews/{long['id']}/plan")).status_code == 422
    assert world.model.prompts == []


async def test_two_people_cannot_overwrite_each_others_decision(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = f"{BASE}/reviews/{(await review(world, client))['id']}/decision"
    bodies = [{"decision": d, "revision": 0} for d in ("approved", "changes requested", "approved")]
    answers = await asyncio.gather(*(client.put(url, json=b) for b in bodies))
    assert sorted(r.status_code for r in answers) == [200, 409, 409]
    assert (await client.put(url, json={"decision": "open", "revision": 1})).status_code == 200


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    url = f"{BASE}/reviews/{(await review(world, ann))['id']}"
    attempts = [
        bob.get(url), bob.delete(url), bob.post(f"{url}/plan"),
        bob.put(f"{url}/decision", json={"decision": "approved", "revision": 0}),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    assert (await bob.get(f"{BASE}/reviews")).json() == []


async def test_the_database_itself_separates_customers(world: World) -> None:
    await review(world, await world.sign_up("sam@example.com"))
    query = "SELECT count(*) AS n FROM sql_guardian_reviews"
    async with world.services.database.transaction() as db:
        assert (await (await db.execute(query)).fetchone())["n"] == 0
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        assert (await (await db.execute(query)).fetchone())["n"] == 1


async def test_paging_and_plan_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setitem(PLANS, "free", PLANS["free"].__class__(**{**vars(PLANS["free"]), "storage_items": 3}))
    bodies = [{"name": str(i), "script": "SELECT 1"} for i in range(5)]
    answers = await asyncio.gather(*(client.post(f"{BASE}/reviews", json=b) for b in bodies))
    assert sorted(r.status_code for r in answers) == [202, 202, 202, 402, 402]
    first = (await client.get(f"{BASE}/reviews?limit=2")).json()
    rest = (await client.get(f"{BASE}/reviews?limit=2&before={first[-1]['id']}")).json()
    assert len({r["id"] for r in first + rest}) == 3 and len(rest) == 1


async def test_a_stale_job_changes_nothing_and_a_failing_one_is_reported(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    saved = await review(world, client)
    url = f"{BASE}/reviews/{saved['id']}"
    world.model.answers = [RuntimeError("bug")] * MAX_ATTEMPTS
    await client.post(f"{url}/plan")
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    after = (await client.get(url)).json()
    assert after["plan_status"] == "failed" and "app failed" in after["plan_error"]
    world.model.answers = [plan("SELECT 1")]
    async with world.services.database.transaction() as db:
        await db.execute("UPDATE jobs SET failed_at = NULL, run_at = now(), attempts = 0")
    await world.work()
    assert (await client.get(url)).json()["plan"] is None and len(world.model.prompts) == MAX_ATTEMPTS


SETUP = """
DROP SCHEMA IF EXISTS guardian CASCADE; CREATE SCHEMA guardian; SET search_path = guardian;
CREATE TABLE c (id int PRIMARY KEY); INSERT INTO c SELECT generate_series(1, 50);
CREATE TABLE a (id int PRIMARY KEY, b int, x text);
INSERT INTO a SELECT n, n, n::text FROM generate_series(1, 50) n;
CREATE INDEX i ON a (b); CREATE INDEX j ON a (x);
"""
REWRITES = {"default-rewrite", "type-change", "table-rewrite"}
ON_POSTGRES = {  # A statement on table `a`, and the rules that must find something in it.
    "DROP TABLE a": {"drop-table"},
    "ALTER TABLE a DROP COLUMN b": {"drop-column"},
    "TRUNCATE a": {"truncate"},
    "DELETE FROM a": {"delete-all"},
    "UPDATE a SET b = 1": {"update-all"},
    "CREATE INDEX n ON a (b)": {"index-blocking"},
    "DROP INDEX i": {"drop-index-blocking"},
    "DROP INDEX i, j": {"drop-index-blocking"},
    "REINDEX TABLE a": {"reindex-blocking"},
    "ALTER TABLE a ALTER COLUMN b TYPE bigint": {"type-change"},
    "ALTER TABLE a ALTER COLUMN b SET NOT NULL": {"set-not-null"},
    "ALTER TABLE a ADD COLUMN n int CHECK (n > 0)": {"check-validating"},
    "ALTER TABLE a ADD COLUMN n uuid DEFAULT gen_random_uuid()": {"default-rewrite"},
    "ALTER TABLE a ADD COLUMN n bigserial": {"default-rewrite"},
    "ALTER TABLE a ADD COLUMN n int GENERATED ALWAYS AS (b + 1) STORED": {"default-rewrite"},
    "ALTER TABLE a ADD COLUMN n int NOT NULL DEFAULT 0": set(),
    "ALTER TABLE a ADD COLUMN n timestamptz DEFAULT now()": set(),
    "ALTER TABLE a ADD CONSTRAINT f FOREIGN KEY (b) REFERENCES c (id)": {"fk-validating"},
    "ALTER TABLE a ADD CONSTRAINT k CHECK (b > 0)": {"check-validating"},
    "ALTER TABLE a ADD CONSTRAINT u UNIQUE (b)": {"unique-blocking"},
    "ALTER TABLE a RENAME COLUMN b TO n": {"rename"},
    "ALTER TABLE a SET UNLOGGED": {"table-rewrite"},
    "CLUSTER a USING i": {"table-rewrite"},
}


async def test_locks_rewrites_and_replacements_match_a_real_postgres(migrated: None) -> None:
    rules, owner = load_rules(), get_settings().owner_database_url.replace("+psycopg", "")
    async with await psycopg.AsyncConnection.connect(owner, autocommit=True) as db:

        async def one(sql: str) -> Any:
            row = await (await db.execute(sql)).fetchone()  # type: ignore[call-overload]
            return row[0] if row else None

        for sql, expected in ON_POSTGRES.items():
            findings = [
                f for f in analyse(sql, rules, db.info.server_version // 10_000).findings if f.rule != "no-lock-timeout"
            ]
            assert {f.rule for f in findings} == expected, sql
            await db.execute(SETUP)
            before = await one("SELECT pg_relation_filenode('a')")
            await db.execute("BEGIN")
            table = await one("SELECT 'a'::regclass::oid::int")
            await db.execute(sql)  # type: ignore[call-overload]
            held = f"SELECT array_agg(mode) FROM pg_locks WHERE relation = {table} AND pid = pg_backend_pid()"
            modes = await one(held)
            if not expected & {"drop-table", "truncate"}:
                rewritten = await one("SELECT pg_relation_filenode('a')") != before
                assert rewritten == bool(expected & REWRITES), sql
            await db.execute("ROLLBACK")
            for finding in findings:
                lock = (finding.lock or "").split(" on ")[0].title().replace(" ", "") + "Lock"
                assert lock in modes, f"{sql}: {lock} is not in {modes}"
                for replacement in finding.safer:
                    await db.execute(replacement)  # type: ignore[call-overload]
        await db.execute("DROP SCHEMA guardian CASCADE")
    print(f"\n{len(ON_POSTGRES)} statements agree with PostgreSQL")
