"""GitHub-compatible *fixture* API (read endpoints only) for offline demos and tests."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

_PULL = re.compile(r"^/repos/([^/]+/[^/]+)/pulls/(\d+)$")
_COMMIT = re.compile(r"^/repos/([^/]+/[^/]+)/commits/([0-9a-f]+)$")
_CHECKS = re.compile(r"^/repos/([^/]+/[^/]+)/commits/([0-9a-f]+)/check-runs$")


class GitHubFixtureAPI:
    def __init__(self, dataset: dict[str, Any]) -> None:
        self.pulls: dict[tuple[str, int], dict[str, Any]] = {
            (p["repo"], int(p["number"])): p for p in dataset.get("pulls", [])
        }
        self.commits: dict[tuple[str, str], dict[str, Any]] = {
            (c["repo"], c["sha"]): c for c in dataset.get("commits", [])
        }
        self.check_runs: list[dict[str, Any]] = list(dataset.get("check_runs", []))
        self.page_size = int(dataset.get("page_size", 100))
        self.hidden_repos: set[str] = set(dataset.get("hidden_repos", []))
        self.requests: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        if request.method != "GET":
            return _json(405, {"message": "fixture is read-only"})
        if m := _CHECKS.match(path):
            return self._checks(m.group(1), m.group(2), request)
        if m := _PULL.match(path):
            pr = self.pulls.get((m.group(1), int(m.group(2))))
            if pr is None or m.group(1) in self.hidden_repos:
                return _json(404, {"message": "Not Found"})
            return _json(200, _pull_json(pr))
        if m := _COMMIT.match(path):
            c = self.commits.get((m.group(1), m.group(2)))
            if c is None:
                return _json(404, {"message": "Not Found"})
            return _json(
                200,
                {
                    "sha": c["sha"],
                    "parents": [{"sha": p} for p in c.get("parents", [])],
                    "commit": {"message": c.get("message", ""), "committer": {"date": c["date"]}},
                },
            )
        return _json(404, {"message": "Not Found"})

    def _checks(self, repo: str, sha: str, request: httpx.Request) -> httpx.Response:
        runs = [r for r in self.check_runs if r["repo"] == repo and r["head_sha"] == sha]
        per_page = min(int(request.url.params.get("per_page", 30)), self.page_size)
        page = int(request.url.params.get("page", 1))
        chunk = runs[(page - 1) * per_page : page * per_page]
        return _json(
            200,
            {
                "total_count": len(runs),
                "check_runs": [
                    {
                        "name": r["name"],
                        "status": r["status"],
                        "conclusion": r.get("conclusion"),
                        "head_sha": r["head_sha"],
                        "app": {"slug": r.get("app", "github-actions")},
                        "completed_at": r.get("completed_at"),
                    }
                    for r in chunk
                ],
            },
        )


def _pull_json(pr: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": pr["number"],
        "state": pr.get("state", "open"),
        "draft": pr.get("draft", False),
        "merged": pr.get("merged", False),
        "merged_at": pr.get("merged_at"),
        "merge_commit_sha": pr.get("merge_commit_sha"),
        "title": pr.get("title", ""),
        "body": pr.get("body", ""),
        "created_at": pr["created_at"],
        "head": {"sha": pr["head_sha"], "ref": pr["head_ref"], "repo": {"full_name": pr["repo"]}},
        "base": {"ref": pr.get("base_ref", "main"), "repo": {"full_name": pr["repo"]}},
    }


def _json(status: int, body: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        status, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )
