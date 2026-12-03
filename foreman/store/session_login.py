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

import logging
import re
import secrets
from dataclasses import dataclass
from urllib.parse import quote

from .dialect import is_database_address

logger = logging.getLogger(__name__)

_PASSWORD_OPTION = re.compile(r"(?i)([?&])password=[^&]*&?")

#: Tables a session login does not read: the dashboard's API tokens.
UNREADABLE_TABLES: tuple[str, ...] = ("api_tokens",)
#: Tables it reads and never changes: the engine's leases (and so its fencing)
#: and where notifications go. ``foreman engine status`` and ``foreman notify``
#: show them to a manager.
READ_ONLY_TABLES: tuple[str, ...] = ("leases", "notification_destinations", "notification_deliveries")


@dataclass
class SessionLogin:
    """A login that was made, its address, and how to remove it."""

    #: A ``postgresql://`` address that uses the session's own role.
    location: str
    _admin: str
    _role: str

    def drop(self) -> None:
        """Remove the role. Never raises: a session's end is not worth failing over."""

        from .postgres import PostgresConnection

        try:
            admin = PostgresConnection(self._admin)
        except Exception:  # noqa: BLE001 - the server is gone; its roles with it
            return
        try:
            admin.execute(f'DROP OWNED BY "{self._role}"')
            admin.execute(f'DROP ROLE IF EXISTS "{self._role}"')
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not drop session role %s: %s", self._role, type(exc).__name__)
        finally:
            admin.close()


def _address_with_login(address: str, user: str, password: str) -> str:
    """``address`` with its login replaced by ``user:password``; its other options are kept."""

    scheme, _, rest = address.strip().partition("://")
    # The userinfo is everything up to the last ``@`` (see ``redacted_address``).
    rest = rest[rest.rfind("@") + 1 :]
    # A ``password=`` option would override the session's own.
    rest = _PASSWORD_OPTION.sub(lambda m: m.group(1), rest).rstrip("?&")
    return f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}@{rest}"


def make_session_login(address: str | None) -> SessionLogin | None:
    """A scoped login on the database ``address`` names, or ``None``."""

    if not address or not is_database_address(address):
        return None
    from .postgres import PostgresConnection

    role = f"foreman_session_{secrets.token_hex(6)}"
    password = secrets.token_hex(24)
    login = SessionLogin(_address_with_login(address, role, password), address, role)
    admin = None
    try:
        admin = PostgresConnection(address)
        database = admin.execute("SELECT current_database()").fetchone()[0].replace('"', '""')
        # The role and its password are hex made here: safe to write into the statements.
        admin.execute(
            f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}' "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"
        )
        admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO "{role}"')
        admin.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        admin.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
        for table in UNREADABLE_TABLES:
            admin.execute(f'REVOKE ALL ON TABLE "{table}" FROM "{role}"')
        for table in READ_ONLY_TABLES:
            admin.execute(f'REVOKE INSERT, UPDATE, DELETE ON TABLE "{table}" FROM "{role}"')
        # Sequences (event numbering) it may use.
        admin.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
    except Exception as exc:  # noqa: BLE001 - no CREATEROLE, or no server: no login
        logger.warning("could not make a session login: %s", type(exc).__name__)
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
