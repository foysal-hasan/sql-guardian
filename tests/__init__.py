"""Settings for tests. They must be in place before any application module is imported."""

import os

# Every checkout, and every parallel test process, uses a database of its own.
DATABASE = "_".join(
    filter(None, (os.environ.get("TEST_DB_NAME", "platform_test"), os.environ.get("PYTEST_XDIST_WORKER")))
)
os.environ["DB_NAME"] = os.environ["REDIS_PREFIX"] = DATABASE
os.environ["PUBLIC_URL"] = "http://test"
os.environ["ANTHROPIC_API_KEY"] = ""
