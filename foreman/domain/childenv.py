"""The environment of a process Foreman starts that is not Foreman itself.

The engine, the dashboard and ``foreman serve`` hold the database's location
in their environment: a Postgres address with the server's password. A child that runs a model, the branch's tests, a git hook or
``npm`` is not given it, whatever the variable is called (FOR-F60).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable, Mapping
from typing import Any

from .on_a_copy import git_on_a_copy, on_a_copy

#: A variable that names the database a ``foreman`` command opens.
DATABASE_ENV = "FOREMAN_DB"
#: A ``postgresql://`` address: the database the store opens.
DATABASE_URL_ENV = "FOREMAN_DATABASE_URL"
#: What the dashboard's reload mode hands its worker: the same location.
DASHBOARD_DATABASE_ENV = "FOREMAN_DASHBOARD_DB_PATH"
#: Every variable that holds the database's location.
DATABASE_ENV_NAMES: tuple[str, ...] = (DATABASE_ENV, DATABASE_URL_ENV, DASHBOARD_DATABASE_ENV)

#: Set in the environment of every agent's step (``runner.env.agent_environment``)
#: and of what runs code an agent wrote: the project's tests (``engine.commands``),
#: the ``worktree_setup_command`` (``repo.worktrees``) and git with its hooks
#: (``run_clean``). A ``foreman`` command run there then knows it, whatever directory
#: it runs in.
AGENT_STEP_ENV = "FOREMAN_AGENT_STEP"

#: The addresses of the databases this process opened: registered by the store's
#: seam. A value that holds one of them, or equals one's password, is the
#: server's login, whatever the variable is called. (A project's own
#: ``DATABASE_URL`` for the code it builds is another address and is not touched.)
_OPENED_ADDRESSES: set[str] = set()
#: The passwords of those addresses (given by the store, which reads addresses).
_OPENED_SECRETS: set[str] = set()
#: A password shorter than this is not looked for inside any value (``USER=foreman``
#: with the password ``foreman`` would drop the user's name); it is looked for
#: only in a value that is written like an address or a connection string.
_SUBSTRING_MIN_LENGTH = 8
#: libpq's own variables that name a password, or the file or service that holds one.
LIBPQ_SECRET_ENV_NAMES: tuple[str, ...] = ("PGPASSWORD", "PGPASSFILE", "PGSERVICE", "PGSERVICEFILE")


def register_database_address(address: str, secrets: "Iterable[str]" = ()) -> None:
    """Remember an address this process opened, and its passwords, for ``without_database_env``."""

    address = address.strip()
    if address:
        _OPENED_ADDRESSES.add(address)
    _OPENED_SECRETS.update(secret for secret in secrets if len(secret) >= 4)


def _known_addresses(*environments: Mapping[str, str]) -> set[str]:
    known = set(_OPENED_ADDRESSES)
    for environ in (*environments, os.environ):
        for name in DATABASE_ENV_NAMES:
            value = (environ.get(name) or "").strip()
            if value and "://" in value:
                known.add(value)
    return known


def _looks_like_a_connection(value: str) -> bool:
    lowered = value.lower()
    return "://" in value or "password" in lowered or "@" in value


def _holds(value: str, known: set[str]) -> bool:
    """Whether ``value`` has an opened address or a password in it, in any spelling."""

    if any(address in value for address in known):
        return True
    for secret in _OPENED_SECRETS:
        if secret not in value:
            continue
        if len(secret) >= _SUBSTRING_MIN_LENGTH or _looks_like_a_connection(value):
            return True
    return False


#: The names of the variables that hold a credential of the server's own, which a
#: project's settings name: its token for the forge (``ci_token_env``).
_SERVER_SECRET_NAMES: set[str] = set()


def keep_from_children(name: str) -> None:
    """Keep the variable ``name`` from every process that runs an agent's code from here on.

    Named by a project's settings, so it is noted wherever those are read
    (``settings_of``). A project that passes the same variable to its agents
    (``agent_env_passthrough``) still does.
    """

    if name:
        _SERVER_SECRET_NAMES.add(name)


def in_agent_step(environ: Mapping[str, str] | None = None) -> bool:
    """Whether an agent's step, or something else that runs an agent's code, started this process."""

    return bool(((os.environ if environ is None else environ).get(AGENT_STEP_ENV) or "").strip())


def refuses_database_variable(name: str) -> bool:
    """Whether ``name`` is one of the variables that holds the database's location."""

    return name in DATABASE_ENV_NAMES or name.upper() in LIBPQ_SECRET_ENV_NAMES


def holds_database_address(value: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether ``value`` holds an address this process opened (or its password), under any name."""

    return _holds(value, _known_addresses(environ or {}))


def without_database_env(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` without the database's location, for a process that runs an agent's code.

    Dropped by name (``FOREMAN_DB``, ``FOREMAN_DATABASE_URL``,
    ``FOREMAN_DASHBOARD_DB_PATH``) and by value: whatever it is called, a
    variable that holds the store's address, or its password, holds the
    server's login (a role's ``DBX = "env:..."``). So is what a project's
    settings name as the server's own (``keep_from_children``).
    """

    known = _known_addresses(environ)
    return {
        name: value
        for name, value in environ.items()
        if not refuses_database_variable(name)
        and name not in _SERVER_SECRET_NAMES
        and name.upper() not in LIBPQ_SECRET_ENV_NAMES
        and not _holds(value, known)
    }


def child_environment() -> dict[str, str]:
    """This process's environment for a child that is not Foreman."""

    return without_database_env(os.environ)


def run_clean(*args: Any, **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """``subprocess.run`` for Foreman's own git: no database in its environment, and marked.

    Git starts the repository's hooks, and where ``core.hooksPath`` names a
    tracked folder those are the branch's, which an agent may have written. So
    they get the mark of an agent's step, as the project's tests do (FOR-F348).

    Every git command is marked, not a list of those known to start a hook:
    ``git status`` starts one too (``post-index-change``), and a filter or a diff
    driver is also a program of the repository's. That is safe: git does not
    read the variable, only the ``foreman`` command line does. It is set on the child
    alone, so neither this process nor a person's own git carries it.

    An ``env`` given by the caller is cleaned and marked in the same way.

    On a copy of the database only git that reads is run (``domain/on_a_copy.py``):
    the repository is the real one.
    """

    given = kwargs.pop("env", None)
    if on_a_copy():
        command, *others = args
        args = (git_on_a_copy(command), *others)
    env = without_database_env(os.environ if given is None else given)
    env[AGENT_STEP_ENV] = "1"
    return subprocess.run(*args, env=env, **kwargs)
