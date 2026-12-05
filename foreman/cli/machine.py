"""Checking a machine for the programs an agent's step needs, and installing them.

The server's machine and a worker's need the same ones (``worker.machine``):
``foreman db setup`` and ``foreman worker enrol`` both end with this check,
and ``foreman worker setup`` is the check alone.
"""

from __future__ import annotations

import shlex
import sys

from ..worker import machine
from .common import print_lines


def _machine_lines(missing: tuple[machine.Prerequisite, ...]) -> list[str]:
    return [f"- {item.program}: {item.purpose}" for item in missing]


def set_up_machine(*, install: bool, ask: bool) -> bool:
    """Say what this machine lacks, and install what its package manager offers.

    ``install`` false only reports. ``ask`` asks before the command is run,
    when a person is at the terminal; with nobody there it is not run. True
    when nothing is missing at the end.
    """

    missing = machine.missing_prerequisites()
    if not missing:
        print_lines("This machine has what running an agent's step needs: git, the harness and the sandbox.")
        return True
    print_lines("This machine lacks:", *_machine_lines(missing))
    command = machine.install_command(missing)
    if command is not None and install:
        shown = shlex.join(command)
        if ask and not sys.stdin.isatty():
            print_lines(f"Install with: {shown}")
        elif not ask or input(f"Install with `{shown}`? [Y/n] ").strip().lower() in ("", "y", "yes"):
            if not machine.install(command):
                print(f"foreman: `{shown}` did not succeed.", file=sys.stderr)
            missing = machine.missing_prerequisites()
    elif command is not None:
        print_lines(f"Install with: {shlex.join(command)} (or `foreman worker setup`)")
    elif any(item.package for item in missing):
        names = " ".join(dict.fromkeys(item.package for item in missing if item.package))
        print_lines(f"Install these packages with this machine's package manager: {names}")
    for item in machine.by_hand(missing):
        print_lines(f"{item.program}: {item.by_hand}.")
    if missing and install:
        print_lines("Still missing: " + ", ".join(item.program for item in missing) + ".")
    return not missing
