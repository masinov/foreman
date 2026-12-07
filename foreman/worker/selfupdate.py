"""A worker that keeps itself up to date (``foreman worker run --self-update``).

Off unless asked for. A worker started from a git checkout compares the
commit it runs with the one the server says it runs, when it has no step.
When the server's is not in its own history, it updates its checkout:

1. never when the checkout has changes to tracked files: they are a
   person's, and are left alone;
2. ``git pull --ff-only``, so a checkout whose branch went another way is
   left as it is;
3. the install step (``pip install -e``) when ``pyproject.toml`` changed; an
   editable install reads the new code without it. When it fails, the
   checkout is put back on the commit the program runs;
4. it ends its loop and the program starts again with the same arguments
   (``restart_program``).

Each outcome but "up to date" is written to the log and sent to the server
(``POST /worker/self-update``). One that did not update is tried again for
the same server commit after ``RETRY_SECONDS``, so a person who cleans the
checkout or fixes its remote does not have to restart anything.
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..domain.childenv import run_clean
from ..runner.process import EngineShutdown

#: The outcomes a worker reports. ``up_to_date`` and ``ahead`` are not reported.
UP_TO_DATE = "up_to_date"
AHEAD = "ahead"
DIRTY = "dirty"
PULL_FAILED = "pull_failed"
NOTHING_NEWER = "nothing_newer"
INSTALL_FAILED = "install_failed"
UPDATED = "updated"
OUTCOMES: tuple[str, ...] = (DIRTY, PULL_FAILED, NOTHING_NEWER, INSTALL_FAILED, UPDATED)

#: How long before an update that did not happen is tried again for the same server commit.
RETRY_SECONDS = 600.0
#: How long a pull and an install may take.
PULL_TIMEOUT_SECONDS = 300
INSTALL_TIMEOUT_SECONDS = 900
#: How many changed files a refusal names.
_NAMED_PATHS = 5

Run = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True, slots=True)
class UpdateOutcome:
    """What one look at the server's commit came to."""

    outcome: str
    message: str
    server_commit: str
    from_commit: str
    to_commit: str | None = None

    @property
    def updated(self) -> bool:
        return self.outcome == UPDATED

    @property
    def reported(self) -> bool:
        return self.outcome in OUTCOMES

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "message": self.message,
            "server_commit": self.server_commit,
            "from_commit": self.from_commit,
            "to_commit": self.to_commit,
        }


def _short(commit: str | None) -> str:
    return (commit or "")[:10] or "?"


def _tail(text: str, limit: int = 600) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else "..." + text[-limit:]


class SelfUpdate:
    """Brings one checkout up to the server's commit, between steps."""

    def __init__(
        self,
        checkout: Path,
        running_commit: str,
        *,
        python: str = sys.executable,
        run: Run = run_clean,
        monotonic: Callable[[], float] = time.monotonic,
        retry_seconds: float = RETRY_SECONDS,
    ) -> None:
        self.checkout = Path(checkout)
        #: The commit this process loaded its code from.
        self.running_commit = running_commit
        self._python = python
        self._run = run
        self._monotonic = monotonic
        self._retry_seconds = retry_seconds
        #: The server commit last looked at, and when, for one that did not update.
        self._tried: dict[str, float] = {}

    # -- git and the install step ---------------------------------------------

    def _command(self, args: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        try:
            return self._run(
                list(args),
                cwd=self.checkout,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(list(args), 124, "", f"it took longer than {timeout:.0f} seconds")
        except OSError as exc:
            return subprocess.CompletedProcess(list(args), 127, "", str(exc))

    def _git(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        return self._command(["git", *args], timeout)

    def _contains(self, commit: str) -> bool:
        """Whether ``commit`` is in the history of the checkout's ``HEAD``."""

        return self._git("merge-base", "--is-ancestor", commit, "HEAD").returncode == 0

    def _changed_paths(self) -> list[str] | None:
        """The tracked files with changes; ``None`` when git could not say."""

        status = self._git("status", "--porcelain", "--untracked-files=no")
        if status.returncode != 0:
            return None
        return [line[3:] for line in status.stdout.splitlines() if line.strip()]

    def _head(self) -> str | None:
        head = self._git("rev-parse", "HEAD")
        return head.stdout.strip() if head.returncode == 0 else None

    # -- the look ---------------------------------------------------------------

    def consider(self, server_commit: str | None) -> UpdateOutcome | None:
        """Look at the server's commit and update when behind it.

        ``None`` when there is nothing to do now: the server names no commit,
        or this one was tried a short while ago.
        """

        if not server_commit:
            return None
        running = self.running_commit
        if server_commit == running:
            return UpdateOutcome(UP_TO_DATE, "This worker runs the server's commit.", server_commit, running)
        tried = self._tried.get(server_commit)
        if tried is not None and self._monotonic() - tried < self._retry_seconds:
            return None
        self._tried[server_commit] = self._monotonic()
        outcome = self._update(server_commit)
        if outcome.updated:
            self._tried.pop(server_commit, None)
        elif outcome.outcome == AHEAD:
            # Newer than the server: nothing to look at again for this commit.
            self._tried[server_commit] = math.inf
        return outcome

    def _update(self, server: str) -> UpdateOutcome:
        running = self.running_commit

        def said(outcome: str, message: str, to: str | None = None) -> UpdateOutcome:
            return UpdateOutcome(outcome, message, server, running, to)

        if self._contains(server):
            return said(AHEAD, f"This worker's checkout already holds the server's commit {_short(server)}.")
        changed = self._changed_paths()
        if changed is None or changed:
            named = ", ".join((changed or [])[:_NAMED_PATHS])
            more = f" and {len(changed) - _NAMED_PATHS} more" if changed and len(changed) > _NAMED_PATHS else ""
            return said(
                DIRTY,
                f"Not updated: the checkout {self.checkout} has local changes"
                + (f" ({named}{more})" if named else " (git could not read its status)")
                + f". The server runs {_short(server)}, this worker {_short(running)}; "
                "commit or undo the changes, or update it by hand.",
            )
        pulled = self._git("pull", "--ff-only", timeout=PULL_TIMEOUT_SECONDS)
        if pulled.returncode != 0:
            return said(
                PULL_FAILED,
                f"Not updated: `git pull --ff-only` failed in {self.checkout}: "
                f"{_tail(pulled.stderr or pulled.stdout) or 'no output'}",
            )
        head = self._head()
        if head is None or head == running:
            return said(
                NOTHING_NEWER,
                f"Not updated: the server runs {_short(server)}, and `git pull` brought nothing newer "
                f"to {self.checkout}: the server's commit is not on this checkout's branch.",
            )
        if self._dependencies_changed(head):
            installed = self._command(
                [self._python, "-m", "pip", "install", "--quiet", "-e", str(self.checkout)],
                INSTALL_TIMEOUT_SECONDS,
            )
            if installed.returncode != 0:
                back = self._git("reset", "--keep", running)
                where = (
                    f"the checkout was put back on {_short(running)}"
                    if back.returncode == 0
                    else f"the checkout could not be put back on {_short(running)}: "
                    f"{_tail(back.stderr)}; it is on {_short(head)}"
                )
                return said(
                    INSTALL_FAILED,
                    f"Not updated: the install step failed ({_tail(installed.stderr or installed.stdout)}); "
                    f"{where}.",
                )
        return said(
            UPDATED,
            f"Updated {self.checkout} from {_short(running)} to {_short(head)} "
            f"(the server runs {_short(server)}); starting again.",
            head,
        )

    def _dependencies_changed(self, head: str) -> bool:
        """Whether what the install step reads changed between the running commit and ``head``."""

        diff = self._git("diff", "--quiet", self.running_commit, head, "--", "pyproject.toml")
        return diff.returncode != 0


def restart_program(
    argv: Sequence[str], *, python: str = sys.executable, windows: bool | None = None
) -> int:
    """Start this program again with ``argv`` (the arguments after the program's name).

    On Linux and macOS the process is replaced (``exec``): its process id,
    and so a service manager's hold on it, stays. Windows has no such call:
    the new program is started in the same console and this one waits for it,
    and ends with its exit code. Ctrl-C reaches both; this one goes on
    waiting until the new one has ended.
    """

    command = [python, "-m", "foreman", *argv]
    sys.stdout.flush()
    sys.stderr.flush()
    if not (os.name == "nt" if windows is None else windows):
        os.execv(python, command)  # noqa: S606 - this program's own interpreter and arguments
        return 0  # Not reached: the process is the new program now.
    child = subprocess.Popen(command)  # noqa: S603 - this program's own interpreter and arguments
    while True:
        try:
            return child.wait()
        except (KeyboardInterrupt, EngineShutdown):
            # Ctrl-C and a shutdown reach the new program too; wait for it.
            continue
