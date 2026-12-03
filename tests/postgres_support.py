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


class PostgresTestServer:
    """Creates and drops databases on the server, one connection to its admin database."""

    def __init__(self, admin: str) -> None:
        self.admin = admin
        # Opened as a store would, so only the seam knows the driver.
        self._admin = ForemanStore(admin)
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
            self._run(f'CREATE DATABASE "{name}"')
        return name, address_of(self.admin, name)

    def drop(self, name: str) -> None:
        self._run(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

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
