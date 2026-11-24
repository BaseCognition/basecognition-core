import asyncio
from datetime import UTC, datetime

from basecognition.evidence.provider import CollectionContext, ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.fixtures.github_api import GitHubFixtureAPI
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import EvidenceRequest
from basecognition.providers.integrations.github import GitHubProvider
from basecognition.security.secrets import SecretResolver

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
SHA = "a" * 40
PR = {
    "repo": "o/r",
    "number": 7,
    "head_sha": SHA,
    "head_ref": "agent/x",
    "base_ref": "main",
    "created_at": "2026-11-24T12:01:00Z",
    "body": "BaseCognition-Task: key-1",
}


def collect(api: GitHubFixtureAPI, op: str, params: dict, task_key: str | None = "key-1"):
    transports = FixtureTransports()
    transports.register("gh", api.transport)
    conn = ConnectionConfig(
        connection_id="gh",
        provider_id="github",
        base_url="https://api.github.com",
        allowed_hosts=["api.github.com"],
        allowed_operations=[op],
        transport="fixture:gh",
    )
    ctx = CollectionContext(
        task_id="t",
        namespace="default",
        run_id="r",
        attempt=1,
        spec_id="s",
        evidence_id="ev",
        now=NOW,
        deadline=NOW,
        connection=conn,
        secrets=SecretResolver({}),
        transports=transports,
    )
    req = EvidenceRequest(
        provider_id="github",
        connection_id="gh",
        operation_id=op,
        typed_parameters=params,
        task_key=task_key,
    )
    return asyncio.run(GitHubProvider().collect(req, ctx))


def test_pr_marker_correlation() -> None:
    env = collect(
        GitHubFixtureAPI({"pulls": [PR]}), "get_pull_request", {"repo": "o/r", "number": 7}
    )
    assert env.correlation.status is CorrelationStatus.TASK_BOUND
    other = collect(
        GitHubFixtureAPI({"pulls": [PR]}),
        "get_pull_request",
        {"repo": "o/r", "number": 7},
        task_key="key-2",
    )
    assert other.correlation.status is CorrelationStatus.UNESTABLISHED


def test_marker_must_be_unique() -> None:
    pr = {**PR, "body": "BaseCognition-Task: key-1\nBaseCognition-Task: key-2"}
    env = collect(
        GitHubFixtureAPI({"pulls": [pr]}), "get_pull_request", {"repo": "o/r", "number": 7}
    )
    assert env.correlation.status is CorrelationStatus.UNESTABLISHED


def test_404_is_not_authoritative() -> None:
    env = collect(GitHubFixtureAPI({}), "get_pull_request", {"repo": "o/r", "number": 7})
    assert env.error and env.error.code is EvidenceErrorCode.NOT_FOUND
    assert env.completeness is not Completeness.COMPLETE


def test_check_runs_paginated_and_complete() -> None:
    runs = [
        {
            "repo": "o/r",
            "head_sha": SHA,
            "name": f"c{i}",
            "status": "completed",
            "conclusion": "success",
        }
        for i in range(5)
    ]
    env = collect(
        GitHubFixtureAPI({"check_runs": runs, "page_size": 2}),
        "list_check_runs",
        {"repo": "o/r", "sha": SHA},
    )
    assert env.completeness is Completeness.COMPLETE and env.data["count"] == 5


def test_invalid_repo_and_sha_rejected() -> None:
    api = GitHubFixtureAPI({})
    assert collect(api, "get_pull_request", {"repo": "../etc", "number": 1}).error
    assert collect(api, "list_check_runs", {"repo": "o/r", "sha": "zz"}).error
    assert api.requests == []
