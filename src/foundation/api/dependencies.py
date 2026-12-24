"""Who is calling, and how often they may."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request

from foundation.domain.errors import Forbidden, Unauthenticated
from foundation.domain.identity import Owner, Principal
from foundation.domain.plans import PLANS
from foundation.services import Services

COOKIE = "session"
SAFE = {"GET", "HEAD", "OPTIONS"}


def get_services(request: Request) -> Services:
    return request.app.state.services


ServicesDep = Annotated[Services, Depends(get_services)]


def check_origin(request: Request, services: Services) -> None:
    """Browsers send Origin with every write. Cookies are only accepted from our own pages."""
    origin = request.headers.get("origin")
    ours = urlsplit(services.settings.public_url)
    if request.method not in SAFE and origin != f"{ours.scheme}://{ours.netloc}":
        raise Forbidden("This request did not come from the app.")


async def get_principal(request: Request, services: ServicesDep) -> Principal:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and key:
        principal = await services.accounts.authenticate_key(key.strip())
    elif token := request.cookies.get(COOKIE):
        check_origin(request, services)
        principal = await services.accounts.authenticate_session(token)
    else:
        raise Unauthenticated("Sign in or send an API key.")
    await services.limiter.check(f"org:{principal.org_id}", PLANS[principal.plan].requests_per_minute, 60)
    return principal


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def get_owner(who: PrincipalDep) -> Owner:
    """For data that is private to a person. API keys belong to nobody, so they are refused."""
    return Owner(who.org_id, who.require_person())


OwnerDep = Annotated[Owner, Depends(get_owner)]


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def limit_sign_in(request: Request, services: ServicesDep) -> None:
    check_origin(request, services)
    await services.limiter.check(f"sign-in:{client_address(request)}", 20, 300, required=True)
