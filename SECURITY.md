# Security policy

BaseCognition is a trust product. Please report suspected vulnerabilities privately to the
maintainers via the repository's private security advisory feature rather than opening a public issue.

## Scope highlights
Of particular interest: any way to make a receipt `VERIFIED` without sufficient, correlated,
independent evidence; contract/intent tampering by the agent role; SSRF, SQL injection or command
execution via providers; secret leakage in logs, errors, receipts or evidence; replayed or forged
webhook events being accepted as trusted facts.

## Status
No independent security audit has been performed. No compliance certifications are claimed.
Threat model: see `docs/adr/0005-security-boundaries.md` and (forthcoming) `docs/trust-model.md`.
