import time
from typing import Any

import pytest

from products.sql_guardian.domain.analysis import Analysis, analyse
from products.sql_guardian.domain.planning import Plan, Step, build_prompt, verify
from products.sql_guardian.domain.sql import SQLError, split
from products.sql_guardian.module import load_rules

RULES = load_rules()


def check(script: str, **options: Any) -> Analysis:
    return analyse(script, RULES, **options)


def rules(script: str, **options: Any) -> set[str]:
    return {f.rule for f in check("SET lock_timeout='3s';" + script, **options).findings}


def test_splitter_respects_quotes_comments_and_functions() -> None:
    script = """-- a; b
/* x; /* nested; */ */
INSERT INTO t VALUES ('a;''b', E'c\\';d');
CREATE FUNCTION f() RETURNS void AS $body$ BEGIN DELETE FROM t; END; $body$ LANGUAGE plpgsql;
SELECT "odd;name" FROM t"""
    assert [(p.index, p.line) for p in split(script)] == [(1, 3), (2, 4), (3, 5)]


@pytest.mark.parametrize("script", ["SELECT 'x", "/* x", "$$ x", "SELECT E'\\'", 'SELECT "x'])
def test_unclosed_text_is_reported_with_its_line(script: str) -> None:
    with pytest.raises(SQLError, match="line 2 is never closed"):
        split("\n" + script)


@pytest.mark.parametrize("script", [
    "SELECT '\n\\'; DROP TABLE a; --'",  # A line that starts with a backslash inside a string.
    "-- harmless\rDROP TABLE a;",  # A carriage return ends a comment.
    "SELECT $ä$ ' $ä$; DROP TABLE a; SELECT $ä$ ' $ä$",
    "\\set x 'it''s\nDROP TABLE a;",
])
def test_a_statement_cannot_hide(script: str) -> None:
    assert "drop-table" in rules("SELECT 1;\n" + script)


def test_a_function_body_is_one_statement() -> None:
    body = "CREATE FUNCTION f() RETURNS int BEGIN ATOMIC DELETE FROM a; SELECT CASE WHEN true THEN 1 END; END;"
    assert len(split(body + " SELECT 1")) == 2
    assert rules(f"BEGIN; {body} CREATE INDEX CONCURRENTLY i ON a (b); COMMIT") == {"concurrently-in-transaction"}


@pytest.mark.parametrize("sql,expected", [
    ("DROP TABLE IF EXISTS a, b CASCADE", {"drop-table", "cascade"}),
    ("ALTER TABLE a DROP COLUMN b", {"drop-column"}),
    ("ALTER TABLE a DROP b", {"drop-column"}),
    ("ALTER TABLE a DROP CONSTRAINT b", set()),
    ("TRUNCATE a", {"truncate"}),
    ("DELETE FROM a", {"delete-all"}),
    ("DELETE FROM a WHERE id = 1", set()),
    ('DELETE FROM "a WHERE b"', {"delete-all"}),
    ("UPDATE a SET x = 1", {"update-all"}),
    ("UPDATE a SET x = (SELECT y FROM b WHERE b.id = a.id)", {"update-all"}),
    ("CREATE UNIQUE INDEX i ON a (b)", {"index-blocking"}),
    ("CREATE INDEX CONCURRENTLY i ON a (b)", set()),
    ("BEGIN; CREATE INDEX CONCURRENTLY i ON a (b); COMMIT", {"concurrently-in-transaction"}),
    ("ALTER TABLE a ALTER COLUMN b TYPE bigint", {"type-change"}),
    ("ALTER TABLE a ALTER COLUMN type SET NOT NULL", {"set-not-null"}),
    ('ALTER TABLE a ALTER COLUMN "my type" SET NOT NULL', {"set-not-null"}),
    ("ALTER TABLE a ADD COLUMN b int NOT NULL", {"not-null-no-default"}),
    ("ALTER TABLE a ADD COLUMN b int NOT NULL DEFAULT 0", set()),
    ("ALTER TABLE a ADD COLUMN b timestamptz DEFAULT now()", set()),
    ("ALTER TABLE a ADD COLUMN b uuid DEFAULT gen_random_uuid()", {"default-rewrite"}),
    ("ALTER TABLE a ADD COLUMN b bigserial", {"default-rewrite"}),
    ("ALTER TABLE a ADD COLUMN b int GENERATED ALWAYS AS IDENTITY", {"default-rewrite"}),
    ("ALTER TABLE a ADD COLUMN b int GENERATED ALWAYS AS (c + 1) STORED", {"default-rewrite"}),
    ("ALTER TABLE a ADD CONSTRAINT f FOREIGN KEY (b) REFERENCES c (id)", {"fk-validating"}),
    ("ALTER TABLE a ADD CONSTRAINT f FOREIGN KEY (b) REFERENCES c (id) NOT VALID", set()),
    ("ALTER TABLE a ADD CONSTRAINT u UNIQUE (b)", {"unique-blocking"}),
    ("ALTER TABLE a ADD CONSTRAINT u UNIQUE USING INDEX i", set()),
    ("ALTER TABLE a RENAME COLUMN b TO c", {"rename"}),
    ("VACUUM FULL a", {"table-rewrite"}),
    ("VACUUM a", set()),
    ("DO $$ BEGIN DROP TABLE x; END $$", {"not-assessed"}),
    ("SELECT cleanup_everything()", {"not-assessed"}),
    ("EXPLAIN DELETE FROM a", set()),
    ("EXPLAIN ANALYZE DELETE FROM a", {"not-assessed"}),
    ("ALTER TABLE a ADD b int, DROP c", {"drop-column"}),
    ("ALTER TABLE a ADD COLUMN b int DEFAULT 0 CHECK (b >= 0)", {"check-validating"}),
])
def test_rules(sql: str, expected: set[str]) -> None:
    assert rules(sql) == expected


def test_version_changes_the_answer() -> None:
    assert rules("ALTER TABLE a ADD b int DEFAULT 0", version=10) == {"default-rewrite"}
    script = (
        "ALTER TABLE a ADD CONSTRAINT c CHECK (b IS NOT NULL) NOT VALID; ALTER TABLE a VALIDATE CONSTRAINT c; "
        "ALTER TABLE a ALTER b SET NOT NULL;"
    )
    assert rules(script) == set() and rules(script, version=11) == {"set-not-null"}
    assert "validate-same-transaction" in rules(script, implicit_transaction=True)


def test_new_tables_are_exempt_and_size_scales_risk() -> None:
    new = "CREATE TABLE n (id int); CREATE INDEX i ON n (id); ALTER TABLE public.n ADD x int NOT NULL"
    assert rules(new) == set()
    small, large = (check("CREATE INDEX i ON a (b);", rows={"a": n}).score for n in (500, 900_000_000))
    assert small < 50 < 80 <= large
    assert check('CREATE INDEX i ON "A" (b);', rows={'"A"': 900_000_000}).score == large


@pytest.mark.parametrize("before", [
    "", "SET lock_timeout=0;", "SET lock_timeout='3s'; RESET lock_timeout;",
    "BEGIN; SET LOCAL lock_timeout='3s'; COMMIT;", "SET LOCAL lock_timeout='3s';",
])
def test_missing_lock_timeout(before: str) -> None:
    assert "no-lock-timeout" in {f.rule for f in check(before + "ALTER TABLE a DROP b").findings}


@pytest.mark.parametrize("sql,strong", [
    ("ALTER TABLE a ADD COLUMN b int", True), ("ALTER TABLE a DROP CONSTRAINT c", True),
    ("ALTER TABLE a ADD CONSTRAINT c CHECK (b > 0) NOT VALID", True), ("ALTER TABLE a VALIDATE CONSTRAINT c", False),
    ("ALTER TABLE a ALTER b SET STATISTICS 500", False), ("CREATE TABLE a (b int); ALTER TABLE a ADD c int", False),
])
def test_quick_changes_also_need_a_lock_timeout(sql: str, strong: bool) -> None:
    assert ("no-lock-timeout" in {f.rule for f in check(sql).findings}) is strong


def test_replacements_that_postgres_accepts_and_that_mean_the_same() -> None:
    assert check("DROP INDEX IF EXISTS a, s.b").findings[0].safer == [
        "DROP INDEX CONCURRENTLY IF EXISTS a;", "DROP INDEX CONCURRENTLY IF EXISTS s.b;",
    ]
    assert check("DROP INDEX a CASCADE").findings[0].safer == []
    for options in ("UNIQUE NULLS NOT DISTINCT (b)", "UNIQUE (b) INCLUDE (c)", "UNIQUE (b) DEFERRABLE"):
        found = check(f"ALTER TABLE a ADD CONSTRAINT u {options}").findings[0]
        assert found.safer == [] and "same options" in found.advice


def test_sizes_of_tables_that_are_not_in_the_script_are_named() -> None:
    sizes = {"orders": 1, "app.items": 2, "Users": 3, "ordrs": 4, "items": 5}
    script = "ALTER TABLE orders ADD b int; ALTER TABLE app.items ADD b int; ALTER TABLE users ADD b int"
    assert check(script, rows=sizes).unused_sizes == ["items", "ordrs"]


def test_passwords_are_not_sent_to_the_ai() -> None:
    script = (
        "CREATE ROLE shop LOGIN PASSWORD 'it''s hunter2'; UPDATE t SET api_key = 'hunter2' "
        "WHERE password = old.password"
    )
    prompt = build_prompt(script, vars(check(script)) | {"findings": []}, {})
    assert "hunter2" not in prompt and "password = old.password" in prompt


@pytest.mark.parametrize("sql", [
    "ALTER TABLE a ALTER COLUMN b SET NOT NULL",
    "CREATE /* index */ INDEX i ON a (b)",
    "ALTER TABLE a ADD CONSTRAINT u UNIQUE (b)",
    "ALTER TABLE a ADD CONSTRAINT f FOREIGN KEY (b) REFERENCES c (id)",
    'ALTER TABLE "Odd Name" ALTER COLUMN "B" SET NOT NULL',
])
def test_suggested_sql_passes_its_own_rules(sql: str) -> None:
    finding = check("SET lock_timeout='3s';" + sql).findings[0]
    assert finding.safer and rules("\n".join(finding.safer)) == set()


def step(sql: str, in_transaction: bool = False) -> Step:
    return Step(title="t", sql=sql, in_transaction=in_transaction, explanation="e", rollback="r")


def test_plan_sql_is_checked() -> None:
    plan = Plan(summary="s", open_questions=[], steps=[
        step("SET lock_timeout='3s'; ALTER TABLE orders ADD CONSTRAINT c CHECK (b IS NOT NULL) NOT VALID"),
        step("ALTER TABLE orders VALIDATE CONSTRAINT c"),
        step("ALTER TABLE orders ALTER COLUMN b SET NOT NULL"),
        step("CREATE INDEX CONCURRENTLY i ON orders (b)", in_transaction=True),
        step("DELETE FROM invoices"),
        step("SELECT 'oops"),
        step(""),
    ])
    result = verify(plan, "ALTER TABLE orders ALTER COLUMN b SET NOT NULL", RULES, 16, {})
    steps = result["steps"]
    assert not any(s["problems"] or s["risks"] for s in steps[:3])
    assert steps[3]["risks"][0]["rule"] == "concurrently-in-transaction"
    assert "invoices" in steps[4]["problems"][0] and "could not be read" in steps[5]["problems"][0]
    assert result["problem_count"] == 2 and result["worst_points"] == 90


@pytest.mark.parametrize("sql", [
    "WITH batch AS (SELECT id FROM orders WHERE b IS NULL LIMIT 1000 FOR UPDATE SKIP LOCKED) "
    "UPDATE orders o SET b = 0 FROM batch WHERE o.id = batch.id",
    "UPDATE orders SET b = 0 WHERE id IN (SELECT generate_series FROM generate_series(1, 1000))",
    "SELECT indisvalid FROM pg_index WHERE indexrelid = 'i'::regclass",
    'UPDATE "Odd Name" SET b = 0 WHERE b IS DISTINCT FROM 0',
    "DROP INDEX CONCURRENTLY i",
])
def test_normal_backfills_are_not_reported_as_unknown_tables(sql: str) -> None:
    script = 'ALTER TABLE orders ALTER COLUMN b SET NOT NULL; ALTER TABLE "Odd Name" ADD b int'
    result = verify(Plan(summary="", open_questions=[], steps=[step(sql)]), script, RULES, 16, {})
    assert result["steps"][0]["problems"] == []


SIZE = 200_000
HOSTILE = {
    "statements": "a;" * (SIZE // 2),
    "lines": "\n" * (SIZE // 2) + "a\n;" * (SIZE // 6),
    "strings": "'a'" * (SIZE // 3),
    "open string": "'" + "a''" * (SIZE // 3),
    "escapes": "E'\\' " * (SIZE // 5),
    "comments": "/*" * (SIZE // 2),
    "dollars": "$a$ $b$ " * (SIZE // 8),
    "parentheses": "ALTER TABLE a ADD UNIQUE " + "(" * SIZE,
    "generated": "ALTER TABLE a ADD b int " + "GENERATED ALWAYS AS ( " * (SIZE // 22),
    "defaults": "ALTER TABLE a ADD b int " + "DEFAULT NOT " * (SIZE // 12),
    "checks": "ALTER TABLE a ADD CONSTRAINT c " + "CHECK (b IS NOT " * (SIZE // 16),
    "clauses": "ALTER TABLE a " + "x," * (SIZE // 2),
    "renames": "ALTER TYPE " + "a RENAM " * (SIZE // 8),
    "names": "DROP TABLE " + "a." * (SIZE // 2),
    "explain": "EXPLAIN " + "ANALYZ " * (SIZE // 7),
    "calls": "SELECT " + "count (" * (SIZE // 7),
}


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_scripts_take_linear_time(name: str) -> None:
    started = time.process_time()
    try:
        check(HOSTILE[name])
    except SQLError:
        pass
    assert time.process_time() - started < 5
