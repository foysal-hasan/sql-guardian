# SQL guardian

Find the locks, rewrites and data loss in a PostgreSQL migration before you run it.

![A review of an invented migration, with the riskiest statements first and marked in the SQL](docs/images/main.png)

## What it does

For teams that change a PostgreSQL database while customers are using it.

- Paste a migration before you run it. It is read and never run, and no connection to your database is needed.
- See which statements block reads or writes, rewrite a table, destroy data, break running code or will fail.
- Each finding names the line, the lock and the reason, and gives safer SQL where there is a direct replacement.
- Enter table sizes, and the risk of blocking statements grows or shrinks with them.
- If you ask for it, get a plan in smaller steps from the AI. The same rules check its SQL.
- Record a decision with a comment: approved, or changes requested. Reviews are shared with your organization.

## How it works

```
SQL ─► split into statements ─► rules, from top to bottom ─► findings, score 0 to 100
                                      │
                                      └─► AI plan, if asked for ─► the same rules on its SQL
```

1. The text is split into statements. A statement cannot hide behind an odd string, comment
   or quoted name.
2. The rules follow the script, because earlier statements change later ones: a table created in the same script has no
   rows to lock, a validated check makes `SET NOT NULL` cheap, and `CONCURRENTLY` fails inside a transaction.
3. The PostgreSQL version matters. A constant default rewrites the table before version 11 and not after.
4. The worst finding sets the score, and each other finding adds a little. The points are judgements from a data file
   (`data/rules.json`), not measurements.

A statement that no rule understands is reported as "not assessed", never as safe.

## Where AI is used, and how it is checked

- **Findings and score use no AI.** The same script always gives the same result.
- **The staged plan** is written by Claude, only when you ask.
- Code then runs the rules on the plan's SQL, step after step. It shows the risks that remain, SQL that cannot
  be read, and tables that your migration does not name.
- The rules cannot tell whether the plan does the same as your migration. Compare the two before you use it.
- Without AI the review and the decision work the same, and the page says why there is no plan.

## How good it is

23 kinds of statement were run on a real PostgreSQL 18, on a small invented table. For each, the test compares the
rules with what the database did: the lock it took, whether it rewrote the table, and whether it accepts the safer SQL. All 23
agree.

```sh
uv run pytest -q -s tests/integration/test_sql_guardian.py -k real_postgres
```

This covers the common statements on one version. It does not measure how long a lock lasts on your tables, or how many
risks in real migrations are missed. The plans have been tested with prepared replies only: live model output has not
been tried.

## Try it with the API

```sh
curl https://app.example.com/api/v1/sql-guardian/reviews -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name": "0052", "script": "CREATE INDEX parcels_customer_idx ON parcels (customer_id);",
       "version": 17, "rows": {"parcels": 60000000}}'
```
```json
{"id": "01a2a69b-f290-…", "name": "0052", "status": "checking", "score": null, …}
```

Read it until the status is `ready`:

```sh
curl https://app.example.com/api/v1/sql-guardian/reviews/$ID -H "Authorization: Bearer $KEY"
```
```json
{"status": "ready", "score": 89, "level": "critical", "analysis": {"findings": [
  {"rule": "index-blocking", "line": 1, "table": "parcels", "title": "Index build blocks writes", "lock": "SHARE", "points": 88,
   "safer": ["CREATE INDEX CONCURRENTLY parcels_customer_idx ON parcels (customer_id);"], …},
  {"rule": "no-lock-timeout", "points": 20, "safer": ["SET lock_timeout = '3s';"], …}], …}, …}
```

## Limits

- **PostgreSQL only,** versions 9 to 30 as a number. Versions after 18 are treated like 18.
- **Size:** 200,000 characters for each script and 500 table sizes. The AI plans scripts of up to 40,000 characters. The
  free plan keeps 500 reviews, the team plan 5,000, the business plan 20,000.
- **It sees only the script.** It does not know your indexes, foreign keys, triggers, partitions, column types or
  running queries. Widening a `varchar` is reported although it is quick.
- **Not found:** a condition that is always true (`WHERE true`), a large `UPDATE` or `DELETE` with a `WHERE`, a large
  `INSERT … SELECT`, functions called in `SELECT … FROM`, and locks that `CREATE TABLE … PARTITION OF` or
  `REFERENCES` take on another table.
- **Not read:** the inside of functions that the script creates.
- **Not assessed,** and said so: `DO` blocks, triggers, `COPY`, `MERGE`, attaching partitions, dropping views, and
  writes inside `WITH`.
- **Partitioned tables:** `CREATE INDEX CONCURRENTLY` is suggested, but PostgreSQL refuses it on the parent table.
- **Many statements in one transaction** keep all their locks until the end. The findings rate each statement alone.
- **Table sizes** must use the same name and schema as the script. Sizes that match no table are listed.
- A score of 0 means that no rule found something. It does not prove that the migration is safe.

## Data and privacy

- **Stored:** the SQL as you paste it, table sizes, findings, the plan, the decision and the comment, with the email
  address of the person who added or decided. Passwords in the SQL are stored too, so take them out first.
- **Who sees it:** everybody in your organization, and programs with one of its API keys. Every member can decide and
  delete.
- **Sent to Anthropic:** the script, the findings and the table sizes, only when you ask for a plan. Passwords and keys
  that are recognized are removed from this copy.
- **How long:** until somebody deletes the review. This removes everything about it at once; backups
  keep it for 14 days.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/sql_guardian/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
