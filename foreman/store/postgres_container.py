"""A Postgres in a container Foreman starts, for the tests an agent's step runs.

The owner's decision (2026-12-03, ``docs/directions/central-server-and-workers.md``):
use Docker for Postgres for the time being. So the Postgres a developer's or a
reviewer's step tests against is a container of Foreman's own, never a server
named in the configuration and never the server Foreman's database is on. This
module is the service: start it (or find it running), make a login or a
database with a login of its own in it, hand out its address, drop them.

How it is reached. A review's commands run with no network of their own
(Claude Code's Linux sandbox unshares it), so ``127.0.0.1`` is the sandbox's own
loopback and a published port would not be reached. A unix socket is a file: the
container's socket directory is a directory of the host, and a process that can
read it connects through it. The server has no TCP listener at all.

Who may connect. The directory sits in ``<state dir>`` (``0700``, the operator's
own); the socket's own directory is open inside it, so only a process given that
path reaches the server. Inside, the superuser ``postgres`` connects without a
password (the operator's path), and every other role needs its scram password: a
login made here sees only what it owns, and a database made here refuses every
other role (``REVOKE CONNECT ... FROM PUBLIC``).

Docker's rootless mode and Podman are both used as they are: the socket
directory is mounted at the server's own, and the server's data lives in a volume
of the container, gone with it.
"""

from __future__ import annotations

import fcntl
import os
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from ..domain.errors import ForemanError

#: The oldest version Foreman supports (docs/TESTING.md).
IMAGE = "postgres:13-alpine"
CONTAINER_NAME = "foreman-test-postgres"
#: Where the image's server puts its socket.
_SOCKET_IN_CONTAINER = "/var/run/postgresql"

#: Replaces the image's ``pg_hba.conf`` once the cluster exists (the image runs
#: this folder's scripts during its first start): the superuser by the socket's
#: own directory, every other role by password.
_HBA_SCRIPT = """#!/bin/sh
cat > "$PGDATA/pg_hba.conf" <<HBA
local all postgres trust
local all all scram-sha-256
HBA
"""


class PostgresContainerError(ForemanError):
    """The container cannot be started or used: no runtime, no image, a server that does not answer."""


def default_state_dir() -> Path:
    """``$XDG_STATE_HOME/foreman/postgres``, else ``~/.local/state/foreman/postgres``."""

    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "foreman" / "postgres"


def container_runtime(which: Callable[[str], str | None] = shutil.which) -> str:
    """``docker`` or ``podman``, whichever this machine has (Docker first)."""

    for program in ("docker", "podman"):
        if which(program):
            return program
    raise PostgresContainerError(
        "Foreman starts a Postgres in a container for the tests of an agent's step, and this "
        "machine has neither docker nor podman. Install one (rootless Docker works) or turn "
        "the setting `agent_test_postgres` off."
    )


@dataclass(frozen=True)
class ContainerLogin:
    """A role (and, when one was made, its database) in the container, and how to reach it."""

    role: str
    #: ``postgresql://role:password@/database?host=<socket directory>``. Carries a password.
    address: str
    database: str


class PostgresContainer:
    """One container per machine: started on first use, found running after that."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        name: str = CONTAINER_NAME,
        image: str = IMAGE,
        runtime: str | None = None,
        start_timeout_seconds: float = 90.0,
    ) -> None:
        self.state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
        self.name = name
        self.image = image
        self._runtime = runtime
        self.start_timeout_seconds = start_timeout_seconds

    # --- where it is ---

    @property
    def socket_dir(self) -> Path:
        """The host directory the server's socket is in: a step that connects reads it."""

        return self.state_dir / "socket"

    @property
    def runtime(self) -> str:
        if self._runtime is None:
            self._runtime = container_runtime()
        return self._runtime

    def address_of(self, role: str, database: str, password: str | None = None) -> str:
        login = quote(role, safe="") + (f":{quote(password, safe='')}" if password else "")
        return f"postgresql://{login}@/{quote(database, safe='')}?host={quote(str(self.socket_dir), safe='/')}"

    @property
    def admin_address(self) -> str:
        """The superuser's address; no password, because only the socket's directory reaches it."""

        return self.address_of("postgres", "postgres")

    # --- running it ---

    def ensure_running(self) -> None:
        """Start the container, or find it running; return when the server answers."""

        self._prepare_directories()
        with self._lock():
            state = self._state()
            if state == "running":
                pass
            elif state == "stopped":
                self._docker("start", self.name)
            else:
                self._create()
        self._wait_until_it_answers()

    def stop(self, *, forget_socket: bool = False) -> None:
        """Remove the container and its data (the next ``ensure_running`` makes a new one).

        The socket's directory belongs to the container's user while it lives
        (a subordinate id under rootless Docker), so the operator cannot empty it;
        ``forget_socket`` has a throwaway container of the same image do it.
        """

        self._docker("rm", "-f", "-v", self.name, check=False)
        if forget_socket and self.socket_dir.exists():
            self._docker(
                "run", "--rm", "-v", f"{self.socket_dir}:/forget", "--entrypoint", "sh", self.image,
                "-c", "rm -rf /forget/.s.* /forget/*", check=False,
            )

    def _prepare_directories(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.chmod(0o700)
        self.socket_dir.mkdir(exist_ok=True)
        # The server inside may run as another user (rootless Docker maps the
        # image's user to a subordinate id): it needs to write its socket here.
        # Only the state directory, which is the operator's alone, leads to it.
        try:
            self.socket_dir.chmod(0o777)
        except PermissionError:
            # The image's own start-up made the directory its user's: already open.
            pass
        init = self.state_dir / "init"
        init.mkdir(exist_ok=True)
        script = init / "10-hba.sh"
        if not script.exists() or script.read_text(encoding="utf-8") != _HBA_SCRIPT:
            script.write_text(_HBA_SCRIPT, encoding="utf-8")
        script.chmod(0o755)

    def _lock(self):
        class _Lock:
            def __init__(self, path: Path) -> None:
                self.path = path

            def __enter__(self):
                self.handle = open(self.path, "a+")
                fcntl.flock(self.handle, fcntl.LOCK_EX)

            def __exit__(self, *_: object) -> None:
                fcntl.flock(self.handle, fcntl.LOCK_UN)
                self.handle.close()

        return _Lock(self.state_dir / "lock")

    def _state(self) -> str:
        result = self._docker(
            "inspect", "-f", "{{.State.Running}}", self.name, check=False
        )
        if result.returncode != 0:
            return "missing"
        return "running" if result.stdout.strip() == "true" else "stopped"

    def _create(self) -> None:
        self._docker(
            "run", "-d", "--name", self.name,
            "--label", "foreman.test-postgres=1",
            "-v", f"{self.socket_dir}:{_SOCKET_IN_CONTAINER}",
            "-v", f"{self.state_dir / 'init'}:/docker-entrypoint-initdb.d:ro",
            # Trust is for the image's own set-up; the script above narrows it to
            # the superuser on the socket, and there is no TCP listener.
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e", "POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8",
            self.image,
            "postgres",
            "-c", "listen_addresses=",
            "-c", "unix_socket_permissions=0777",
            "-c", "password_encryption=scram-sha-256",
            "-c", "fsync=off",
            "-c", "max_connections=200",
        )

    def _wait_until_it_answers(self) -> None:
        import psycopg

        deadline = time.monotonic() + self.start_timeout_seconds
        last = ""
        while time.monotonic() < deadline:
            # The image starts a temporary server to set the cluster up, stops it,
            # and starts the real one: only after this line is it the real one.
            logs = self._docker("logs", self.name, check=False)
            ready = "init process complete" in (logs.stdout + logs.stderr) or (
                "Skipping initialization" in (logs.stdout + logs.stderr)
            )
            if ready:
                try:
                    with psycopg.connect(self.admin_address, autocommit=True, connect_timeout=3) as connection:
                        connection.execute("SELECT 1")
                    return
                except psycopg.Error as exc:
                    last = str(exc)
            time.sleep(0.5)
        raise PostgresContainerError(
            f"The Postgres container {self.name!r} did not answer within "
            f"{self.start_timeout_seconds:.0f} s ({last or 'still starting'}). "
            f"`{self.runtime} logs {self.name}` says why."
        )

    def _docker(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                [self.runtime, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PostgresContainerError(f"`{self.runtime} {args[0]}` failed: {exc}") from exc
        if check and result.returncode != 0:
            raise PostgresContainerError(
                f"`{self.runtime} {args[0]}` failed: {(result.stderr or result.stdout).strip()}"
            )
        return result

    # --- logins and databases ---

    def create_login(self, label: str, *, create_databases: bool = False) -> ContainerLogin:
        """A role of its own with a password, able to connect to ``postgres`` (and make databases).

        What a step's tests use: the Postgres cases create a database each from
        the maintenance database, and the role owns them, so it drops them.
        """

        role = _unique_name("fm", label)
        password = secrets.token_urlsafe(24)
        self._admin_sql(
            f"CREATE ROLE {_ident(role)} LOGIN NOSUPERUSER NOCREATEROLE "
            f"{'CREATEDB' if create_databases else 'NOCREATEDB'} PASSWORD {{password}}",
            password=password,
        )
        return ContainerLogin(role, self.address_of(role, "postgres", password), "postgres")

    def create_database(self, label: str) -> ContainerLogin:
        """A database and the role that owns it; no other role may connect to it."""

        role = _unique_name("fm", label)
        password = secrets.token_urlsafe(24)
        self._admin_sql(
            f"CREATE ROLE {_ident(role)} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {{password}}",
            password=password,
        )
        self._admin_sql(
            f"CREATE DATABASE {_ident(role)} OWNER {_ident(role)} TEMPLATE template0 "
            "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"
        )
        self._admin_sql(f"REVOKE ALL ON DATABASE {_ident(role)} FROM PUBLIC")
        self._admin_sql(f"GRANT ALL ON DATABASE {_ident(role)} TO {_ident(role)}")
        return ContainerLogin(role, self.address_of(role, role, password), role)

    def drop(self, login: ContainerLogin | str) -> None:
        """Drop the role and every database it owns, after ending the connections to them."""

        import psycopg

        role = login.role if isinstance(login, ContainerLogin) else login
        with psycopg.connect(self.admin_address, autocommit=True) as connection:
            owned = connection.execute(
                "SELECT d.datname FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba "
                "WHERE r.rolname = %s",
                (role,),
            ).fetchall()
            for (name,) in owned:
                connection.execute(f"DROP DATABASE IF EXISTS {_ident(name)} WITH (FORCE)")
            connection.execute(f"DROP ROLE IF EXISTS {_ident(role)}")

    def _admin_sql(self, statement: str, **literals: str) -> None:
        import psycopg
        from psycopg import sql

        composed = sql.SQL(statement.replace("{password}", "{}")).format(
            *[sql.Literal(value) for value in literals.values()]
        ) if literals else sql.SQL(statement)
        try:
            with psycopg.connect(self.admin_address, autocommit=True) as connection:
                connection.execute(composed)
        except psycopg.OperationalError as exc:
            raise PostgresContainerError(f"The Postgres container does not answer: {exc}") from exc


def _unique_name(prefix: str, label: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in label.lower())[:24].strip("_")
    return f"{prefix}_{cleaned}_{secrets.token_hex(4)}" if cleaned else f"{prefix}_{secrets.token_hex(6)}"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
