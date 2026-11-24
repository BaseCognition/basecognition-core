"""Compile + (optionally) register drafts. Never approves: approval is a separate admin action."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse
from pydantic import ValidationError

from basecognition.compiler.compiler import CompileReport, CompileRequest, compile_contract
from basecognition.contracts.loader import contract_from_dict
from basecognition.contracts.registry import RegistryError
from basecognition.models.common import ContractStatus
from basecognition.runtime.service import ServiceError, VerificationService
from basecognition.security.roles import Principal


def compile_and_register(
    service: VerificationService,
    request: CompileRequest,
    *,
    principal: Principal,
    register: bool = True,
    use_model: bool = True,
) -> CompileReport:
    principal.require_admin()
    adapter = service.model_adapter if use_model else None
    report = compile_contract(request, adapter=adapter, providers=service.collector.providers)
    if register and report.contract is not None and report.digest is not None:
        contract = contract_from_dict(report.contract)
        try:
            service.registry.add(
                contract,
                status=ContractStatus.DRAFT,
                source=f"compiler:{report.method}",
                now=service.clock(),
            )
            if report.ok:
                service.registry.transition(
                    contract.ref,
                    ContractStatus.VALIDATED,
                    actor=f"compiler:{principal.name}",
                    reason="static + fixture + fault validation passed",
                    now=service.clock(),
                )
        except RegistryError as exc:
            raise ServiceError(str(exc)) from exc
    return report


async def compile_from_api(
    service: VerificationService, body: dict[str, Any], principal: Principal
) -> Any:
    try:
        request = CompileRequest.model_validate(body)
    except ValidationError as exc:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "invalid compile request",
                    "details": [e["msg"] for e in exc.errors()[:10]],
                }
            },
        )
    report = compile_and_register(service, request, principal=principal)
    return report.to_dict()
