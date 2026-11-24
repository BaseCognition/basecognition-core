"""API glue for the experimental compiler (implemented in M5)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from basecognition.runtime.service import VerificationService
from basecognition.security.roles import Principal


async def compile_from_api(
    service: VerificationService, body: dict[str, Any], principal: Principal
) -> Any:
    return JSONResponse(
        status_code=501,
        content={
            "error": {
                "code": "not_implemented",
                "message": "the experimental compiler is not available yet",
                "details": None,
            }
        },
    )
