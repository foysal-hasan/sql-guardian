"""Users, organizations and what each role may do."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .errors import Forbidden, InvalidInput

MIN_PASSWORD, MAX_PASSWORD = 12, 200
API_KEY_PREFIX = "aip_"


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"


RANK = {Role.MEMBER: 0, Role.ADMIN: 1, Role.OWNER: 2}


@dataclass(frozen=True)
class User:
    id: UUID
    email: str
    name: str
    password_hash: str
    verified: bool
    disabled: bool


@dataclass(frozen=True)
class Principal:
    """Who is making a request, and for which organization."""

    org_id: UUID
    org_name: str
    plan: str
    role: Role
    user_id: UUID | None = None  # None for API keys
    email: str | None = None
    name: str | None = None

    @property
    def actor(self) -> str:
        return self.email or "api key"

    def require(self, role: Role) -> None:
        if RANK[self.role] < RANK[role]:
            raise Forbidden(f"This needs the {role} role.")

    def require_person(self) -> UUID:
        if self.user_id is None:
            raise Forbidden("Sign in to do this. API keys cannot.")
        return self.user_id


@dataclass(frozen=True)
class Owner:
    """The one person who can see something private. Colleagues and administrators cannot."""

    org_id: UUID
    user_id: UUID


@dataclass(frozen=True)
class Member:
    user_id: UUID
    email: str
    name: str
    role: Role


@dataclass(frozen=True)
class ApiKey:
    id: UUID
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None


@dataclass(frozen=True)
class Invitation:
    org_id: UUID
    email: str
    role: Role


def normalize_email(email: str) -> str:
    return email.strip().lower()


def check_password(password: str, email: str = "") -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise InvalidInput(f"Use a password of {MIN_PASSWORD} to {MAX_PASSWORD} characters.")
    name = email.split("@")[0]
    if len(set(password)) < 5 or (len(name) >= 4 and name in password.lower()):
        raise InvalidInput("This password is too easy to guess.")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_api_key() -> tuple[str, str]:
    """Return the full key, shown once, and the short prefix that identifies it in lists."""
    key = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return key, key[:12]


def digest(token: str) -> str:
    """Tokens are random and long, so a plain hash is enough. Passwords use argon2 instead."""
    return hashlib.sha256(token.encode()).hexdigest()
