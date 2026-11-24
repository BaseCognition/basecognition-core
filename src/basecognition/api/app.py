"""BaseCognition REST API (v1).

Security defaults: binds to loopback; bearer tokens map to roles (agent / intent_authority /
admin) and namespaces; admin endpoints (validate/compile/approve) always require an admin token;
unauthenticated mode is opt-in, same-host only and never grants admin. HTTP status reflects the
API call, not the verification verdict (which is in the receipt body).
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
from typing import Any, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from basecognition import __version__
from basecognition.config import ApiConfig
from basecognition.contracts.loader import ContractLoadError, contract_digest, load_contract_text
from basecognition.contracts.registry import RegistryError
from basecognition.contracts.validator import validate_contract
from basecognition.models.common import ContractStatus, Scope
from basecognition.runtime.service import NotFound, ReplayError, ServiceError, VerificationService
from basecognition.security.roles import AuthorizationError, Principal, Role
from basecognition.security.secrets import SecretResolver
from basecognition.security.webhooks import WebhookRejected


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegisterTaskBody(_Body):
    task_id: str
    contract: str | None = None
    operation: str | None = None
    intent: dict[str, Any] | None = None
    scopes: list[Scope] | None = None
    namespace: str = "default"
    policy_refs: list[str] | None = None
    execution_id: str | None = None
    trace_id: str | None = None
    idempotency_key: str | None = None


class VerifyBody(_Body):
    wait: bool = True
    final: bool = False


class ValidateBody(_Body):
    document: str = Field(max_length=262144)
    format: Literal["yaml", "json"] = "yaml"


class ApproveBody(_Body):
    reason: str = ""


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "details": details}},
    )


class Authenticator:
    def __init__(self, cfg: ApiConfig, secrets: SecretResolver) -> None:
        self.cfg = cfg
        self.tokens: list[tuple[str, Principal]] = []
        for t in cfg.tokens:
            value = secrets.resolve(t.token)
            if value is None or len(value) < 16:
                raise ValueError(f"API token {t.name} must resolve to >= 16 characters")
            self.tokens.append(
                (
                    value,
                    Principal(name=t.name, role=Role(t.role), namespaces=frozenset(t.namespaces)),
                )
            )

    def __call__(self, request: Request) -> Principal:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            supplied = header[7:].strip()
            for value, principal in self.tokens:
                if hmac.compare_digest(supplied.encode(), value.encode()):
                    return principal
            raise AuthorizationError("invalid token")
        if self.cfg.allow_unauthenticated_local and _is_loopback(request):
            return Principal(name="local-unauthenticated", role=Role(self.cfg.unauthenticated_role))
        raise AuthorizationError("authentication required")


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("testclient", "localhost")


def create_app(
    service: VerificationService,
    cfg: ApiConfig | None = None,
    secrets: SecretResolver | None = None,
) -> FastAPI:
    cfg = cfg or ApiConfig()
    auth = Authenticator(cfg, secrets or service.collector.secrets)
    app = FastAPI(
        title="BaseCognition Core API",
        version=__version__,
        description="AI executes. BaseCognition verifies. Local verification API.",
    )
    background: set[asyncio.Task[Any]] = set()

    @app.middleware("http")
    async def limit_body(request: Request, call_next: Any) -> Any:
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > cfg.max_body_bytes:
            return _error(413, "payload_too_large", "request body exceeds the configured limit")
        return await call_next(request)

    @app.exception_handler(AuthorizationError)
    async def _auth(_: Request, exc: AuthorizationError) -> JSONResponse:
        code = 401 if "authentication" in str(exc) or "invalid token" in str(exc) else 403
        return _error(code, "unauthorized" if code == 401 else "forbidden", str(exc))

    @app.exception_handler(NotFound)
    async def _nf(_: Request, exc: NotFound) -> JSONResponse:
        return _error(404, "not_found", str(exc))

    @app.exception_handler(ReplayError)
    async def _replay(_: Request, exc: ReplayError) -> JSONResponse:
        return _error(409, "replay_unavailable", str(exc))

    @app.exception_handler(ServiceError)
    async def _svc(_: Request, exc: ServiceError) -> JSONResponse:
        msg = str(exc)
        if msg.startswith("unsupported"):
            return _error(422, "unsupported", msg)
        if "immutable" in msg or "already" in msg:
            return _error(409, "conflict", msg)
        return _error(400, "invalid_request", msg)

    @app.exception_handler(WebhookRejected)
    async def _wh(_: Request, exc: WebhookRejected) -> JSONResponse:
        return _error(401, "webhook_rejected", str(exc))

    @app.exception_handler(RequestValidationError)
    async def _val(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()[:20]]
        return _error(422, "validation_error", "request validation failed", details)

    def principal(request: Request) -> Principal:
        return auth(request)

    def admin(p: Principal = Depends(principal)) -> Principal:
        p.require_admin()
        return p

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        service.store.schema_version()
        return {"status": "ready", "contracts": len(service.registry.entries())}

    @app.post("/v1/tasks", status_code=201)
    async def register_task(
        body: RegisterTaskBody, p: Principal = Depends(principal)
    ) -> dict[str, Any]:
        task = await service.aregister_task(
            task_id=body.task_id,
            contract=body.contract,
            operation=body.operation,
            intent=body.intent,
            scopes=body.scopes,
            namespace=body.namespace,
            principal=p,
            policy_refs=body.policy_refs,
            execution_id=body.execution_id,
            trace_id=body.trace_id,
            idempotency_key=body.idempotency_key,
            supplied_by=f"api:{p.name}",
        )
        return task.model_dump(mode="json")

    @app.post("/v1/tasks/{task_id}/events", status_code=201)
    async def ingest_event(
        task_id: str, body: dict[str, Any], p: Principal = Depends(principal)
    ) -> dict[str, Any]:
        ev, inserted = service.ingest_event(task_id, body, p)
        return {"event_id": ev.event_id, "inserted": inserted}

    @app.post("/v1/tasks/{task_id}/verify", response_model=None)
    async def verify(
        task_id: str, body: VerifyBody | None = None, p: Principal = Depends(principal)
    ) -> Any:
        body = body or VerifyBody()
        task = service.get_task(task_id, p)
        if body.wait:
            receipt = await service.averify(task.task_id, principal=p, force_final=body.final)
            return receipt.model_dump(mode="json")
        run_id = service._active_run(task)
        job = asyncio.create_task(service.run_attempt(run_id, force_final=body.final))
        background.add(job)
        job.add_done_callback(background.discard)
        return JSONResponse(status_code=202, content={"run_id": run_id, "status": "accepted"})

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: str, p: Principal = Depends(principal)) -> dict[str, Any]:
        run = service.get_run(run_id, p)
        return {
            k: run[k]
            for k in (
                "run_id",
                "task_id",
                "namespace",
                "state",
                "attempt",
                "next_attempt_at",
                "deadline",
                "latest_receipt_id",
            )
        }

    @app.get("/v1/receipts/{receipt_id}")
    async def get_receipt(receipt_id: str, p: Principal = Depends(principal)) -> dict[str, Any]:
        return service.get_receipt(receipt_id, p).model_dump(mode="json")

    @app.post("/v1/receipts/{receipt_id}/replay")
    async def replay(receipt_id: str, p: Principal = Depends(principal)) -> dict[str, Any]:
        result = service.replay(receipt_id, p)
        return {
            "matches": result.matches,
            "original": result.original.semantic_digest,
            "replayed": result.replayed.model_dump(mode="json"),
        }

    @app.get("/v1/contracts")
    async def list_contracts(_: Principal = Depends(principal)) -> list[dict[str, Any]]:
        return [
            {
                "id": e.contract.id,
                "version": e.contract.version,
                "status": e.status.value,
                "digest": e.digest,
                "kind": e.contract.kind,
            }
            for e in service.registry.entries()
        ]

    @app.get("/v1/contracts/{contract_id}/{version}")
    async def get_contract(
        contract_id: str, version: str, _: Principal = Depends(principal)
    ) -> dict[str, Any]:
        try:
            entry = service.registry.get(contract_id, version)
        except RegistryError as exc:
            raise NotFound(str(exc)) from exc
        return {
            "status": entry.status.value,
            "digest": entry.digest,
            "source": entry.source,
            "contract": entry.contract.model_dump(mode="json"),
        }

    @app.post("/v1/contracts/validate")
    async def validate(body: ValidateBody, _: Principal = Depends(admin)) -> dict[str, Any]:
        try:
            contract = load_contract_text(body.document, fmt=body.format)
        except ContractLoadError as exc:
            return {"valid": False, "errors": [str(exc)], "warnings": []}
        report = validate_contract(contract, service.collector.providers)
        return {
            "valid": report.ok,
            "ref": contract.ref,
            "digest": contract_digest(contract),
            "errors": report.errors,
            "warnings": report.warnings,
        }

    @app.post("/v1/contracts/compile", response_model=None)
    async def compile_contract(body: dict[str, Any], p: Principal = Depends(admin)) -> Any:
        from basecognition.compiler.service import compile_from_api

        return await compile_from_api(service, body, p)

    @app.post("/v1/contracts/{contract_id}/{version}/approve")
    async def approve(
        contract_id: str,
        version: str,
        body: ApproveBody | None = None,
        p: Principal = Depends(admin),
    ) -> dict[str, Any]:
        entry = service.transition_contract(
            f"{contract_id}@{version}",
            ContractStatus.APPROVED,
            principal=p,
            reason=(body or ApproveBody()).reason,
        )
        return {"ref": entry.ref, "status": entry.status.value, "digest": entry.digest}

    @app.post("/v1/webhooks/{source_id}", status_code=202)
    async def webhook(source_id: str, request: Request) -> dict[str, Any]:
        body = await request.body()
        event_id, inserted = service.ingest_webhook(source_id, dict(request.headers), body)
        return {"event_id": event_id, "inserted": inserted}

    return app
