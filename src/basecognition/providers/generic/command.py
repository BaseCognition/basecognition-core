"""Command / CI evidence provider.

Two read-side operations producing the same normalized test-report evidence:

* ``read_test_report``: read a JUnit XML report produced by trusted CI for an exact commit SHA
  from a protected artifact directory (``artifact_root/<sha>/<suite>.xml``). The report must
  declare ``commit_sha`` in its properties. This is the default, recommended path.
* ``run_protected_suite``: execute a *protected* test suite (copied from a protected directory,
  overriding anything in the repository) against ``git archive <sha>`` of a trusted mirror,
  inside a bubblewrap sandbox: no network, read-only system, clean environment, no host home or
  credentials, time and output limits. Disabled unless the sandbox is available; never falls
  back to unsandboxed execution. Arbitrary shell strings are never accepted: argv comes from the
  admin-reviewed connection config with only ``{python}`` and ``{report}`` placeholders.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path
from typing import Any

from pydantic import Field

from basecognition.canonical import digest
from basecognition.evidence.provider import (
    CollectionContext,
    OperationManifest,
    ProviderError,
    ProviderManifest,
)
from basecognition.models.common import (
    Completeness,
    CorrelationStatus,
    EvidenceErrorCode,
    StrictModel,
)
from basecognition.models.evidence import CorrelationInfo, EvidenceEnvelope, EvidenceRequest
from basecognition.providers.base import envelope, error_envelope, require_str

VERSION = "0.1.0"
SOURCE = "ci"
MAX_REPORT_BYTES = 5 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_SUITE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


class SuiteConfig(StrictModel):
    required_tests: list[str] = Field(default_factory=list, max_length=10000)
    repo_mirror: str | None = None
    tests_dir: str | None = None
    tests_target: str = Field(default="protected_tests", pattern=r"^[a-z][a-z0-9_]*$")
    argv: list[str] = Field(default_factory=list, max_length=64)
    timeout_s: int = Field(default=120, ge=1, le=3600)


class CIOptions(StrictModel):
    artifact_root: str | None = None
    suites: dict[str, SuiteConfig] = Field(default_factory=dict)
    isolation: str = Field(default="bwrap", pattern=r"^bwrap$")
    python: str | None = None
    fixture: bool = False


def interpreter_mounts(python: str) -> list[str]:
    """Directories the sandbox must mount read-only for `python` to start.

    Includes symlink targets: a venv interpreter often links into a managed
    Python install whose real path differs from sys.base_prefix.
    """
    paths = {sys.prefix, sys.base_prefix}
    link = Path(python).absolute()
    for _ in range(40):
        paths.add(str(link.parent.parent))
        if not link.is_symlink():
            break
        link = (link.parent / link.readlink()).absolute()
    paths |= {str(Path(p).resolve()) for p in list(paths)}
    return sorted(p for p in paths if not p.startswith("/usr"))


def sandbox_available() -> bool:
    exe = shutil.which("bwrap")
    if exe is None:
        return False
    try:
        probe = subprocess.run(  # noqa: S603 - fixed argv
            [
                exe,
                "--ro-bind",
                "/",
                "/",
                "--unshare-all",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "true",
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def parse_junit(xml_bytes: bytes, required: list[str]) -> dict[str, Any]:
    if len(xml_bytes) > MAX_REPORT_BYTES:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "test report too large")
    if b"<!DOCTYPE" in xml_bytes or b"<!ENTITY" in xml_bytes:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "DTDs/entities are not allowed")
    try:
        root = ET.fromstring(xml_bytes)  # noqa: S314 - DTD/entities rejected above
    except ET.ParseError as exc:
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "malformed JUnit XML") from exc
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    if root.tag not in ("testsuite", "testsuites"):
        raise ProviderError(EvidenceErrorCode.SCHEMA_MISMATCH, "not a JUnit report")
    props: dict[str, str] = {}
    tests: dict[str, str] = {}
    for suite in suites:
        for prop in suite.iter("property"):
            props[str(prop.get("name"))] = str(prop.get("value"))
        for case in suite.iter("testcase"):
            tid = f"{case.get('classname', '')}::{case.get('name', '')}"
            outcome = "passed"
            if case.find("failure") is not None:
                outcome = "failed"
            elif case.find("error") is not None:
                outcome = "error"
            elif case.find("skipped") is not None:
                outcome = "skipped"
            if tid in tests:
                outcome = "duplicate"
            tests[tid] = outcome
    counts = {
        k: sum(1 for v in tests.values() if v == k)
        for k in ("passed", "failed", "error", "skipped", "duplicate")
    }
    missing = sorted(t for t in required if t not in tests)
    not_passed = sorted(t for t in required if t in tests and tests[t] != "passed")
    return {
        "commit_sha": props.get("commit_sha"),
        "tests": dict(sorted(tests.items())[:5000]),
        "total": len(tests),
        **counts,
        "required_total": len(required),
        "required_missing": missing,
        "required_not_passed": not_passed,
        "required_digest": digest(sorted(required)),
    }


class CIProvider:
    def describe(self) -> ProviderManifest:
        return ProviderManifest(
            provider_id="ci",
            version=VERSION,
            source_type=SOURCE,
            description="Protected CI test reports and sandboxed protected test runs.",
            permissions=["Read access to the protected CI artifact directory"],
            limitations=[
                "Passing tests do not prove arbitrary code correctness.",
                "Local execution requires bubblewrap; without it run_protected_suite is disabled.",
            ],
            operations=[
                OperationManifest(
                    operation_id="read_test_report",
                    parameters={"sha": "hex", "suite": "string"},
                    output="test report",
                    establishes_completeness=True,
                ),
                OperationManifest(
                    operation_id="run_protected_suite",
                    parameters={"sha": "hex", "suite": "string"},
                    output="test report",
                    establishes_completeness=True,
                ),
            ],
        )

    async def collect(
        self, request: EvidenceRequest, context: CollectionContext
    ) -> EvidenceEnvelope:
        fixture = context.connection.transport is not None or bool(
            context.connection.options.get("fixture")
        )
        try:
            try:
                options = CIOptions.model_validate(context.connection.options)
            except ValueError as exc:
                raise ProviderError(
                    EvidenceErrorCode.INVALID_REQUEST,
                    "invalid CI connection options (isolation must be bwrap)",
                ) from exc
            sha = require_str(request.typed_parameters, "sha")
            suite = require_str(request.typed_parameters, "suite")
            if not _SHA_RE.match(sha) or not _SUITE_RE.match(suite):
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "invalid sha or suite")
            cfg = options.suites.get(suite)
            if cfg is None:
                raise ProviderError(
                    EvidenceErrorCode.POLICY_DENIED, f"suite {suite!r} is not configured"
                )
            if request.operation_id == "read_test_report":
                report, runner = self._read_report(options, cfg, sha, suite), "ci_artifact"
            elif request.operation_id == "run_protected_suite":
                report = await asyncio.to_thread(self._run_sandboxed, options, cfg, sha)
                runner = "local_bwrap_sandbox"
            else:
                raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "unsupported operation")
            data = {"sha": sha, "suite": suite, "runner": runner, **report}
            return envelope(
                request,
                context,
                source_type=SOURCE,
                provider_version=VERSION,
                data=data,
                source_identity=context.connection.account_identity,
                record_ids=[sha],
                completeness=Completeness.COMPLETE,
                correlation=CorrelationInfo(
                    status=CorrelationStatus.RESOURCE_BOUND,
                    method="report bound to exact commit sha",
                ),
                fixture=fixture,
            )
        except ProviderError as exc:
            return error_envelope(
                request, context, exc, source_type=SOURCE, provider_version=VERSION, fixture=fixture
            )

    # ------------------------------------------------------------------ artifacts

    def _read_report(
        self, options: CIOptions, cfg: SuiteConfig, sha: str, suite: str
    ) -> dict[str, Any]:
        if not options.artifact_root:
            raise ProviderError(EvidenceErrorCode.INVALID_REQUEST, "artifact_root not set")
        root = Path(options.artifact_root).resolve()
        path = (root / sha / f"{suite}.xml").resolve()
        if root not in path.parents:
            raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "path escapes artifact root")
        if not path.is_file():
            raise ProviderError(
                EvidenceErrorCode.NOT_FOUND,
                f"no protected report for {sha[:12]} yet",
                retriable=True,
            )
        report = parse_junit(path.read_bytes()[: MAX_REPORT_BYTES + 1], cfg.required_tests)
        if report["commit_sha"] != sha:
            raise ProviderError(
                EvidenceErrorCode.CORRELATION_UNESTABLISHED,
                "report does not declare the expected commit_sha",
            )
        return report

    # ------------------------------------------------------------------ sandboxed run

    def _run_sandboxed(self, options: CIOptions, cfg: SuiteConfig, sha: str) -> dict[str, Any]:
        if not sandbox_available():
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED,
                "local command execution is disabled: no sandbox (bwrap) "
                "available; use protected CI artifacts instead",
            )
        if not (cfg.repo_mirror and cfg.tests_dir and cfg.argv):
            raise ProviderError(
                EvidenceErrorCode.INVALID_REQUEST,
                "suite lacks repo_mirror/tests_dir/argv for local runs",
            )
        python = options.python or sys.executable
        for i, arg in enumerate(cfg.argv):
            placeholders = set(re.findall(r"\{[^}]*\}", arg))
            allowed = {"{report}"} | ({"{python}"} if i == 0 and arg == "{python}" else set())
            if not placeholders <= allowed:
                raise ProviderError(EvidenceErrorCode.POLICY_DENIED, "unknown placeholder in argv")
        argv = [python if (i == 0 and a == "{python}") else a for i, a in enumerate(cfg.argv)]
        if argv[0] != python:
            raise ProviderError(
                EvidenceErrorCode.POLICY_DENIED, "only the configured interpreter may be executed"
            )
        git = shutil.which("git")
        bwrap = shutil.which("bwrap")
        if git is None or bwrap is None:
            raise ProviderError(EvidenceErrorCode.UNAVAILABLE, "git/bwrap not found")
        mirror = str(Path(cfg.repo_mirror).resolve())
        exists = subprocess.run(  # noqa: S603 - fixed argv
            [git, "-C", mirror, "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if exists.returncode != 0:
            raise ProviderError(EvidenceErrorCode.NOT_FOUND, "commit not in trusted mirror")
        with tempfile.TemporaryDirectory(prefix="bc-run-") as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            archive = subprocess.run(  # noqa: S603 - fixed argv
                [git, "-C", mirror, "archive", "--format=tar", sha],
                capture_output=True,
                timeout=120,
                check=False,
            )
            if archive.returncode != 0:
                raise ProviderError(EvidenceErrorCode.UNAVAILABLE, "git archive failed")
            with tarfile.open(fileobj=BytesIO(archive.stdout)) as tar:
                tar.extractall(work, filter="data")
            target = work / cfg.tests_target
            if target.exists():
                shutil.rmtree(target)  # the repository can never supply protected tests
            shutil.copytree(cfg.tests_dir, target)
            report_path = "/work/.bc_report.xml"
            argv = [a.replace("{report}", report_path) for a in argv]
            cmd = [
                bwrap,
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--clearenv",
                "--setenv",
                "PATH",
                "/usr/bin:/bin",
                "--setenv",
                "HOME",
                "/work",
                "--setenv",
                "PYTHONDONTWRITEBYTECODE",
                "1",
                "--ro-bind",
                "/usr",
                "/usr",
                "--ro-bind-try",
                "/lib",
                "/lib",
                "--ro-bind-try",
                "/lib64",
                "/lib64",
                "--ro-bind-try",
                "/bin",
                "/bin",
                "--ro-bind-try",
                "/etc/alternatives",
                "/etc/alternatives",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--tmpfs",
                "/tmp",  # noqa: S108 - fresh tmpfs inside the sandbox
                "--bind",
                str(work),
                "/work",
                "--chdir",
                "/work",
            ]
            for prefix in interpreter_mounts(python):
                cmd += ["--ro-bind", prefix, prefix]
            try:
                proc = subprocess.run(  # noqa: S603 - fixed argv, sandboxed
                    [*cmd, *argv], capture_output=True, timeout=cfg.timeout_s, check=False
                )
            except subprocess.TimeoutExpired as exc:
                raise ProviderError(EvidenceErrorCode.TIMEOUT, "protected suite timed out") from exc
            host_report = work / ".bc_report.xml"
            if not host_report.is_file():
                raise ProviderError(
                    EvidenceErrorCode.UNAVAILABLE,
                    f"suite produced no report (exit {proc.returncode})",
                )
            report = parse_junit(host_report.read_bytes(), cfg.required_tests)
        report["commit_sha"] = sha
        report["exit_code"] = proc.returncode
        report["output_tail"] = proc.stdout[-MAX_OUTPUT_BYTES:].decode("utf-8", "replace")[-2000:]
        return report
