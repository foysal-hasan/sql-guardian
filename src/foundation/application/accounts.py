"""Use cases for signing up, signing in and managing a team."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from foundation.domain.errors import (
    Conflict,
    Forbidden,
    InvalidInput,
    LimitReached,
    NotFound,
    Unauthenticated,
)
from foundation.domain.identity import (
    RANK,
    ApiKey,
    Invitation,
    Member,
    Principal,
    Role,
    check_password,
    digest,
    new_api_key,
    new_token,
    normalize_email,
)
from foundation.domain.plans import PLANS

from .ports import IdentityUnit, IdentityUnits, PasswordHasher

SESSION_LIFE = timedelta(days=14)
VERIFY_LIFE = timedelta(hours=24)
RESET_LIFE = timedelta(hours=1)
INVITE_LIFE = timedelta(days=7)
EXPIRED = "This link has expired or was already used. Ask for a new one."


def _now() -> datetime:
    return datetime.now(UTC)


class Accounts:
    def __init__(self, units: IdentityUnits, hasher: PasswordHasher, public_url: str, signups_open: bool = True):
        self._units, self._hasher = units, hasher
        self._url, self._signups_open = public_url.rstrip("/"), signups_open

    # Signing up and in

    async def register(self, email: str, password: str, name: str, organization: str) -> None:
        """Answers the same way whether or not the email is known, so it cannot reveal who has an account."""
        if not self._signups_open:
            raise Forbidden("New sign-ups are closed. Ask a customer admin for an invitation.")
        email = normalize_email(email)
        check_password(password, email)
        password_hash = await self._hasher.hash(password)
        async with self._units() as unit:
            user_id = await unit.identity.add_user(email, name.strip(), password_hash, verified=False)
            if user_id is None:
                existing = await unit.identity.user_by_email(email)
                if existing and not existing.verified:
                    await self._send_verification(unit, existing.id, email)
                else:
                    await self._mail(
                        unit, email, "You already have an account",
                        f"Someone tried to sign up with this address. Sign in at {self._url}/login or reset "
                        "your password there. If it was not you, ignore this message.",
                    )
                return
            org_id = await unit.identity.add_organization(organization.strip())
            await unit.identity.add_member(org_id, user_id, Role.OWNER)
            await unit.identity.audit(org_id, email, "organization.created")
            await self._send_verification(unit, user_id, email)

    async def verify_email(self, token: str) -> None:
        async with self._units() as unit:
            user_id = await unit.identity.take_email_token(digest(token), "verify")
            if user_id is None:
                raise InvalidInput(EXPIRED)
            await unit.identity.mark_verified(user_id)

    async def login(self, email: str, password: str) -> tuple[str, datetime]:
        email = normalize_email(email)
        async with self._units() as unit:
            user = await unit.identity.user_by_email(email)
        # Always hash once, so response time does not reveal whether the account exists.
        valid = await self._hasher.verify(user.password_hash if user else "", password)
        if user is None or not valid or user.disabled:
            raise Unauthenticated("The email or password is wrong.")
        if not user.verified:
            raise Forbidden("Confirm your email address first. Sign up again to get a new link.")
        async with self._units() as unit:
            return await self._open_session(unit, user.id, await unit.identity.first_organization(user.id))

    async def logout(self, token: str) -> None:
        async with self._units() as unit:
            await unit.identity.delete_session(digest(token))

    async def authenticate_session(self, token: str) -> Principal:
        async with self._units() as unit:
            principal = await unit.identity.session_principal(digest(token))
        if principal is None:
            raise Unauthenticated("Your session has ended. Sign in again.")
        return principal

    async def authenticate_key(self, key: str) -> Principal:
        async with self._units() as unit:
            principal = await unit.identity.api_key_principal(digest(key))
        if principal is None:
            raise Unauthenticated("This API key is not valid.")
        return principal

    async def request_reset(self, email: str) -> None:
        email = normalize_email(email)
        async with self._units() as unit:
            user = await unit.identity.user_by_email(email)
            if user is None or user.disabled:
                return
            token = new_token()
            await unit.identity.add_email_token(digest(token), user.id, "reset", _now() + RESET_LIFE)
            await self._mail(
                unit, email, "Reset your password",
                f"Choose a new password: {self._url}/login#reset={token}\n\nThe link works once, for one hour. "
                "If you did not ask for it, ignore this message.",
            )

    async def reset_password(self, token: str, password: str) -> None:
        check_password(password)
        password_hash = await self._hasher.hash(password)
        async with self._units() as unit:
            user_id = await unit.identity.take_email_token(digest(token), "reset")
            if user_id is None:
                raise InvalidInput(EXPIRED)
            await unit.identity.set_password(user_id, password_hash)
            await unit.identity.mark_verified(user_id)  # The link proves they own the address.
            await unit.identity.delete_user_sessions(user_id)

    # Team

    async def members(self, who: Principal) -> list[Member]:
        async with self._units() as unit:
            return await unit.identity.members(who.org_id)

    async def invite(self, who: Principal, email: str, role: Role) -> None:
        who.require(Role.ADMIN)
        if RANK[role] > RANK[who.role]:
            raise Forbidden("You cannot give a role above your own.")
        email = normalize_email(email)
        async with self._units() as unit:
            await unit.identity.lock_organization(who.org_id)
            members = await unit.identity.members(who.org_id)
            if any(m.email == email for m in members):
                raise Conflict("This person is already in your organization.")
            limit = PLANS[who.plan].members
            if len(members) + await unit.identity.pending_invitations(who.org_id) >= limit:
                raise LimitReached(f"Your plan includes {limit} members, counting open invitations.")
            token = new_token()
            await unit.identity.add_invitation(
                digest(token), Invitation(who.org_id, email, role), _now() + INVITE_LIFE
            )
            await unit.identity.audit(who.org_id, who.actor, "member.invited", email)
            await self._mail(
                unit, email, f"Join {who.org_name}",
                f"{who.actor} invited you to {who.org_name}. Accept here: {self._url}/login#invite={token}\n\n"
                "The link works for 7 days.",
            )

    async def accept_invitation(self, token: str, name: str, password: str) -> tuple[str, datetime]:
        """New people choose a password here. People with an account confirm with their current one."""
        async with self._units() as unit:
            invitation = await unit.identity.take_invitation(digest(token))
            if invitation is None:
                raise InvalidInput(EXPIRED)
            user = await unit.identity.user_by_email(invitation.email)
            if user is None:
                check_password(password, invitation.email)
                password_hash = await self._hasher.hash(password)
                user_id = await unit.identity.add_user(invitation.email, name.strip(), password_hash, verified=True)
                if user_id is None:
                    raise Conflict("This account was just created. Try again.")
            else:
                if user.disabled or not await self._hasher.verify(user.password_hash, password):
                    raise Unauthenticated("You already have an account. Enter its current password.")
                user_id = user.id
                await unit.identity.mark_verified(user_id)
            await unit.identity.add_member(invitation.org_id, user_id, invitation.role)
            await unit.identity.audit(invitation.org_id, invitation.email, "member.joined")
            return await self._open_session(unit, user_id, invitation.org_id)

    async def remove_member(self, who: Principal, user_id: UUID) -> None:
        who.require(Role.ADMIN)
        async with self._units() as unit:
            await unit.identity.lock_organization(who.org_id)
            members = await unit.identity.members(who.org_id)
            target = next((m for m in members if m.user_id == user_id), None)
            if target is None:
                raise NotFound("This person is not in your organization.")
            if RANK[target.role] > RANK[who.role]:
                raise Forbidden("You cannot remove someone with a role above your own.")
            if target.role is Role.OWNER and sum(m.role is Role.OWNER for m in members) == 1:
                raise Conflict("An organization needs at least one owner.")
            await unit.identity.remove_member(who.org_id, user_id)
            await unit.identity.audit(who.org_id, who.actor, "member.removed", target.email)

    # API keys and history

    async def create_api_key(self, who: Principal, name: str) -> tuple[UUID, str]:
        who.require(Role.ADMIN)
        user_id = who.require_person()
        key, prefix = new_api_key()
        async with self._units() as unit:
            await unit.identity.lock_organization(who.org_id)
            limit = PLANS[who.plan].api_keys
            if len(await unit.identity.api_keys(who.org_id)) >= limit:
                raise LimitReached(f"Your plan includes {limit} API keys. Revoke one first.")
            key_id = await unit.identity.add_api_key(who.org_id, name.strip(), prefix, digest(key), user_id)
            await unit.identity.audit(who.org_id, who.actor, "api_key.created", prefix)
        return key_id, key

    async def api_keys(self, who: Principal) -> list[ApiKey]:
        who.require(Role.ADMIN)
        async with self._units() as unit:
            return await unit.identity.api_keys(who.org_id)

    async def revoke_api_key(self, who: Principal, key_id: UUID) -> None:
        who.require(Role.ADMIN)
        who.require_person()
        async with self._units() as unit:
            if not await unit.identity.revoke_api_key(who.org_id, key_id):
                raise NotFound("There is no such API key.")
            await unit.identity.audit(who.org_id, who.actor, "api_key.revoked", str(key_id))

    async def history(self, who: Principal) -> list[dict]:
        who.require(Role.ADMIN)
        async with self._units() as unit:
            return await unit.identity.audit_entries(who.org_id, 100)

    # Helpers

    async def _open_session(self, unit: IdentityUnit, user_id: UUID, org_id: UUID | None) -> tuple[str, datetime]:
        if org_id is None:
            raise Forbidden("You are no longer in an organization. Ask for a new invitation.")
        token, expires = new_token(), _now() + SESSION_LIFE
        await unit.identity.add_session(digest(token), user_id, org_id, expires)
        return token, expires

    async def _send_verification(self, unit: IdentityUnit, user_id: UUID, email: str) -> None:
        token = new_token()
        await unit.identity.add_email_token(digest(token), user_id, "verify", _now() + VERIFY_LIFE)
        await self._mail(
            unit, email, "Confirm your email address",
            f"Finish signing up: {self._url}/login#verify={token}\n\nThe link works once, for 24 hours.",
        )

    @staticmethod
    async def _mail(unit: IdentityUnit, to: str, subject: str, text: str) -> None:
        await unit.jobs.add("email.send", {"to": to, "subject": subject, "text": text})
