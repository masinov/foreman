"""Who a command acts as (ADR-0050 section 5).

A command acts as the person the command line is signed in as
(``foreman login``): what they may do is checked, and records name them.
With no sign-in, a command on the server's own machine acts as the server,
as it always did, and records name the operating system user: whoever can
read the database's address could write to the database anyway.

An agent's or the manager's session never acts as the person at the
terminal, whatever sign-in file it can read: nor does a command in a task's
worktree or a sandbox (under ``.foreman/``), with ``--db`` too (FOR-F243).
"""

from __future__ import annotations

from pathlib import Path

from ..domain.actors import person_actor
from ..domain.childenv import in_agent_step
from ..domain.credentials import CredentialsError, read_credentials
from ..domain.people import Person
from ..engine.control import default_command_requester
from ..manager.proposals import manager_session
from ..mutations.people import holder_of_token
from ..repo.scaffold import inside_runtime_dir
from ..store import DATABASE_ERRORS, ForemanStore

_UNREAD = object()


def acting_person(store: ForemanStore) -> Person | None:
    """The person this command acts as, or ``None`` when it is the server's own."""

    found = getattr(store, "_cli_acting_person", _UNREAD)
    if found is not _UNREAD:
        return found  # type: ignore[return-value]
    person = _signed_in_person(store)
    try:
        store._cli_acting_person = person  # type: ignore[attr-defined]
    except AttributeError:
        pass
    return person


def _signed_in_person(store: ForemanStore) -> Person | None:
    if manager_session() is not None or in_agent_step() or inside_runtime_dir(Path.cwd()):
        return None
    try:
        credentials = read_credentials()
    except CredentialsError:
        return None
    location = getattr(store, "location", None)
    if credentials is None or not location:
        return None
    try:
        # A connection of its own: a session's database login may not read
        # the tokens, and that refusal must not spoil the command's own work.
        with ForemanStore(location) as lookup:
            holder = holder_of_token(lookup, credentials.token)
    except DATABASE_ERRORS:
        return None
    return holder.person if holder is not None else None


def acting_name(store: ForemanStore) -> str:
    """What a record names for this command: the signed-in person, else the OS user."""

    person = acting_person(store)
    return person_actor(person.id) if person is not None else default_command_requester()
