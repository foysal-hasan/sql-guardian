import json

import pytest
import structlog

from foundation.domain.errors import InvalidInput
from foundation.domain.privacy import HiddenError, describe, hidden_details
from foundation.infrastructure.logs import configure_logs


def test_an_error_leaves_without_its_message() -> None:
    with pytest.raises(HiddenError, match=r"^ValueError at test_privacy.py:\d+$"), hidden_details():
        raise ValueError("my secret")
    with pytest.raises(InvalidInput, match="for the user"), hidden_details():
        raise InvalidInput("for the user")


def test_production_logs_hold_no_local_variables(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logs(True)
    try:
        with pytest.raises(HiddenError) as caught, hidden_details():
            private = "my " + "secret"
            raise ValueError(private)
        structlog.get_logger().error("job_failed", exc_info=caught.value)
        line = capsys.readouterr().out
        assert json.loads(line)["exception"][0]["exc_type"] == "HiddenError" and "my secret" not in line
    finally:
        structlog.reset_defaults()


def test_a_hidden_error_keeps_the_place_it_came_from() -> None:
    with pytest.raises(HiddenError) as caught, hidden_details():
        raise ValueError("my secret")
    assert describe(caught.value) == str(caught.value)
