"""``basecognition`` CLI.

Exit codes: 0 verified / admin success, 1 failed, 2 usage or configuration error, 3 pending,
4 inconclusive, 5 unsupported.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from basecognition import __version__
from basecognition.app import build_service
from basecognition.config import DEFAULT_CONFIG_NAME, default_config_text, load_config
from basecognition.contracts.loader import ContractLoadError, contract_digest, load_contract_file
from basecognition.contracts.registry import RegistryError
from basecognition.models.common import ContractStatus, IntentOriginKind, Scope
from basecognition.models.contract import ContractTemplate
from basecognition.receipts.render import EXIT_CODES, render_text
from basecognition.runtime.service import ServiceError, VerificationService
from basecognition.security.roles import AuthorizationError

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="BaseCognition Core: AI executes. BaseCognition verifies.",
)
contracts_app = typer.Typer(no_args_is_help=True, help="Inspect and manage contracts.")
tasks_app = typer.Typer(no_args_is_help=True, help="Register tasks.")
events_app = typer.Typer(no_args_is_help=True, help="Ingest tool/trace events.")
receipts_app = typer.Typer(no_args_is_help=True, help="Show, export and replay receipts.")
providers_app = typer.Typer(no_args_is_help=True, help="Evidence providers.")
app.add_typer(contracts_app, name="contracts")
app.add_typer(tasks_app, name="tasks")
app.add_typer(events_app, name="events")
app.add_typer(receipts_app, name="receipts")
app.add_typer(providers_app, name="providers")

ConfigOpt = Annotated[
    Path | None, typer.Option("--config", "-c", help="Path to basecognition.yaml")
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output")]


def _fail(message: str, code: int = 2) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(code)


def _service(config: Path | None) -> VerificationService:
    try:
        return build_service(load_config(config))
    except (ValueError, ContractLoadError, RegistryError) as exc:
        _fail(str(exc))


def _emit(obj: Any, as_json: bool, text: str) -> None:
    if as_json:
        typer.echo(json.dumps(obj, indent=2, sort_keys=True, default=str))
    else:
        typer.echo(text)


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


@app.command()
def init(path: Annotated[Path, typer.Argument()] = Path(DEFAULT_CONFIG_NAME)) -> None:
    """Write a starter basecognition.yaml (never overwrites)."""
    if path.exists():
        _fail(f"{path} already exists")
    path.write_text(default_config_text(), encoding="utf-8")
    typer.echo(f"wrote {path}")


@app.command()
def doctor(config: ConfigOpt = None) -> None:
    """Check configuration, storage and registry health."""
    svc = _service(config)
    entries = svc.registry.entries()
    typer.echo(f"basecognition {__version__}")
    typer.echo(f"store: {svc.store.path} (schema v{svc.store.schema_version()})")
    typer.echo(f"contracts: {len(entries)} ({sum(1 for e in entries if e.runnable)} approved)")
    typer.echo(f"connections: {', '.join(svc.collector.connections) or 'none configured'}")
    typer.echo("AI features: disabled unless enabled in config (no model calls by default)")


# ------------------------------------------------------------------ contracts


@contracts_app.command("list")
def contracts_list(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
    provider: Annotated[str | None, typer.Option()] = None,
) -> None:
    """List registered contract versions."""
    svc = _service(config)
    entries = svc.registry.search(provider=provider)
    rows = [
        {"ref": e.ref, "status": e.status.value, "digest": e.digest, "source": e.source}
        for e in entries
    ]
    text = "\n".join(f"{r['ref']:<48} {r['status']:<10} {r['source']}" for r in rows)
    _emit(rows, as_json, text or "no contracts")


@contracts_app.command("show")
def contracts_show(ref: str, config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Show a pinned contract version (id@version) and its limitations."""
    svc = _service(config)
    try:
        entry = svc.registry.get_ref(ref)
    except RegistryError as exc:
        _fail(str(exc))
    doc = entry.contract.model_dump(mode="json")
    body = {
        "status": entry.status.value,
        "digest": entry.digest,
        "source": entry.source,
        "contract": doc,
        "audit": svc.registry.audit(ref),
    }
    c = entry.contract
    lines = [f"{c.ref}  [{entry.status.value}]  {entry.digest}", c.description, ""]
    if isinstance(c, ContractTemplate):
        lines.append(f"claim_type: {c.claim_type.value}")
        lines.append(
            "inputs: "
            + ", ".join(
                f"{k}:{v.type}{'' if v.required else '?'}({v.origin})" for k, v in c.inputs.items()
            )
        )
        lines.append(
            "evidence: " + ", ".join(f"{e.id}<-{e.provider}.{e.operation}" for e in c.evidence)
        )
        lines.extend(f"  [{a.scope.value}] {a.id}: {a.expression}" for a in c.assertions)
    lines.append("limitations:")
    lines.extend(f"  - {x}" for x in c.limitations)
    _emit(body, as_json, "\n".join(lines))


@contracts_app.command("validate")
def contracts_validate(path: Path, as_json: JsonOpt = False) -> None:
    """Statically validate a contract file (schema + expressions). Does not approve it."""
    from basecognition.contracts.validator import validate_contract

    try:
        contract = load_contract_file(path)
    except ContractLoadError as exc:
        _emit({"valid": False, "errors": [str(exc)]}, as_json, f"INVALID: {exc}")
        raise typer.Exit(1) from None
    report = validate_contract(contract)
    body = {
        "valid": report.ok,
        "ref": contract.ref,
        "digest": contract_digest(contract),
        "errors": report.errors,
        "warnings": report.warnings,
    }
    text = "\n".join(
        [f"{'VALID' if report.ok else 'INVALID'}: {contract.ref}"]
        + [f"  error: {e}" for e in report.errors]
        + [f"  warning: {w}" for w in report.warnings]
    )
    _emit(body, as_json, text)
    raise typer.Exit(0 if report.ok else 1)


@contracts_app.command("compile")
def contracts_compile(
    request: Annotated[Path, typer.Argument(help="Compile request YAML (see docs/compiler.md)")],
    openapi: Annotated[Path, typer.Option(help="OpenAPI document of the unfamiliar API")],
    config: ConfigOpt = None,
    register: Annotated[bool, typer.Option(help="Store as draft/validated")] = True,
    use_model: Annotated[bool, typer.Option(help="Use the configured model (ai.enabled)")] = True,
    as_json: JsonOpt = False,
) -> None:
    """EXPERIMENTAL: generate and validate a draft contract. Never approves it."""
    from basecognition.compiler.compiler import CompileRequest
    from basecognition.compiler.service import compile_and_register
    from basecognition.contracts.loader import parse_document
    from basecognition.security.roles import LOCAL_ADMIN

    svc = _service(config)
    doc = parse_document(request.read_text(encoding="utf-8"))
    spec = parse_document(openapi.read_text(encoding="utf-8"))
    try:
        req = CompileRequest.model_validate({**doc, "openapi": spec})
        report = compile_and_register(
            svc, req, principal=LOCAL_ADMIN, register=register, use_model=use_model
        )
    except (ValueError, ServiceError) as exc:
        _fail(str(exc))
    body = report.to_dict()
    text = "\n".join(
        [
            f"{'VALIDATED' if report.ok else 'NOT VALIDATED'} (stage {report.stage}, "
            f"method {report.method})",
            f"faults caught: {body['faults_caught']}/{body['faults_total']}",
            *[f"  error: {e}" for e in report.errors],
            *[f"  warning: {w}" for w in report.warnings],
            *[f"  unsupported: {u}" for u in report.unsupported_requirements],
            "Approve explicitly after review: basecognition contracts approve <id@version>",
        ]
    )
    _emit(body, as_json, text)
    raise typer.Exit(0 if report.ok else 1)


@contracts_app.command("approve")
def contracts_approve(
    ref: str, reason: Annotated[str, typer.Option()] = "", config: ConfigOpt = None
) -> None:
    """Approve a validated contract version (local admin action; audited)."""
    _transition(ref, ContractStatus.APPROVED, reason, config)


@contracts_app.command("deactivate")
def contracts_deactivate(
    ref: str,
    revoke: Annotated[bool, typer.Option()] = False,
    reason: Annotated[str, typer.Option()] = "",
    config: ConfigOpt = None,
) -> None:
    """Deprecate (or --revoke) a contract version. History is preserved."""
    _transition(
        ref, ContractStatus.REVOKED if revoke else ContractStatus.DEPRECATED, reason, config
    )


def _transition(ref: str, to: ContractStatus, reason: str, config: Path | None) -> None:
    svc = _service(config)
    try:
        entry = svc.registry.transition(ref, to, actor="local-cli", reason=reason)
    except RegistryError as exc:
        _fail(str(exc))
    typer.echo(f"{entry.ref} -> {entry.status.value}")


# ------------------------------------------------------------------ tasks / events / verify


@tasks_app.command("register")
def tasks_register(
    task_id: str,
    contract: Annotated[str, typer.Option(help="Pinned contract id@version")],
    intent: Annotated[str | None, typer.Option(help="Structured intent JSON")] = None,
    scope: Annotated[list[Scope] | None, typer.Option()] = None,
    namespace: Annotated[str, typer.Option()] = "default",
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Register a task with trusted structured intent (local operator = intent authority)."""
    svc = _service(config)
    try:
        intent_obj = json.loads(intent) if intent else None
        task = svc.register_task(
            task_id=task_id,
            contract=contract,
            intent=intent_obj,
            scopes=scope,
            namespace=namespace,
            intent_origin=IntentOriginKind.AUTHORIZED_STRUCTURED_REQUEST,
            supplied_by="local-cli",
        )
    except (ServiceError, AuthorizationError, json.JSONDecodeError) as exc:
        _fail(str(exc))
    _emit(
        task.model_dump(mode="json"), as_json, f"registered {task.task_id} -> {task.contract_ref}"
    )


@events_app.command("ingest")
def events_ingest(
    task_id: str,
    event: Annotated[str, typer.Option(help="Event JSON, or @file.json")],
    config: ConfigOpt = None,
) -> None:
    """Ingest an (untrusted) agent tool event for a task. Duplicates are ignored."""
    svc = _service(config)
    raw = Path(event[1:]).read_text(encoding="utf-8") if event.startswith("@") else event
    try:
        ev, inserted = svc.ingest_event(task_id, json.loads(raw))
    except (ServiceError, AuthorizationError, json.JSONDecodeError) as exc:
        _fail(str(exc))
    typer.echo(f"{'ingested' if inserted else 'duplicate ignored'}: {ev.event_id}")


@events_app.command("ingest-otel")
def events_ingest_otel(
    task_id: str, spans: Annotated[Path, typer.Argument()], config: ConfigOpt = None
) -> None:
    """Ingest tool-call spans from an OpenTelemetry-style JSON file (list of spans)."""
    from basecognition.context.otel import events_from_spans

    svc = _service(config)
    data = json.loads(spans.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("spans", [])
    inserted = 0
    for ev in events_from_spans(items):
        try:
            _, new = svc.ingest_event(task_id, ev)
        except (ServiceError, AuthorizationError) as exc:
            _fail(str(exc))
        inserted += int(new)
    typer.echo(f"ingested {inserted} tool-call event(s) from {len(items)} span(s)")


@app.command()
def verify(
    task_id: str,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
    final: Annotated[bool, typer.Option("--final", help="Evaluate as final now")] = False,
) -> None:
    """Run one verification attempt and print the receipt. Exit code reflects the verdict."""
    svc = _service(config)
    try:
        receipt = svc.verify(task_id, force_final=final)
    except (ServiceError, AuthorizationError) as exc:
        _fail(str(exc))
    _emit(receipt.model_dump(mode="json"), as_json, render_text(receipt))
    raise typer.Exit(EXIT_CODES[receipt.status])


@receipts_app.command("show")
def receipts_show(receipt_id: str, config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Show a stored receipt."""
    svc = _service(config)
    try:
        receipt = svc.get_receipt(receipt_id)
    except ServiceError as exc:
        _fail(str(exc))
    _emit(receipt.model_dump(mode="json"), as_json, render_text(receipt))


@receipts_app.command("export")
def receipts_export(task_id: str, out: Path, config: ConfigOpt = None) -> None:
    """Export all receipts for a task as JSON."""
    svc = _service(config)
    try:
        receipts = svc.receipts_for_task(task_id)
    except ServiceError as exc:
        _fail(str(exc))
    out.write_text(
        json.dumps([r.model_dump(mode="json") for r in receipts], indent=2, sort_keys=True),
        encoding="utf-8",
    )
    typer.echo(f"wrote {len(receipts)} receipt(s) to {out}")


@receipts_app.command("purge-evidence")
def receipts_purge_evidence(
    run_id: str,
    config: ConfigOpt = None,
    yes: Annotated[bool, typer.Option("--yes", help="Confirm deletion")] = False,
) -> None:
    """Retention: delete stored evidence content for a run (digests kept; replay disabled)."""
    if not yes:
        _fail("this permanently removes evidence content; re-run with --yes")
    svc = _service(config)
    from basecognition.models.common import utcnow

    n = svc.store.delete_evidence_content(run_id, utcnow())
    typer.echo(f"purged evidence content for {n} snapshot(s); receipts now report it unavailable")


@receipts_app.command("replay")
def receipts_replay(receipt_id: str, config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Re-evaluate a receipt from stored evidence only (no source is contacted)."""
    svc = _service(config)
    try:
        result = svc.replay(receipt_id)
    except ServiceError as exc:
        _fail(str(exc))
    body = {
        "matches": result.matches,
        "original": result.original.semantic_digest,
        "replayed": result.replayed.semantic_digest,
        "status": result.replayed.status.value,
    }
    _emit(
        body,
        as_json,
        f"replay {'MATCHES' if result.matches else 'DIFFERS'}: "
        f"{result.replayed.status.value} ({result.replayed.semantic_digest})",
    )
    raise typer.Exit(0 if result.matches else 1)


@providers_app.command("list")
def providers_list(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """List registered evidence providers and their read-only operations."""
    svc = _service(config)
    manifests = svc.collector.providers.manifests()
    rows = [m.model_dump(mode="json") for m in manifests]
    text = "\n".join(
        f"{m.provider_id} {m.version}: " + ", ".join(o.operation_id for o in m.operations)
        for m in manifests
    )
    _emit(rows, as_json, text)


connections_app = typer.Typer(no_args_is_help=True, help="Configured source connections.")
app.add_typer(connections_app, name="connections")


@connections_app.command("check")
def connections_check(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Statically check connections: provider, read-only operations, secrets, host allowlists.

    Does not contact any source. Exit 0 when every connection is usable, 2 otherwise.
    """
    from basecognition.security.secrets import SecretError

    svc = _service(config)
    rows: list[dict[str, Any]] = []
    for cid, conn in svc.collector.connections.items():
        problems: list[str] = []
        provider = svc.collector.providers.get(conn.provider_id)
        if provider is None:
            problems.append(f"provider {conn.provider_id!r} is not registered")
        else:
            manifest = provider.describe()
            if not manifest.dynamic_operations:
                for op in conn.allowed_operations:
                    if manifest.operation(op) is None:
                        problems.append(
                            f"operation {op!r} is not a read operation of {conn.provider_id}"
                        )
        if conn.base_url and not conn.allowed_hosts:
            problems.append("base_url set but allowed_hosts is empty")
        if conn.secret:
            try:
                svc.collector.secrets.resolve(conn.secret)
            except SecretError as exc:
                problems.append(str(exc))
        if not conn.allowed_operations:
            problems.append("no allowed_operations: every evidence read would be denied")
        rows.append(
            {
                "connection": cid,
                "provider": conn.provider_id,
                "ok": not problems,
                "fixture": bool(conn.transport or conn.options.get("fixture")),
                "problems": problems,
            }
        )
    text = (
        "\n".join(
            f"{'ok ' if r['ok'] else 'BAD'} {r['connection']} ({r['provider']})"
            + "".join(f"\n    - {p}" for p in r["problems"])
            for r in rows
        )
        or "no connections"
    )
    _emit(rows, as_json, text)
    raise typer.Exit(0 if all(r["ok"] for r in rows) else 2)


worker_app = typer.Typer(no_args_is_help=True, help="Local verification worker.")
app.add_typer(worker_app, name="worker")


@worker_app.command("run")
def worker_run(
    config: ConfigOpt = None,
    once: Annotated[bool, typer.Option("--once", help="Process due runs once and exit")] = False,
    idle_seconds: Annotated[float, typer.Option()] = 5.0,
) -> None:
    """Poll due pending runs (evidence polling only; never retries business actions)."""
    import asyncio

    from basecognition.runtime.worker import Worker

    svc = _service(config)
    worker = Worker(svc)
    if once:
        result = asyncio.run(worker.tick())
        for r in result.receipts:
            typer.echo(
                f"{r.run_id} attempt {r.attempt}: {r.status.value}{' (final)' if r.final else ''}"
            )
        for err in result.errors:
            typer.echo(f"error: {err}", err=True)
        typer.echo(f"processed {len(result.receipts)} run(s)")
        return
    typer.echo("worker running (Ctrl+C to stop)")
    try:
        asyncio.run(worker.run(idle_seconds=idle_seconds))
    except KeyboardInterrupt:  # pragma: no cover
        typer.echo("stopped")


@app.command()
def serve(
    config: ConfigOpt = None,
    host: Annotated[str | None, typer.Option(help="Bind address (default from config)")] = None,
    port: Annotated[int | None, typer.Option()] = None,
) -> None:
    """Run the local REST API (loopback by default; remote binding requires API tokens)."""
    import ipaddress

    import uvicorn

    from basecognition.api.app import create_app

    cfg = load_config(config)
    bind = host or cfg.api.host
    try:
        loopback = ipaddress.ip_address(bind).is_loopback
    except ValueError:
        loopback = bind == "localhost"
    if not loopback and not cfg.api.tokens:
        _fail("refusing to bind a non-loopback address without API tokens configured")
    if not loopback and cfg.api.allow_unauthenticated_local:
        _fail("allow_unauthenticated_local is only permitted on loopback")
    svc = _service(config)
    uvicorn.run(create_app(svc, cfg.api), host=bind, port=port or cfg.api.port, log_level="warning")


@app.command()
def mcp(
    config: ConfigOpt = None,
    role: Annotated[str, typer.Option(help="Session role: agent or intent_authority")] = "agent",
) -> None:
    """Run the MCP server on stdio (never exposes approval, secrets or commands)."""
    from basecognition.mcp_server.server import run_stdio

    if role not in ("agent", "intent_authority"):
        _fail("role must be agent or intent_authority")
    run_stdio(_service(config), role)


# ------------------------------------------------------------------ demos


@app.command()
def demo(
    name: Annotated[str, typer.Argument(help="Demo name: refund")],
    scenario: Annotated[str | None, typer.Option(help="Scenario (default: all)")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Run an offline, fixture-backed end-to-end demo (no live systems are touched)."""
    from basecognition.demos import registry as demos

    runner = demos.DEMOS.get(name)
    if runner is None:
        _fail(f"unknown demo {name!r}; available: {', '.join(demos.DEMOS)}")
    names = [scenario] if scenario else runner.scenarios()
    unknown = [n for n in names if n not in runner.scenarios()]
    if unknown:
        _fail(f"unknown scenario(s) {unknown}; available: {', '.join(runner.scenarios())}")
    results = [runner.run(n) for n in names]
    if as_json:
        typer.echo(
            json.dumps(
                [
                    {
                        "scenario": r.scenario,
                        "expected": r.expected,
                        "actual": r.actual,
                        "receipt": r.receipt_json,
                    }
                    for r in results
                ],
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for r in results:
            typer.echo(
                f"=== [FIXTURE] demo {name} / {r.scenario}: {r.actual} (expected {r.expected}) ==="
            )
            typer.echo(r.receipt_text)
            typer.echo("")
        if len(results) > 1:
            typer.echo("Summary:")
            for r in results:
                typer.echo(f"  {'ok ' if r.ok else 'MISMATCH'} {r.scenario:<28} {r.actual}")
    if any(not r.ok for r in results):
        raise typer.Exit(1)
    if len(results) == 1:
        from basecognition.models.common import OutcomeStatus

        if results[0].actual in OutcomeStatus.__members__:
            raise typer.Exit(EXIT_CODES[OutcomeStatus(results[0].actual)])


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
