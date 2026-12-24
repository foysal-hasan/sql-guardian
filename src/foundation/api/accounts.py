"""Sign-up, sign-in, team, API keys and usage."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field

from foundation.domain.identity import MAX_PASSWORD, Role, digest, normalize_email

from .dependencies import COOKIE, PrincipalDep, ServicesDep, limit_sign_in

Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
Password = Annotated[str, Field(min_length=1, max_length=MAX_PASSWORD)]
Token = Annotated[str, Field(min_length=20, max_length=100)]


class Registration(BaseModel):
    email: EmailStr
    password: Password
    name: Name
    organization: Name


class Login(BaseModel):
    email: EmailStr
    password: Password


class EmailOnly(BaseModel):
    email: EmailStr


class TokenOnly(BaseModel):
    token: Token


class NewPassword(BaseModel):
    token: Token
    password: Password


class Acceptance(BaseModel):
    token: Token
    name: str = Field(default="", max_length=100)
    password: Password


class Me(BaseModel):
    email: str | None
    name: str | None
    organization: str
    role: Role
    plan: str


class MemberOut(BaseModel):
    user_id: UUID
    email: str
    name: str
    role: Role


class InvitationIn(BaseModel):
    email: EmailStr
    role: Role = Role.MEMBER


class ApiKeyIn(BaseModel):
    name: Name


class ApiKeyOut(BaseModel):
    id: UUID
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None


class NewApiKey(BaseModel):
    id: UUID
    key: str = Field(description="Shown only once. Store it safely.")


class AiUsage(BaseModel):
    spent_usd: float
    limit_usd: float


class AuditEntry(BaseModel):
    at: datetime
    actor: str
    action: str
    detail: str


class Message(BaseModel):
    message: str


auth = APIRouter(prefix="/auth", tags=["Sign in"], dependencies=[Depends(limit_sign_in)])
account = APIRouter(prefix="/account", tags=["Account"])
CHECK_MAIL = Message(message="Check your email for the next step.")


def _set_cookie(response: Response, services: ServicesDep, token: str, expires: datetime) -> None:
    response.set_cookie(
        COOKIE, token, expires=expires, httponly=True, samesite="lax", secure=services.settings.secure_cookies
    )


async def _limit_address(services: ServicesDep, purpose: str, email: str, limit: int) -> None:
    """Protects one account from guesses spread over many machines, and one inbox from floods."""
    await services.limiter.check(f"{purpose}:{digest(normalize_email(email))}", limit, 900, required=True)


@auth.post("/register", status_code=202)
async def register(body: Registration, services: ServicesDep) -> Message:
    """Create an account and an organization. Always answers the same, also when the address is known."""
    await _limit_address(services, "mail", body.email, 5)
    await services.accounts.register(body.email, body.password, body.name, body.organization)
    return CHECK_MAIL


@auth.post("/verify", status_code=204)
async def verify(body: TokenOnly, services: ServicesDep) -> None:
    """Confirm an email address with the token from the message."""
    await services.accounts.verify_email(body.token)


@auth.post("/login", status_code=204)
async def login(body: Login, services: ServicesDep, response: Response) -> None:
    """Sign in and get the session cookie."""
    await _limit_address(services, "login", body.email, 10)
    _set_cookie(response, services, *await services.accounts.login(body.email, body.password))


@auth.post("/logout", status_code=204)
async def logout(request: Request, response: Response, services: ServicesDep) -> None:
    """End this session."""
    if token := request.cookies.get(COOKIE):
        await services.accounts.logout(token)
    response.delete_cookie(COOKIE)


@auth.post("/request-reset", status_code=202)
async def request_reset(body: EmailOnly, services: ServicesDep) -> Message:
    """Send a link for a new password, if the account exists."""
    await _limit_address(services, "mail", body.email, 5)
    await services.accounts.request_reset(body.email)
    return CHECK_MAIL


@auth.post("/reset", status_code=204)
async def reset(body: NewPassword, services: ServicesDep) -> None:
    """Choose a new password with the token from the message. Ends every session."""
    await services.accounts.reset_password(body.token, body.password)


@auth.post("/accept-invitation", status_code=204)
async def accept_invitation(body: Acceptance, services: ServicesDep, response: Response) -> None:
    """Join an organization with the token from the invitation."""
    _set_cookie(response, services, *await services.accounts.accept_invitation(body.token, body.name, body.password))


@account.get("/me")
async def me(who: PrincipalDep) -> Me:
    """Who is signed in, and for which organization."""
    return Me(email=who.email, name=who.name, organization=who.org_name, role=who.role, plan=who.plan)


@account.get("/members")
async def members(who: PrincipalDep, services: ServicesDep) -> list[MemberOut]:
    """The people in your organization."""
    return [MemberOut(**vars(m)) for m in await services.accounts.members(who)]


@account.post("/invitations", status_code=202)
async def invite(body: InvitationIn, who: PrincipalDep, services: ServicesDep) -> Message:
    """Invite somebody by email. Needs the admin role."""
    await _limit_address(services, "mail", body.email, 5)
    await services.accounts.invite(who, body.email, body.role)
    return Message(message=f"Invitation sent to {body.email}.")


@account.delete("/members/{user_id}", status_code=204)
async def remove_member(user_id: UUID, who: PrincipalDep, services: ServicesDep) -> None:
    """Remove somebody from your organization. Needs the admin role."""
    await services.accounts.remove_member(who, user_id)


@account.get("/api-keys")
async def api_keys(who: PrincipalDep, services: ServicesDep) -> list[ApiKeyOut]:
    """Your organization's API keys, without the keys themselves."""
    return [ApiKeyOut(**vars(k)) for k in await services.accounts.api_keys(who)]


@account.post("/api-keys", status_code=201)
async def create_api_key(body: ApiKeyIn, who: PrincipalDep, services: ServicesDep) -> NewApiKey:
    """Create a key for your own programs. It is shown only once."""
    key_id, key = await services.accounts.create_api_key(who, body.name)
    return NewApiKey(id=key_id, key=key)


@account.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(key_id: UUID, who: PrincipalDep, services: ServicesDep) -> None:
    """Make a key useless at once."""
    await services.accounts.revoke_api_key(who, key_id)


@account.get("/ai-usage")
async def ai_usage(who: PrincipalDep, services: ServicesDep) -> AiUsage:
    """AI cost of your organization this month, and its limit."""
    return AiUsage(**await services.budget.summary(who.org_id, who.plan))


@account.get("/history")
async def history(who: PrincipalDep, services: ServicesDep) -> list[AuditEntry]:
    """The latest 100 changes to members, keys and plan."""
    return [AuditEntry(**e) for e in await services.accounts.history(who)]
