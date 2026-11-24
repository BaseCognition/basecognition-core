"""Stripe read-side evidence provider.

Uses documented Stripe REST read endpoints only (``GET /v1/account``, ``GET /v1/refunds`` with
``payment_intent``/``charge`` filters and ``starting_after`` cursor pagination). Mapping status:
fixture-tested against a Stripe-compatible local fixture; **not live-tested**. Operations such as
``find_refund_by_request`` are BaseCognition abstractions, not Stripe endpoints.

Correlation: a refund is task-bound only when its ``metadata.request_id`` equals the trusted task
key registered with the task. Agent-supplied refund ids are lookup hints and are corroborated.
"""

from __future__ import annotations

from typing import Any

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str, unix_to_dt
from basecognition.providers.generic.http import GuardedHttpClient

VERSION = "0.1.0"
API_VERSION = "2024-06-20"
SOURCE = "stripe"
REFUND_STATUSES = frozenset({"pending", "requires_action", "succeeded", "failed", "canceled"})


class StripeProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="stripe",
            version=VERSION,
            source_type=SOURCE,
            api_version=API_VERSION,
            description="Stripe payments evidence (read-only).",
            permissions=["Restricted key: Refunds read, PaymentIntents read, Account read"],
            limitations=[
                "Processor status does not establish bank posting.",
                "Task correlation requires metadata.request_id set by the merchant.",
            ],
            operations=[
                OperationManifest(
                    operation_id="find_refund_by_request",
                    description="Find the refund for a payment stamped with the task request key.",
                    parameters={"payment_id": "string", "request_id": "string"},
                    output="refund",
                    paginated=True,
                    establishes_completeness=True,
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="get_payment_intent",
                    description="Read a PaymentIntent by id.",
                    parameters={"payment_id": "string"},
                    output="payment",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="get_subscription",
                    description="Read a Subscription by id.",
                    parameters={"subscription_id": "string"},
                    output="subscription",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="list_refunds_for_request",
                    description="All refunds on a payment stamped with the task request key.",
                    parameters={"payment_id": "string", "request_id": "string"},
                    output="{records: [refund]}",
                    paginated=True,
                    establishes_completeness=True,
                    correlation="task_bound",
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None
        try:
            if request.operation_id in ("get_payment_intent", "get_subscription"):
                async with GuardedHttpClient(context, timeout=request.timeout_seconds) as client:
                    account = await self._account(client, context)
                    return await self._object(client, request, context, account, fixture)
            if request.operation_id not in ("find_refund_by_request", "list_refunds_for_request"):
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST,
                    f"unsupported operation {request.operation_id}",
                )
            async with GuardedHttpClient(context, timeout=request.timeout_seconds) as client:
                account = await self._account(client, context)
                refunds, complete = await self._list_refunds(client, request)
            return self._build(request, context, account, refunds, complete, fixture)
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    # ------------------------------------------------------------------ source reads

    async def _object(
        self,
        client: GuardedHttpClient,
        request: EvidenceRequest,
        context: CollectionContext,
        account: str,
        fixture: bool,
    ) -> EvidenceEnvelope:
        if request.operation_id == "get_payment_intent":
            ident = require_str(request.typed_parameters, "payment_id")
            if not ident.startswith("pi_"):
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "payment_id must be pi_*")
            raw = await client.get_json(f"/v1/payment_intents/{ident}")
            data = self.normalize_payment(raw)
        else:
            ident = require_str(request.typed_parameters, "subscription_id")
            if not ident.startswith("sub_"):
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST, "subscription_id must be sub_*"
                )
            raw = await client.get_json(f"/v1/subscriptions/{ident}")
            data = self.normalize_subscription(raw)
        key = request.task_key
        corr = CorrelationInfo(
            status=CorrelationStatus.TASK_BOUND
            if key and data.get("request_id") == key
            else CorrelationStatus.UNESTABLISHED
            if key
            else CorrelationStatus.RESOURCE_BOUND,
            method="metadata.request_id == registered task key",
        )
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data=data,
            source_identity=account,
            record_ids=[ident],
            resource_time=_dt(data["created_at"]),
            completeness=Completeness.COMPLETE,
            correlation=corr,
            api_version=API_VERSION,
            fixture=fixture,
        )

    @staticmethod
    def _meta_key(raw: dict[str, Any]) -> str | None:
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        assert isinstance(meta, dict)
        value = meta.get("request_id")
        return value if isinstance(value, str) else None

    def normalize_payment(self, raw: Any) -> dict[str, Any]:
        try:
            created = unix_to_dt(raw["created"])
            amount = raw["amount"]
            if created is None or isinstance(amount, bool) or not isinstance(amount, int):
                raise KeyError("created/amount")
            return {
                "payment_id": str(raw["id"]),
                "amount_minor": amount,
                "amount_received_minor": raw.get("amount_received"),
                "currency": str(raw["currency"]).lower(),
                "status": str(raw["status"]),
                "customer_id": raw.get("customer"),
                "created_at": created.isoformat().replace("+00:00", "Z"),
                "request_id": self._meta_key(raw),
            }
        except (KeyError, TypeError) as exc:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected PaymentIntent shape"
            ) from exc

    def normalize_subscription(self, raw: Any) -> dict[str, Any]:
        def ts(v: Any) -> str | None:
            dt = unix_to_dt(v)
            return dt.isoformat().replace("+00:00", "Z") if dt else None

        try:
            items = [
                {"price_id": str(i["price"]["id"]), "quantity": int(i.get("quantity", 1))}
                for i in raw["items"]["data"]
            ]
            created = ts(raw["created"])
            if created is None:
                raise KeyError("created")
            return {
                "subscription_id": str(raw["id"]),
                "customer_id": str(raw["customer"]),
                "status": str(raw["status"]),
                "items": items,
                "cancel_at_period_end": bool(raw.get("cancel_at_period_end", False)),
                "cancel_at": ts(raw.get("cancel_at")),
                "canceled_at": ts(raw.get("canceled_at")),
                "ended_at": ts(raw.get("ended_at")),
                "current_period_end": ts(raw.get("current_period_end")),
                "created_at": created,
                "request_id": self._meta_key(raw),
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected Subscription shape"
            ) from exc

    async def _account(self, client: GuardedHttpClient, context: CollectionContext) -> str:
        body = await client.get_json("/v1/account")
        account = body.get("id") if isinstance(body, dict) else None
        if not isinstance(account, str):
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "account response missing id")
        expected = context.connection.account_identity
        if expected is not None and account != expected:
            raise ProviderError(
                EvidenceErrorCode.FORBIDDEN,
                "authenticated account does not match the configured account",
            )
        return account

    async def _list_refunds(
        self, client: GuardedHttpClient, request: EvidenceRequest
    ) -> tuple[list[dict[str, Any]], bool]:
        payment_id = require_str(request.typed_parameters, "payment_id")
        filter_key = "charge" if payment_id.startswith(("ch_", "py_")) else "payment_intent"
        params: dict[str, Any] = {filter_key: payment_id, "limit": 100}
        records: list[dict[str, Any]] = []
        for _ in range(request.max_pages):
            body = await client.get_json("/v1/refunds", params)
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected list shape")
            page = body["data"]
            records.extend(r for r in page if isinstance(r, dict))
            if len(records) > request.max_records:
                return records[: request.max_records], False
            if not body.get("has_more"):
                return records, True
            if not page or not isinstance(page[-1].get("id"), str):
                raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "bad pagination cursor")
            params = {**params, "starting_after": page[-1]["id"]}
        return records, False

    # ------------------------------------------------------------------ normalization

    @staticmethod
    def normalize_refund(raw: dict[str, Any]) -> dict[str, Any]:
        refund_id = raw.get("id")
        amount = raw.get("amount")
        currency = raw.get("currency")
        status = raw.get("status")
        created = unix_to_dt(raw.get("created"))
        if (
            not isinstance(refund_id, str)
            or isinstance(amount, bool)
            or not isinstance(amount, int)
        ):
            raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "refund missing id/amount")
        if not isinstance(currency, str) or status not in REFUND_STATUSES or created is None:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH,
                f"refund {refund_id} has unexpected currency/status/created",
            )
        metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        assert isinstance(metadata, dict)
        request_id = metadata.get("request_id")
        return {
            "refund_id": refund_id,
            "payment_id": raw.get("payment_intent") or raw.get("charge"),
            "charge_id": raw.get("charge"),
            "amount_minor": amount,
            "currency": currency.lower(),
            "status": status,
            "created_at": created.isoformat().replace("+00:00", "Z"),
            "request_id": request_id if isinstance(request_id, str) else None,
            "reason": raw.get("reason") if isinstance(raw.get("reason"), str) else None,
        }

    def _build(
        self,
        request: EvidenceRequest,
        context: CollectionContext,
        account: str,
        raw_refunds: list[dict[str, Any]],
        complete: bool,
        fixture: bool,
    ) -> EvidenceEnvelope:
        task_key = request.task_key
        if not task_key:
            raise_err = ProviderError(
                EvidenceErrorCode.CORRELATION_UNESTABLISHED,
                "no trusted task key registered; cannot correlate refunds",
            )
            return error_envelope(
                request,
                context,
                raise_err,
                source_type=SOURCE,
                provider_version=VERSION,
                fixture=fixture,
            )
        normalized = [self.normalize_refund(r) for r in raw_refunds]
        payment_id = request.typed_parameters.get("payment_id")
        matches: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        unlinked = 0
        for r in normalized:
            if r["payment_id"] != payment_id and r["charge_id"] != payment_id:
                rejected.append({"id": r["refund_id"], "reason": "different_payment"})
                continue
            created = r["created_at"]
            if request.not_before is not None and _dt(created) < request.not_before:
                rejected.append({"id": r["refund_id"], "reason": "created_before_task"})
                continue
            if r["request_id"] is None:
                rejected.append({"id": r["refund_id"], "reason": "no_request_key"})
                unlinked += 1
                continue
            if r["request_id"] != task_key:
                rejected.append({"id": r["refund_id"], "reason": "linked_to_other_request"})
                continue
            matches.append(r)
        hint = request.correlation_hints.get("refund_id")
        if hint and hint not in {m["refund_id"] for m in matches}:
            rejected.append({"id": hint, "reason": "agent_hint_not_corroborated"})
        matches.sort(key=lambda r: (r["created_at"], r["refund_id"]))
        completeness = Completeness.COMPLETE if complete else Completeness.PARTIAL
        corr = CorrelationInfo(
            status=CorrelationStatus.TASK_BOUND,
            method="refund.metadata.request_id == registered task key",
            details=f"{len(matches)} matching refund(s) on payment",
        )
        if request.operation_id == "list_refunds_for_request":
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data={"records": matches, "count": len(matches)},
                source_identity=account,
                record_ids=[m["refund_id"] for m in matches],
                completeness=completeness,
                correlation=corr,
                rejected=rejected,
                api_version=API_VERSION,
                fixture=fixture,
            )
        if not matches and unlinked:
            # Refunds exist after the request but carry no request key: linkage is unknown,
            # which is neither proof of absence nor proof of this task's refund.
            exc = ProviderError(
                EvidenceErrorCode.CORRELATION_UNESTABLISHED,
                f"{unlinked} refund(s) on this payment lack a request key; "
                "task linkage cannot be established",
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
            return env.model_copy(update={"rejected": rejected, "source_identity": account})
        if not matches:
            exc = ProviderError(
                EvidenceErrorCode.NOT_FOUND,
                "no refund linked to the task key on this payment",
                retriable=not complete,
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
            return env.model_copy(update={"rejected": rejected, "source_identity": account})
        chosen = matches[0]
        if len(matches) > 1:
            corr = corr.model_copy(update={"details": corr.details + "; earliest selected"})
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data=chosen,
            source_identity=account,
            record_ids=[chosen["refund_id"]],
            resource_time=_dt(chosen["created_at"]),
            completeness=completeness,
            correlation=corr,
            rejected=rejected,
            api_version=API_VERSION,
            fixture=fixture,
        )


def _dt(text: str) -> Any:
    from datetime import datetime

    return datetime.fromisoformat(text.replace("Z", "+00:00"))
