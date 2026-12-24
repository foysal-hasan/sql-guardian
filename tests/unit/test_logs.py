import json

import pytest
import structlog

from foundation.domain.privacy import describe
from foundation.infrastructure.logs import configure_logs

SECRET = "text of " + "a customer"


def fail(text: str) -> None:
    error = ValueError(text)
    error.add_note(text)
    raise ExceptionGroup(text, [error])


def test_production_logs_say_what_failed_but_never_what_was_written(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logs(production=True)
    try:
        try:
            try:
                fail(SECRET)
            except ExceptionGroup as e:
                raise RuntimeError(SECRET) from e
        except RuntimeError:
            structlog.get_logger().exception("request_failed")
    finally:
        structlog.reset_defaults()
    line = capsys.readouterr().out
    assert SECRET not in line
    assert [e["exc_type"] for e in json.loads(line)["exception"]] == ["RuntimeError", "ExceptionGroup"]
    assert "test_logs.py" in line and '"name": "fail"' in line


def test_a_failed_job_keeps_no_text() -> None:
    try:
        raise ValueError(SECRET)
    except ValueError as e:
        assert describe(e).startswith("ValueError at test_logs.py:")
