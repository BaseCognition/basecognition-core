"""Sandboxed command execution properties (bubblewrap). Skipped when no sandbox exists."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from basecognition.evidence.provider import ProviderError
from basecognition.providers.generic.command import CIOptions, parse_junit, sandbox_available

needs_sandbox = pytest.mark.skipif(not sandbox_available(), reason="bubblewrap unavailable")


def _run_in_sandbox(tmp_path: Path, code: str) -> subprocess.CompletedProcess[str]:
    """Run a python snippet with the same bwrap profile the provider uses."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "probe.py").write_text(code)
    cmd = [
        shutil.which("bwrap"),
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
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(work),
        "/work",
        "--chdir",
        "/work",
    ]
    for prefix in sorted({sys.prefix, sys.base_prefix}):
        if not prefix.startswith("/usr"):
            cmd += ["--ro-bind", prefix, prefix]
    return subprocess.run(
        [*cmd, sys.executable, "probe.py"], capture_output=True, text=True, timeout=60, check=False
    )


@needs_sandbox
def test_no_network_inside_sandbox(tmp_path: Path) -> None:
    r = _run_in_sandbox(
        tmp_path,
        (
            "import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 443), timeout=2)\n"
            "    print('NET')\n"
            "except OSError:\n"
            "    print('NONET')\n"
        ),
    )
    assert "NONET" in r.stdout


@needs_sandbox
def test_host_secrets_and_project_files_not_visible(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    r = _run_in_sandbox(
        tmp_path,
        "import os, sys\n"
        "print(sorted(os.environ))\n"
        "e = os.path.exists\n"
        f"print(e('/root'), e('/etc/shadow'), e({str(repo / 'pyproject.toml')!r}),"
        f" e({str(repo / '.git')!r}))\n",
    )
    assert "TOKEN" not in r.stdout and "KEY" not in r.stdout and "PROXY" not in r.stdout
    # Only the interpreter prefix is bind-mounted (read-only); project files and home are not.
    assert "False False False False" in r.stdout, r.stdout


@needs_sandbox
def test_system_is_read_only(tmp_path: Path) -> None:
    r = _run_in_sandbox(
        tmp_path,
        (
            "try:\n"
            "    open('/usr/bc_probe', 'w')\n"
            "    print('WROTE')\n"
            "except OSError:\n"
            "    print('RO')\n"
        ),
    )
    assert "RO" in r.stdout


def test_isolation_none_is_refused() -> None:
    with pytest.raises(ValueError):
        CIOptions.model_validate({"isolation": "none"})


def test_junit_rejects_entities() -> None:
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><testsuite>&a;</testsuite>'
    with pytest.raises(ProviderError):
        parse_junit(bomb, [])


def test_junit_duplicate_tests_flagged() -> None:
    xml = (
        b'<testsuite><testcase classname="a" name="t"/><testcase classname="a" name="t"/>'
        b"</testsuite>"
    )
    report = parse_junit(xml, ["a::t"])
    assert report["duplicate"] == 1 and report["required_not_passed"] == ["a::t"]
