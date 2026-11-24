import pytest

from basecognition.fixtures.postgres_cluster import EphemeralPostgres, PostgresUnavailable


@pytest.fixture(scope="session")
def pg_cluster():
    try:
        cluster = EphemeralPostgres().start()
    except PostgresUnavailable as exc:
        pytest.skip(f"PostgreSQL not available: {exc}")
    yield cluster
    cluster.stop()
