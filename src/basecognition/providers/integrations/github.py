"""GitHub read-side evidence provider (REST API v3, ``X-GitHub-Api-Version: 2022-11-28``).

Endpoints used (read-only): ``GET /repos/{owner}/{repo}/pulls/{number}``,
``GET /repos/{owner}/{repo}/commits/{ref}``, ``GET /repos/{owner}/{repo}/commits/{ref}/check-runs``.
Mapping status: fixture-tested against a GitHub-compatible local fixture; **not live-tested**.

Task correlation: a PR is task-bound only if its body contains the line
``BaseCognition-Task: <task key>`` or its head branch ends with ``/<task key>``. A 404 from GitHub
is never treated as authoritative absence (GitHub returns 404 for resources the token cannot see).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import Completeness, CorrelationStatus, EvidenceErrorCode
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str
from basecognition.providers.generic.http import GuardedHttpClient

VERSION = "0.1.0"
API_VERSION = "2022-11-28"
SOURCE = "github"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_MARKER_RE = re.compile(r"^BaseCognition-Task:\s*(\S+)\s*$", re.MULTILINE)


def _repo(params: dict[str, Any]) -> str:
    repo = require_str(params, "repo")
    if not _REPO_RE.match(repo) or ".." in repo:
        raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "repo must be owner/name")
    return repo


def _sha(params: dict[str, Any], name: str = "sha") -> str:
    sha = require_str(params, name)
    if not _SHA_RE.match(sha):
        raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"{name} must be a hex commit SHA")
    return sha


def _ts(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return (
            datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat().replace("+00:00", "Z")
        )
    except ValueError:
        return None


class GitHubProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="github",
            version=VERSION,
            source_type=SOURCE,
            api_version=API_VERSION,
            description="GitHub pull requests, commits and check runs (read-only).",
            permissions=["Fine-grained token: Pull requests read, Contents read, Checks read"],
            limitations=[
                "PR existence or green checks do not prove a bug is fixed.",
                "404 is not authoritative absence (token visibility).",
            ],
            operations=[
                OperationManifest(
                    operation_id="get_pull_request",
                    parameters={"repo": "owner/name", "number": "integer"},
                    output="pull request",
                    correlation="task_bound",
                ),
                OperationManifest(
                    operation_id="get_commit",
                    parameters={"repo": "owner/name", "sha": "hex"},
                    output="commit",
                ),
                OperationManifest(
                    operation_id="list_check_runs",
                    parameters={"repo": "owner/name", "sha": "hex"},
                    output="{sha, records}",
                    paginated=True,
                    establishes_completeness=True,
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None
        try:
            headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION}
            async with GuardedHttpClient(
                context, extra_headers=headers, timeout=request.timeout_seconds
            ) as client:
                op = request.operation_id
                if op == "get_pull_request":
                    return await self._pull(client, request, context, fixture)
                if op == "get_commit":
                    return await self._commit(client, request, context, fixture)
                if op == "list_check_runs":
                    return await self._checks(client, request, context, fixture)
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, f"unsupported operation {op}")
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    async def _pull(
        self,
        client: GuardedHttpClient,
        request: EvidenceRequest,
        context: CollectionContext,
        fixture: bool,
    ) -> EvidenceEnvelope:
        repo = _repo(request.typed_parameters)
        number = request.typed_parameters.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "number must be a PR number")
        body = await client.get_json(f"/repos/{repo}/pulls/{number}")
        try:
            head, base = body["head"], body["base"]
            data: dict[str, Any] = {
                "repo": repo,
                "number": int(body["number"]),
                "state": str(body["state"]),
                "draft": bool(body.get("draft", False)),
                "merged": bool(body.get("merged", False)),
                "merged_at": _ts(body.get("merged_at")),
                "merge_commit_sha": body.get("merge_commit_sha") if body.get("merged") else None,
                "head_sha": str(head["sha"]),
                "head_ref": str(head["ref"]),
                "head_repo": str((head.get("repo") or {}).get("full_name") or ""),
                "base_ref": str(base["ref"]),
                "title": str(body.get("title") or "")[:500],
                "created_at": _ts(body["created_at"]),
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected pull request shape"
            ) from exc
        markers = _MARKER_RE.findall(str(body.get("body") or ""))
        data["task_marker"] = markers[0] if len(markers) == 1 else None
        key = request.task_key
        head_ref = str(data["head_ref"])
        if key and (data["task_marker"] == key or head_ref.endswith("/" + key)):
            corr = CorrelationInfo(
                status=CorrelationStatus.TASK_BOUND,
                method="PR body marker or head branch suffix == task key",
            )
        elif key:
            corr = CorrelationInfo(
                status=CorrelationStatus.UNESTABLISHED,
                method="PR body marker / head branch",
                details="PR is not marked with this task's key",
            )
        else:
            corr = CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND, method=f"{repo}#{number}"
            )
        created = (
            datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
            if data["created_at"]
            else None
        )
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data=data,
            source_identity=context.connection.account_identity,
            record_ids=[f"{repo}#{number}"],
            resource_time=created,
            completeness=Completeness.COMPLETE,
            correlation=corr,
            api_version=API_VERSION,
            fixture=fixture,
        )

    async def _commit(
        self,
        client: GuardedHttpClient,
        request: EvidenceRequest,
        context: CollectionContext,
        fixture: bool,
    ) -> EvidenceEnvelope:
        repo = _repo(request.typed_parameters)
        sha = _sha(request.typed_parameters)
        body = await client.get_json(f"/repos/{repo}/commits/{sha}")
        try:
            data = {
                "repo": repo,
                "sha": str(body["sha"]),
                "parents": [str(p["sha"]) for p in body.get("parents", [])],
                "committed_at": _ts(body["commit"]["committer"]["date"]),
                "message_first_line": str(body["commit"]["message"]).splitlines()[0][:200]
                if body["commit"]["message"]
                else "",
            }
        except (KeyError, TypeError, IndexError) as exc:
            raise ProviderError(
                EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected commit shape"
            ) from exc
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data=data,
            source_identity=context.connection.account_identity,
            record_ids=[str(data["sha"])],
            completeness=Completeness.COMPLETE,
            correlation=CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND, method="commit sha"
            ),
            api_version=API_VERSION,
            fixture=fixture,
        )

    async def _checks(
        self,
        client: GuardedHttpClient,
        request: EvidenceRequest,
        context: CollectionContext,
        fixture: bool,
    ) -> EvidenceEnvelope:
        repo = _repo(request.typed_parameters)
        sha = _sha(request.typed_parameters)
        records: list[dict[str, Any]] = []
        total = None
        complete = False
        for page in range(1, request.max_pages + 1):
            body = await client.get_json(
                f"/repos/{repo}/commits/{sha}/check-runs", {"per_page": 100, "page": page}
            )
            runs = body.get("check_runs") if isinstance(body, dict) else None
            if not isinstance(runs, list) or not isinstance(body.get("total_count"), int):
                raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected check runs")
            total = body["total_count"]
            for run in runs:
                try:
                    records.append(
                        {
                            "name": str(run["name"]),
                            "status": str(run["status"]),
                            "conclusion": run.get("conclusion"),
                            "head_sha": str(run["head_sha"]),
                            "app": str((run.get("app") or {}).get("slug") or ""),
                            "completed_at": _ts(run.get("completed_at")),
                        }
                    )
                except (KeyError, TypeError) as exc:
                    raise ProviderError(
                        EvidenceErrorCode.SCHEMA_MISMATCH, "unexpected check run shape"
                    ) from exc
            if len(records) >= total or not runs:
                complete = len(records) >= total
                break
        foreign = [r for r in records if r["head_sha"] != sha]
        records = [r for r in records if r["head_sha"] == sha]
        return envelope(
            request,
            context,
            source_type=SOURCE,
            provider_version=VERSION,
            data={
                "repo": repo,
                "sha": sha,
                "records": records,
                "count": len(records),
                "total_count": total,
            },
            source_identity=context.connection.account_identity,
            record_ids=[sha],
            completeness=Completeness.COMPLETE if complete else Completeness.PARTIAL,
            correlation=CorrelationInfo(
                status=CorrelationStatus.RESOURCE_BOUND, method="check runs for exact head sha"
            ),
            rejected=[{"id": r["name"], "reason": "different_head_sha"} for r in foreign],
            api_version=API_VERSION,
            fixture=fixture,
        )
