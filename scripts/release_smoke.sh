#!/usr/bin/env bash
# Build the wheel, install it into a fresh virtualenv (no repo on the path), and smoke-test the
# installed package: bundled registry, an offline demo, and the API health endpoint.
set -euo pipefail
cd "$(dirname "$0")/.."
unset UV_NATIVE_TLS || true
WORK="$(mktemp -d)"
trap 'kill "${SERVER_PID:-0}" 2>/dev/null || true; rm -rf "$WORK"' EXIT
uv build --wheel --out-dir "$WORK/dist" >/dev/null
uv venv -q "$WORK/venv" --python 3.12
WHEEL="$(ls "$WORK"/dist/*.whl)"
uv pip install -q --python "$WORK/venv/bin/python" "${WHEEL}[api]"
cd "$WORK"
./venv/bin/basecognition version
./venv/bin/basecognition contracts list --json -c /dev/null >/dev/null 2>&1 || true
printf 'store: %s/bc.db\n' "$WORK" > "$WORK/basecognition.yaml"
test "$(./venv/bin/basecognition contracts list --json -c "$WORK/basecognition.yaml" | ./venv/bin/python -c 'import json,sys; print(sum(1 for r in json.load(sys.stdin) if r["status"]=="approved"))')" -ge 25
set +e
./venv/bin/basecognition demo refund --scenario partial_amount_mismatch >/dev/null
CODE=$?
set -e
test "$CODE" -eq 1   # FAILED verdict -> exit code 1
./venv/bin/basecognition serve -c "$WORK/basecognition.yaml" --port 18787 &
SERVER_PID=$!
for _ in $(seq 1 50); do
  if ./venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18787/healthz')" 2>/dev/null; then
    echo "release smoke: OK (wheel installs, 25+ approved contracts, demo verdict, API healthy)"
    exit 0
  fi
  sleep 0.2
done
echo "release smoke: API did not become healthy" >&2
exit 1
