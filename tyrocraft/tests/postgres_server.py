"""A PostgreSQL server of its own for the tests, in a temporary folder."""

import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

PASSWORD = "p@ss/w%rd"


def _programs() -> Optional[Path]:
    """The folder with ``initdb`` and ``pg_ctl``, of the newest version there is."""
    if found := shutil.which("pg_ctl"):
        return Path(found).resolve().parent
    versions = sorted(Path("/usr/lib/postgresql").glob("*/bin/pg_ctl"))
    return versions[-1].parent if versions else None


class Server:
    """The server, listening on every address of this machine, with TLS."""

    def __init__(self, folder: Path, programs: Path) -> None:
        self.programs, self.data = programs, folder / "data"
        # The server doesn't run as root
        self.as_user: Dict[str, Any] = {"user": "postgres"} if os.geteuid() == 0 else {}
        if self.as_user:
            shutil.chown(folder, "postgres")
        folder.chmod(0o755)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self._run(
            "initdb", "-D", self.data, "-U", "tyro", "-A", "trust", "-E", "UTF8",
            "--locale=C.UTF-8", "--no-sync",
        )  # fmt: skip
        key = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=db"]
        files = ["-keyout", self.data / "server.key", "-out", self.data / "server.crt"]
        subprocess.run([*key, *files], check=True, capture_output=True, cwd=folder, **self.as_user)
        (self.data / "server.key").chmod(0o600)
        with (self.data / "postgresql.conf").open("a") as conf:
            conf.write(
                f"port = {self.port}\nlisten_addresses = '*'\nssl = on\nfsync = off\n"
                f"unix_socket_directories = '{folder}'\n"
            )
        (self.data / "pg_hba.conf").write_text(
            "local all all trust\nhost all all all scram-sha-256\n"
        )
        self.start()
        import psycopg

        with psycopg.connect(
            host=str(folder), port=self.port, user="tyro", dbname="postgres"
        ) as connection:
            connection.execute(f"ALTER ROLE tyro PASSWORD '{PASSWORD}'")

    def _run(self, program: str, *arguments: Any) -> None:
        command: List[Any] = [self.programs / program, *arguments]
        subprocess.run(
            command,
            check=True,
            stdout=subprocess.DEVNULL,
            cwd=self.data.parent,
            **self.as_user,
        )

    def start(self) -> None:
        self._run("pg_ctl", "-D", self.data, "-w", "-l", self.data.parent / "log", "start")

    def stop(self) -> None:
        """At once, as when the machine fails."""
        self._run("pg_ctl", "-D", self.data, "-w", "-m", "immediate", "stop")

    def location(self, schema: str, host: str = "127.0.0.1", more: str = "") -> str:
        return f"postgresql://tyro@{host}:{self.port}/postgres?schema={schema}{more}"


def serve() -> Iterator[Server]:
    """Start a server, or skip the tests; those that must run set ``REQUIRE_POSTGRES``."""
    programs = _programs()
    if programs is None:
        if os.environ.get("REQUIRE_POSTGRES"):
            pytest.fail("no PostgreSQL server is installed")
        pytest.skip("needs a PostgreSQL server (apt install postgresql)")
    with tempfile.TemporaryDirectory(prefix="tyro-pg-", ignore_cleanup_errors=True) as folder:
        server = Server(Path(folder), programs)
        try:
            yield server
        finally:
            server.stop()
