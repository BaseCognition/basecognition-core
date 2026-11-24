"""Versioned contract registry with explicit status lifecycle and trusted alias resolution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from basecognition.contracts.loader import (
    contract_digest,
    contract_from_dict,
    load_contract_file,
)
from basecognition.models.common import ContractStatus, utcnow
from basecognition.models.contract import CompositeContract, ContractTemplate
from basecognition.storage.sqlite import ConflictError, SQLiteStore

AnyContractModel = ContractTemplate | CompositeContract

#: Allowed status transitions. Approval requires prior validation; revoked is terminal.
_TRANSITIONS: dict[ContractStatus, frozenset[ContractStatus]] = {
    ContractStatus.DRAFT: frozenset({ContractStatus.VALIDATED, ContractStatus.REVOKED}),
    ContractStatus.VALIDATED: frozenset(
        {ContractStatus.APPROVED, ContractStatus.DRAFT, ContractStatus.REVOKED}
    ),
    ContractStatus.APPROVED: frozenset({ContractStatus.DEPRECATED, ContractStatus.REVOKED}),
    ContractStatus.DEPRECATED: frozenset({ContractStatus.APPROVED, ContractStatus.REVOKED}),
    ContractStatus.REVOKED: frozenset(),
}


class RegistryError(ValueError):
    pass


class UnsupportedOperation(RegistryError):
    """No approved, compatible contract resolves for the requested operation identity."""


@dataclass(frozen=True)
class RegistryEntry:
    contract: AnyContractModel
    digest: str
    status: ContractStatus
    source: str

    @property
    def ref(self) -> str:
        return self.contract.ref

    @property
    def runnable(self) -> bool:
        """Only approved versions may be instantiated for new runs (deprecated: existing only)."""
        return self.status is ContractStatus.APPROVED


def parse_ref(ref: str) -> tuple[str, str]:
    if "@" not in ref:
        raise RegistryError(f"contract reference {ref!r} must be pinned as id@version")
    cid, version = ref.split("@", 1)
    return cid, version


class ContractRegistry:
    """Registry backed by the local store. All state lives in SQLite; this is a typed view."""

    def __init__(self, store: SQLiteStore) -> None:
        self._store = store
        self._cache: dict[tuple[str, str], AnyContractModel] = {}

    # ------------------------------------------------------------------ writes

    def add(
        self,
        contract: AnyContractModel,
        *,
        status: ContractStatus = ContractStatus.DRAFT,
        source: str = "local",
        now: datetime | None = None,
    ) -> RegistryEntry:
        d = contract_digest(contract)
        try:
            self._store.upsert_contract_version(
                contract.id,
                contract.version,
                d,
                status.value,
                source,
                contract.model_dump(mode="json"),
                now or utcnow(),
            )
        except ConflictError as exc:
            raise RegistryError(str(exc)) from exc
        return self.get(contract.id, contract.version)

    def load_bundled(self, root: Path, *, now: datetime | None = None) -> list[RegistryEntry]:
        """Load maintainer-reviewed bundled contracts as approved (source=bundled)."""
        entries = []
        for path in sorted(root.rglob("*.yaml")):
            if "schemas" in path.parts or "fixtures" in path.parts:
                continue
            contract = load_contract_file(path)
            existing = self.find(contract.id, contract.version)
            if existing is not None:
                if existing.digest != contract_digest(contract):
                    raise RegistryError(
                        f"bundled {contract.ref} differs from the registered version"
                    )
                entries.append(existing)
                continue
            entries.append(
                self.add(
                    contract,
                    status=ContractStatus.APPROVED,
                    source=f"bundled:{path.relative_to(root)}",
                    now=now,
                )
            )
        return entries

    def transition(
        self,
        ref: str,
        to: ContractStatus,
        *,
        actor: str,
        reason: str = "",
        now: datetime | None = None,
    ) -> RegistryEntry:
        cid, version = parse_ref(ref)
        entry = self.get(cid, version)
        if to not in _TRANSITIONS[entry.status]:
            raise RegistryError(f"cannot move {ref} from {entry.status.value} to {to.value}")
        self._store.set_contract_status(cid, version, to.value, actor, reason, now or utcnow())
        return self.get(cid, version)

    # ------------------------------------------------------------------ reads

    def find(self, contract_id: str, version: str) -> RegistryEntry | None:
        for row in self._store.list_contract_versions():
            if row["contract_id"] == contract_id and row["version"] == version:
                return self._entry(row)
        return None

    def get(self, contract_id: str, version: str) -> RegistryEntry:
        entry = self.find(contract_id, version)
        if entry is None:
            raise RegistryError(f"unknown contract {contract_id}@{version}")
        return entry

    def get_ref(self, ref: str) -> RegistryEntry:
        return self.get(*parse_ref(ref))

    def entries(self) -> list[RegistryEntry]:
        return [self._entry(r) for r in self._store.list_contract_versions()]

    def audit(self, ref: str) -> list[dict[str, object]]:
        return list(self._store.contract_audit(*parse_ref(ref)))

    def resolve_runnable(self, ref: str) -> RegistryEntry:
        entry = self.get_ref(ref)
        if not entry.runnable:
            raise UnsupportedOperation(
                f"{ref} is {entry.status.value}; only approved contracts can run"
            )
        return entry

    def resolve_alias(
        self,
        *,
        provider: str,
        operation: str,
        namespace: str = "default",
        schema_version: str = "1",
    ) -> RegistryEntry:
        """Resolve a *trusted* provider operation identity to exactly one approved contract.

        No fuzzy matching. Zero or multiple candidates → UnsupportedOperation.
        """
        candidates = []
        for entry in self.entries():
            if not entry.runnable or not isinstance(entry.contract, ContractTemplate):
                continue
            for alias in entry.contract.aliases:
                if (alias.provider, alias.operation, alias.namespace, alias.schema_version) == (
                    provider,
                    operation,
                    namespace,
                    schema_version,
                ):
                    candidates.append(entry)
        if not candidates:
            raise UnsupportedOperation(
                f"no approved contract for {provider}:{namespace}:{operation}@{schema_version}"
            )
        if len(candidates) > 1:
            refs = ", ".join(sorted(c.ref for c in candidates))
            raise UnsupportedOperation(f"ambiguous operation alias resolves to: {refs}")
        return candidates[0]

    def search(
        self, *, provider: str | None = None, text: str | None = None
    ) -> list[RegistryEntry]:
        out = []
        for entry in self.entries():
            c = entry.contract
            if provider and not c.id.startswith(provider + "."):
                continue
            if text and text not in c.id:
                continue
            out.append(entry)
        return out

    def _entry(self, row: dict[str, object]) -> RegistryEntry:
        key = (str(row["contract_id"]), str(row["version"]))
        contract = self._cache.get(key)
        if contract is None:
            doc = row["document"]
            assert isinstance(doc, dict)
            contract = contract_from_dict(doc)
            self._cache[key] = contract
        return RegistryEntry(
            contract=contract,
            digest=str(row["digest"]),
            status=ContractStatus(str(row["status"])),
            source=str(row["source"]),
        )
