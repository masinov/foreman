"""What a worker's machine needs installed, and installing it (ADR-0047 section 4).

A worker runs the harness, which needs ``git``, the harness's own program,
and for a sandboxed step the sandbox's programs. None of them is a Python
package, so installing Foreman does not bring them: this module finds what
is missing and installs what the machine's package manager offers.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ..runner.sandbox import SANDBOX_PROGRAMS

Which = Callable[[str], Any]


@dataclass(frozen=True, slots=True)
class Prerequisite:
    """One program a worker's machine needs."""

    program: str
    #: What it is for, as a person is told.
    purpose: str
    #: Its package's name, the same in every Linux package manager here; empty
    #: when no package manager installs it.
    package: str = ""
    #: Its name for Windows' package manager (winget), when it has one.
    winget: str = ""
    #: How a person installs it when no package manager does.
    by_hand: str = ""
    #: Only Linux needs it (Claude Code's sandbox there).
    linux_only: bool = False


PREREQUISITES: tuple[Prerequisite, ...] = (
    Prerequisite(
        "git", "the repository travels as git commits", package="git", winget="Git.Git"
    ),
    Prerequisite(
        "claude",
        "the harness that runs an agent's step",
        by_hand="install Claude Code (https://claude.com/claude-code; on Windows it also "
        "needs Git for Windows) and sign in, or set a model key on the server",
    ),
    Prerequisite(
        "bwrap", "the sandbox of a review step", package="bubblewrap", linux_only=True
    ),
    Prerequisite("socat", "the sandbox of a review step", package="socat", linux_only=True),
)
assert {p.program for p in PREREQUISITES if p.linux_only} == set(SANDBOX_PROGRAMS)

#: A package manager's program, and the command that installs packages
#: without asking again.
PACKAGE_MANAGERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("apt-get", ("apt-get", "install", "-y")),
    ("dnf", ("dnf", "install", "-y")),
    ("pacman", ("pacman", "-S", "--needed", "--noconfirm")),
    ("zypper", ("zypper", "--non-interactive", "install")),
    ("apk", ("apk", "add")),
)


def missing_prerequisites(
    which: Which = shutil.which, platform: str = sys.platform
) -> tuple[Prerequisite, ...]:
    """The programs this machine lacks, in the order a person is told of them."""

    linux = platform.startswith("linux")
    return tuple(
        item
        for item in PREREQUISITES
        if (linux or not item.linux_only) and which(item.program) is None
    )


def install_command(
    missing: Sequence[Prerequisite],
    which: Which = shutil.which,
    *,
    is_root: bool | None = None,
    windows: bool | None = None,
) -> tuple[str, ...] | None:
    """The command that installs what a package manager offers of ``missing``.

    ``None`` when nothing of it is a package, or the machine has no package
    manager this module knows. It is run through ``sudo`` unless the user is
    root already.
    """

    if windows is None:
        windows = os.name == "nt"
    if windows:
        if which("winget") is None:
            return None
        names = tuple(dict.fromkeys(item.winget for item in missing if item.winget))
        # winget asks for its own permission (a Windows prompt) when it needs it.
        return ("winget", "install", "--exact", "--id", *names) if names else None
    packages = tuple(dict.fromkeys(item.package for item in missing if item.package))
    if not packages:
        return None
    if is_root is None:
        is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    for program, install in PACKAGE_MANAGERS:
        if which(program) is None:
            continue
        if is_root:
            return (*install, *packages)
        if which("sudo") is None:
            return None
        return ("sudo", *install, *packages)
    return None


def by_hand(
    missing: Sequence[Prerequisite], *, windows: bool | None = None
) -> tuple[Prerequisite, ...]:
    """What of ``missing`` no package manager installs."""

    if windows is None:
        windows = os.name == "nt"
    return tuple(item for item in missing if not (item.winget if windows else item.package))


def install(command: Sequence[str], run: Callable[..., Any] = subprocess.run) -> bool:
    """Run the install command, with the terminal the person is at. True when it succeeded."""

    try:
        return run(list(command), check=False).returncode == 0  # noqa: S603 - argv is built here
    except OSError:
        return False
