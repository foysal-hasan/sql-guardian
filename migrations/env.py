"""Runs migrations as the owner role. The service itself uses the restricted `app` role."""

from alembic import context
from sqlalchemy import create_engine, pool, text

from foundation.config import get_settings

engine = create_engine(get_settings().owner_database_url, poolclass=pool.NullPool)
with engine.connect() as connection:
    connection.execute(text("SET lock_timeout = '10s'"))  # Fail instead of blocking live traffic.
    connection.commit()
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
