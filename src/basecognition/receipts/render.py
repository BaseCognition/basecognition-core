"""Human-readable receipt rendering for the CLI."""

from __future__ import annotations

from basecognition.models.common import AssertionVerdict, OutcomeStatus
from basecognition.models.receipt import VerificationReceipt

_MARK = {
    AssertionVerdict.PASS: "PASS",
    AssertionVerdict.FAIL: "FAIL",
    AssertionVerdict.PENDING: "PEND",
    AssertionVerdict.UNKNOWN: "UNKN",
    AssertionVerdict.NOT_ASSESSED: " -- ",
}


def render_text(r: VerificationReceipt) -> str:
    lines = [
        f"Receipt {r.receipt_id}  (run {r.run_id}, attempt {r.attempt}"
        f"{', final' if r.final else ', interim'})",
        f"Task    {r.task_id}  namespace={r.namespace}",
        f"STATUS  {r.status.value}   [{r.coverage.display_label}]",
        f"Scopes requested: {', '.join(s.value for s in r.requested_scopes)}",
        "",
    ]
    for o in r.outcomes:
        ref = f"{o.contract.id}@{o.contract.version}" if o.contract else "no contract"
        origin = o.intent_origin.kind.value if o.intent_origin else "unknown"
        lines.append(f"Outcome {o.outcome_id}: {o.status.value}  ({ref}; intent origin: {origin})")
        for s in o.scopes:
            tag = "" if s.in_scope else " (not requested)"
            lines.append(f"  {s.scope.value:<7} {s.status.value:<13}{tag} {s.summary}")
    lines.append("")
    lines.append("Checks:")
    for c in r.checks:
        exp = ""
        if c.expected is not None or c.observed is not None:
            exp = f"  expected={c.expected!r} observed={c.observed!r}"
        req = "" if c.required else " (optional)"
        lines.append(
            f"  [{_MARK[c.verdict]}] {c.scope.value:<6} {c.check_id}{req}: {c.reason_code}{exp}"
        )
    lines.append("")
    lines.append("Evidence:")
    for e in r.evidence:
        src = "fixture" if e.fixture else "live"
        err = f"  error={e.error}" if e.error else ""
        lines.append(
            f"  {e.id} {e.spec_id} {e.provider}/{e.operation} [{src}] "
            f"account={e.source_identity} "
            f"records={','.join(e.resource_ids) or '-'} completeness={e.completeness.value} "
            f"correlation={e.correlation.value}{err}"
        )
        for rej in e.rejected:
            lines.append(f"      rejected {rej['id']}: {rej['reason']}")
    if r.limitations:
        lines.append("")
        lines.append("Limitations:")
        lines.extend(f"  - {x}" for x in r.limitations)
    lines.append("")
    lines.append(
        f"Contract digests: {', '.join(f'{k}={v[:19]}…' for k, v in r.contract_digests.items())}"
    )
    lines.append(f"Semantic digest:  {r.semantic_digest}")
    lines.append(f"Evaluated at:     {r.evaluated_at.isoformat()}  runtime={r.runtime_version}")
    return "\n".join(lines)


EXIT_CODES = {
    OutcomeStatus.VERIFIED: 0,
    OutcomeStatus.FAILED: 1,
    OutcomeStatus.PENDING: 3,
    OutcomeStatus.INCONCLUSIVE: 4,
    OutcomeStatus.UNSUPPORTED: 5,
}
