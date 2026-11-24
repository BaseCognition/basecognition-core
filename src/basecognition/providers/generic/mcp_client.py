"""MCP client evidence provider (stdio transport).

The admin configures exactly which local MCP server to launch (absolute command + args), the
server identity it must report, and an allowlist of evidence tools with optional input-schema
digests (drift detection). Tool annotations are hints, not proof of safety; results are evidence
only to the extent the configured server is a trusted source. The server process receives a
minimal environment (no host secrets).

    options:
      server: {command: /usr/bin/python3, args: [-m, some.server], expected_name: tickets}
      tools:
        get_ticket: {params: {ticket_id: string}, schema_digest: "sha256:...",
                     id_field: id, task_key_field: external_id, time_field: created_at}
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from basecognition.canonical import digest
from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import (
    Completeness,
    CorrelationStatus,
    EvidenceErrorCode,
    StrictModel,
)
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope
from basecognition.providers.integrations.postgres import normalize_value

VERSION = "0.1.0"
SOURCE = "mcp"


class ServerConfig(StrictModel):
    command: str = Field(pattern=r"^/")
    args: list[str] = Field(default_factory=list, max_length=32)
    expected_name: str
    expected_version: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=20, gt=0, le=120)


class ToolConfig(StrictModel):
    params: dict[str, Literal["string", "integer", "boolean"]] = Field(default_factory=dict)
    schema_digest: str | None = None
    id_field: str | None = None
    task_key_field: str | None = None
    time_field: str | None = None


class MCPOptions(StrictModel):
    server: ServerConfig
    tools: dict[str, ToolConfig]
    fixture: bool = False


def _first_provider_error(group: BaseExceptionGroup[BaseException]) -> ProviderError | None:
    for exc in group.exceptions:
        if isinstance(exc, ProviderError):
            return exc
        if isinstance(exc, BaseExceptionGroup):
            found = _first_provider_error(exc)
            if found is not None:
                return found
    return None


def schema_digest(input_schema: Any) -> str:
    return digest(input_schema)


class MCPClientProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="mcp",
            version=VERSION,
            source_type=SOURCE,
            description="Evidence from allowlisted tools of a pinned local MCP server (stdio).",
            dynamic_operations=True,
            limitations=[
                "MCP results are only as trustworthy as the configured server.",
                "Tool annotations (readOnlyHint etc.) are not treated as guarantees.",
            ],
            operations=[OperationManifest(operation_id="<configured tool>")],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        try:
            options = MCPOptions.model_validate(context.connection.options)
        except ValueError as exc:
            err = ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"invalid MCP options: {exc}")
            return error_envelope(
                request, context, err, source_type=SOURCE, provider_version=VERSION
            )
        fixture = options.fixture
        try:
            tool_cfg = options.tools.get(request.operation_id)
            if tool_cfg is None:
                raise ProviderError(
                    EvidenceErrorCode.POLICY_DENIED,
                    f"tool {request.operation_id!r} is not allowlisted",
                )
            arguments = self._arguments(tool_cfg, request.typed_parameters)
            result, server_name = await asyncio.wait_for(
                self._call(options, request.operation_id, tool_cfg, arguments),
                options.server.timeout_seconds,
            )
            data = {k: normalize_value(v) for k, v in result.items()}
            corr = CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND,
                method=f"{server_name}:{request.operation_id}",
            )
            if tool_cfg.task_key_field and request.task_key:
                linked = data.get(tool_cfg.task_key_field) == request.task_key
                corr = CorrelationInfo(
                    status=CorrelationStatus.TASK_BOUND
                    if linked
                    else CorrelationStatus.UNESTABLISHED,
                    method=f"{tool_cfg.task_key_field} == registered task key",
                )
            resource_time = None
            if tool_cfg.time_field and isinstance(data.get(tool_cfg.time_field), str):
                resource_time = datetime.fromisoformat(
                    str(data[tool_cfg.time_field]).replace("Z", "+00:00")
                )
            ids = (
                [str(data[tool_cfg.id_field])]
                if tool_cfg.id_field and data.get(tool_cfg.id_field) is not None
                else []
            )
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data=data,
                source_identity=server_name,
                record_ids=ids,
                resource_time=resource_time,
                completeness=Completeness.COMPLETE,
                correlation=corr,
                fixture=fixture,
            )
        except TimeoutError:
            err = ProviderError(EvidenceErrorCode.TIMEOUT, "MCP server timed out", retriable=True)
            return error_envelope(
                request, context, err, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    @staticmethod
    def _arguments(cfg: ToolConfig, params: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, kind in cfg.params.items():
            value = params.get(name)
            ok = (
                (kind == "string" and isinstance(value, str))
                or (kind == "integer" and isinstance(value, int) and not isinstance(value, bool))
                or (kind == "boolean" and isinstance(value, bool))
            )
            if not ok:
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"{name} must be {kind}")
            out[name] = value
        return out

    async def _call(
        self, options: MCPOptions, tool: str, cfg: ToolConfig, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], str]:
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:  # pragma: no cover
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "install basecognition[mcp]"
            ) from exc
        params = StdioServerParameters(
            command=options.server.command,
            args=list(options.server.args),
            env={"PATH": "/usr/bin:/bin", **options.server.env},
        )
        try:
            async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
                init = await s.initialize()
                name = init.serverInfo.name
                if name != options.server.expected_name or (
                    options.server.expected_version is not None
                    and init.serverInfo.version != options.server.expected_version
                ):
                    raise ProviderError(
                        EvidenceErrorCode.FORBIDDEN,
                        "MCP server identity does not match the pinned identity",
                    )
                listed = {t.name: t for t in (await s.list_tools()).tools}
                if tool not in listed:
                    raise ProviderError(
                        EvidenceErrorCode.SCHEMA_MISMATCH, f"server no longer offers tool {tool!r}"
                    )
                if cfg.schema_digest and schema_digest(listed[tool].inputSchema) != (
                    cfg.schema_digest
                ):
                    raise ProviderError(
                        EvidenceErrorCode.SCHEMA_MISMATCH,
                        "tool input schema changed since it was approved",
                    )
                result = await s.call_tool(tool, arguments)
        except ProviderError:
            raise
        except ExceptionGroup as group:
            inner = _first_provider_error(group)
            if inner is not None:
                raise inner from group
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "MCP server unavailable", retriable=True
            ) from group
        except (OSError, RuntimeError) as exc:
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "MCP server unavailable", retriable=True
            ) from exc
        if result.isError:
            text = " ".join(getattr(c, "text", "") for c in result.content)[:300]
            if "not found" in text.lower():
                raise ProviderError(EvidenceErrorCode.NOT_FOUND, text, retriable=True)
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, f"tool error: {text}", retriable=True
            )
        structured = result.structuredContent
        if (
            isinstance(structured, dict)
            and set(structured) == {"result"}
            and isinstance(structured["result"], dict)
        ):
            structured = structured["result"]
        if not isinstance(structured, dict):
            texts = [getattr(c, "text", None) for c in result.content]
            try:
                structured = json.loads(texts[0]) if texts and texts[0] else None
            except ValueError:
                structured = None
        if not isinstance(structured, dict):
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "tool returned no object")
        return structured, name
