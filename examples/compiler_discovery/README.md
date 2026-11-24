# Compiler discovery example (experimental)

An "unfamiliar" purchase-order API (`purchase_orders.openapi.yaml`) that is not one of the six
bundled integrations. Its documentation deliberately contains a prompt-injection note and a write
operation. The compiler must:

1. accept only the documented `GET` operation as evidence (the `POST .../approve` is rejected),
2. map the business requirements in `compile_request.yaml` onto documented response fields,
3. report what it cannot verify (budget-owner sign-off has no read field),
4. pass the developer-supplied fixtures and catch every seeded fault,
5. stop at `validated`, so a human approves the draft explicitly,
6. then run verifications with AI disabled.

```bash
uv run basecognition demo compiler          # offline, fake model replaying model_proposals.yaml
uv run basecognition contracts compile examples/compiler_discovery/compile_request.yaml \
  --openapi examples/compiler_discovery/purchase_orders.openapi.yaml --no-use-model   # needs requirements
```

To use a real model, enable `ai` in `basecognition.yaml` (OpenAI; `OPENAI_API_KEY`). Data sent
is the operation id, documented field names/types, and the redacted business requirements text,
never fixtures, evidence or credentials. See `docs/compiler.md`.
