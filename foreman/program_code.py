"""Which code this program runs: its package version and, from a git checkout, its commit.

A server tells its workers the commit it runs, and a worker started with
``--self-update`` compares it with its own (``foreman.worker.selfupdate``).
The commit is read once, when first asked: it is the code the process
loaded, not whatever the checkout holds later.
"""

from __future__ import annotations

import functools
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .domain.childenv import run_clean

_GIT_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class ProgramCode:
    """The package version, and the commit of the checkout it runs from (``None`` when none)."""

    version: str
    commit: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "commit": self.commit}


def _git(path: Path, *args: str) -> str | None:
    try:
        done = run_clean(
            ["git", *args],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def program_checkout(package_dir: Path | None = None) -> Path | None:
    """The git checkout this program's code is loaded from; ``None`` for an installed copy.

    It is one only when the package's own folder is in the checkout's top
    level: a package installed into a virtual environment inside some other
    repository is not.
    """

    package = (package_dir or Path(__file__).parent).resolve()
    root = package.parent
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != root:
        return None
    return root


def checkout_commit(checkout: Path) -> str | None:
    """The commit a checkout's ``HEAD`` names."""

    return _git(checkout, "rev-parse", "HEAD")


def package_tree(checkout: Path) -> str | None:
    """Git's name for the package's folder at the checkout's commit: what tells one code from another.

    A commit that changes only documents or tests has the same one. ``None``
    when the files on disk are not that commit's: a merge that is being
    checked out, a checkout left behind its branch, or a person's edits.
    """

    folder = Path(__file__).parent.name
    tree = _git(checkout, "rev-parse", f"HEAD:{folder}")
    changed = _git(
        checkout, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no", "--", folder
    )
    return tree if tree and changed == "" else None


@functools.cache
def running_code() -> ProgramCode:
    """This process's code, read once."""

    checkout = program_checkout()
    return ProgramCode(__version__, checkout_commit(checkout) if checkout else None)
