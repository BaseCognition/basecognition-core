#!/usr/bin/env bash
# Run every quality gate; exits non-zero on the first failure.
set -euo pipefail
cd "$(dirname "$0")/.."
unset UV_NATIVE_TLS || true
uv run ruff check
uv run ruff format --check
uv run mypy src
uv run pytest -q -n auto "$@"
