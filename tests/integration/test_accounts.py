import asyncio

import pytest

from tests.conftest import PASSWORD, World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
AUTH = "/api/v1/auth"
ACCOUNT = "/api/v1/account"


async def test_sign_up_needs_a_confirmed_address(world: World) -> None:
    client = world.new_client()
    body = {"email": "Sam@Example.com", "password": PASSWORD, "name": "Sam", "organization": "Acme"}
    assert (await client.post(f"{AUTH}/register", json=body)).status_code == 202
    login = {"email": "sam@example.com", "password": PASSWORD}
    assert (await client.post(f"{AUTH}/login", json=login)).status_code == 403
    await world.work()
    token = world.outbox.token("sam@example.com")
    assert (await client.post(f"{AUTH}/verify", json={"token": token})).status_code == 204
    assert (await client.post(f"{AUTH}/verify", json={"token": token})).status_code == 422
    response = await client.post(f"{AUTH}/login", json=login)
    assert response.status_code == 204
    assert "httponly" in response.headers["set-cookie"].lower()
    me = (await client.get(f"{ACCOUNT}/me")).json()
    assert me == {"email": "sam@example.com", "name": "Sam", "organization": "Acme", "role": "owner", "plan": "free"}


async def test_sign_up_does_not_reveal_accounts(world: World) -> None:
    await world.sign_up("sam@example.com")
    body = {"email": "sam@example.com", "password": PASSWORD, "name": "Eve", "organization": "Evil"}
    known = await world.new_client().post(f"{AUTH}/register", json=body)
    new = await world.new_client().post(f"{AUTH}/register", json=body | {"email": "new@example.com"})
    assert (known.status_code, known.json()) == (new.status_code, new.json())
    await world.work()
    assert ("sam@example.com", "You already have an account") in [m[:2] for m in world.outbox.messages]


async def test_cookies_only_work_from_our_own_pages(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    evil = await client.post(f"{ACCOUNT}/api-keys", json={"name": "x"}, headers={"origin": "https://evil.example"})
    assert evil.status_code == 403


async def test_reset_ends_every_session(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await client.post(f"{AUTH}/request-reset", json={"email": "sam@example.com"})
    assert (await client.post(f"{AUTH}/request-reset", json={"email": "nobody@example.com"})).status_code == 202
    await world.work()
    body = {"token": world.outbox.token("sam@example.com"), "password": "another good passphrase"}
    assert (await client.post(f"{AUTH}/reset", json=body)).status_code == 204
    assert (await client.get(f"{ACCOUNT}/me")).status_code == 401
    assert (await client.post(f"{AUTH}/reset", json=body)).status_code == 422
    old = await client.post(f"{AUTH}/login", json={"email": "sam@example.com", "password": PASSWORD})
    assert old.status_code == 401


async def test_logout(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    cookie = client.cookies["session"]
    assert (await client.post(f"{AUTH}/logout")).status_code == 204
    again = await world.new_client().get(f"{ACCOUNT}/me", headers={"cookie": f"session={cookie}"})
    assert again.status_code == 401


async def test_guessing_a_password_is_limited(world: World) -> None:
    await world.sign_up("sam@example.com")
    client, codes = world.new_client(), []
    for _ in range(11):
        guess = {"email": "sam@example.com", "password": "wrong wrong wrong"}
        response = await client.post(f"{AUTH}/login", json=guess)
        codes.append(response.status_code)
    assert codes[0] == 401 and codes[-1] == 429 and int(response.headers["retry-after"]) > 0


async def test_team_roles_and_limits(world: World) -> None:
    owner = await world.sign_up("owner@example.com")
    assert (await owner.post(f"{ACCOUNT}/invitations", json={"email": "ann@example.com"})).status_code == 202
    await world.work()
    ann = world.new_client()
    body = {"token": world.outbox.token("ann@example.com"), "name": "Ann", "password": PASSWORD}
    assert (await ann.post(f"{AUTH}/accept-invitation", json=body)).status_code == 204
    assert (await ann.get(f"{ACCOUNT}/me")).json()["role"] == "member"
    assert (await ann.post(f"{ACCOUNT}/invitations", json={"email": "x@example.com"})).status_code == 403
    assert (await ann.get(f"{ACCOUNT}/api-keys")).status_code == 403

    # The free plan has 3 members: two here, so only one of these parallel invitations fits.
    invited = await asyncio.gather(
        *(owner.post(f"{ACCOUNT}/invitations", json={"email": f"p{i}@example.com"}) for i in range(4))
    )
    assert sorted(r.status_code for r in invited) == [202, 402, 402, 402]

    members = {m["email"]: m["user_id"] for m in (await owner.get(f"{ACCOUNT}/members")).json()}
    assert (await owner.delete(f"{ACCOUNT}/members/{members['owner@example.com']}")).status_code == 409
    assert (await owner.delete(f"{ACCOUNT}/members/{members['ann@example.com']}")).status_code == 204
    assert (await ann.get(f"{ACCOUNT}/me")).status_code == 401


async def test_an_invitation_cannot_take_over_an_account(world: World) -> None:
    await world.sign_up("victim@example.com", "Victim")
    attacker = await world.sign_up("attacker@example.com", "Attacker")
    await attacker.post(f"{ACCOUNT}/invitations", json={"email": "victim@example.com"})
    await world.work()
    token = world.outbox.token("victim@example.com")
    body = {"token": token, "name": "V", "password": "guessed password 1"}
    assert (await world.new_client().post(f"{AUTH}/accept-invitation", json=body)).status_code == 401
    joined = await world.new_client().post(f"{AUTH}/accept-invitation", json=body | {"password": PASSWORD})
    assert joined.status_code == 204  # The failed try did not use up the invitation.


async def test_api_keys(world: World) -> None:
    owner = await world.sign_up("owner@example.com")
    created = (await owner.post(f"{ACCOUNT}/api-keys", json={"name": "helpdesk"})).json()
    program = world.new_client()
    program.headers.pop("origin")
    program.headers["authorization"] = f"Bearer {created['key']}"
    assert (await program.get("/api/v1/account/ai-usage")).status_code == 200
    assert (await program.post(f"{ACCOUNT}/api-keys", json={"name": "more"})).status_code == 403
    listed = (await owner.get(f"{ACCOUNT}/api-keys")).json()
    assert created["key"] not in str(listed) and listed[0]["last_used_at"]
    assert (await owner.delete(f"{ACCOUNT}/api-keys/{created['id']}")).status_code == 204
    assert (await program.get("/api/v1/account/ai-usage")).status_code == 401
    actions = [e["action"] for e in (await owner.get(f"{ACCOUNT}/history")).json()]
    assert actions[:2] == ["api_key.revoked", "api_key.created"]
