"""The server as systemd user services: `foreman service install` (Linux only).

Writes ``foreman-dashboard.service`` and the template
``foreman-engine@.service`` into ``~/.config/systemd/user`` and the server's
environment file when it is missing, then prints the ``systemctl --user``
steps that enable and start them, or runs them with ``--start``. The unit
text is ``foreman.domain.service_units``'.

Installing again never restarts a running unit by itself: a restart ends an
engine's running step. A changed file is written, the running units that
still run the old text are named with the command that restarts each, and
only ``--restart`` restarts them.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from ..domain.service_units import (
    DASHBOARD_UNIT,
    ENGINE_TEMPLATE,
    MARKER,
    OLD_ENGINE_TEMPLATE,
    ServiceSetup,
    ServiceUnitError,
    check_project_id,
    command_line,
    env_file_path,
    engine_unit,
    env_file_text,
    path_directories,
    running_units_query,
    systemctl_steps,
    unit_directory,
    unit_texts,
    units_of,
)
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    discover_repo_root,
    print_lines,
    resolve_db_path_or_print,
    set_handler,
)

Runner = Callable[[Sequence[str]], int]
#: The running units among the dashboard and the engines, or ``None`` when
#: systemd could not be asked.
RunningUnits = Callable[[], list[str] | None]
#: The agent programs an engine starts, and what builds the dashboard's pages;
#: where each is must be on the units' PATH.
NEEDED_PROGRAMS = ("claude", "codex", "agy", "npm")

NOT_LINUX = (
    "foreman service runs the server as systemd user services, which only Linux has. "
    "Elsewhere, start `foreman dashboard` and `foreman serve <project>` with what the "
    "system offers."
)


def _run(argv: Sequence[str]) -> int:
    try:
        return subprocess.run(list(argv), check=False).returncode  # noqa: S603 - fixed argv
    except OSError as exc:
        print(f"foreman: {argv[0]}: {exc}", file=sys.stderr)
        return 127


def _running_units() -> list[str] | None:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            running_units_query(), check=False, capture_output=True, text=True
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return [line.split()[0] for line in done.stdout.splitlines() if line.split()]


def handle_service_install(
    args: argparse.Namespace,
    *,
    platform: str | None = None,
    run: Runner = _run,
    running_units: RunningUnits | None = None,
) -> int:
    if (platform or sys.platform) != "linux":
        print(f"foreman: {NOT_LINUX}", file=sys.stderr)
        return 1
    try:
        projects = [check_project_id(p) for p in args.project_ids]
    except ServiceUnitError as exc:
        print(f"foreman: {exc}", file=sys.stderr)
        return 1
    if projects and not _projects_exist(args, projects):
        return 1

    program = Path(args.program) if args.program else Path(sys.executable).with_name("foreman")
    if not program.is_file():
        print(f"foreman: the foreman program is not at {program}; name it with --program.", file=sys.stderr)
        return 1
    env_file = Path(args.env_file).expanduser() if args.env_file else env_file_path()
    program = program.absolute()
    if args.working_dir:
        working_dir = Path(args.working_dir).expanduser().absolute()
    else:
        # Not the current directory: the same command from another one must
        # write the same unit.
        working_dir = discover_repo_root(program.parent) or Path.home()
    setup = ServiceSetup(
        program=program,
        working_dir=working_dir,
        env_file=env_file.absolute(),
        host=args.host,
        port=args.port,
    )
    unit_dir = Path(args.unit_dir).expanduser() if args.unit_dir else unit_directory()
    try:
        texts = unit_texts(setup)
    except ServiceUnitError as exc:
        print(f"foreman: {exc}", file=sys.stderr)
        return 1
    steps = systemctl_steps(projects, user=getpass.getuser())

    if args.print_only:
        for name, text in texts.items():
            print_lines(f"# {unit_dir / name}", text)
        print_lines("Nothing was written. The steps that would follow:", *_indented(steps))
        return 0

    refused = [
        unit_dir / name
        for name in texts
        if (unit_dir / name).is_file() and MARKER not in (unit_dir / name).read_text(encoding="utf-8")
    ]
    if refused and not args.force:
        print(
            "foreman: these unit files were not written by Foreman and are left as they are "
            "(--force replaces them): " + ", ".join(str(p) for p in refused),
            file=sys.stderr,
        )
        return 1

    unit_dir.mkdir(parents=True, exist_ok=True)
    changed: list[str] = []
    lines: list[str] = []
    for name, text in texts.items():
        path = unit_dir / name
        before = path.read_text(encoding="utf-8") if path.is_file() else None
        if before == text:
            lines.append(f"Unchanged: {path}")
            continue
        if before is not None:
            changed.append(name)
        path.write_text(text, encoding="utf-8")
        lines.append(f"Written: {path}")
    if not setup.env_file.exists():
        setup.env_file.parent.mkdir(parents=True, exist_ok=True)
        # It will hold secrets (a database password, a model key).
        fd = os.open(setup.env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(env_file_text())
        lines.append(f"Written: {setup.env_file} (empty; the server's settings go here)")
    else:
        lines.append(f"Environment file: {setup.env_file}")
    if (unit_dir / OLD_ENGINE_TEMPLATE).is_file():
        lines.append(
            f"An older unit, {unit_dir / OLD_ENGINE_TEMPLATE}, runs `foreman serve` too. Two "
            "engines on one project fight over its lock: disable each of its instances "
            "(`systemctl --user disable --now foreman-worker@<project>.service`) and remove the file."
        )
    if not projects:
        lines.append(
            "No project named: no engine is enabled. Name projects to run one each "
            "(foreman-engine@<project>.service)."
        )
    lines.extend(_path_notes(setup))
    # Asked before anything is started: a unit the steps start reads the new file.
    stale = _stale_units(changed, running_units or _running_units) if changed else []
    start = args.start or args.restart
    if changed and stale is None:
        lines.append(
            "systemd could not be asked which units are running. A running unit keeps the text "
            "it was started with until it is restarted, which ends an engine's running step "
            "(its task resumes at that step):"
        )
        lines.extend(
            f"  {command_line(['systemctl', '--user', 'restart', unit])}"
            for unit in [DASHBOARD_UNIT, *[engine_unit(p) for p in projects]]
        )
    elif stale and not args.restart:
        lines.append(
            "Still running the text they were started with, and not restarted (a restart ends "
            "an engine's running step; its task resumes at that step). When you choose"
            + (":" if start else ", after `systemctl --user daemon-reload`:")
        )
        lines.extend(f"  {command_line(['systemctl', '--user', 'restart', unit])}" for unit in stale)
    steps = systemctl_steps(
        projects, user=getpass.getuser(), restart=(stale or []) if args.restart else []
    )
    print_lines(*lines)

    if not start:
        print_lines("To enable and start them, and keep them running without a login:", *_indented(steps))
        return 0
    for step in steps:
        print_lines(f"$ {command_line(step)}")
        code = run(step)
        if code != 0:
            print(f"foreman: `{command_line(step)}` failed (exit {code}).", file=sys.stderr)
            return 1
    units = [DASHBOARD_UNIT, *[engine_unit(p) for p in projects]]
    print_lines(
        "Started. Their state: `systemctl --user status " + " ".join(units) + "`",
        "Their logs: `journalctl --user -u " + " -u ".join(units) + " -f`",
    )
    return 0


def _stale_units(changed: Sequence[str], running_units: RunningUnits) -> list[str] | None:
    """The running units started from a file in ``changed``: they still run its old text."""

    running = running_units()
    if running is None:
        return None
    return [unit for name in changed for unit in units_of(name, running)]


def _path_notes(setup: ServiceSetup) -> list[str]:
    """A program the services start that this shell finds in a directory the units' PATH does not hold."""

    try:
        env_lines = setup.env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        env_lines = []
    if any(line.strip().startswith("PATH=") for line in env_lines):
        return []  # the environment file's PATH replaces the units'
    held = path_directories(setup.program, Path.home())
    notes = []
    for name in NEEDED_PROGRAMS:
        found = shutil.which(name)
        if found and str(Path(found).parent) not in held:
            notes.append(
                f"`{name}` is at {found}, which the units' PATH does not hold "
                f"({':'.join(held)}): the services would not find it. Put a PATH= line that "
                f"holds {Path(found).parent} in {setup.env_file}."
            )
    return notes


def _indented(steps: list[list[str]]) -> list[str]:
    return [f"  {command_line(step)}" for step in steps]


def _projects_exist(args: argparse.Namespace, projects: list[str]) -> bool:
    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return False
    with ForemanStore(db_path) as store:
        missing = [p for p in projects if store.get_project(p) is None]
    if missing:
        print(f"foreman: no such project: {', '.join(missing)}", file=sys.stderr)
        return False
    return True


def register_service(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman service` to the parser."""

    service_parser = subparsers.add_parser(
        "service",
        help="Run the server as systemd user services (Linux only).",
    )
    service_sub = service_parser.add_subparsers(dest="service_command", required=True)
    install = service_sub.add_parser(
        "install",
        help=(
            f"Write the systemd user units {DASHBOARD_UNIT} and {ENGINE_TEMPLATE} (one engine "
            "per project) and print the systemctl --user steps that start them (Linux only)."
        ),
    )
    install.add_argument(
        "project_ids",
        nargs="*",
        metavar="PROJECT",
        help="Projects to run an engine for: foreman-engine@<project>.service each.",
    )
    install.add_argument(
        "--start",
        action="store_true",
        help=(
            "Run the steps (daemon-reload, enable --now, enable-linger) instead of printing "
            "them. A unit that is not running is started; a running one is left as it is."
        ),
    )
    install.add_argument(
        "--restart",
        action="store_true",
        help=(
            "Like --start, and restart the running units whose file changed. This ends an "
            "engine's running step as a stop does; its task resumes at that step."
        ),
    )
    install.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="Print the units and the steps; write nothing.",
    )
    install.add_argument("--host", default=None, help="foreman dashboard --host (default: its own).")
    install.add_argument("--port", type=int, default=None, help="foreman dashboard --port (default: its own).")
    install.add_argument(
        "--env-file",
        default=None,
        help="The server's environment file (default: ~/.config/foreman/server.env).",
    )
    install.add_argument(
        "--working-dir",
        default=None,
        help=(
            "The services' working directory (default: the checkout the foreman program is "
            "in, else your home directory)."
        ),
    )
    install.add_argument(
        "--program",
        default=None,
        help="The foreman program the units run (default: this install's).",
    )
    install.add_argument(
        "--unit-dir",
        default=None,
        help="Where the units are written (default: ~/.config/systemd/user).",
    )
    install.add_argument(
        "--force",
        action="store_true",
        help="Replace unit files of the same name that Foreman did not write.",
    )
    add_db_option(install, help_text=f"The database the projects are in. {DB_OPTION_NOTE}")
    set_handler(install, handle_service_install, "service install")
