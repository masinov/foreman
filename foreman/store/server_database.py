"""A server's database: Foreman's own Postgres in a container, or a server a person runs.

``foreman db setup`` (ADR-0047 §2: nobody sets up Postgres by hand) takes one of
two ways, and either way the operator writes no SQL:

- **Foreman's own container** (``ServerContainer``): Docker (rootless works) or
  Podman runs ``postgres`` with the data in a named volume, so a restart, a removal
  of the container and a new image of the same major version keep it. It has no
  network: Foreman reaches it through a unix socket in its state directory, which
  is the operator's alone. Foreman connects as a login of its own, ``foreman``, that
  owns the database ``foreman`` (sorted by bytes, as the store needs) and is not a
  superuser. It may make roles, for a manager session's scoped login, and from
  Postgres 16 it reaches only the roles it made. The superuser's password is in the
  state directory and is used only to set the login up.
- **An existing Postgres** (``check_existing``): a database and a role made for
  Foreman. The role must own the database and must not be a superuser; the
  database must sort by bytes. A role that may not make roles still works, but a
  manager session then gets no database (``NO_SESSION_LOGIN`` says what to grant).

Then the store migrates the database (``ForemanStore.initialize``).
"""

from __future__ import annotations

import hashlib
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from .postgres_container import PostgresContainer, PostgresContainerError

#: The login Foreman connects as, and the database it owns, in its own container.
FOREMAN_ROLE = "foreman"
FOREMAN_DATABASE = "foreman"
SERVER_CONTAINER_PREFIX = "foreman-postgres"


def server_state_dir() -> Path:
    """``$XDG_STATE_HOME/foreman/server``, else ``~/.local/state/foreman/server``."""

    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "foreman" / "server"


class ServerContainer(PostgresContainer):
    """Foreman's own Postgres for a server: its data outlives the container."""

    LABEL = "foreman.server-postgres=1"

    def __init__(self, *, state_dir: Path | None = None, **options) -> None:
        state = Path(state_dir) if state_dir is not None else server_state_dir()
        digest = hashlib.sha1(str(state.resolve()).encode()).hexdigest()[:10]
        options.setdefault("name", f"{SERVER_CONTAINER_PREFIX}-{digest}")
        super().__init__(state_dir=state, **options)

    def is_listening(self) -> bool:
        """Whether a server listens on the socket (a removed container leaves the file behind)."""

        import socket

        path = self.socket_dir / ".s.PGSQL.5432"
        if not path.exists():
            return False
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(2)
        try:
            probe.connect(str(path))
        except OSError:
            return False
        finally:
            probe.close()
        return True

    @property
    def volume(self) -> str:
        """The named volume the data is in: it is not removed with the container."""

        return f"{self.name}-data"

    def _run_options(self) -> tuple[str, ...]:
        return (
            "-v", f"{self.volume}:/var/lib/postgresql/data",
            # Back after the machine or the container runtime restarts (a rootless
            # runtime starts at boot only for a user with lingering on).
            "--restart", "unless-stopped",
        )

    def _server_settings(self) -> tuple[str, ...]:
        # A server's data is kept: fsync stays on.
        return ()

    def stop(self, *, forget_socket: bool = False) -> None:
        """Remove the container and keep the data: the next ``ensure_running`` makes it again on the volume."""

        self._docker("rm", "-f", self.name, check=False)

    def release(self) -> None:  # pragma: no cover - a guard
        raise PostgresContainerError("A server's database is never released with a step's: use `remove`.")

    def remove(self) -> None:
        """Remove the container, its data and its state directory. Nothing of the database is left."""

        import shutil

        self._docker("rm", "-f", "-v", self.name, check=False)
        self._docker("volume", "rm", "-f", self.volume, check=False)
        shutil.rmtree(self.state_dir, ignore_errors=True)

    def image_of_container(self) -> str | None:
        """The image id the container runs, or ``None`` when there is no container."""

        found = self._docker("inspect", "-f", "{{.Image}}", self.name, check=False)
        if found.returncode != 0:
            return None
        return found.stdout.strip() or None

    def image_id(self) -> str | None:
        found = self._docker("image", "inspect", "-f", "{{.Id}}", self.image, check=False)
        if found.returncode != 0:
            return None
        return found.stdout.strip() or None

    def upgrade(self) -> bool:
        """Run the container on the image Foreman names now, keeping the data; whether it changed.

        Only within one major version: Postgres's data directory does not move to
        another major version by itself (``pg_upgrade``).
        """

        current, wanted = self.image_of_container(), self.image_id()
        if wanted is None:
            raise PostgresContainerError(
                f"The image {self.image} is not on this machine: `{self.runtime} pull {self.image}` first."
            )
        if current == wanted:
            return False
        self.stop()
        self.ensure_running()
        return True

    def foreman_address(self) -> str:
        """Make (or find) Foreman's login and database; its address, with the password."""

        from psycopg import sql

        password_file = self.state_dir / "foreman-password"
        if not password_file.exists():
            descriptor = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(24))
        password = password_file.read_text(encoding="utf-8").strip()
        role = sql.Identifier(FOREMAN_ROLE)
        with self.admin_connection() as connection:
            exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (FOREMAN_ROLE,)).fetchone()
            verb = "ALTER" if exists else "CREATE"
            connection.execute(
                sql.SQL(
                    verb + " ROLE {} LOGIN NOSUPERUSER CREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(role, sql.Literal(password))
            )
            # It acts as the roles it makes (a manager session's login), and as no other.
            connection.execute(sql.SQL("ALTER ROLE {} SET createrole_self_grant = 'set, inherit'").format(role))
            if not connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (FOREMAN_DATABASE,)).fetchone():
                connection.execute(
                    sql.SQL(
                        "CREATE DATABASE {} OWNER {} TEMPLATE template0 ENCODING 'UTF8' "
                        "LC_COLLATE 'C' LC_CTYPE 'C'"
                    ).format(sql.Identifier(FOREMAN_DATABASE), role)
                )
                connection.execute(
                    sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(FOREMAN_DATABASE))
                )
        return self.address_of(FOREMAN_ROLE, FOREMAN_DATABASE, password)


@dataclass
class ExistingServerCheck:
    """What ``check_existing`` found: refusals stop the setup, notes do not."""

    refusals: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    server_version: str = ""


def check_existing(address: str) -> ExistingServerCheck:
    """Whether the database ``address`` names is one Foreman may be set up on.

    Raises ``ExistingServerError`` when it cannot be reached at all; otherwise
    says what is wrong.
    """

    import psycopg

    found = ExistingServerCheck()
    try:
        connection = psycopg.connect(address, autocommit=True, connect_timeout=10)
    except psycopg.Error as exc:
        raise ExistingServerError(f"The database could not be reached: {_first_line(exc)}") from exc
    with connection:
        found.server_version = connection.execute("SHOW server_version").fetchone()[0]
        superuser, createrole, user = connection.execute(
            "SELECT rolsuper, rolcreaterole, rolname FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        database, owner, collate, ctype = connection.execute(
            "SELECT d.datname, pg_get_userbyid(d.datdba), d.datcollate, d.datctype "
            "FROM pg_database d WHERE d.datname = current_database()"
        ).fetchone()
        major = connection.info.server_version // 10000
    if superuser:
        found.refusals.append(
            f"The role {user!r} is a superuser. Foreman needs a role of its own that is not one: "
            f"CREATE ROLE foreman LOGIN CREATEROLE PASSWORD '...'; then give it the database."
        )
    if owner != user:
        found.refusals.append(
            f"The database {database!r} belongs to {owner!r}, not to {user!r}. Foreman's role owns its "
            f"database: ALTER DATABASE \"{database}\" OWNER TO \"{user}\" (as its owner or a superuser)."
        )
    if collate not in ("C", "POSIX") or ctype not in ("C", "POSIX"):
        found.refusals.append(
            f"The database sorts text by {collate!r}; Foreman's sorts by bytes. Create it with "
            f"CREATE DATABASE \"{database}\" OWNER \"{user}\" TEMPLATE template0 ENCODING 'UTF8' "
            "LC_COLLATE 'C' LC_CTYPE 'C'."
        )
    if major < 13:
        found.refusals.append(f"The server is Postgres {found.server_version}; Foreman needs 13 or later.")
    if not createrole:
        found.notes.append(
            f"The role {user!r} may not make roles (CREATEROLE), so a manager session will get no "
            "database. ALTER ROLE ... CREATEROLE gives it one."
        )
    elif major < 16:
        found.notes.append(
            f"Postgres {found.server_version}: before 16 a role that may make roles may also give itself "
            "most of the server's predefined roles. Postgres 16 or later keeps it to the roles it made."
        )
    return found


class ExistingServerError(PostgresContainerError):
    """The existing server named cannot be reached."""


def _first_line(exc: BaseException) -> str:
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]
