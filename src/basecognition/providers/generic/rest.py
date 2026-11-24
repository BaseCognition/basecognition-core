"""Declarative REST/OpenAPI evidence provider.

Operations are admin-reviewed templates in the connection config (never agent/model supplied):

    options:
      operations:
        get_purchase_order:
          path: /v1/purchase-orders/{po_id}       # typed path params only
          params: {po_id: string}
          query: {expand: lines}                  # static query values
          query_params: {status: status}          # query name -> typed param
          record_path: data                       # dotted path to the record (optional)
          list_path: null                         # dotted path to a list instead of a record
          fields: {id: id, status: status, total_minor: totals.amount_minor}
          id_field: id
          time_field: created_at
          task_key_field: metadata.request_id
          absence: unknown                        # or 'authoritative' when 404 is reliable
          pagination: {style: cursor, cursor_param: starting_after, cursor_field: id,
                       has_more_path: has_more}   # or {style: page, page_param, size_param, size}

Only GET is used. Field values are normalized (no floats; timestamps RFC 3339 UTC).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote

from pydantic import Field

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
from basecognition.providers.generic.http import GuardedHttpClient
from basecognition.providers.integrations.postgres import normalize_value

VERSION = "0.1.0"
SOURCE = "rest"
_PATH_PARAM = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_DOTTED = r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$"


class Pagination(StrictModel):
    style: Literal["none", "cursor", "page"] = "none"
    cursor_param: str = "starting_after"
    cursor_field: str = "id"
    has_more_path: str = "has_more"
    page_param: str = "page"
    size_param: str = "per_page"
    size: int = Field(default=100, ge=1, le=1000)


class RestOperation(StrictModel):
    path: str = Field(pattern=r"^/[A-Za-z0-9_./{}-]*$")
    params: dict[str, Literal["string", "integer"]] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, str] = Field(default_factory=dict)
    record_path: str | None = Field(default=None, pattern=_DOTTED)
    list_path: str | None = Field(default=None, pattern=_DOTTED)
    fields: dict[str, str] = Field(min_length=1)
    id_field: str | None = None
    time_field: str | None = None
    task_key_field: str | None = None
    absence: Literal["unknown", "authoritative"] = "unknown"
    pagination: Pagination = Pagination()


class RestOptions(StrictModel):
    operations: dict[str, RestOperation] = Field(default_factory=dict)
    auth_scheme: Literal["Bearer", "Basic", "Token"] = "Bearer"


def dig(obj: Any, path: str | None) -> Any:
    if not path:
        return obj
    for part in path.split("."):
        if isinstance(obj, dict) and part in obj:
            obj = obj[part]
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def map_record(raw: Any, op: RestOperation) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "record is not an object")
    return {name: normalize_value(dig(raw, path)) for name, path in op.fields.items()}


class RestProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="rest",
            version=VERSION,
            source_type=SOURCE,
            description="Declarative REST evidence from admin-reviewed GET operation templates.",
            dynamic_operations=True,
            limitations=["Semantics are only as good as the reviewed field mapping."],
            operations=[
                OperationManifest(
                    operation_id="<configured>",
                    description=("Operations are defined per connection under options.operations"),
                )
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None
        try:
            try:
                options = RestOptions.model_validate(context.connection.options)
            except ValueError as exc:
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST, f"invalid REST options: {exc}"
                ) from exc
            op = options.operations.get(request.operation_id)
            if op is None:
                raise ProviderError(
                    EvidenceErrorCode.POLICY_DENIED,
                    f"operation {request.operation_id!r} is not configured",
                )
            path, query = self._build(op, request.typed_parameters)
            async with GuardedHttpClient(
                context, auth_scheme=options.auth_scheme, timeout=request.timeout_seconds
            ) as client:
                if op.list_path is not None:
                    return await self._list(client, op, path, query, request, context, fixture)
                try:
                    body = await client.get_json(path, query)
                except ProviderError as exc:
                    if exc.code is EvidenceErrorCode.NOT_FOUND:
                        authoritative = op.absence == "authoritative"
                        exc.retriable = not authoritative
                        return error_envelope(
                            request,
                            context,
                            exc,
                            source_type=SOURCE,
                            provider_version=VERSION,
                            completeness=Completeness.COMPLETE
                            if authoritative
                            else Completeness.UNKNOWN,
                            fixture=fixture,
                        )
                    raise
            raw = dig(body, op.record_path)
            data = map_record(raw, op)
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data=data,
                source_identity=context.connection.account_identity,
                record_ids=[str(data[op.id_field])]
                if op.id_field and data.get(op.id_field) is not None
                else [],
                resource_time=self._time(data, op),
                completeness=Completeness.COMPLETE,
                correlation=self._correlation(raw, op, request),
                fixture=fixture,
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    @staticmethod
    def _build(op: RestOperation, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        def typed(name: str) -> str:
            kind = op.params.get(name)
            value = params.get(name)
            if kind is None:
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST, f"parameter {name!r} is not declared"
                )
            if kind == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"{name} must be integer")
            if kind == "string" and not isinstance(value, str):
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"{name} must be string")
            return str(value)

        path = _PATH_PARAM.sub(lambda m: quote(typed(m.group(1)), safe=""), op.path)
        query: dict[str, Any] = dict(op.query)
        for qname, pname in op.query_params.items():
            if params.get(pname) is not None:
                query[qname] = typed(pname)
        return path, query

    @staticmethod
    def _time(data: dict[str, Any], op: RestOperation) -> datetime | None:
        if not op.time_field or not isinstance(data.get(op.time_field), str):
            return None
        try:
            return datetime.fromisoformat(str(data[op.time_field]).replace("Z", "+00:00"))
        except ValueError:
            return None

    @staticmethod
    def _correlation(raw: Any, op: RestOperation, request: EvidenceRequest) -> CorrelationInfo:
        if op.task_key_field and request.task_key:
            linked = dig(raw, op.task_key_field) == request.task_key
            return CorrelationInfo(
                status=CorrelationStatus.TASK_BOUND if linked else CorrelationStatus.UNESTABLISHED,
                method=f"{op.task_key_field} == registered task key",
            )
        return CorrelationInfo(status=CorrelationStatus.RESOURCE_BOUND, method="resource id")

    async def _list(
        self,
        client: GuardedHttpClient,
        op: RestOperation,
        path: str,
        query: dict[str, Any],
        request: EvidenceRequest,
        context: CollectionContext,
        fixture: bool,
    ) -> EvidenceEnvelope:
        records: list[dict[str, Any]] = []
        complete = False
        q = dict(query)
        if op.pagination.style == "page":
            q[op.pagination.size_param] = op.pagination.size
        for page in range(1, request.max_pages + 1):
            if op.pagination.style == "page":
                q[op.pagination.page_param] = page
            body = await client.get_json(path, q)
            items = dig(body, op.list_path)
            if not isinstance(items, list):
                raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "list_path is not a list")
            records.extend(map_record(i, op) for i in items)
            if op.pagination.style == "none":
                complete = True
                break
            if op.pagination.style == "cursor":
                if not dig(body, op.pagination.has_more_path):
                    complete = True
                    break
                last = items[-1] if items else None
                cursor = dig(last, op.pagination.cursor_field) if last else None
                if cursor is None:
                    raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "missing cursor")
                q[op.pagination.cursor_param] = cursor
            elif len(items) < op.pagination.size:
                complete = True
                break
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={"records": records, "count": len(records)},
            source_identity=context.connection.account_identity,
            completeness=Completeness.COMPLETE if complete else Completeness.PARTIAL,
            correlation=CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND, method="bounded list"
            ),
            fixture=fixture,
        )
