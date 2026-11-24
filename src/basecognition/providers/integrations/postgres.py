"""PostgreSQL read-only evidence provider.

Safety (§7.1, §13): only (a) typed lookups against admin-allowlisted tables/columns built with
``psycopg.sql.Identifier`` and (b) admin-approved parameterized query templates. Every read runs in
a ``REPEATABLE READ READ ONLY`` transaction with ``statement_timeout`` and a row budget. Agents and
models can never supply SQL. Use a dedicated read-only database role; ``READ ONLY`` transactions
block DML/DDL but cannot neutralize side-effecting functions a role is allowed to call.

Connection ``options`` (admin-reviewed)::

    tables:
      orders: {relation: public.orders, key: id, columns: [id, status, amount_minor],
               task_key_column: request_id, time_column: created_at,
               authoritative_absence: false}
    queries:
      open_grants: {sql: "SELECT ... WHERE employee_id = %(employee_id)s",
                    params: {employee_id: string}, max_rows: 100}
    snapshots:
      customers_src: {relation: src.customers, key: id, columns: [id, email, balance_minor],
                      watermark_column: updated_at, required_non_null: [email]}
    statement_timeout_ms: 5000
    max_rows: 10000
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from basecognition.canonical import digest, format_timestamp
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
from basecognition.providers.base import envelope, error_envelope, require_str
from basecognition.security.secrets import SecretError

VERSION = "0.1.0"
SOURCE = "postgresql"
_IDENT = r"[a-z_][a-z0-9_]{0,62}"
_RELATION_RE = re.compile(rf"^({_IDENT}\.)?{_IDENT}$")
_COLUMN_RE = re.compile(rf"^{_IDENT}$")
_TEMPLATE_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_PARAM_RE = re.compile(r"%\(([a-z_][a-z0-9_]*)\)s")


class TableConfig(StrictModel):
    relation: str = Field(pattern=_RELATION_RE.pattern)
    key: str = Field(pattern=_COLUMN_RE.pattern)
    columns: list[str] = Field(min_length=1, max_length=200)
    task_key_column: str | None = Field(default=None, pattern=_COLUMN_RE.pattern)
    time_column: str | None = Field(default=None, pattern=_COLUMN_RE.pattern)
    #: Only set when the configured role is known to see every row (no RLS/column filtering).
    authoritative_absence: bool = False


class QueryTemplate(StrictModel):
    sql: str = Field(max_length=20000)
    params: dict[str, str] = Field(default_factory=dict)
    max_rows: int = Field(default=1000, ge=1, le=100000)


class SnapshotConfig(StrictModel):
    relation: str = Field(pattern=_RELATION_RE.pattern)
    key: str = Field(pattern=_COLUMN_RE.pattern)
    columns: list[str] = Field(min_length=1, max_length=200)
    watermark_column: str | None = Field(default=None, pattern=_COLUMN_RE.pattern)
    required_non_null: list[str] = Field(default_factory=list)
    sum_columns: list[str] = Field(default_factory=list)


class PostgresOptions(StrictModel):
    tables: dict[str, TableConfig] = Field(default_factory=dict)
    queries: dict[str, QueryTemplate] = Field(default_factory=dict)
    snapshots: dict[str, SnapshotConfig] = Field(default_factory=dict)
    statement_timeout_ms: int = Field(default=5000, ge=100, le=300000)
    max_rows: int = Field(default=10000, ge=1, le=1_000_000)
    connect_timeout_s: int = Field(default=5, ge=1, le=60)

    def check(self) -> None:
        for name, t in self.tables.items():
            for col in [t.key, *t.columns, t.task_key_column, t.time_column]:
                if col is not None and not _COLUMN_RE.match(col):
                    raise ValueError(f"table {name}: invalid column {col!r}")
        for name, s in self.snapshots.items():
            for col in [s.key, *s.columns, *s.required_non_null, *s.sum_columns]:
                if not _COLUMN_RE.match(col):
                    raise ValueError(f"snapshot {name}: invalid column {col!r}")
        for name, q in self.queries.items():
            validate_template(name, q)


def validate_template(name: str, q: QueryTemplate) -> None:
    if not _TEMPLATE_START.match(q.sql):
        raise ValueError(f"query {name}: templates must be SELECT/WITH statements")
    if ";" in q.sql.strip().rstrip(";"):
        raise ValueError(f"query {name}: multiple statements are not allowed")
    used = set(_PARAM_RE.findall(q.sql))
    if used != set(q.params):
        raise ValueError(
            f"query {name}: placeholders {sorted(used)} must match declared "
            f"params {sorted(q.params)}"
        )
    if "%" in _PARAM_RE.sub("", q.sql).replace("%%", ""):
        raise ValueError(f"query {name}: only %(name)s placeholders are allowed")


def normalize_value(value: Any) -> Any:
    """Map database values to evidence-safe JSON (no floats; timestamps RFC 3339 UTC)."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, Decimal):
        if value == value.to_integral_value() and abs(value) < 2**63:
            return int(value)
        return str(value)
    if isinstance(value, float):
        return repr(value)  # floats are carried as strings; contracts compare explicitly
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH, "timestamp without time zone; use timestamptz"
            )
        return format_timestamp(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return [normalize_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): normalize_value(v) for k, v in value.items()}
    return str(value)


class PostgresProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="postgres",
            version=VERSION,
            source_type=SOURCE,
            description="PostgreSQL read-only evidence (allowlisted tables and approved "
            "query templates).",
            permissions=["Dedicated role with SELECT on configured relations only"],
            limitations=[
                "READ ONLY transactions block writes but not side-effecting functions; use a "
                "restricted role.",
                "Absence is authoritative only for tables explicitly configured as such.",
            ],
            dynamic_operations=True,
            operations=[
                OperationManifest(
                    operation_id="get_record",
                    parameters={"table": "string", "key": "string|integer"},
                    output="row",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="record_exists",
                    parameters={"table": "string", "key": "string|integer"},
                    output="{exists}",
                    establishes_completeness=True,
                ),
                OperationManifest(
                    operation_id="run_query",
                    parameters={"template": "string", "...": "template params"},
                    output="{records, count, scalar}",
                    establishes_completeness=True,
                ),
                OperationManifest(
                    operation_id="table_snapshot",
                    parameters={"snapshot": "string", "watermark": "timestamp"},
                    output="{count, distinct_keys, duplicate_keys, row_digests, nulls, sums}",
                    establishes_completeness=True,
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None or bool(
            context.connection.options.get("fixture")
        )
        try:
            try:
                options = PostgresOptions.model_validate(
                    {k: v for k, v in context.connection.options.items() if k != "fixture"}
                )
                options.check()
            except ValueError as exc:
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST, f"invalid connection options: {exc}"
                ) from exc
            op = request.operation_id
            if op == "get_record":
                return await self._get_record(request, context, options, fixture)
            if op == "record_exists":
                return await self._record_exists(request, context, options, fixture)
            if op == "run_query":
                return await self._run_query(request, context, options, fixture)
            if op == "table_snapshot":
                return await self._snapshot(request, context, options, fixture)
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"unsupported operation {op}")
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    # ------------------------------------------------------------------ db access

    async def _fetch(
        self,
        context: CollectionContext,
        options: PostgresOptions,
        query: Any,
        params: dict[str, Any] | tuple[Any, ...],
        max_rows: int,
    ) -> tuple[list[dict[str, Any]], bool, str]:
        try:
            import psycopg
            from psycopg import errors, sql
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "install basecognition[postgres]"
            ) from exc
        try:
            dsn = context.secrets.resolve(context.connection.secret)
        except SecretError as exc:
            raise ProviderError(EvidenceErrorCode.UNAUTHORIZED, str(exc)) from exc
        if not dsn:
            raise ProviderError(EvidenceErrorCode.UNAUTHORIZED, "no DSN secret configured")
        try:
            conn = await psycopg.AsyncConnection.connect(
                dsn,
                connect_timeout=options.connect_timeout_s,
                autocommit=False,
                row_factory=dict_row,
            )
        except psycopg.OperationalError as exc:
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "database unavailable", retriable=True
            ) from exc
        try:
            async with conn.cursor() as cur:
                await cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                await cur.execute(
                    sql.SQL("SET LOCAL statement_timeout = {}").format(
                        sql.Literal(options.statement_timeout_ms)
                    )
                )
                await cur.execute("SELECT current_user AS u, current_database() AS d")
                ident = await cur.fetchone()
                identity = f"{ident['u']}@{ident['d']}" if ident else "unknown"
                expected = context.connection.account_identity
                if expected is not None and identity != expected:
                    raise ProviderError(
                        EvidenceErrorCode.FORBIDDEN,
                        "database identity does not match the configured one",
                    )
                await cur.execute(query, params)
                rows = await cur.fetchmany(max_rows + 1)
            await conn.rollback()
        except errors.QueryCanceled as exc:
            raise ProviderError(
                EvidenceErrorCode.TIMEOUT, "statement timeout", retriable=True
            ) from exc
        except errors.InsufficientPrivilege as exc:
            raise ProviderError(EvidenceErrorCode.FORBIDDEN, "insufficient privilege") from exc
        except (errors.UndefinedTable, errors.UndefinedColumn) as exc:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH, "relation or column does not exist"
            ) from exc
        except errors.ReadOnlySqlTransaction as exc:
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED, "write attempted in read-only transaction"
            ) from exc
        except psycopg.OperationalError as exc:
            raise ProviderError(
                EvidenceErrorCode.UNAVAILABLE, "database error", retriable=True
            ) from exc
        except psycopg.Error as exc:
            raise ProviderError(
                EvidenceErrorCode.INVALID_REQUEST, f"query failed: {type(exc).__name__}"
            ) from exc
        finally:
            await conn.close()
        complete = len(rows) <= max_rows
        return [dict(r) for r in rows[:max_rows]], complete, identity

    @staticmethod
    def _relation(name: str) -> Any:
        from psycopg import sql

        return sql.Identifier(*name.split("."))

    def _table(self, options: PostgresOptions, request: EvidenceRequest) -> TableConfig:
        table = require_str(request.typed_parameters, "table")
        cfg = options.tables.get(table)
        if cfg is None:
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED,
                f"table {table!r} is not allowlisted on this connection",
            )
        return cfg

    @staticmethod
    def _key(request: EvidenceRequest) -> Any:
        key = request.typed_parameters.get("key")
        if isinstance(key, bool) or not isinstance(key, str | int):
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "key must be string/integer")
        return key

    # ------------------------------------------------------------------ operations

    async def _get_record(
        self,
        request: EvidenceRequest,
        context: CollectionContext,
        options: PostgresOptions,
        fixture: bool,
    ) -> EvidenceEnvelope:
        from psycopg import sql

        cfg = self._table(options, request)
        key = self._key(request)
        cols = list(
            dict.fromkeys(
                [cfg.key, *cfg.columns, *[c for c in (cfg.task_key_column, cfg.time_column) if c]]
            )
        )
        query = sql.SQL("SELECT {} FROM {} WHERE {} = %s LIMIT 2").format(
            sql.SQL(", ").join(sql.Identifier(c) for c in cols),
            self._relation(cfg.relation),
            sql.Identifier(cfg.key),
        )
        rows, _, identity = await self._fetch(context, options, query, (key,), 2)
        completeness = Completeness.COMPLETE if cfg.authoritative_absence else Completeness.UNKNOWN
        if not rows:
            exc = ProviderError(
                EvidenceErrorCode.NOT_FOUND,
                "no row with this key",
                retriable=not cfg.authoritative_absence,
            )
            env = error_envelope(
                request,
                context,
                exc,
                source_type=SOURCE,
                provider_version=VERSION,
                completeness=completeness,
                fixture=fixture,
            )
            return env.model_copy(update={"source_identity": identity})
        if len(rows) > 1:
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "key is not unique")
        row = {k: normalize_value(v) for k, v in rows[0].items()}
        corr = CorrelationInfo(
            status=CorrelationStatus.RESOURCE_BOUND, method=f"{cfg.relation}.{cfg.key} lookup"
        )
        if cfg.task_key_column and request.task_key:
            linked = row.get(cfg.task_key_column) == request.task_key
            corr = CorrelationInfo(
                status=CorrelationStatus.TASK_BOUND if linked else CorrelationStatus.UNESTABLISHED,
                method=f"{cfg.task_key_column} == registered task key",
                details="" if linked else "row is not stamped with this task's key",
            )
        resource_time = None
        if cfg.time_column and isinstance(row.get(cfg.time_column), str):
            resource_time = datetime.fromisoformat(str(row[cfg.time_column]).replace("Z", "+00:00"))
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data=row,
            source_identity=identity,
            record_ids=[str(key)],
            resource_time=resource_time,
            completeness=completeness,
            correlation=corr,
            fixture=fixture,
        )

    async def _record_exists(
        self,
        request: EvidenceRequest,
        context: CollectionContext,
        options: PostgresOptions,
        fixture: bool,
    ) -> EvidenceEnvelope:
        from psycopg import sql

        cfg = self._table(options, request)
        key = self._key(request)
        query = sql.SQL("SELECT count(*) AS n FROM {} WHERE {} = %s").format(
            self._relation(cfg.relation), sql.Identifier(cfg.key)
        )
        rows, _, identity = await self._fetch(context, options, query, (key,), 1)
        n = int(rows[0]["n"]) if rows else 0
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={
                "exists": n > 0,
                "count": n,
                "key": normalize_value(key),
                "authoritative": cfg.authoritative_absence,
            },
            source_identity=identity,
            record_ids=[str(key)],
            completeness=Completeness.COMPLETE
            if cfg.authoritative_absence
            else Completeness.UNKNOWN,
            correlation=CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND, method=f"{cfg.relation}.{cfg.key} lookup"
            ),
            fixture=fixture,
        )

    async def _run_query(
        self,
        request: EvidenceRequest,
        context: CollectionContext,
        options: PostgresOptions,
        fixture: bool,
    ) -> EvidenceEnvelope:
        name = require_str(request.typed_parameters, "template")
        template = options.queries.get(name)
        if template is None:
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED,
                f"query template {name!r} is not approved on this connection",
            )
        params: dict[str, Any] = {}
        supplied = dict(request.typed_parameters)
        spread = supplied.pop("params", None)
        if isinstance(spread, dict):
            supplied = {**spread, **supplied}
        for pname, ptype in template.params.items():
            value = supplied.get(pname)
            ok = (
                (ptype == "string" and isinstance(value, str))
                or (ptype == "integer" and isinstance(value, int) and not isinstance(value, bool))
                or (
                    ptype == "string_list"
                    and isinstance(value, list)
                    and all(isinstance(v, str) for v in value)
                )
            )
            if not ok:
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST,
                    f"template parameter {pname!r} must be {ptype}",
                )
            params[pname] = value
        max_rows = min(template.max_rows, options.max_rows)
        rows, complete, identity = await self._fetch(
            context, options, template.sql, params, max_rows
        )
        records = [{k: normalize_value(v) for k, v in r.items()} for r in rows]
        scalar = None
        if len(records) == 1 and len(records[0]) == 1:
            scalar = next(iter(records[0].values()))
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={"records": records, "count": len(records), "scalar": scalar, "template": name},
            source_identity=identity,
            completeness=Completeness.COMPLETE if complete else Completeness.PARTIAL,
            fixture=fixture,
        )

    async def _snapshot(
        self,
        request: EvidenceRequest,
        context: CollectionContext,
        options: PostgresOptions,
        fixture: bool,
    ) -> EvidenceEnvelope:
        from psycopg import sql

        name = require_str(request.typed_parameters, "snapshot")
        cfg = options.snapshots.get(name)
        if cfg is None:
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED,
                f"snapshot {name!r} is not configured on this connection",
            )
        cols = list(dict.fromkeys([cfg.key, *cfg.columns]))
        query = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(sql.Identifier(c) for c in cols), self._relation(cfg.relation)
        )
        params: tuple[Any, ...] = ()
        watermark = request.typed_parameters.get("watermark")
        if cfg.watermark_column:
            if not isinstance(watermark, str):
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST,
                    "a watermark is required for a consistent snapshot",
                )
            query = query + sql.SQL(" WHERE {} <= %s::timestamptz").format(
                sql.Identifier(cfg.watermark_column)
            )
            params = (watermark,)
        query = query + sql.SQL(" ORDER BY {}").format(sql.Identifier(cfg.key))
        rows, complete, identity = await self._fetch(
            context, options, query, params, options.max_rows
        )
        digests: dict[str, str] = {}
        seen: dict[str, int] = {}
        nulls = dict.fromkeys(cfg.required_non_null, 0)
        sums = dict.fromkeys(cfg.sum_columns, 0)
        for raw in rows:
            row = {k: normalize_value(v) for k, v in raw.items()}
            key = str(row[cfg.key])
            seen[key] = seen.get(key, 0) + 1
            digests[key] = digest({c: row.get(c) for c in cols})[7:23]
            for c in cfg.required_non_null:
                if row.get(c) is None:
                    nulls[c] += 1
            for c in cfg.sum_columns:
                v = row.get(c)
                if isinstance(v, int) and not isinstance(v, bool):
                    sums[c] += v
                elif v is not None:
                    raise ProviderError(
                        EvidenceErrorCode.SCHEMA_MISMATCH, f"sum column {c} is not integer"
                    )
        dups = sorted(k for k, n in seen.items() if n > 1)
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={
                "snapshot": name,
                "relation": cfg.relation,
                "watermark": watermark,
                "count": len(rows),
                "distinct_keys": len(seen),
                "duplicate_keys": dups[:100],
                "duplicate_key_count": len(dups),
                "row_digests": digests,
                "null_violations": nulls,
                "sums": sums,
                "columns": cols,
            },
            source_identity=identity,
            completeness=Completeness.COMPLETE if complete else Completeness.PARTIAL,
            correlation=CorrelationInfo(
                status=CorrelationStatus.NOT_APPLICABLE, method=f"snapshot <= watermark {watermark}"
            ),
            fixture=fixture,
        )
