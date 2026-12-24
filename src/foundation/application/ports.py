"""Interfaces the use cases need. `infrastructure` implements them; tests can replace them."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel

from foundation.domain.ai import Image
from foundation.domain.identity import ApiKey, Invitation, Member, Principal, Role, User


class IdentityStore(Protocol):
    async def add_user(self, email: str, name: str, password_hash: str, verified: bool) -> UUID | None:
        """Return None when the email is taken."""

    async def user_by_email(self, email: str) -> User | None: ...
    async def user_by_id(self, user_id: UUID) -> User | None: ...
    async def mark_verified(self, user_id: UUID) -> None: ...
    async def set_password(self, user_id: UUID, password_hash: str) -> None: ...

    async def add_organization(self, name: str) -> UUID: ...
    async def lock_organization(self, org_id: UUID) -> None:
        """Serialize changes that are checked against a plan limit."""

    async def set_plan(self, org_id: UUID, plan: str) -> bool: ...
    async def add_member(self, org_id: UUID, user_id: UUID, role: Role) -> None: ...
    async def remove_member(self, org_id: UUID, user_id: UUID) -> None: ...
    async def members(self, org_id: UUID) -> list[Member]: ...
    async def first_organization(self, user_id: UUID) -> UUID | None: ...

    async def add_session(self, token_hash: str, user_id: UUID, org_id: UUID, expires: datetime) -> None: ...
    async def session_principal(self, token_hash: str) -> Principal | None: ...
    async def delete_session(self, token_hash: str) -> None: ...
    async def delete_user_sessions(self, user_id: UUID) -> None: ...

    async def add_email_token(self, token_hash: str, user_id: UUID, purpose: str, expires: datetime) -> None: ...
    async def take_email_token(self, token_hash: str, purpose: str) -> UUID | None:
        """Use a token once. Return its user, or None if it is unknown, used or expired."""

    async def add_invitation(self, token_hash: str, invitation: Invitation, expires: datetime) -> None: ...
    async def pending_invitations(self, org_id: UUID) -> int: ...
    async def take_invitation(self, token_hash: str) -> Invitation | None: ...

    async def add_api_key(self, org_id: UUID, name: str, prefix: str, key_hash: str, user_id: UUID) -> UUID: ...
    async def api_keys(self, org_id: UUID) -> list[ApiKey]: ...
    async def revoke_api_key(self, org_id: UUID, key_id: UUID) -> bool: ...
    async def api_key_principal(self, key_hash: str) -> Principal | None: ...

    async def audit(self, org_id: UUID, actor: str, action: str, detail: str = "") -> None: ...
    async def audit_entries(self, org_id: UUID, limit: int) -> list[dict[str, Any]]: ...


class JobQueue(Protocol):
    async def add(
        self, kind: str, payload: dict[str, Any], org_id: UUID | None = None, delay_seconds: int = 0
    ) -> None:
        """Runs only if the surrounding transaction commits, and not before the delay is over."""


class IdentityUnit(Protocol):
    @property
    def identity(self) -> IdentityStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class IdentityUnits(Protocol):
    def __call__(self) -> AbstractAsyncContextManager[IdentityUnit]: ...


class PasswordHasher(Protocol):
    async def hash(self, password: str) -> str: ...
    async def verify(self, password_hash: str, password: str) -> bool: ...


class RateLimiter(Protocol):
    async def check(self, key: str, limit: int, seconds: int, *, required: bool = False) -> None:
        """Raise TooManyRequests above the limit. `required` limits also stop when the limiter is down."""


class Mailer(Protocol):
    async def send(self, to: str, subject: str, text: str) -> None: ...


class LanguageModel(Protocol):
    async def structured[T: BaseModel](
        self, *, org_id: UUID, plan: str, product: str, system: str, prompt: str, schema: type[T],
        images: Sequence[Image] = (),
    ) -> T:
        """Metered call. The model sees the images before the prompt.

        Raises LimitReached or Unavailable with a message for the user."""


@dataclass(frozen=True)
class PdfText:
    pages: list[str]  # those that were read
    page_count: int
    cut: bool  # the reader's limit of characters was reached


class PdfReader(Protocol):
    async def read(self, data: bytes) -> PdfText:
        """Raise InvalidInput for damaged, locked, or too demanding files."""


class Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...
