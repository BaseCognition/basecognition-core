# Writing an evidence provider

Providers turn an approved, read-only operation into a normalized `EvidenceEnvelope`: facts,
completeness, correlation and typed errors, **never a verdict**. Prefer declarative configuration
of an existing generic provider (`rest`, `postgres` templates, `browser` routes, `mcp` tools)
before writing code. Code providers are trusted code: register them explicitly; nothing is
auto-installed.

```python
from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str
from basecognition.providers.generic.http import GuardedHttpClient


class InventoryProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="inventory",
            version="0.1.0",
            source_type="inventory",
            limitations=["Stock counts are eventually consistent."],
            operations=[
                OperationManifest(
                    operation_id="get_item",
                    parameters={"sku": "string"},
                    output="item",
                    correlation="none",
                )
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        try:
            sku = require_str(request.typed_parameters, "sku")
            async with GuardedHttpClient(context) as http:  # allowlist, SSRF guard, no redirects
                body = await http.get_json(f"/items/{sku}")
            qty = body.get("quantity")
            if isinstance(qty, bool) or not isinstance(qty, int):
                raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "quantity not integer")
            return envelope(
                request,
                context,
                source_type="inventory",
                provider_version="0.1.0",
                data={"sku": sku, "quantity": qty},
                source_identity=context.connection.account_identity,
                record_ids=[sku],
                completeness=Completeness.COMPLETE,
                correlation=CorrelationInfo(status=CorrelationStatus.RESOURCE_BOUND, method="sku"),
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type="inventory", provider_version="0.1.0"
            )
```

Register and use it:

```python
from basecognition.app import build_service, default_providers

providers = default_providers()
providers.register(InventoryProvider())
service = build_service(config, providers=providers)
```

```yaml
# contract
evidence:
  - {id: item, provider: inventory, connection: inventory_read, operation: get_item,
     parameters: {sku: {ref: inputs.sku}}}
assertions:
  - {id: restocked, scope: intent, requires: [item], expression: evidence.item.quantity >= inputs.min_quantity}
```

## Rules (enforced by `tests/integration/test_provider_conformance.py`)

* Declare only read-only operations and state limitations in the manifest.
* Never raise for source problems: return `error_envelope` with a typed code (`unauthorized`,
  `forbidden`, `not_found`, `rate_limited`, `unavailable`, `timeout`, `schema_mismatch`,
  `incomplete`, `invalid_request`, `correlation_unestablished`, `policy_denied`) and `retriable`.
* `not_found` is authoritative only with `Completeness.COMPLETE` over a bounded search the
  credential can fully see.
* Correlate to the task only via the trusted `request.task_key`; treat
  `request.correlation_hints` (agent output) as hints to corroborate.
* Normalize: integers for money, RFC 3339 UTC strings for time, no floats, no secrets, minimal
  fields. Set `resource_time` (or `time_filtered=True` for bounded searches that applied
  `not_before`).
* Never echo credentials in error messages; use `security.secrets.redact` for anything external.
