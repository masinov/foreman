"""What a ``foreman`` command may do inside an agent's step (finding FOR-F155).

An agent's process carries ``FOREMAN_AGENT_STEP`` (``runner.env.agent_environment``),
and so does every command it starts, whatever directory it runs in. There the
command line refuses everything that is not listed here, so it never gives a
person's command, with their sign-in or as the server. New commands are refused
until listed.

The exception is a database that is the step's own. A step that works on
Foreman itself runs its commands against the throwaway Postgres it was given
(``FOREMAN_TEST_POSTGRES_URL``), which holds nobody's work.

It stops a mistake and is not a wall: an agent has a shell as the engine's
user, and can clear the variable.
"""

from __future__ import annotations

import argparse
import os

from ..domain.database_config import DatabaseConfigError, read_config
from ..domain.settings import TEST_POSTGRES_URL_ENV
from ..store.addresses import is_database_address, is_same_database, on_same_server
from .common import named_database

#: Commands that read and change no project: what the installation ships, and
#: holding a resource, which the step's own engine answers.
AGENT_STEP_COMMANDS: frozenset[str] = frozenset({"resource hold", "roles", "workflows"})

#: Commands that change the machine, whichever database they are given.
MACHINE_COMMANDS: frozenset[str] = frozenset({"service install"})

AGENT_STEP_REFUSAL = (
    "This runs inside an agent's step, and Foreman's database and a person's sign-in "
    "are out of its reach on purpose, from any directory. Report work through the step's "
    "report and signals; what only a person may do is theirs to do. (A database on the "
    f"step's own test server, ${TEST_POSTGRES_URL_ENV}, may be named with --db.)"
)


def allowed_in_agent_step(command_path: str | None, args: argparse.Namespace) -> bool:
    """Whether this command may run inside an agent's step."""

    if command_path in AGENT_STEP_COMMANDS:
        return True
    # A command with no --db works on the machine or with the sign-in file.
    if command_path in MACHINE_COMMANDS or not hasattr(args, "db"):
        return False
    return _is_the_steps_own(named_database(args.db))


def _is_the_steps_own(address: str | None) -> bool:
    """Whether ``address`` is on the step's test server, and is not the database Foreman runs on."""

    own = (os.environ.get(TEST_POSTGRES_URL_ENV) or "").strip()
    if not is_database_address(address) or not is_database_address(own):
        return False
    if not on_same_server(address, own):
        return False
    try:
        configured = read_config()
    except DatabaseConfigError:
        # A review's sandbox closes the operator's home directory: what it
        # cannot read it cannot have taken the address from.
        return True
    return configured is None or not is_same_database(address, configured.address)
