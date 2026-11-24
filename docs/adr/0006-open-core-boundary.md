# ADR 0006: Open-core boundary

* Status: Accepted (2026-11-24)

## Decision
Open (this repository, Apache-2.0): local engine, contract spec, registry, standard contracts,
provider SDK, generic + initial application integrations, local storage, receipt format, CLI, REST,
SDKs, MCP, and the **experimental, opt-in, bring-your-own-model** basic Intent Resolver and
Verification Compiler.

Future commercial (not implemented, not simulated here): advanced automated discovery, managed
validation, fleet-wide policy management, enterprise connectors, private worker fleets, cloud
audit/compliance, hosted analytics, SSO/RBAC, multi-tenancy, billing.

Core has no cloud dependency, licensing gate, paywall or telemetry. Module boundaries (storage,
registry, provider, model interfaces) are the extension points future services would use.
