"""Finds statements that lock, rewrite, fail or destroy. It reads SQL text and never runs it."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from .rules import RuleBook
from .sql import Statement, Token, clauses, name_at, quote, split, table_names, values, words

VOLATILE = re.compile(r"\b(RANDOM|GEN_RANDOM_UUID|UUID_GENERATE_V\w+|UUIDV\d|CLOCK_TIMESTAMP|TIMEOFDAY|NEXTVAL)\b")
STABLE_CALLS = {
    "NOW", "CURRENT_TIMESTAMP", "TRANSACTION_TIMESTAMP", "STATEMENT_TIMESTAMP", "LOWER", "UPPER", "COALESCE",
}
CALL = re.compile(r"\b([A-Z_]\w*) \(")
UNKNOWN_CALL = re.compile(r"\b(?!(?:COUNT|SETVAL|SUM|MAX|MIN|NOW|COALESCE|SET_CONFIG) )[A-Z_]\w* \(")
HARMLESS = re.compile(
    r"(SAVEPOINT|RELEASE|ROLLBACK|SET|RESET|SHOW|SELECT|INSERT|COMMENT|GRANT|ANALYZE|NOTIFY|UPDATE|DELETE FROM"
    r"|EXPLAIN(?!.*\bANALY[SZ]E\b)|VACUUM(?!.*\bFULL\b)"
    r"|CREATE (UNLOGGED |TEMP |TEMPORARY )?TABLE"
    r"|CREATE (SCHEMA|TYPE|EXTENSION|SEQUENCE|DOMAIN|ROLE|USER|VIEW|MATERIALIZED VIEW|OR REPLACE VIEW)"
    r"|CREATE (OR REPLACE )?(FUNCTION|PROCEDURE))\b"
)
DEFAULT = re.compile(r"\bDEFAULT (.+?)(?= NOT NULL| NULL$| CHECK| REFERENCES| UNIQUE| CONSTRAINT|$)")
# (?>...) finds the first GENERATED only once, so many of them cannot make the search slow.
SERIAL = re.compile(r".*\b(SMALL|BIG)?SERIAL\d?\b|(?>.*?\bGENERATED\b).*\bAS IDENTITY\b")
STORED = re.compile(r"(?>.*?\bGENERATED ALWAYS AS \().*\) STORED\b")
NO_TIMEOUT = {"0", "DEFAULT", "'0'", "'0ms'", "'0s'"}
BACKFILL = (
    "Add the column as nullable without a default, set the default for new rows, backfill in batches, "
    "then add NOT NULL safely."
)
# Forms of ALTER TABLE that let reads and writes go on. All others wait for running queries, and block new ones.
WEAK_LOCK = re.compile(r"VALIDATE CONSTRAINT|ALTER (COLUMN )?\S+ SET STATISTICS|(SET|RESET) \(|ATTACH PARTITION")
OUTSIDE_TRANSACTION = "Run it outside a transaction."
FIND_DEPENDENTS = "List dependent objects in pg_depend first, and drop them by name."


@dataclass(frozen=True)
class Finding:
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
    safer: list[str] = field(default_factory=list)
    advice: str = ""


@dataclass(frozen=True)
class StatementInfo:
    index: int
    line: int
    text: str


@dataclass(frozen=True)
class Analysis:
    score: int
    level: str
    version: int
    statements: list[StatementInfo]
    findings: list[Finding]
    unused_sizes: list[str]  # Table sizes that were given for tables that the script does not name.


def analyse(
    script: str, rules: RuleBook, version: int = 16, rows: Mapping[str, int] | None = None,
    implicit_transaction: bool = False,
) -> Analysis:
    return _Analyzer(split(script), rules, version, rows or {}, implicit_transaction).run()


class _Analyzer:
    """Follows a script from top to bottom, because earlier statements change the risk of later ones."""

    def __init__(
        self, statements: Sequence[Statement], rules: RuleBook, version: int, rows: Mapping[str, int],
        in_transaction: bool,
    ):
        self.statements, self.rules, self.version, self.in_transaction = statements, rules, version, in_transaction
        self.rows = {k.replace('"', "").lower().removeprefix("public."): v for k, v in rows.items()}
        self.findings: list[Finding] = []
        self.created: set[str] = set()
        self.timeout = self.timeout_after_commit = False
        self.strong_without_timeout: Statement | None = None
        self.unvalidated: set[tuple[str, str]] = set()  # constraints added in the open transaction
        self.proven_not_null: set[tuple[str, str]] = set()  # columns with a validated CHECK (column IS NOT NULL)
        self.pending_checks: dict[tuple[str, str], str] = {}

    def run(self) -> Analysis:
        for statement in self.statements:
            self.check(statement)
        if self.strong_without_timeout:
            self.add(
                "no-lock-timeout", self.strong_without_timeout, safer=["SET lock_timeout = '3s';"],
                advice="Set it at the top of the migration and retry when it is hit.",
            )
        order = sorted(self.findings, key=lambda f: (-f.points, f.statement))
        # The worst finding sets the score. Others add a little, because each is another chance to fail.
        score = min(100, round(order[0].points + sum(f.points for f in order[1:]) * 0.05)) if order else 0
        return Analysis(
            score, self.rules.level(score), self.version,
            [StatementInfo(s.index, s.line, s.text) for s in self.statements], order,
            sorted(self.rows.keys() - table_names(self.statements)) if self.rows else [],
        )

    def add(
        self, rule: str, st: Statement, table: str | None = None, safer: Sequence[str] = (), advice: str = ""
    ) -> None:
        if table and table in self.created:
            return  # Created in this script: no old rows and no other users yet.
        info = self.rules[rule]
        points = self.rules.points(info, self.rows.get(table.lower()) if table else None)
        self.findings.append(Finding(
            rule, st.index, st.line, table, info.title, info.why, info.kind, info.lock, points,
            self.rules.level(points), list(safer), advice,
        ))
        if info.needs_strong_lock:
            self.take_strong_lock(st)

    def take_strong_lock(self, st: Statement) -> None:
        if not self.timeout and self.strong_without_timeout is None:
            self.strong_without_timeout = st

    def check(self, st: Statement) -> None:
        if "CONCURRENTLY" in st.outer and self.in_transaction and not st.words.startswith("REFRESH"):
            self.add(
                "concurrently-in-transaction", st,
                advice="Move it to its own migration with the transaction switched off in your migration tool.",
            )
        for pattern, handler in HANDLERS:
            if pattern.match(st.words):
                handler(self, st)
                return
        if not HARMLESS.match(st.words):
            self.add("not-assessed", st)

    # Transactions and settings

    def begin(self, st: Statement) -> None:
        self.in_transaction = True

    def end(self, st: Statement) -> None:
        self.in_transaction, self.timeout = False, self.timeout_after_commit
        self.unvalidated.clear()

    def set_timeout(self, st: Statement) -> None:
        local = st.words.startswith("SET LOCAL")
        if local and not self.in_transaction:
            return  # PostgreSQL ignores it there, with a warning.
        self.timeout = st.tokens[-1].value not in NO_TIMEOUT
        if not local:
            self.timeout_after_commit = self.timeout

    def reset_timeout(self, st: Statement) -> None:
        self.timeout = self.timeout_after_commit = False

    # Tables, indexes and other objects

    def create_table(self, st: Statement) -> None:
        i = values(st.tokens).index("TABLE") + 1
        if values(st.tokens[i : i + 3]) != ["IF", "NOT", "EXISTS"]:  # That form may meet a table with data.
            self.created.add(name_at(st.tokens, i)[0])

    def create_index(self, st: Statement) -> None:
        if "CONCURRENTLY" in st.outer:
            return
        i = next((i for i, t in enumerate(st.tokens) if t.value == "ON"), len(st.tokens)) + 1
        self.add(
            "index-blocking", st, name_at(st.tokens, _skip(st.tokens, i, "ONLY"))[0], st.with_concurrently("INDEX"),
            f"{OUTSIDE_TRANSACTION} If it fails, drop the invalid index it leaves behind and try again.",
        )

    def drop_index(self, st: Statement) -> None:
        if "CONCURRENTLY" in st.outer:
            return
        if "CASCADE" in st.outer:
            advice = "CONCURRENTLY cannot be combined with CASCADE. " + FIND_DEPENDENTS
            self.add("drop-index-blocking", st, advice=advice)
            return
        i = _skip(st.tokens, 2, "IF", "EXISTS")
        start = "DROP INDEX CONCURRENTLY " + ("IF EXISTS " if i > 2 else "")
        # One statement for each index, because CONCURRENTLY takes only one.
        safer = [f"{start}{quote(name_at(part, 0)[0])};" for part in clauses(st.tokens[i:])]
        self.add("drop-index-blocking", st, safer=safer, advice=OUTSIDE_TRANSACTION)

    def reindex(self, st: Statement) -> None:
        if "CONCURRENTLY" in st.outer:
            return
        safer = st.with_concurrently("INDEX", "TABLE", "SCHEMA", "DATABASE") if self.version >= 12 else []
        advice = "" if safer else "Build a replacement index concurrently, then swap the names."
        self.add("reindex-blocking", st, safer=safer, advice=advice)

    def drop_schema(self, st: Statement) -> None:
        self.add("drop-schema", st, advice="Take a backup and confirm that you can restore it before you run this.")

    def drop_table(self, st: Statement) -> None:
        for part in clauses(st.tokens[_skip(st.tokens, 2, "IF", "EXISTS") :]):
            table = name_at(part, 0)[0]
            self.add(
                "drop-table", st, table,
                [f"ALTER TABLE {quote(table)} RENAME TO {quote(table.split('.')[-1] + '_to_drop')};"],
                "First deploy code that no longer uses the table. Rename it, wait at least one release, back it up, "
                "then drop it.",
            )
        if "CASCADE" in st.outer:
            self.add("cascade", st, advice=FIND_DEPENDENTS)

    def truncate(self, st: Statement) -> None:
        for part in clauses(st.tokens[_skip(st.tokens, 1, "TABLE") :]):
            table = name_at(part, _skip(part, 0, "ONLY"))[0]
            self.add("truncate", st, table, advice="Confirm the target environment and take a backup.")

    def delete(self, st: Statement) -> None:
        if "WHERE" not in st.outer:
            self.add(
                "delete-all", st, name_at(st.tokens, _skip(st.tokens, 2, "ONLY"))[0],
                advice="Add a WHERE clause. For large deletes, work in batches by primary key.",
            )

    def update(self, st: Statement) -> None:
        if "WHERE" not in st.outer:
            self.add(
                "update-all", st, name_at(st.tokens, _skip(st.tokens, 1, "ONLY"))[0],
                advice="Update in batches by primary key range, and commit after each batch.",
            )

    def rename(self, st: Statement) -> None:
        self.add("rename", st, advice="Update the code to accept both names first.")

    def add_enum_value(self, st: Statement) -> None:
        if self.in_transaction:
            advice = "Put it in its own migration, before the one that uses the value."
            self.add("enum-in-transaction", st, advice=advice)

    def rewrite(self, st: Statement) -> None:
        advice = "Use plain VACUUM, or a tool such as pg_repack, if you need the space back."
        self.add("table-rewrite", st, advice=advice)

    def lock(self, st: Statement) -> None:
        advice = "Use the weakest lock mode that works and keep the transaction short."
        self.add("explicit-lock", st, advice=advice)

    def refresh(self, st: Statement) -> None:
        if "CONCURRENTLY" not in st.outer:
            advice = "This needs a unique index on the view."
            self.add("refresh-blocking", st, safer=st.with_concurrently("VIEW"), advice=advice)

    def select(self, st: Statement) -> None:
        if "FROM" not in st.words.split() and UNKNOWN_CALL.search(st.words):
            self.add("not-assessed", st, advice="It calls a function whose effects are not visible here.")

    # ALTER TABLE

    def alter_table(self, st: Statement) -> None:
        i = _skip(st.tokens, _skip(st.tokens, 2, "IF", "EXISTS"), "ONLY")
        table, i = name_at(st.tokens, i)
        for part in clauses(st.tokens[i:]):
            if table not in self.created and not WEAK_LOCK.match(words(part)):
                self.take_strong_lock(st)
            self.alter_action(st, table, part)

    def alter_action(self, st: Statement, table: str, part: list[Token]) -> None:
        action = words(part)
        column = name_at(part, _skip(part, 1, "COLUMN"))[0]
        if action.startswith("DROP CONSTRAINT"):
            if "CASCADE" in action.split():
                self.add("cascade", st, table, advice="Drop the dependent foreign keys by name instead.")
        elif action.startswith("DROP "):
            self.drop_column(st, table, part)
        elif action.startswith("RENAME"):
            self.add(
                "rename", st, table,
                advice="Add the new name next to the old one, move the code over, then remove the old name in a "
                "later release.",
            )
        elif re.match(r"ALTER (COLUMN )?\S+ SET NOT NULL$", action):
            self.set_not_null(st, table, column)
        elif re.match(r"ALTER (COLUMN )?\S+ (SET DATA )?TYPE\b", action):
            self.add(
                "type-change", st, table,
                advice="If the change needs a rewrite: add a new column, write to both, backfill in batches, "
                f"switch reads, then drop {column}.",
            )
        elif re.match(r"ALTER (COLUMN )?\S+ ((SET|DROP) DEFAULT|DROP NOT NULL|SET STATISTICS|SET STORAGE)\b", action):
            return
        elif action.startswith("VALIDATE CONSTRAINT"):
            self.validate(st, table, part)
        elif re.match(r"ADD (CONSTRAINT|FOREIGN|CHECK|UNIQUE|PRIMARY|EXCLUDE)\b", action):
            self.add_constraint(st, table, part, action)
        elif action.startswith("ADD "):
            self.add_column(st, table, action)
        elif re.match(r"SET (LOGGED|UNLOGGED|TABLESPACE|ACCESS METHOD)\b", action):
            self.add("table-rewrite", st, table)
        elif not re.match(r"(SET \(|RESET \(|OWNER TO|ENABLE|DISABLE|FORCE|NO FORCE|REPLICA IDENTITY)", action):
            self.add("not-assessed", st, table)

    def drop_column(self, st: Statement, table: str, part: list[Token]) -> None:
        column = name_at(part, _skip(part, _skip(part, 1, "COLUMN"), "IF", "EXISTS"))[0]
        self.add(
            "drop-column", st, table,
            advice=f"First deploy code that no longer reads or writes {column}. Back up the values, then drop the "
            "column in a later release.",
        )
        if "CASCADE" in values(part):
            self.add("cascade", st, table, advice=FIND_DEPENDENTS)

    def validate(self, st: Statement, table: str, part: list[Token]) -> None:
        name = name_at(part, 2)[0]
        if (table, name) in self.unvalidated:
            self.add(
                "validate-same-transaction", st, table,
                ["COMMIT;", f"ALTER TABLE {quote(table)} VALIDATE CONSTRAINT {quote(name)};"],
                "Commit first, then validate in a separate transaction.",
            )
        if column := self.pending_checks.get((table, name)):
            self.proven_not_null.add((table, column))

    def set_not_null(self, st: Statement, table: str, column: str) -> None:
        skips_scan = self.version >= 12
        if skips_scan and (table, column) in self.proven_not_null:
            return
        t, c, name = quote(table), quote(column), quote(f"{table.split('.')[-1]}_{column}_not_null"[:63])
        safer = [
            f"ALTER TABLE {t} ADD CONSTRAINT {name} CHECK ({c} IS NOT NULL) NOT VALID;",
            f"ALTER TABLE {t} VALIDATE CONSTRAINT {name};",
        ]
        advice = "Backfill NULLs first. Commit after each step."
        if skips_scan:
            safer += [f"ALTER TABLE {t} ALTER COLUMN {c} SET NOT NULL;", f"ALTER TABLE {t} DROP CONSTRAINT {name};"]
        else:
            advice += " Before version 12, keep the check constraint instead of SET NOT NULL."
        self.add("set-not-null", st, table, safer, advice)

    def add_constraint(self, st: Statement, table: str, part: list[Token], action: str) -> None:
        name = name_at(part, 2)[0] if part[1].value == "CONSTRAINT" else None
        if re.search(r"\bUSING INDEX\b(?! TABLESPACE)", action):
            return
        if re.match(r"ADD (CONSTRAINT \S+ )?(UNIQUE|PRIMARY KEY|EXCLUDE)\b", action):
            self.add_unique(st, table, part, name, action)
            return
        valid = not action.endswith("NOT VALID")
        if name and self.in_transaction:
            self.unvalidated.add((table, name))
        if name and (column := _not_null_check(part)):
            self.pending_checks[table, name] = column
            if valid:
                self.proven_not_null.add((table, column))
        if valid:
            t, safer = quote(table), []
            if name:
                safer = [
                    f"ALTER TABLE {t} {_source(st, part)} NOT VALID;",
                    f"ALTER TABLE {t} VALIDATE CONSTRAINT {quote(name)};",
                ]
            self.add(
                "fk-validating" if "FOREIGN KEY" in action else "check-validating", st, table, safer,
                "Commit between the two steps." if name
                else "Name the constraint, add it as NOT VALID, commit, then validate it.",
            )

    def add_unique(self, st: Statement, table: str, part: list[Token], name: str | None, action: str) -> None:
        columns = re.search(r"\(([^()]*)\)", _source(st, part))
        primary, safer = "PRIMARY KEY" in action, []
        if columns and "EXCLUDE" not in action:
            t, key = quote(table), quote(name or f"{table.split('.')[-1]}_new_key")
            safer = [
                f"CREATE UNIQUE INDEX CONCURRENTLY {key} ON {t} ({columns[1]});",
                f"ALTER TABLE {t} ADD CONSTRAINT {key} {'PRIMARY KEY' if primary else 'UNIQUE'} USING INDEX {key};",
            ]
        advice = "Run the index build outside a transaction."
        if re.search(r"\b(INCLUDE|NULLS|DEFERRABLE|INITIALLY|WITH|TABLESPACE)\b", action):
            safer = []  # A replacement that silently loses an option would be a different constraint.
            advice = (
                "Build a unique index concurrently with the same options, then attach it with ADD CONSTRAINT ... "
                "USING INDEX. " + advice
            )
        if primary:
            advice += " For a primary key, make the columns NOT NULL safely first."
        self.add("unique-blocking", st, table, safer, advice)

    def add_column(self, st: Statement, table: str, action: str) -> None:
        default = DEFAULT.search(action)
        if SERIAL.match(action) or STORED.match(action):
            self.add("default-rewrite", st, table, advice=BACKFILL)
        elif default:
            volatile = VOLATILE.search(default[1])
            unknown = set(CALL.findall(default[1])) - STABLE_CALLS
            if volatile or unknown or self.version < 11:
                doubt = "The default calls a function that may be volatile. " if unknown and not volatile else ""
                self.add("default-rewrite", st, table, advice=doubt + BACKFILL)
        elif re.search(r"\bNOT NULL\b|\bPRIMARY KEY\b", action):
            self.add(
                "not-null-no-default", st, table,
                advice="Give it a constant default, or add it as nullable, backfill, and make it NOT NULL later.",
            )
        if re.search(r"\bCHECK \(", action):
            advice = "Add the column first, then the check as NOT VALID, commit, then validate it."
            self.add("check-validating", st, table, advice=advice)
        if re.search(r"\bUNIQUE\b|\bPRIMARY KEY\b", action):
            advice = "Add the column first, then build a unique index concurrently and attach it."
            self.add("unique-blocking", st, table, advice=advice)
        if re.search(r"\bREFERENCES\b", action) and default and default[1] != "NULL":
            advice = "Add the column first, then the foreign key as NOT VALID, then validate it."
            self.add("fk-validating", st, table, advice=advice)


type Handler = Callable[[_Analyzer, Statement], None]
HANDLERS: list[tuple[re.Pattern[str], Handler]] = [(re.compile(pattern), handler) for pattern, handler in (
    (r"(BEGIN|START TRANSACTION)\b", _Analyzer.begin),
    (r"(COMMIT|END|ABORT|ROLLBACK)\b(?! TO)", _Analyzer.end),
    (r"SET (SESSION |LOCAL )?LOCK_TIMEOUT\b", _Analyzer.set_timeout),
    (r"RESET (LOCK_TIMEOUT|ALL)\b", _Analyzer.reset_timeout),
    (r"CREATE (UNLOGGED |TEMP |TEMPORARY )?TABLE\b", _Analyzer.create_table),
    (r"CREATE (UNIQUE )?INDEX\b", _Analyzer.create_index),
    (r"DROP INDEX\b", _Analyzer.drop_index),
    (r"REINDEX\b", _Analyzer.reindex),
    (r"DROP (SCHEMA|DATABASE|OWNED)\b", _Analyzer.drop_schema),
    (r"DROP TABLE\b", _Analyzer.drop_table),
    (r"TRUNCATE\b", _Analyzer.truncate),
    (r"DELETE FROM\b", _Analyzer.delete),
    (r"UPDATE\b", _Analyzer.update),
    (r"ALTER TABLE\b", _Analyzer.alter_table),
    (r"ALTER (TYPE|VIEW|SEQUENCE|INDEX|MATERIALIZED VIEW)\b.* RENAME\b", _Analyzer.rename),
    (r"ALTER TYPE .* ADD VALUE\b", _Analyzer.add_enum_value),
    (r"VACUUM\b.*\bFULL\b|CLUSTER\b", _Analyzer.rewrite),
    (r"LOCK\b", _Analyzer.lock),
    (r"REFRESH MATERIALIZED VIEW\b", _Analyzer.refresh),
    (r"SELECT\b", _Analyzer.select),
)]


def _skip(tokens: Sequence[Token], i: int, *keywords: str) -> int:
    """The position after these optional keywords."""
    return i + len(keywords) if values(tokens[i : i + len(keywords)]) == list(keywords) else i


def _source(st: Statement, part: Sequence[Token]) -> str:
    base = st.tokens[0].pos
    return st.text[part[0].pos - base : part[-1].pos - base + len(part[-1].text)]


def _not_null_check(part: Sequence[Token]) -> str | None:
    """The column of `CHECK (column IS NOT NULL)`."""
    for i, token in enumerate(part):
        if token.value == "CHECK" and values(part[i + 1 : i + 2]) == ["("]:
            column, after = name_at(part, i + 2)
            if values(part[after : after + 4]) == ["IS", "NOT", "NULL", ")"]:
                return column
    return None
