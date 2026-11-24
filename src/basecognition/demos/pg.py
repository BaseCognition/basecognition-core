"""Shared ephemeral PostgreSQL for demos (started lazily, stopped at interpreter exit)."""

from __future__ import annotations

import atexit
import os

from basecognition.fixtures.postgres_cluster import EphemeralPostgres, PostgresUnavailable

_CLUSTER: EphemeralPostgres | None = None


class DemoUnavailable(RuntimeError):
    pass


def demo_postgres_dsn() -> str:
    """DSN for the demo server: BASECOGNITION_DEMO_PG_DSN if set, else an ephemeral cluster."""
    global _CLUSTER
    external = os.environ.get("BASECOGNITION_DEMO_PG_DSN")
    if external:
        return external
    if _CLUSTER is None:
        try:
            _CLUSTER = EphemeralPostgres().start()
        except PostgresUnavailable as exc:
            raise DemoUnavailable(
                f"{exc}. Install PostgreSQL server binaries, set BASECOGNITION_PG_BIN, or point "
                "BASECOGNITION_DEMO_PG_DSN at a disposable local database "
                "(e.g. the docker compose 'postgres' service)."
            ) from exc
        atexit.register(_CLUSTER.stop)
    return _CLUSTER.dsn


def with_dbname(dsn: str, dbname: str) -> str:
    parts = [p for p in dsn.split() if not p.startswith("dbname=")]
    return " ".join([*parts, f"dbname={dbname}"])
