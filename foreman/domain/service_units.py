"""The server as systemd user services: the units ``foreman service install`` writes.

Two units, both **user** units (``~/.config/systemd/user``), Linux only:

- ``foreman-dashboard.service``: ``foreman dashboard``.
- ``foreman-engine@.service``: a template, one instance per project,
  ``foreman-engine@<project>.service`` running ``foreman serve <project>``.

Both read the server's environment file, ``~/.config/foreman/server.env``
(``KEY=VALUE`` lines; optional), log to the journal, start at boot (with
lingering) and start again after a crash, for as long as it takes: there is
no start limit, so a database that is down for an hour leaves no unit failed.

The text depends on what the person asked for (the program, the working
directory, the dashboard's bind, the environment file) and on nothing else of
their shell: not its ``PATH``, not its current directory. Writing it again
from another shell gives the same file.

Stopping an engine unit ends its running step as ``foreman engine shutdown``
does: ``KillMode=mixed`` sends SIGTERM to ``foreman serve`` alone, which ends
its agents' process groups itself, settles the run as ``killed`` with the task
resumable, releases its lock and exits 0. Only what is left afterwards is
killed by systemd. ``KillMode=control-group`` would signal the agents at the
same moment as the engine and race its settling.

This module is text and paths only: writing the files and running
``systemctl`` is the command line's (``foreman.cli.service``).
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

DASHBOARD_UNIT = "foreman-dashboard.service"
ENGINE_TEMPLATE = "foreman-engine@.service"
#: The unit name the shipped template used before it was generated; it ran
#: ``foreman serve`` too, so both must not be enabled for one project.
OLD_ENGINE_TEMPLATE = "foreman-worker@.service"
ENV_FILE_NAME = "server.env"
#: First line of every unit written here; a file without it was not written by
#: Foreman and is not replaced unless asked.
MARKER = "# Written by `foreman service install`; run it again to rewrite this file."

#: Exit status of a ``foreman serve`` or ``foreman dashboard`` that refused the
#: database's schema, or of an engine that refused a copy of the database
#: (``foreman.cli.common.EXIT_SCHEMA_REFUSED``). Restarting cannot fix either,
#: so systemd does not.
SCHEMA_REFUSED_STATUS = 78
#: Seconds between starts. There is no start limit (``StartLimitIntervalSec=0``):
#: a user unit cannot be ordered after the system's database, and an engine
#: killed hard holds the project's lease for up to two minutes, so starts fail
#: for as long as the outage lasts and must go on. One start a minute does not
#: spin when the fault never passes. Fixed, not ``RestartSteps=``: that needs
#: systemd 254, an older one warns about it, and its delay grows with every
#: restart since the unit was started by hand, a clean `engine shutdown` too.
RESTART_SECONDS = 60
#: The units' ``PATH`` after the program's own directory. ``%h`` is the home
#: of the user whose manager runs the unit: ``claude`` is usually in
#: ``~/.local/bin``, which a user unit's own ``PATH`` lacks.
PATH_TAIL = (
    "%h/.local/bin",
    "/usr/local/sbin",
    "/usr/local/bin",
    "/usr/sbin",
    "/usr/bin",
    "/sbin",
    "/bin",
)

# A systemd instance name, unescaped: what ``%i`` gives back as written. A
# project id outside it would need ``systemd-escape`` and read differently in
# ``systemctl`` than in Foreman.
_INSTANCE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*")


class ServiceUnitError(ValueError):
    """A unit cannot be written as asked."""


@dataclass(frozen=True, slots=True)
class ServiceSetup:
    """What the units are written with, taken from the person who installs them."""

    #: The ``foreman`` program to run (this install's, beside its interpreter).
    program: Path
    #: The services' working directory.
    working_dir: Path
    #: The server's environment file.
    env_file: Path
    #: ``foreman dashboard --host`` / ``--port``; ``None`` keeps the dashboard's default.
    host: str | None = None
    port: int | None = None


def unit_directory(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_CONFIG_HOME/systemd/user``, else ``~/.config/systemd/user``."""

    environ = os.environ if environ is None else environ
    base = environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def env_file_path(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_CONFIG_HOME/foreman/server.env``, beside ``database.toml``."""

    environ = os.environ if environ is None else environ
    base = environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "foreman" / ENV_FILE_NAME


def check_project_id(project_id: str) -> str:
    if not _INSTANCE.fullmatch(project_id):
        raise ServiceUnitError(
            f"Project id {project_id!r} cannot name a systemd unit: it may hold letters, "
            "digits, '_', '.', ':' and '-', and not start with '.', ':' or '-'."
        )
    return project_id


def engine_unit(project_id: str) -> str:
    """``foreman-engine@<project>.service``."""

    return f"foreman-engine@{check_project_id(project_id)}.service"


def env_file_text() -> str:
    """What a new environment file holds: nothing set, and how to set it."""

    return (
        "# The Foreman server's environment, read by foreman-dashboard.service and\n"
        "# foreman-engine@<project>.service (`foreman service install`).\n"
        "# One KEY=VALUE per line; no `export`, no shell expansion. After a change:\n"
        "#   systemctl --user restart foreman-dashboard.service 'foreman-engine@*.service'\n"
        "# For example:\n"
        "#   FOREMAN_DATABASE_URL=postgresql://foreman:secret@localhost:5432/foreman\n"
        "#   FOREMAN_DASHBOARD_ALLOWED_ORIGINS=https://foreman.example.org\n"
        "#   FOREMAN_GATEWAY_ANTHROPIC_API_KEY=...\n"
    )


def dashboard_unit_text(setup: ServiceSetup) -> str:
    argv: list[str] = [str(setup.program), "dashboard"]
    if setup.host is not None:
        argv += ["--host", setup.host]
    if setup.port is not None:
        argv += ["--port", str(setup.port)]
    return _unit(
        description="Foreman dashboard",
        setup=setup,
        exec_start=argv,
        identifier="foreman-dashboard",
        restart_comment=(
            "# Started again after any exit, a crash included; `systemctl --user stop`\n"
            "# stops it for good.\n"
        ),
        stop_lines=("KillMode=mixed", "TimeoutStopSec=30"),
    )


def engine_unit_text(setup: ServiceSetup) -> str:
    return _unit(
        description="Foreman engine for project %i",
        setup=setup,
        exec_start=[str(setup.program), "serve"],
        exec_tail="%i",
        identifier="foreman-engine-%i",
        restart_comment=(
            "# Started again after any exit, a crash included. `foreman engine shutdown`\n"
            "# exits 0 and ending an engine holds nothing (ADR-0043), so it starts again\n"
            "# too: `systemctl --user stop` is what stops it.\n"
        ),
        stop_lines=(
            "# A stop ends the running step as `foreman engine shutdown` does: SIGTERM\n"
            "# goes to `foreman serve` alone, which ends its agents, settles the run as\n"
            "# killed with the task resumable and exits 0. What is left after it is killed.\n"
            "KillMode=mixed",
            "KillSignal=SIGTERM",
            "TimeoutStopSec=60",
        ),
    )


def path_directories(program: Path, home: Path) -> list[str]:
    """The directories of the units' ``PATH``, in order, for the user whose home is ``home``."""

    return [str(program.parent), *(entry.replace("%h", str(home)) for entry in PATH_TAIL)]


def unit_texts(setup: ServiceSetup) -> dict[str, str]:
    """Each unit's file name and text."""

    return {DASHBOARD_UNIT: dashboard_unit_text(setup), ENGINE_TEMPLATE: engine_unit_text(setup)}


def systemctl_steps(
    project_ids: Sequence[str], *, user: str, restart: Sequence[str] = (), dashboard: bool = True
) -> list[list[str]]:
    """The commands that enable and start the units, in order.

    ``enable --now`` starts a unit that is not running and leaves a running
    one as it is. ``restart``: the running units to start again so they read a
    changed file, only ever the ones the person asked to restart (it ends an
    engine's running step); ``try-restart`` leaves one that stopped meanwhile
    stopped. Lingering starts the user's services at boot, before the person
    logs in, and keeps them after they log out.
    """

    units = ([DASHBOARD_UNIT] if dashboard else []) + [engine_unit(p) for p in project_ids]
    steps = [["systemctl", "--user", "daemon-reload"]]
    if units:
        steps.append(["systemctl", "--user", "enable", "--now", *units])
    if restart:
        steps.append(["systemctl", "--user", "try-restart", *restart])
    steps.append(["loginctl", "enable-linger", user])
    return steps


def running_units_query() -> list[str]:
    """The command that lists the running units among the dashboard and every engine."""

    return [
        "systemctl", "--user", "list-units", "--plain", "--no-legend", "--state=active",
        DASHBOARD_UNIT, ENGINE_TEMPLATE.replace("@", "@*"),
    ]  # fmt: skip


def units_of(file_name: str, running: Sequence[str]) -> list[str]:
    """The units among ``running`` that were started from the unit file ``file_name``."""

    if file_name == ENGINE_TEMPLATE:
        prefix = ENGINE_TEMPLATE.partition("@")[0] + "@"
        return [unit for unit in running if unit.startswith(prefix) and unit.endswith(".service")]
    return [unit for unit in running if unit == file_name]


def command_line(argv: Sequence[str]) -> str:
    return shlex.join(argv)


# ── unit file syntax ─────────────────────────────────────────────────────


def _unit(
    *,
    description: str,
    setup: ServiceSetup,
    exec_start: list[str],
    identifier: str,
    restart_comment: str,
    stop_lines: Sequence[str],
    exec_tail: str = "",
) -> str:
    exec_line = " ".join(_exec_word(word) for word in exec_start)
    if exec_tail:
        # A specifier, written as is so systemd expands it.
        exec_line += f" {exec_tail}"
    stops = "\n".join(stop_lines)
    return (
        f"{MARKER}\n"
        "[Unit]\n"
        f"Description={description}\n"
        "# No start limit: a start that fails (the database is down, another engine\n"
        "# holds the project's lock) is tried again for as long as it takes.\n"
        "StartLimitIntervalSec=0\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={_specifiers(str(setup.working_dir))}\n"
        "# The program's own directory, ~/.local/bin (%h: where `claude` usually is;\n"
        "# a user unit's own PATH lacks it) and the system's. A PATH= line in the\n"
        "# environment file below replaces it.\n"
        f"Environment={_path_setting(setup.program)}\n"
        "# The server's environment (KEY=VALUE lines). '-': it may be missing.\n"
        f"EnvironmentFile=-{_specifiers(str(setup.env_file))}\n"
        f"ExecStart={exec_line}\n"
        f"{restart_comment}"
        "Restart=always\n"
        f"RestartSec={RESTART_SECONDS}\n"
        "# The database's schema is not this Foreman's (`foreman db migrate`, or\n"
        "# upgrade Foreman): restarting cannot fix it, so systemd does not.\n"
        f"RestartPreventExitStatus={SCHEMA_REFUSED_STATUS}\n"
        f"{stops}\n"
        "StandardOutput=journal\n"
        "StandardError=journal\n"
        f"SyslogIdentifier={identifier}\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _specifiers(text: str) -> str:
    """Escape what systemd would expand: ``%`` starts a specifier."""

    if "\n" in text:
        raise ServiceUnitError(f"A unit cannot hold a line break: {text!r}")
    return text.replace("%", "%%")


def _quoted(text: str) -> str:
    """One double-quoted word, as ``Environment=`` and ``ExecStart=`` read it."""

    escaped = _specifiers(text).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _path_setting(program: Path) -> str:
    """``"PATH=…"``: the program's directory escaped, ``PATH_TAIL``'s ``%h`` left for systemd."""

    own = _quoted(str(program.parent))[1:-1]
    return '"PATH=' + ":".join([own, *PATH_TAIL]) + '"'


def _exec_word(word: str) -> str:
    """One ``ExecStart=`` argument: ``$`` is a variable there, ``%`` a specifier."""

    word = word.replace("$", "$$")
    if word and re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", word):
        return _specifiers(word)
    return _quoted(word)
