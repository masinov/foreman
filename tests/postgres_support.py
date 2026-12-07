"""A Postgres for the store tests: one database per test, made from a template.

The server is the developer's own (``docker run``, rootless Docker works; see
``docs/TESTING.md``) or CI's service, named by ``FOREMAN_TEST_POSTGRES_URL``, an
address of its maintenance database with the right to create databases. It is
never a server anything else uses. A test never touches the databases of
another: each one is created from a template that holds the migrated schema and
dropped when the test ends.

Without the variable the Postgres cases are skipped, with the reason. In CI
``FOREMAN_REQUIRE_POSTGRES=1`` turns a missing or unreachable server into a
failure: a skipped case there would be a case nobody runs.

Only the store's own seam opens Postgres (nothing here imports psycopg).
"""

from __future__ import annotations

import hashlib
import os
import uuid
from urllib.parse import urlsplit, urlunsplit

from foreman.store import ForemanStore

ADMIN_URL_ENV = "FOREMAN_TEST_POSTGRES_URL"
REQUIRE_ENV = "FOREMAN_REQUIRE_POSTGRES"

SKIP_REASON = (
    f"no Postgres for the tests: set {ADMIN_URL_ENV} to the address of a throwaway "
    "server (docs/TESTING.md, \"The Postgres cases\")"
)


def required() -> bool:
    return os.environ.get(REQUIRE_ENV, "").strip().lower() in ("1", "true", "yes")


def admin_address() -> str | None:
    return (os.environ.get(ADMIN_URL_ENV) or "").strip() or None


def address_of(admin: str, database: str) -> str:
    parts = urlsplit(admin)
    return urlunsplit((parts.scheme, parts.netloc, "/" + database, parts.query, parts.fragment))


def login_address(admin: str, role: str, password: str, database: str | None = None) -> str:
    """``admin``'s server (a host and port, or a socket in ``?host=``) as ``role``, on ``database``."""

    parts = urlsplit(admin)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{role}:{password}@{host}" + (f":{parts.port}" if parts.port else "")
    path = "/" + database if database is not None else parts.path
    return urlunsplit((parts.scheme, netloc, path, parts.query, parts.fragment))


def with_options(address: str, options: str) -> str:
    """``address`` with more query options, after the ones it has (a socket's ``host``)."""

    return f"{address}{'&' if urlsplit(address).query else '?'}{options}"


_BYTE_ORDER_DATABASE = "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"


class PostgresTestServer:
    """Creates and drops databases on the server, one connection to its admin database."""

    def __init__(self, admin: str) -> None:
        self.admin = admin
        # Opened as a store would, so only the seam knows the driver.
        self._admin = ForemanStore(admin)
        self._logins: dict[str, list[str]] = {}
        self.template = f"foreman_tpl_{uuid.uuid4().hex[:12]}"

    def _run(self, sql: str) -> None:
        self._admin._connection.execute(sql)

    def create_template(self) -> None:
        """A database at the current schema, which each test's database is copied from."""

        # Byte order, as SQLite sorts text: a locale's rules would order ids differently
        # (docs/guide/moving-the-store-to-postgres.md). Copies of the template keep it.
        self._run(
            f'CREATE DATABASE "{self.template}" TEMPLATE template0 '
            "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"
        )
        with ForemanStore(address_of(self.admin, self.template)) as store:
            store.initialize()

    def new_database(self, *, migrated: bool) -> tuple[str, str]:
        """A database of this test's own: (name, address). Empty unless ``migrated``."""

        name = f"foreman_test_{uuid.uuid4().hex[:12]}"
        if migrated:
            self._run(f'CREATE DATABASE "{name}" TEMPLATE "{self.template}"')
        else:
            self._run(f'CREATE DATABASE "{name}" TEMPLATE template0 {_BYTE_ORDER_DATABASE}')
        return name, address_of(self.admin, name)

    def new_database_with_collation(self, collation: str) -> tuple[str, str]:
        """An empty database sorting by ``collation``, for the test that it is refused."""

        name = f"foreman_test_{uuid.uuid4().hex[:12]}"
        self._run(
            f'CREATE DATABASE "{name}" TEMPLATE template0 ENCODING \'UTF8\' '
            f"LC_COLLATE '{collation}' LC_CTYPE '{collation}'"
        )
        return name, address_of(self.admin, name)

    def is_superuser(self) -> bool:
        """Whether the server's login may make roles and end other roles' sessions (a review step's own login may not)."""

        row = self._admin._connection.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        return bool(row and row[0])

    def can_create_roles(self) -> bool:
        """Whether the server's login may make roles: a superuser, or a login with CREATEROLE."""

        row = self._admin._connection.execute(
            "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        return bool(row and row[0])

    def new_login(self, database: str) -> tuple[str, str]:
        """A login of its own on ``database``: (address, its password).

        A password that occurs nowhere else (random per call): a test that
        looks for it in an output cannot match a database's or a user's name.
        The role is a superuser of this throwaway server, so the commands
        under test may create roles; it is dropped with the database.
        """

        role = f"leak_{uuid.uuid4().hex[:10]}"
        password = f"Pw{uuid.uuid4().hex}"
        self._run(f"CREATE ROLE \"{role}\" LOGIN SUPERUSER PASSWORD '{password}'")
        self._logins.setdefault(database, []).append(role)
        return login_address(self.admin, role, password, database), password

    def drop(self, name: str) -> None:
        self._run(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        for role in self._logins.pop(name, []):
            self._run(f'DROP ROLE IF EXISTS "{role}"')

    def close(self) -> None:
        try:
            self.drop(self.template)
        finally:
            self._admin.close()


def connect_server() -> PostgresTestServer | None:
    """The server, or None when there is none to use; raises where CI requires one."""

    admin = admin_address()
    if admin is None:
        if required():
            raise RuntimeError(f"{REQUIRE_ENV} is set but {ADMIN_URL_ENV} is not")
        return None
    try:
        server = PostgresTestServer(admin)
        server.create_template()
    except Exception as exc:
        if required():
            raise
        raise _Unreachable(f"{ADMIN_URL_ENV} is set but the server did not answer: {exc}") from exc
    return server


class _Unreachable(Exception):
    pass


# --- A store opened on a path opens a database of its own ---
#
# The suite names its databases by paths: the stores the tests open on a
# path, in this process and in the ``foreman`` commands the tests start, open a
# Postgres database instead: one for each distinct path, named from the path so
# that every process that opens the same path opens the same database. It is
# created empty, as a new file is, and dropped when the test that made it ends
# (one made before a test began, by a class's or a module's set-up, lives until
# the pytest session ends). A suite's worth of them held at once took 20 GB.

SESSION_ENV = "FOREMAN_TEST_REDIRECT_SESSION"
REDIRECT_PREFIX = "ftr_"


def database_name_for(path: str, session: str) -> str:
    digest = hashlib.sha1(os.path.realpath(path).encode()).hexdigest()[:16]
    return f"{REDIRECT_PREFIX}{session}_{digest}"


class PathRedirect:
    """Opens (creating it when new) the Postgres database a path stands for."""

    def __init__(self, admin: str, session: str) -> None:
        self.admin = admin
        self.session = session
        self._admin: ForemanStore | None = None
        self._known: set[str] = set()

    def _connection(self):
        if self._admin is None:
            self._admin = ForemanStore(self.admin)
        return self._admin._connection

    def address_for(self, path: str) -> str:
        name = database_name_for(path, self.session)
        if name not in self._known:
            connection = self._connection()
            row = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
            ).fetchone()
            if row is None:
                try:
                    connection.execute(
                        f'CREATE DATABASE "{name}" TEMPLATE template0 '
                        "ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"
                    )
                except Exception:  # noqa: BLE001 - another process made it first
                    pass
            self._known.add(name)
        return address_of(self.admin, name)

    def names(self) -> set[str]:
        """The databases of this session that exist now, whichever process made them."""

        rows = self._connection().execute(
            "SELECT datname FROM pg_database WHERE datname LIKE %s",
            (f"{REDIRECT_PREFIX}{self.session}_%",),
        ).fetchall()
        return {row["datname"] for row in rows}

    def drop_except(self, keep: set[str]) -> None:
        """Drop this session's databases that are not in ``keep``: the ones a test made."""

        connection = self._connection()
        for name in self.names() - keep:
            connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            self._known.discard(name)

    def drop_all(self) -> None:
        self.drop_except(set())
        if self._admin is not None:
            self._admin.close()
            self._admin = None


def install_path_redirect(redirect: PathRedirect):
    """Make ``StoreBase(path)`` open the path's database; returns the function that undoes it."""

    from foreman.store.base import StoreBase
    from foreman.store.addresses import is_database_address

    original = StoreBase.__init__

    def opened_on_postgres(self, db_path, *args, **kwargs):
        text = str(db_path)
        if not is_database_address(text):
            if text == ":memory:":
                # Never shared: a database of its own, named once.
                text = f"memory-{uuid.uuid4().hex}"
            db_path = redirect.address_for(text)
        original(self, db_path, *args, **kwargs)

    StoreBase.__init__ = opened_on_postgres  # type: ignore[method-assign]

    def undo() -> None:
        StoreBase.__init__ = original  # type: ignore[method-assign]

    return undo


def install_no_server(reason: str):
    """Without a server, a test that opens a store on a path is skipped, with the reason."""

    import pytest

    from foreman.store.base import StoreBase
    from foreman.store.addresses import is_database_address

    original = StoreBase.__init__

    def skipped(self, db_path, *args, **kwargs):
        if not is_database_address(str(db_path)):
            pytest.skip(reason)
        original(self, db_path, *args, **kwargs)

    StoreBase.__init__ = skipped  # type: ignore[method-assign]

    def undo() -> None:
        StoreBase.__init__ = original  # type: ignore[method-assign]

    return undo


def install_from_environment() -> None:
    """Called in a command the suite started: redirect as the suite does, from its environment."""

    admin, session = admin_address(), os.environ.get(SESSION_ENV)
    if not admin or not session:
        return
    install_path_redirect(PathRedirect(admin, session))
