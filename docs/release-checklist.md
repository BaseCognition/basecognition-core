# Release checklist (0.1.0)

Run from a clean checkout. Record actual results in the release report; never mark a step done
without running it.

- [ ] `uv sync --all-extras --locked`
- [ ] `./scripts/gate.sh` (ruff, format, mypy --strict, full pytest in parallel)
- [ ] `uv run python scripts/gen_catalog.py` and `scripts/export_openapi.py`: no unexpected diff
- [ ] `uv run python scripts/scorecard.py`: 0 false passes; mismatches investigated
- [ ] `uv run python scripts/bench.py` (record environment)
- [ ] `uv build`, then install the wheel into a fresh venv and run `basecognition demo refund`
      and `basecognition serve` → `GET /healthz` (`scripts/release_smoke.sh`)
- [ ] `cd sdks/typescript && npm ci && npm test` (the live test runs via pytest when node_modules exist)
- [ ] `docker compose build && docker compose up -d api` → `/healthz` (CI `compose` job)
- [ ] All six demos: `basecognition demo <name>` show `ok` for every scenario
- [ ] README/docs match implemented behaviour; CHANGELOG updated; versions consistent
- [ ] Live provider tests: record exactly which providers were live-tested, and against which
      API versions (0.1.0: **none**)
- [ ] No secrets in the repository (`git grep -nE "sk_live|ghp_|BEGIN .*PRIVATE"`)
- [ ] Explicit founder approval before tagging, publishing packages or pushing images
