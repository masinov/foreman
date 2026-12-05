"""A Postgres in a container Foreman starts, for the tests an agent's step runs.

The owner's decision (2026-12-03, ``docs/directions/central-server-and-workers.md``):
use Docker for Postgres for the time being. So the Postgres a developer's or a
reviewer's step tests against is a container of Foreman's own, never a server
named in the configuration and never the server Foreman's database is on. This
module is the service: start a container (or find it running), make a login or
a database with a login of its own in it, hand out its address, drop them, and
remove the container.

**One container for each step** (``PostgresContainer.private``). A step runs
code nobody has read, and what it can reach in the server is the whole server's
to it, so a step's server holds nothing but its own: another step's databases and
a review's copy of the records of another project are in another container, whose
socket the step is never given. A container starts in a few seconds; it is removed
when the step ends, and one that an engine that died left behind is removed when
the next starts (``sweep_stale``). A single shared container is also what the
class is (``PostgresContainer(state_dir=...)``), for a user that wants one.

**How it is reached.** A review's commands run with no network of their own
(Claude Code's Linux sandbox unshares it), so ``127.0.0.1`` is the sandbox's own
loopback and a published port would not be reached. A unix socket is a file: the
container's socket directory is a directory of the host, and a process that can
read it connects through it. The container has **no network at all**
(``--network none``): nothing in it reaches the machine's other addresses (the
dashboard), and nothing reaches it but by the socket.

**Who may connect, and as whom.** Every role needs its scram password: there is no
``trust`` for anyone. The superuser's password is Foreman's alone, in a file of
the container's state directory (``0600``) that is never in the socket directory,
the only directory a step is given. A step's login is not a superuser: it owns a
database of its own (the one its address names) and may create databases, and
``PUBLIC`` may connect to none of the others, nor create in ``public`` of
``template1`` or ``postgres``. A step's test login (``create_login`` with
``create_databases``) may also make roles and end the connections of the roles it
made (``CREATEROLE``, ``pg_signal_backend``), because the cases it tests do (a
manager turn makes a session login; a test database is dropped ``WITH (FORCE)``).
From Postgres 16 a ``CREATEROLE`` role administers only the roles it made, and
``pg_signal_backend`` never reaches a superuser's connection, so the image is 16 or
later. What no login can do: run a program, read a file, or reach another role's
data.

Docker's rootless mode and Podman are both used as they are: the socket directory
is mounted at the server's own, and the server's data lives in a volume of the
container, gone with it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

try:
    import fcntl
except ImportError:  # Windows: a worker's machine, which never starts this container.
    fcntl = None  # type: ignore[assignment]

from ..domain.errors import ForemanError

logger = logging.getLogger(__name__)

#: Foreman's own containers. Not the oldest version Foreman supports (13, docs/TESTING.md,
#: which CI's service tests): 16 or later, where a ``CREATEROLE`` login reaches only the roles
#: it made and cannot grant itself a predefined role such as ``pg_execute_server_program``.
IMAGE = "postgres:17-alpine"
CONTAINER_NAME = "foreman-test-postgres"
#: Where the image's server puts its socket.
_SOCKET_IN_CONTAINER = "/var/run/postgresql"
#: What the operating system allows of a unix socket's path, ``sun_path``, less its end.
SOCKET_PATH_LIMIT = 107

#: Run once, as the image's first start sets the cluster up: the superuser gets
#: its password and ``pg_hba.conf`` has no ``trust`` (the image's own start-up
#: uses it until now); nobody may connect to ``postgres`` or ``template1`` but the
#: superuser, nor create in their ``public`` schema.
_INIT_SCRIPT = """#!/bin/sh
set -e
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres <<SQL
SET password_encryption = 'scram-sha-256';
ALTER ROLE postgres PASSWORD '${FOREMAN_ADMIN_PASSWORD}';
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
\\connect template1
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
cat > "$PGDATA/pg_hba.conf" <<HBA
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


def container_name_for(state_dir: Path) -> str:
    """The container of a state directory: named from it, so one directory has one container.

    The socket the container makes is in the state directory; a name that did not
    follow it (a fixed one, with ``$HOME`` or ``$XDG_STATE_HOME`` another) would
    find another user's container running and wait for a socket that is not there.
    """

    digest = hashlib.sha1(str(Path(state_dir).resolve()).encode()).hexdigest()[:10]
    return f"{CONTAINER_NAME}-{digest}"


@dataclass(frozen=True)
class ContainerLogin:
    """A role and the database it owns in the container, and how to reach them."""

    role: str
    #: ``postgresql://role:password@/database?host=<socket directory>``. Carries a password.
    address: str
    database: str


class PostgresContainer:
    """A container: started on first use, found running after that."""

    #: The directory of the private containers' state (the superuser's password), in the default state directory.
    PRIVATE_DIRECTORY = "s"
    #: Where a private container's socket is: apart from its state, so the directory a step is
    #: allowed to read is never beside the state of the others (see ``socket_dir``).
    PRIVATE_SOCKETS = "sockets"

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        name: str | None = None,
        image: str = IMAGE,
        runtime: str | None = None,
        start_timeout_seconds: float = 90.0,
    ) -> None:
        self.state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
        self.name = name or container_name_for(self.state_dir)
        self.image = image
        self._runtime = runtime
        self.start_timeout_seconds = start_timeout_seconds
        self._alive: Any = None
        self._private = False

    @classmethod
    def private(cls, *, base: Path | None = None, **options: Any) -> "PostgresContainer":
        """A container of its own, in a new directory under ``base``: for one step."""

        root = Path(base) if base is not None else default_state_dir()
        made = cls(state_dir=root / cls.PRIVATE_DIRECTORY / secrets.token_hex(4), **options)
        made._private = True
        return made

    @property
    def is_private(self) -> bool:
        """Whether it is one step's own, removed by whoever made it when the step ends."""

        return self._private

    # --- where it is ---

    @property
    def socket_dir(self) -> Path:
        """The host directory the server's socket is in: a step that connects reads it.

        A private container's is not under its state directory: a review sandbox's
        Read rules are listed when the step starts, one entry at a time along the
        path to what it may read, so a directory another step makes later beside
        the allowed one is not refused. Beside ``s/<token>`` that would be another
        step's password file; beside ``sockets/<token>`` it is a socket that needs a
        password. ``s`` itself holds nothing a step may read, so one rule closes it whole.
        """

        if self._private:
            return self.state_dir.parent.parent / self.PRIVATE_SOCKETS / self.state_dir.name
        return self.state_dir / "socket"

    @property
    def runtime(self) -> str:
        if self._runtime is None:
            self._runtime = container_runtime()
        return self._runtime

    def address_of(self, role: str, database: str, password: str | None = None) -> str:
        login = quote(role, safe="") + (f":{quote(password, safe='')}" if password else "")
        return f"postgresql://{login}@/{quote(database, safe='')}?host={quote(str(self.socket_dir), safe='/')}"

    def _check_socket_path(self) -> None:
        path = self.socket_dir / ".s.PGSQL.5432"
        if len(os.fsencode(str(path))) > SOCKET_PATH_LIMIT:
            raise PostgresContainerError(
                f"The socket's path is {len(os.fsencode(str(path)))} bytes, and a unix socket's path may "
                f"be {SOCKET_PATH_LIMIT} at most: {path}. Set XDG_STATE_HOME to a shorter directory."
            )

    # --- the superuser, which only Foreman is. ---

    def _admin_password(self) -> str:
        return (self.state_dir / "admin-password").read_text(encoding="utf-8").strip()

    def admin_connection(self):
        """A connection as the superuser, for Foreman's own work; never given to a step."""

        import psycopg

        try:
            return psycopg.connect(
                self.address_of("postgres", "postgres"), password=self._admin_password(),
                autocommit=True, connect_timeout=5,
            )
        except (OSError, psycopg.Error) as exc:
            raise PostgresContainerError(f"The Postgres container does not answer: {exc}") from exc

    # --- running it ---

    def ensure_running(self) -> None:
        """Start the container, or find it running; return when the server answers."""

        self._check_socket_path()
        if self._private:
            self.hold()
        self._prepare_directories()
        with self._lock():
            state = self._state()
            if state == "running":
                started = False
            elif state == "stopped":
                self._docker("start", self.name)
                started = True
            else:
                self._create()
                started = False
        self._wait_until_it_answers()
        if started:
            # Nothing can have been using a container that was stopped: what it holds is left over.
            self.sweep()

    def hold(self) -> None:
        """Say the container is in use: a lock that is let go when this process ends, however it ends.

        ``sweep_stale`` takes the lock of every directory it finds and removes it. One
        found between this opening the file and locking it is removed under us, so the
        lock is only ours when it was taken on the file that is still there.
        """

        if self._alive is not None:
            return
        for _ in range(20):
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            handle = open(self.state_dir / "alive", "a+")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                current = os.stat(self.state_dir / "alive")
            except OSError:
                # Locked by a sweep (it is removing the directory), or removed since.
                handle.close()
                time.sleep(0.05)
                continue
            if os.fstat(handle.fileno()).st_ino != current.st_ino:
                handle.close()
                continue
            self._alive = handle
            return
        raise PostgresContainerError(f"The state directory {self.state_dir} could not be held: it keeps being removed.")

    def release(self) -> None:
        """The step is done: remove the container, its data and its directory.

        With no container runtime on the machine nothing was ever started: there is
        nothing to remove, and no error for it. A container that could not be removed
        keeps its directory (so ``sweep_stale`` finds it) and the error is raised.
        """

        try:
            try:
                runtime: str | None = self.runtime
            except PostgresContainerError:
                runtime = None
            if runtime is not None:
                self.stop(forget_socket=True)
        except BaseException:
            if self._alive is not None:
                self._alive.close()
                self._alive = None
            raise
        if self._alive is not None:
            self._alive.close()
            self._alive = None
        shutil.rmtree(self.state_dir, ignore_errors=True)
        if self._private:
            shutil.rmtree(self.socket_dir, ignore_errors=True)

    def stop(self, *, forget_socket: bool = False) -> None:
        """Remove the container and its data (the next ``ensure_running`` makes a new one).

        The socket's directory belongs to the container's user while it lives
        (a subordinate id under rootless Docker), so the operator cannot empty it;
        ``forget_socket`` has a throwaway container of the same image do it.
        """

        self._docker("rm", "-f", "-v", self.name, check=False)
        if forget_socket and self.socket_dir.exists():
            self._docker(
                "run", "--rm", "--network", "none", "-v", f"{self.socket_dir}:/forget",
                "--entrypoint", "sh", self.image, "-c", "rm -rf /forget/.s.* /forget/*", check=False,
            )

    def _prepare_directories(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.chmod(0o700)
        self.socket_dir.mkdir(parents=True, exist_ok=True)
        if self._private:
            # Only the operator reaches the directory of sockets, as the state directory is theirs alone.
            self.socket_dir.parent.chmod(0o700)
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
        script = init / "10-secure.sh"
        if not script.exists() or script.read_text(encoding="utf-8") != _INIT_SCRIPT:
            script.write_text(_INIT_SCRIPT, encoding="utf-8")
        script.chmod(0o755)
        password = self.state_dir / "admin-password"
        if not password.exists():
            descriptor = os.open(password, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(24))
        environment = self.state_dir / "environment"
        descriptor = os.open(environment, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            # In a file, not an argument: ``ps`` shows a command's arguments.
            handle.write(f"FOREMAN_ADMIN_PASSWORD={self._admin_password()}\n")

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

    #: What marks a container as one of the tests' (a server's is marked otherwise).
    LABEL = "foreman.test-postgres=1"

    def _run_options(self) -> tuple[str, ...]:
        """What a kind of container adds to ``run``: a volume for data that outlives it, a restart policy."""

        return ()

    def _server_settings(self) -> tuple[str, ...]:
        """The server's ``-c`` settings beyond those every container has."""

        # A test's data is thrown away: nothing is worth waiting for the disk.
        return ("-c", "fsync=off")

    def _create(self) -> None:
        self._docker(
            "run", "-d", "--name", self.name,
            "--label", self.LABEL,
            *self._run_options(),
            # Nothing in it reaches the machine's addresses, and nothing reaches it but the socket.
            "--network", "none",
            "--security-opt", "no-new-privileges",
            "--cap-drop", "ALL",
            # Docker's 64 MB is too little for a server under a parallel suite's load.
            "--shm-size", "256m",
            *(f"--cap-add={name}" for name in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")),
            "-v", f"{self.socket_dir}:{_SOCKET_IN_CONTAINER}",
            "-v", f"{self.state_dir / 'init'}:/docker-entrypoint-initdb.d:ro",
            "--env-file", str(self.state_dir / "environment"),
            # Trust is the image's own for its first start; the script above takes it out
            # before the server that is kept starts.
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e", "POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8",
            self.image,
            "postgres",
            "-c", "listen_addresses=",
            "-c", "unix_socket_permissions=0777",
            "-c", "password_encryption=scram-sha-256",
            "-c", "max_connections=200",
            *self._server_settings(),
        )

    def _wait_until_it_answers(self) -> None:
        import psycopg

        deadline = time.monotonic() + self.start_timeout_seconds
        last = ""
        while time.monotonic() < deadline:
            # The image starts a temporary server to set the cluster up, stops it,
            # and starts the real one: only after this line is it the real one.
            logs = self._docker("logs", self.name, check=False)
            text = logs.stdout + logs.stderr
            if "init process complete" in text or "Skipping initialization" in text:
                try:
                    with self.admin_connection() as connection:
                        connection.execute("SELECT 1")
                    return
                except (PostgresContainerError, psycopg.Error) as exc:
                    last = str(exc)
            time.sleep(0.5)
        raise PostgresContainerError(
            f"The Postgres container {self.name!r} did not answer within "
            f"{self.start_timeout_seconds:.0f} s ({last or 'still starting'}). Its socket should be in "
            f"{self.socket_dir}. `{self.runtime} logs {self.name}` says why."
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
        """A role of its own with a password, owning a database of its own (its address names it).

        What a step's tests use, with ``create_databases``: the Postgres cases
        make a database each from the one its address names, and the role owns
        them; they make session logins (``CREATEROLE``) and drop a database whose
        connections are still open (``pg_signal_backend``). It is not a superuser
        and connects to no other database.
        """

        return self._make(label, create_databases=create_databases)

    def create_database(self, label: str) -> ContainerLogin:
        """A database and the role that owns it; no other role may connect to it."""

        return self._make(label, create_databases=False)

    def _make(self, label: str, *, create_databases: bool) -> ContainerLogin:
        from psycopg import sql

        import psycopg

        role = _unique_name("fm", label)
        password = secrets.token_urlsafe(24)
        name = sql.Identifier(role)
        try:
            with self.admin_connection() as connection:
                connection.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN NOSUPERUSER NOREPLICATION NOBYPASSRLS "
                        + ("CREATEDB CREATEROLE" if create_databases else "NOCREATEDB NOCREATEROLE")
                        + " PASSWORD {}"
                    ).format(name, sql.Literal(password))
                )
                if create_databases:
                    connection.execute(sql.SQL("GRANT pg_signal_backend TO {}").format(name))
                    # As before Postgres 16: it may act as the roles it makes (give them
                    # what it owns, drop what they own), and as no other.
                    connection.execute(
                        sql.SQL("ALTER ROLE {} SET createrole_self_grant = 'set, inherit'").format(name)
                    )
                connection.execute(
                    sql.SQL(
                        "CREATE DATABASE {} OWNER {} TEMPLATE template0 ENCODING 'UTF8' "
                        "LC_COLLATE 'C' LC_CTYPE 'C'"
                    ).format(name, name)
                )
                connection.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(name))
        except psycopg.Error as exc:
            # A role made before the failure keeps its password: take it back out.
            try:
                self.drop(role)
            except PostgresContainerError as left:
                logger.warning("the login %s was left behind: %s", role, left)
            raise PostgresContainerError(f"The login {role!r} could not be made: {exc}") from exc
        return ContainerLogin(role, self.address_of(role, role, password), role)

    def drop(self, login: ContainerLogin | str) -> None:
        """Drop the role and every database it owns, after ending the connections to them.

        Raises if the role cannot be dropped: a role left behind keeps its password.
        """

        import psycopg
        from psycopg import sql

        role = login.role if isinstance(login, ContainerLogin) else login
        try:
            with self.admin_connection() as connection:
                owned = connection.execute(
                    "SELECT d.datname FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba "
                    "WHERE r.rolname = %s",
                    (role,),
                ).fetchall()
                for (name,) in owned:
                    connection.execute(
                        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
                    )
                # What it owns or was granted in the database the superuser is in.
                if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                    connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                    connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
        except psycopg.Error as exc:
            raise PostgresContainerError(f"The role {role!r} could not be dropped: {exc}") from exc

    def sweep(self) -> int:
        """Drop every login a Foreman that died left (roles ``fm_*``) and what they own; the count."""

        with self.admin_connection() as connection:
            left = [
                row[0] for row in connection.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname LIKE 'fm\\_%'"
                ).fetchall()
            ]
        for role in left:
            self.drop(role)
        return len(left)


def sweep_stale(base: Path | None = None, *, runtime: str | None = None) -> int:
    """Remove the private containers of steps whose engine is gone; the count.

    A running private container holds a lock (``PostgresContainer.hold``) that its
    process's end lets go of, however it ends; a directory whose lock can be taken
    belonged to a process that died.
    """

    root = (Path(base) if base is not None else default_state_dir()) / PostgresContainer.PRIVATE_DIRECTORY
    if not root.is_dir():
        return 0
    removed = 0
    for state in sorted(root.iterdir()):
        alive = state / "alive"
        if not state.is_dir() or not alive.exists():
            continue
        with open(alive, "a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue
            stale = PostgresContainer(state_dir=state, runtime=runtime)
            stale._private = True  # its socket directory is the private one's
            stale.release()
            removed += 1
    return removed


def _unique_name(prefix: str, label: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in label.lower())[:24].strip("_")
    return f"{prefix}_{cleaned}_{secrets.token_hex(4)}" if cleaned else f"{prefix}_{secrets.token_hex(6)}"
