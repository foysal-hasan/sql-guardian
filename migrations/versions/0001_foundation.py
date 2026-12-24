"""Accounts, jobs and AI budgets."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("""
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO app;

    CREATE TABLE users (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        email text NOT NULL UNIQUE CHECK (email = lower(email)),
        name text NOT NULL,
        password_hash text NOT NULL,
        verified_at timestamptz,
        disabled_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE organizations (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        name text NOT NULL,
        plan text NOT NULL DEFAULT 'free',
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE memberships (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
        role text NOT NULL CHECK (role IN ('owner', 'admin', 'member')),
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, user_id)
    );
    CREATE INDEX ON memberships (user_id);
    CREATE TABLE sessions (
        token_hash text PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        expires_at timestamptz NOT NULL
    );
    CREATE INDEX ON sessions (user_id);
    CREATE INDEX ON sessions (expires_at);
    CREATE TABLE email_tokens (
        token_hash text PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
        purpose text NOT NULL CHECK (purpose IN ('verify', 'reset')),
        expires_at timestamptz NOT NULL
    );
    CREATE INDEX ON email_tokens (user_id);
    CREATE TABLE invitations (
        token_hash text PRIMARY KEY,
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        email text NOT NULL,
        role text NOT NULL CHECK (role IN ('owner', 'admin', 'member')),
        expires_at timestamptz NOT NULL
    );
    CREATE INDEX ON invitations (org_id);
    CREATE TABLE api_keys (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        prefix text NOT NULL,
        key_hash text NOT NULL UNIQUE,
        created_by uuid REFERENCES users ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        last_used_at timestamptz,
        revoked_at timestamptz
    );
    CREATE INDEX ON api_keys (org_id);
    CREATE TABLE audit_log (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        at timestamptz NOT NULL DEFAULT now(),
        actor text NOT NULL,
        action text NOT NULL,
        detail text NOT NULL
    );
    CREATE INDEX ON audit_log (org_id, id DESC);

    CREATE TABLE jobs (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        kind text NOT NULL,
        payload jsonb NOT NULL,
        org_id uuid REFERENCES organizations ON DELETE CASCADE,
        run_at timestamptz NOT NULL DEFAULT now(),
        attempts int NOT NULL DEFAULT 0,
        last_error text,
        failed_at timestamptz
    );
    CREATE INDEX ON jobs (run_at) WHERE failed_at IS NULL;
    CREATE INDEX ON jobs (org_id);

    CREATE TABLE ai_budgets (
        scope text NOT NULL,
        month date NOT NULL,
        spent_micros bigint NOT NULL DEFAULT 0,
        reserved_micros bigint NOT NULL DEFAULT 0,
        PRIMARY KEY (scope, month)
    );
    CREATE TABLE ai_calls (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL,
        product text NOT NULL,
        month date NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        settled_at timestamptz,
        reserved_micros bigint NOT NULL,
        cost_micros bigint,
        model text,
        input_tokens int,
        output_tokens int
    );
    CREATE INDEX ON ai_calls (org_id, month);
    CREATE INDEX ON ai_calls (created_at) WHERE settled_at IS NULL;
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE ai_calls, ai_budgets, jobs, audit_log, api_keys, invitations, email_tokens, sessions,
        memberships, organizations, users
    """)
