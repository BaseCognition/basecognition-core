"""Receipts: a verdict with digests of its evidence, chained so history can't be edited unseen."""

import hashlib
import json
from typing import Any


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def receipt(
    *,
    action_id: str,
    rule_id: str,
    rule_version: int,
    verdict: dict[str, Any],
    evidence: dict[str, Any],
    evidence_source: str,
    prev_hash: str | None,
) -> dict[str, Any]:
    """Build a receipt. `hash` covers every other field, including the previous receipt's hash."""
    body = {
        "action_id": action_id,
        "rule": {"id": rule_id, "version": rule_version},
        "verdict": verdict,
        "evidence_digest": digest(evidence),
        "evidence_source": evidence_source,
        "prev_hash": prev_hash,
    }
    return {**body, "hash": digest(body)}


def verify_chain(receipts: list[dict[str, Any]]) -> bool:
    """True when every receipt's hash is intact and links to the one before it."""
    prev = None
    for item in receipts:
        body = {k: v for k, v in item.items() if k != "hash"}
        if item.get("prev_hash") != prev or digest(body) != item.get("hash"):
            return False
        prev = item["hash"]
    return True
