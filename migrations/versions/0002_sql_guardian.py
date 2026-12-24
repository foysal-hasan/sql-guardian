"""SQL guardian: reviews of migrations, visible only to their organization."""

from alembic import op

revision = "sql_guardian_01"
down_revision = "0001"


def upgrade() -> None:
    op.execute("""
    CREATE TABLE sql_guardian_reviews (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        script text NOT NULL,
        version int NOT NULL,
        table_rows jsonb NOT NULL,
        implicit_transaction boolean NOT NULL,
        status text NOT NULL DEFAULT 'checking' CHECK (status IN ('checking', 'ready', 'failed')),
        error text,
        analysis jsonb,
        score int,
        level text,
        plan_status text NOT NULL DEFAULT 'none' CHECK (plan_status IN ('none', 'working', 'ready', 'failed')),
        plan_run int NOT NULL DEFAULT 0,
        plan jsonb,
        plan_error text,
        decision text NOT NULL DEFAULT 'open' CHECK (decision IN ('open', 'approved', 'changes requested')),
        comment text NOT NULL DEFAULT '',
        decided_by text,
        revision int NOT NULL DEFAULT 0,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON sql_guardian_reviews (org_id, id DESC);
    ALTER TABLE sql_guardian_reviews ENABLE ROW LEVEL SECURITY;
    CREATE POLICY own_organization ON sql_guardian_reviews TO app
        USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
        WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE sql_guardian_reviews")
