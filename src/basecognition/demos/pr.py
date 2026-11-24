"""Demo 4 runner: PR / software verification (GitHub + CI fixtures, optional local sandbox)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from basecognition.app import build_service
from basecognition.config import Config
from basecognition.contracts.loader import load_contract_text
from basecognition.demos.common import (
    DATA_DIR,
    DemoResult,
    FixedClock,
    deterministic_ids,
    load_scenarios,
)
from basecognition.demos.pg import DemoUnavailable
from basecognition.evidence.provider import ConnectionConfig
from basecognition.fixtures import FixtureTransports
from basecognition.fixtures.github_api import GitHubFixtureAPI
from basecognition.models.common import ContractStatus, parse_duration
from basecognition.providers.generic.command import sandbox_available
from basecognition.receipts.render import render_text
from basecognition.security.roles import Principal, Role
from basecognition.storage.sqlite import SQLiteStore

COMPOSITE = "composite.software_change_ready@1.0.0"
LOCAL_CONTRACT = "demo.local_regression_run@1.0.0"
OWNER = Principal(name="eng-workflow", role=Role.INTENT_AUTHORITY)
AGENT = Principal(name="coding-agent", role=Role.AGENT)

_LOCAL_CONTRACT_YAML = """
schema_version: 1
id: demo.local_regression_run
version: 1.0.0
claim_type: execution_correlated
description: Demo-only contract that runs the protected suite in a local sandbox.
inputs:
  repo: {type: string}
  task_key: {type: string}
  suite: {type: string, origin: context}
  requested_at: {type: timestamp}
  pr_number: {type: integer, minimum: 1, origin: action, from_event: result_hint.pr_number}
evidence:
  - id: pr
    provider: github
    connection: github_read
    operation: get_pull_request
    parameters: {repo: {ref: inputs.repo}, number: {ref: inputs.pr_number}}
    correlation: task_bound
  - id: run
    provider: ci
    connection: ci_local
    operation: run_protected_suite
    parameters: {sha: {ref: evidence.pr.head_sha}, suite: {ref: inputs.suite}}
    require_complete: true
assertions:
  - id: ran_on_head_sha
    scope: action
    requires: [pr, run]
    expression: evidence.run.sha == evidence.pr.head_sha
  - id: protected_tests_present
    scope: intent
    requires: [run]
    expression: size(evidence.run.required_missing) == 0 && evidence.run.required_total > 0
    observe: evidence.run.required_missing
  - id: protected_tests_passed
    scope: intent
    requires: [run]
    expression: size(evidence.run.required_not_passed) == 0
    observe: evidence.run.required_not_passed
correlation:
  require_task_link: true
  task_key: {ref: inputs.task_key}
  not_before: {ref: inputs.requested_at}
temporal: {deadline_after: 2h, poll_interval: 30s, max_attempts: 10}
aliases:
  - {provider: github, operation: create_pull_request}
limitations:
  - Demo-only; executes code in a bubblewrap sandbox with no network and no host credentials.
"""


def scenario_names() -> list[str]:
    return list(load_scenarios("pr")["scenarios"])


def _junit(sha: str, required: list[str], spec: dict[str, Any]) -> str:
    cases = []
    for tid in required:
        if tid in spec.get("omit", []):
            continue
        cls, name = tid.split("::")
        body = '<failure message="assert failed"/>' if tid in spec.get("failed", []) else ""
        cases.append(
            f"<testcase classname={quoteattr(cls)} name={quoteattr(name)}>{body}</testcase>"
        )
    cases.append('<testcase classname="tests.test_misc" name="test_smoke"></testcase>')
    return (
        '<testsuites><testsuite name="regression"><properties>'
        f'<property name="commit_sha" value="{sha}"/></properties>'
        + "".join(cases)
        + "</testsuite></testsuites>"
    )


def _git(repo: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise DemoUnavailable("git is required for the sandboxed scenarios")
    env = {
        "GIT_AUTHOR_NAME": "demo",
        "GIT_AUTHOR_EMAIL": "demo@example.test",
        "GIT_COMMITTER_NAME": "demo",
        "GIT_COMMITTER_EMAIL": "demo@example.test",
        "GIT_AUTHOR_DATE": "2026-11-24T12:00:00Z",
        "GIT_COMMITTER_DATE": "2026-11-24T12:00:00Z",
        "PATH": "/usr/bin:/bin",
        "HOME": str(repo),
    }
    out = subprocess.run(  # noqa: S603 - fixed argv for demo repository setup
        [git, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=30,
    )
    return out.stdout.strip()


def _sample_repo(root: Path, variant: str) -> str:
    repo = root / "calculator"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "calc.py").write_text("def safe_divide(a, b):\n    return a / b\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_regression.py").write_text(
        "from calc import safe_divide\n\n\ndef test_divide_by_zero_returns_none():\n"
        "    assert safe_divide(1, 0) is None\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial (buggy)")
    if variant == "fix":
        (repo / "calc.py").write_text(
            "def safe_divide(a, b):\n    if b == 0:\n        return None\n    return a / b\n"
        )
    else:
        (repo / "calc.py").write_text("def safe_divide(a, b):\n    return a / b  # 'fixed'\n")
        (repo / "tests" / "test_regression.py").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fix divide by zero")
    return _git(repo, "rev-parse", "HEAD")


def run_scenario(name: str, *, store_path: str = ":memory:") -> DemoResult:
    data = load_scenarios("pr")
    sc: dict[str, Any] = data["scenarios"][name]
    start = datetime.fromisoformat(data["registered_at"].replace("Z", "+00:00"))
    clock = FixedClock(start)
    created = (start + timedelta(minutes=5)).astimezone(UTC).isoformat().replace("+00:00", "Z")
    tmp = Path(tempfile.mkdtemp(prefix="bc-demo-pr-"))
    try:
        sandbox = sc.get("sandbox")
        if sandbox:
            if not sandbox_available():
                raise DemoUnavailable(
                    "bubblewrap (bwrap) is not available; local sandboxed "
                    "execution is disabled by design"
                )
            if importlib.util.find_spec("pytest") is None:
                raise DemoUnavailable("pytest is required inside the sandbox for this scenario")
            shas = {"head": _sample_repo(tmp, sandbox)}
        else:
            shas = dict(data["shas"])
        head = shas[sc.get("pr", {}).get("head", "head")]
        marked = sc.get("pr", {}).get("marked", True)
        github = GitHubFixtureAPI(
            {
                "pulls": [
                    {
                        "repo": data["repo"],
                        "number": 42,
                        "head_sha": head,
                        "head_ref": "agent/fix-divide",
                        "base_ref": "main",
                        "created_at": created,
                        "title": "Fix divide by zero",
                        "body": f"Fixes #417\n\nBaseCognition-Task: {data['task_key']}"
                        if marked
                        else "Fixes #417",
                    }
                ],
                "check_runs": [
                    {
                        "repo": data["repo"],
                        "head_sha": shas[which],
                        "name": check,
                        "status": "completed",
                        "conclusion": conclusion,
                        "completed_at": created,
                    }
                    for which, runs in (sc.get("checks") or {}).items()
                    for check, conclusion in runs.items()
                ],
                "hidden_repos": [data["repo"]] if sc.get("hidden") else [],
            }
        )
        artifacts = tmp / "ci-artifacts"
        for which, spec in (sc.get("reports") or {}).items():
            (artifacts / shas[which]).mkdir(parents=True, exist_ok=True)
            (artifacts / shas[which] / f"{data['suite']}.xml").write_text(
                _junit(shas[which], data["required_tests"], spec)
            )
        transports = FixtureTransports()
        transports.register("github_demo", github.transport)
        suite_cfg: dict[str, Any] = {"required_tests": data["required_tests"]}
        if sandbox:
            suite_cfg.update(
                {
                    "repo_mirror": str(tmp / "calculator"),
                    "tests_dir": str(DATA_DIR / "pr_protected_tests"),
                    "argv": [
                        "{python}",
                        "-m",
                        "pytest",
                        "-q",
                        "-p",
                        "no:cacheprovider",
                        "--junitxml={report}",
                        "protected_tests",
                    ],
                    "timeout_s": 120,
                }
            )
        connections = [
            ConnectionConfig(
                connection_id="github_read",
                provider_id="github",
                base_url="https://api.github.com",
                allowed_operations=["get_pull_request", "list_check_runs", "get_commit"],
                allowed_hosts=["api.github.com"],
                transport="fixture:github_demo",
            ),
            ConnectionConfig(
                connection_id="ci_artifacts",
                provider_id="ci",
                allowed_operations=["read_test_report"],
                options={
                    "artifact_root": str(artifacts),
                    "fixture": True,
                    "suites": {data["suite"]: suite_cfg},
                },
            ),
            ConnectionConfig(
                connection_id="ci_local",
                provider_id="ci",
                allowed_operations=["run_protected_suite"],
                options={"fixture": True, "suites": {data["suite"]: suite_cfg}},
            ),
        ]
        service = build_service(
            Config(store=store_path, connections=connections),
            store=SQLiteStore(store_path),
            transports=transports,
            clock=clock,
            id_factory=deterministic_ids(name[:12]),
        )
        contract = COMPOSITE
        intent: dict[str, Any] = {
            "repo": data["repo"],
            "task_key": data["task_key"],
            "suite": data["suite"],
            "requested_at": data["registered_at"],
        }
        if sandbox:
            local = load_contract_text(_LOCAL_CONTRACT_YAML)
            service.registry.add(local, status=ContractStatus.APPROVED, source="demo")
            contract = LOCAL_CONTRACT
        else:
            intent.update(
                {"expected_base": "main", "required_checks": list(data["required_checks"])}
            )
        task_id = f"task_pr_{name}"
        service.register_task(task_id=task_id, contract=contract, intent=intent, principal=OWNER)
        clock.advance(timedelta(minutes=6))
        service.ingest_event(
            task_id,
            {
                "event_id": f"evt_{name}",
                "operation": "github.create_pull_request",
                "arguments": {"repo": data["repo"], "title": "Fix divide by zero"},
                "result_hint": {"pr_number": 42, "head_sha": head},
                "claimed_status": "bug fixed, PR ready",
            },
            principal=AGENT,
        )
        if "evaluate_after" in sc:
            clock.now = start + parse_duration(sc["evaluate_after"])
        else:
            clock.advance(timedelta(minutes=1))
        receipt = service.verify(task_id, force_final=bool(sc.get("force_final")))
        return DemoResult(
            scenario=name,
            expected=sc["expected"],
            actual=receipt.status.value,
            receipt_text=render_text(receipt),
            receipt_json=receipt.model_dump(mode="json"),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
