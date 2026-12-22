"""An engine whose code on disk is no longer the code it runs.

Foreman develops Foreman: a merge changes the checkout an engine was started
from, and every engine of the machine runs from that checkout. An engine runs
one version, the one it started with (its shipped definitions included,
``foreman.data``), and moves to the next only between tasks and only when the
next one says it would start: ``CodeWatch`` sees the change and asks it
(``foreman serve <project> --check``, run from the new code). Until it would,
because the database waits for ``foreman db migrate`` or the new code is
broken, the engine goes on with the code it has.
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ...program_code import package_tree, program_checkout
from ...store.addresses import redact_text

#: How long the new code may take to say whether it would start.
CHECK_TIMEOUT_SECONDS = 60
#: How long an answer stands before the same code is asked again.
RECHECK_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class NewCode:
    """The code on disk, when it is not the code this process runs."""

    #: What identifies it: git's name for the package's folder at that commit.
    tree: str
    #: Why the engine cannot restart onto it; empty when it can.
    refusal: str = ""

    @property
    def ready(self) -> bool:
        return not self.refusal


class CodeWatch:
    """Whether the checkout holds newer code than this process, and whether it would start."""

    def __init__(
        self,
        checkout: Path,
        started_with: str,
        *,
        would_start: Callable[[], str],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.checkout = checkout
        self.started_with = started_with
        #: Asks the code on disk: empty when it would start, else why not.
        self._would_start = would_start
        self._monotonic = monotonic
        #: The last answer, and when it was given.
        self._answer: tuple[NewCode, float] | None = None

    def look(self, *, to_restart: bool = False) -> NewCode | None:
        """The newer code, or None when there is none (or it is not whole on disk yet).

        Asking takes a second and is done by the thread that reads the
        engine's commands. A refusal is asked again each minute; that code is
        ready stands while tasks end, until ``to_restart`` asks for an answer
        no older than a minute.
        """

        tree = package_tree(self.checkout)
        if tree is None or tree == self.started_with:
            return None
        if self._answer is not None and self._answer[0].tree == tree:
            answer, asked_at = self._answer
            fresh = self._monotonic() - asked_at < RECHECK_SECONDS
            if fresh or (answer.ready and not to_restart):
                return answer
        found = NewCode(tree, self._would_start())
        self._answer = (found, self._monotonic())
        return found


def watch_this_program(serve_arguments: Sequence[str]) -> CodeWatch | None:
    """A watch over the checkout this process runs from; None when it runs from none.

    ``serve_arguments`` are the arguments this engine was started with: the
    new code is asked about the same project and database.
    """

    checkout = program_checkout()
    if checkout is None:
        return None
    return CodeWatch(
        checkout,
        # Started from files that are no commit's (a person's edits, a merge
        # being checked out): the first whole commit is newer code.
        package_tree(checkout) or "",
        would_start=lambda: ask_new_code([*serve_arguments, "--check"]),
    )


def ask_new_code(arguments: Sequence[str]) -> str:
    """Run the code on disk's own check. Empty when it would start, else what it said."""

    try:
        # With this engine's own environment: the check opens the engine's database.
        done = subprocess.run(  # noqa: S603 - this program's own interpreter and arguments
            [sys.executable, "-m", "foreman", *arguments],
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return f"its check did not end within {CHECK_TIMEOUT_SECONDS} seconds"
    except OSError as exc:
        return f"its check could not be run: {exc}"
    if done.returncode == 0:
        return ""
    said = (done.stderr.strip() or done.stdout.strip()).splitlines()
    return redact_text(said[-1]) if said else f"its check ended with exit code {done.returncode}"
