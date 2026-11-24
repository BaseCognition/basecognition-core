# Optional AI features (experimental)

Both features are **off by default**. With AI disabled no model is called, and the deterministic
runtime is fully functional. Neither feature can approve contracts, widen allowlists or reach
connectors.

```yaml
ai:
  enabled: true
  provider: openai
  model: <model id>
  api_key: env:OPENAI_API_KEY
```

The OpenAI adapter (`llm/adapter.py`) uses chat completions in JSON mode with local Pydantic
validation and no tools. It is tested over a mock transport; **it has not been live-tested**.

## Natural-language intent (`intent/nl.py`)

`BaseCognition.register_task(task_id, intent="<request text>")`

* **Sent to the model:** the redacted request text (max 8,000 characters), and, for each allowed
  approved contract, its id, description and intent input names/types. Nothing else: no
  evidence, no records, no credentials.
* The model must choose one allowed contract and fill only declared intent inputs. The output is
  type-checked with the contract's own input rules.
* Missing required fields, any stated ambiguity, undeclared fields, invalid JSON or a
  non-allowlisted contract → **unresolved**. The caller is asked rather than guessing.
* Resolved intent is labelled `ai_extracted` with model id and prompt version (`intent-extract/1`).
  Receipts add "structured output is not proof of correct interpretation". Verification itself
  remains deterministic.

## Verification Compiler (`compiler/`)

```bash
uv run basecognition demo compiler
uv run basecognition contracts compile examples/compiler_discovery/compile_request.yaml \
  --openapi examples/compiler_discovery/purchase_orders.openapi.yaml
uv run basecognition contracts approve procurement.purchase_order_approved@0.1.0   # human step
```

The pipeline:

1. **Inspect.** Find the `operationId` in the OpenAPI document. Only `GET` qualifies, and only
   documented scalar response fields can be referenced.
2. **Propose.** Developer-supplied structured requirements (offline) or a model proposal. The
   model returns requirements (`field`, `op`, `input`/`value`), assumptions and unsupported
   requirements. **It never writes expressions.**
3. **Build.** The deterministic builder creates the contract and a REST operation template for the
   connection.
4. **Static validation.** Schema, CEL subset and contract lint.
5. **Fixture tests.** Developer positive *and* negative fixtures are required.
6. **Seeded faults.** For every checked field, a changed value and a missing field must not
   verify.
7. **Report and register.** Errors, warnings, faults caught/total, assumptions and unsupported
   requirements. Success registers `validated`; otherwise `draft`. **Approval is always an
   explicit admin action.**

**Sent to the model:** the operation id, documented field names and types, and the redacted
business requirements and description. Never fixtures, evidence or credentials.

**Limits:** the compiler demonstrates the abstraction on one unfamiliar API. It cannot infer absent
business intent or validate semantic completeness from its own tests, and generalization is
unproven. A reviewer must read the draft and report before approving.
