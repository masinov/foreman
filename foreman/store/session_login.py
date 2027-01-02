"""A login for one agent session, scoped to what the session may do.

The address the dashboard and the engine open holds the server's own login: it
can create databases and roles. A session that runs a model with a shell (the
manager's, ADR-0022) is never given it. On Postgres ``make_session_login``
makes a role for that session alone: no right to create databases or roles, no
right to change the schema (it owns nothing), no right to the tables that hold
credentials, and the rights to read and write rows. Writing rows is needed:
the manager's CLI proves a proposal by applying its operations in a
transaction it rolls back (``foreman proposal create``), so it cannot be given
``proposals`` alone. What the session may change is held by the CLI
(``MANAGER_SESSION_COMMANDS``); the role's own limit is that it is no more
than that, and ends with the session. ``drop`` removes the role. A server that will not make one gives ``None``: the
session then has no database, and nothing falls back to the server's login.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass

from .addresses import address_for_database, handed_out_address, is_database_address

logger = logging.getLogger(__name__)

#: Tables a session login does not read: the API tokens, and people with their
#: password hashes, sessions and one-time links.
UNREADABLE_TABLES: tuple[str, ...] = ("api_tokens", "people", "sessions", "password_links", "personal_tokens", "device_codes", "workers", "worker_steps", "worker_step_events")
#: Tables it reads and never changes: the engine's leases (and so its fencing),
#: where notifications go, and the registry of resources (ADR-0051 decision 9),
#: changed only by a person. ``foreman engine status`` and ``foreman notify``
#: show them to a manager. And what it was put in charge of, what it decided
#: under that and what its turns cost: its own limits are never its to write.
#: And what CI said of the default branch, which is read from the forge alone.
READ_ONLY_TABLES: tuple[str, ...] = (
    "leases",
    "notification_destinations",
    "notification_deliveries",
    "resources",
    "project_resources",
    "mandates",
    "mandate_decisions",
    "manager_turn_costs",
    "ci_commits",
    "ci_readings",
    "forge_allowances",
    "forge_requests",
)


#: How long a session role may log in. A session ends long before; a role past
#: this that is still there was left by a crash, and the next session login sweeps it.
SESSION_ROLE_LIFETIME_HOURS = 12


def session_role_prefix(database: str) -> str:
    """The start of the names of the session roles made for ``database``.

    A server may hold several installs' databases, and the sweep must drop
    only what this install made: the database's name, hashed, is in each name.
    """

    tag = hashlib.sha256(database.encode("utf-8")).hexdigest()[:8]
    return f"foreman_session_{tag}_"


def _current_database(connection) -> str:
    return connection.execute("SELECT current_database()").fetchone()[0]


def _drop_role(admin_address: str, role: str) -> None:
    """Remove ``role`` and what it owns or was granted in every database. Raises on failure.

    ``DROP ROLE`` fails while the role owns an object or holds a grant in any
    database of the server, so ``DROP OWNED`` runs in each one first (a role
    that planted a table in another database is cleaned there too).
    """

    from .postgres import PostgresConnection

    quoted = role.replace('"', '""')
    admin = PostgresConnection(admin_address)
    try:
        if admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is None:
            return
        # A login that has CREATEROLE and is no superuser may drop a role only
        # as a member of it (``DROP OWNED`` asks for it): it made the role, so
        # it joins it. A superuser needs no membership, and a refusal here is
        # not the end: the drop then says what it cannot do.
        try:
            admin.execute(f'GRANT "{quoted}" TO CURRENT_USER')
            admin.commit()
        except Exception:  # noqa: BLE001
            admin.rollback()
        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", (role,))
        # The databases where the role owns something or was granted something:
        # the ones ``DROP ROLE`` would refuse over (``pg_shdepend``), and no others.
        databases = [
            row[0]
            for row in admin.execute(
                "SELECT DISTINCT d.datname FROM pg_shdepend s JOIN pg_database d ON d.oid = s.dbid "
                "JOIN pg_roles r ON r.oid = s.refobjid WHERE r.rolname = %s AND s.dbid <> 0 AND d.datallowconn",
                (role,),
            ).fetchall()
        ]
        for database in databases:
            try:
                connection = PostgresConnection(address_for_database(admin_address, database))
            except Exception:
                # A database dropped since the list was read has nothing of the role's.
                still = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,)).fetchone()
                if still is None:
                    continue
                raise
            try:
                connection.execute(f'DROP OWNED BY "{quoted}"')
                connection.commit()
            finally:
                connection.close()
        admin.execute(f'DROP ROLE IF EXISTS "{quoted}"')
        admin.commit()
    finally:
        admin.close()


def sweep_session_roles(admin_address: str) -> int:
    """Drop the session roles whose time is past, left by a session that did not end cleanly.

    Only roles of this database's install (``session_role_prefix``) and past
    their ``VALID UNTIL``: another manager's live session, and another
    install's roles, are never touched. Returns how many were removed; a failure is logged, not hidden.
    """

    from .postgres import PostgresConnection

    try:
        admin = PostgresConnection(admin_address)
        try:
            prefix = session_role_prefix(_current_database(admin))
            roles = [
                row[0]
                for row in admin.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname LIKE %s "
                    "AND rolvaliduntil IS NOT NULL AND rolvaliduntil < now()",
                    (prefix.replace("_", "\\_") + "%",),
                ).fetchall()
            ]
        finally:
            admin.close()
    except Exception as exc:  # noqa: BLE001
        logger.error("could not look for left-over session roles: %s", type(exc).__name__)
        return 0
    removed = 0
    for role in roles:
        try:
            _drop_role(admin_address, role)
            removed += 1
        except Exception as exc:  # noqa: BLE001
            logger.error("could not drop left-over session role %s: %s", role, type(exc).__name__)
    return removed


@dataclass
class SessionLogin:
    """A login that was made, its address, and how to remove it."""

    #: A ``postgresql://`` address that uses the session's own role.
    location: str
    _admin: str
    _role: str

    def drop(self) -> bool:
        """Remove the role and everything it owns. Never raises: a session's end is not worth failing over.

        A role that cannot be dropped is logged as an error (it keeps a login
        until its ``VALID UNTIL``, and the next session login sweeps it) and ``False``
        is returned.
        """

        try:
            _drop_role(self._admin, self._role)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "could not drop session role %s: %s; it expires within %s hours and the next session login sweeps it",
                self._role,
                type(exc).__name__,
                SESSION_ROLE_LIFETIME_HOURS,
            )
            return False
        return True


def make_session_login(address: str | None) -> SessionLogin | None:
    """A scoped login on the database ``address`` names, or ``None``."""

    if not address or not is_database_address(address):
        return None
    from .postgres import PostgresConnection

    password = secrets.token_hex(24)
    expires = (datetime.now(timezone.utc) + timedelta(hours=SESSION_ROLE_LIFETIME_HOURS)).strftime(
        "%Y-%m-%d %H:%M:%S+00"
    )
    login = None
    admin = None
    try:
        sweep_session_roles(address)
        admin = PostgresConnection(address)
        current = _current_database(admin)
        database = current.replace('"', '""')
        role = f"{session_role_prefix(current)}{secrets.token_hex(6)}"
        login = SessionLogin(handed_out_address(address, role, password), address, role)
        # The role and its password are hex made here: safe to write into the statements.
        admin.execute(
            f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}' "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
            f"VALID UNTIL '{expires}'"
        )
        # No object planted where the engine's own login would find it (a
        # function in ``public`` that shadows a built-in): nobody creates in
        # this database's ``public`` schema but its owner. Other databases'
        # grants are not changed; what the role makes there is dropped with it.
        admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        admin.execute(f'ALTER ROLE "{role}" SET search_path = public')
        admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO "{role}"')
        admin.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        admin.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
        for table in UNREADABLE_TABLES:
            admin.execute(f'REVOKE ALL ON TABLE "{table}" FROM "{role}"')
        for table in READ_ONLY_TABLES:
            admin.execute(f'REVOKE INSERT, UPDATE, DELETE ON TABLE "{table}" FROM "{role}"')
        # Sequences (event numbering) it may use.
        admin.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
        # The REVOKE above is a silent no-op for a login that does not own
        # ``public`` (before Postgres 15 it belongs to ``postgres``): the role
        # could then plant objects. Such a role is not given out.
        can_create = admin.execute(
            "SELECT has_schema_privilege(%s, 'public', 'CREATE')", (role,)
        ).fetchone()[0]
        if can_create:
            raise PermissionError(
                "the session role could create objects in schema public: as its owner, "
                "run REVOKE CREATE ON SCHEMA public FROM PUBLIC in this database"
            )
    except PermissionError as exc:
        # Our own refusal: its words hold no secret, and they say what to change.
        logger.warning("could not make a session login: %s", exc)
        if login is not None:
            login.drop()
        return None
    except Exception as exc:  # noqa: BLE001 - no CREATEROLE, or no server: no login
        logger.warning("could not make a session login: %s", type(exc).__name__)
        if login is not None:
            login.drop()
        return None
    finally:
        if admin is not None:
            admin.close()
    return login


def session_database(location: str | None) -> tuple[str | None, SessionLogin | None]:
    """The database a session is given, and the login to ``drop`` when it ends.

    A file is given as it is (``(path, None)``). A database that holds the
    server's login is never given as it is: the session gets a scoped login,
    or, when none can be made, no database (``(None, None)``).
    """

    if not location or not is_database_address(location):
        return location, None
    login = make_session_login(location)
    return (login.location if login else None), login


def lacks_session_database(location: str | None, session_location: str | None) -> bool:
    """Whether a session on a database server was left with no database of its own.

    ``location`` is the store's; ``session_location`` what ``session_database``
    gave. A server that would not make a login gives a Postgres session none,
    and the session must be told so, not left to find some other database.
    """

    return bool(location) and is_database_address(location) and session_location is None
