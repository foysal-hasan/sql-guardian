import time

import pytest

from foundation.domain.redaction import SHAPES, redact


@pytest.mark.parametrize("secret", [
    "DB_PASSWORD=hunter2", 'password: "hun ter2"', '{"api_key":"hunter2","a":1}', '{\\"token\\":\\"hunter2\\"}',
    "postgres://bob:hunter2@db/x", "postgres://bob:p@hunter2/x@db:5432/x", "Authorization: Bearer hunter2",
    "curl -H 'Authorization: Basic hunter2'", "GET /x?access_token=hunter2&page=2", "mysql --password hunter2",
    "the password is hunter2", "redis://:hunter2@cache:6379", "Set-Cookie: sid=hunter2; Path=/",
    "-----BEGIN RSA PRIVATE KEY-----\nhunter2\n-----END RSA PRIVATE KEY-----", "client_secret => 'hunter2'",
    'password="x\\"hunter2"', "DB_PASS=hunter2", "aws_secret_access_key = hunter2",
])
def test_credentials_are_removed(secret: str) -> None:
    clean, count = redact(f"before {secret} after")
    assert "hunter2" not in clean and count == 1 and clean.startswith("before ")
    assert redact(clean) == (clean, 0)


@pytest.mark.parametrize("key", [
    "AKIAIOSFODNN7EXAMPLE", "ghp_" + "a1" * 18, "xoxb-1234567890-abcdef", "sk-ant-api03-" + "x" * 30,
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc", "sk_live_" + "4e" * 12, "AIza" + "B" * 35,
])
def test_known_keys_are_removed_without_a_name(key: str) -> None:
    assert key not in redact(f"it said {key}, odd")[0]


@pytest.mark.parametrize("text", [
    "token expired for user 5", "tokens=500", "http://host:8080/a?email=x@y.com", "passed: 5 tests",
    "the password is wrong", "2026-03-04T14:02:41Z ERROR payments-api timeout waiting for connection after 3000 ms",
    "[2026-03-04 14:15] Tom: the 14:00 deploy changed the pool size. I think it might be that",
])
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert redact(text) == (text, 0)


def test_lines_keep_their_numbers() -> None:
    key = "-----BEGIN PRIVATE KEY-----\nabc\ndef\n-----END PRIVATE KEY-----"
    clean, count = redact(f"one\n{key}\nlast\n-----BEGIN PRIVATE KEY-----\n{'A' * 40}\n")
    assert count == 2 and clean.split("\n")[5] == "last" and clean.count("\n") == 8 and "def" not in clean


def test_shapes_leave_names_alone() -> None:
    assert redact("password: str, key AKIAIOSFODNN7EXAMPLE", SHAPES) == ("password: str, key [removed: access key]", 1)


def test_repeated_token_starts_are_quick() -> None:
    started = time.process_time()
    redact("eyJaaaaaaaa-" * 80_000)
    assert time.process_time() - started < 3
