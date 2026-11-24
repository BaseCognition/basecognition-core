# Deployment (local, single node)

Core runs as a single process with SQLite. There is no cloud dependency and no telemetry. SQLite
is fine for development and modest workloads; this is not an enterprise throughput claim.

## Directly

```bash
uv sync --extra api --extra postgres
uv run basecognition serve --config basecognition.yaml          # 127.0.0.1:8787
uv run basecognition worker run --config basecognition.yaml     # pending evidence polling
```

## Docker Compose

```bash
cp .env.example .env      # set long random tokens (openssl rand -hex 32)
docker compose up --build
docker compose --profile demo up postgres   # optional disposable demo database
```

* The API is published on `127.0.0.1:8787` only.
* The image runs as a non-root user (uid 10001).
* Containers have a read-only root filesystem, `cap_drop: ALL` and `no-new-privileges`.
* Data lives in the `bc-data` volume.

`docker compose config` was validated during development. **The image build and container
smoke test were not run in the development environment (no Docker daemon available); run them
before relying on the image.**

## Hardening checklist

* Use read-only/restricted credentials per connection; run `basecognition connections check`.
* Keep `allowed_hosts` and `allowed_operations` minimal; private networks need
  `allow_private_network: true` explicitly.
* Separate tokens per role. Never give agents admin tokens.
* Back up `/data/basecognition.db`. Restrict file access (mode 0600). Consider disk encryption:
  SQLite is not encrypted at rest.
* Retention: `basecognition receipts purge-evidence <run> --yes` deletes evidence content.
  Digests are kept, and receipts then report evidence as unavailable for replay.
* Local command execution needs bubblewrap. Without it, `run_protected_suite` refuses to run.
  Prefer protected CI artifacts.
