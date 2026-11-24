"""Local roles. Enterprise identity/RBAC is out of scope; capability separation is not."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    #: Executing agents: may register tasks *without* authoritative intent, ingest events,
    #: request verification and read receipts/contracts.
    AGENT = "agent"
    #: Trusted callers (the application/workflow that owns the user's request): may also
    #: register authoritative structured intent.
    INTENT_AUTHORITY = "intent_authority"
    #: Local administrators: contract validation/compilation/approval and connection management.
    ADMIN = "admin"


class AuthorizationError(PermissionError):
    pass


@dataclass(frozen=True)
class Principal:
    name: str
    role: Role
    namespaces: frozenset[str] = frozenset({"default"})

    def can_assert_intent(self) -> bool:
        return self.role in (Role.INTENT_AUTHORITY, Role.ADMIN)

    def is_admin(self) -> bool:
        return self.role is Role.ADMIN

    def require_namespace(self, namespace: str) -> None:
        if "*" not in self.namespaces and namespace not in self.namespaces:
            raise AuthorizationError(
                f"principal {self.name!r} cannot access namespace {namespace!r}"
            )

    def require_admin(self) -> None:
        if not self.is_admin():
            raise AuthorizationError("this operation requires the admin role")


LOCAL_ADMIN = Principal(name="local-admin", role=Role.ADMIN, namespaces=frozenset({"*"}))
