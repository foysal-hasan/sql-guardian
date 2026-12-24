from uuid import UUID

import pytest

from foundation.domain.ai import Usage, worst_case_micros
from foundation.domain.errors import Forbidden, InvalidInput
from foundation.domain.identity import Principal, Role, check_password, digest, new_api_key

A = UUID(int=1)


def test_cost_counts_cache_and_unknown_models_are_priced_high() -> None:
    assert Usage("claude-opus-5-6", 1000, 500).cost_micros == 1000 * 4 + 500 * 20
    assert Usage("claude-opus-5-6", 0, 0, 1000, 1000).cost_micros == 5000 + 200
    assert Usage("something-new", 1000, 0).cost_micros == 5000
    assert worst_case_micros("claude-opus-5-6", 4000, 8000) > Usage("claude-opus-5-6", 1500, 8000).cost_micros


@pytest.mark.parametrize("password", ["short", "aaaaaaaaaaaaaaaa", "sam.jones-is-here", "x" * 201])
def test_weak_passwords_are_refused(password: str) -> None:
    with pytest.raises(InvalidInput):
        check_password(password, "sam.jones@example.com")


def test_a_short_email_name_does_not_rule_passwords_out() -> None:
    check_password("correct horse battery", "s@example.com")
    check_password("correct horse battery", "at@example.com")


def test_keys_are_stored_only_as_hashes_and_roles_are_ordered() -> None:
    key, prefix = new_api_key()
    assert key.startswith(prefix) and len(key) > 40 and key not in digest(key)
    member = Principal(A, "Acme", "free", Role.MEMBER)
    with pytest.raises(Forbidden):
        member.require(Role.ADMIN)
    with pytest.raises(Forbidden):
        member.require_person()
