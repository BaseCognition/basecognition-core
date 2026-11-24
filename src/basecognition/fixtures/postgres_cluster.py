"""Ephemeral local PostgreSQL cluster for offline tests and demos.

Uses the locally installed PostgreSQL server binaries (``initdb``/``pg_ctl``), a private unix
socket directory and trust auth for a throwaway superuser. Never used against a real database.
Commands are fixed argv lists (no shell). When running as root, the server runs as the
``postgres`` OS user via ``runuser`` because PostgreSQL refuses to run as root.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

CANDIDATE_BIN_DIRS = [
    os.environ.get("BASECOGNITION_PG_BIN", ""),
    "/usr/lib/postgresql/17/bin",
    "/usr/lib/postgresql/16/bin",
    "/usr/lib/postgresql/15/bin",
    "/usr/local/pgsql/bin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
]


class PostgresUnavailable(RuntimeError):
    pass


def find_bin_dir() -> Path | None:
    for d in CANDIDATE_BIN_DIRS:
        if d and (Path(d) / "initdb").exists() and (Path(d) / "pg_ctl").exists():
            return Path(d)
    found = shutil.which("initdb")
    return Path(found).parent if found else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class EphemeralPostgres:
    def __init__(self, user: str = "bc") -> None:
        self.user = user
        self.bin_dir = find_bin_dir()
        if self.bin_dir is None:
            raise PostgresUnavailable("PostgreSQL server binaries (initdb/pg_ctl) not found")
        self.root = Path(tempfile.mkdtemp(prefix="bc-pg-"))
        self.root.chmod(0o755)
        self.data = self.root / "data"
        self.port = _free_port()
        self._as_postgres = os.geteuid() == 0
        self.started = False

    def _run(self, *argv: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        cmd = list(argv)
        if self._as_postgres:
            cmd = ["runuser", "-u", "postgres", "--", *cmd]
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd, check=False, capture_output=True, text=True, timeout=timeout, cwd="/"
        )

    @property
    def dsn(self) -> str:
        return f"host={self.root} port={self.port} user={self.user} dbname=postgres"

    def start(self) -> EphemeralPostgres:
        assert self.bin_dir is not None
        if self._as_postgres:
            shutil.chown(self.root, user="postgres")
        res = self._run(
            str(self.bin_dir / "initdb"),
            "-D",
            str(self.data),
            "-A",
            "trust",
            "-U",
            self.user,
            "--no-instructions",
        )
        if res.returncode != 0:
            raise PostgresUnavailable(f"initdb failed: {res.stderr[-500:]}")
        opts = f"-p {self.port} -k {self.root} -c listen_addresses='' -c fsync=off"
        res = self._run(
            str(self.bin_dir / "pg_ctl"),
            "-D",
            str(self.data),
            "-o",
            opts,
            "-l",
            str(self.root / "server.log"),
            "-w",
            "start",
        )
        if res.returncode != 0:
            raise PostgresUnavailable(f"pg_ctl start failed: {res.stderr[-500:]}")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            ready = self._run(
                str(self.bin_dir / "pg_isready"),
                "-h",
                str(self.root),
                "-p",
                str(self.port),
                timeout=5,
            )
            if ready.returncode == 0:
                self.started = True
                return self
            time.sleep(0.2)
        raise PostgresUnavailable("server did not become ready")

    def stop(self) -> None:
        if self.started and self.bin_dir is not None:
            self._run(str(self.bin_dir / "pg_ctl"), "-D", str(self.data), "-m", "fast", "stop")
            self.started = False
        with contextlib.suppress(OSError):
            shutil.rmtree(self.root)

    def __enter__(self) -> EphemeralPostgres:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
