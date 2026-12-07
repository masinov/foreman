"""A worker that keeps itself up to date (``foreman worker run --self-update``).

Off unless asked for. A worker started from a git checkout compares the
commit it runs with the one the server says it runs, when it has no step.
When the server's is not in its own history, it updates its checkout:

1. never when the checkout has changes to tracked files: they are a
   person's, and are left alone;
2. ``git pull --ff-only``, so a checkout whose branch went another way is
   left as it is. Git is run so that it can ask nobody anything (no
   terminal, no credential dialog), and a pull that takes too long is ended
   with everything it started;
3. the server's commit must then be in the checkout's history. When it is
   not (another branch, a fork, a commit the remote does not have yet), the
   checkout is put back where it was and the program goes on as it is;
4. the install step (``pip install -e``) when ``pyproject.toml`` changed; an
   editable install reads the new code without it. When it fails, the
   checkout is put back where it was, and that it is back is checked;
5. it ends its loop and the program starts again with the same arguments
   (``restart_program``).

A checkout that is no longer on the commit this process started from (a
person pulled it by hand) and holds the server's commit is not pulled: the
install step is run when needed and the program starts again onto it.

Each outcome but "up to date" and "ahead" is written to the log and sent to the server
(``POST /worker/self-update``). One that did not update is tried again for
the same server commit after ``RETRY_SECONDS``, so a person who cleans the
checkout or fixes its remote does not have to restart anything.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..domain.childenv import child_environment
from ..runner import process_windows
from ..runner.process import EngineShutdown

#: The outcomes a worker reports. ``up_to_date`` and ``ahead`` are not reported.
UP_TO_DATE = "up_to_date"
AHEAD = "ahead"
DIRTY = "dirty"
PULL_FAILED = "pull_failed"
NOTHING_NEWER = "nothing_newer"
#: The pull moved the checkout, but not onto the server's commit; it was put back.
SERVER_COMMIT_MISSING = "server_commit_missing"
INSTALL_FAILED = "install_failed"
#: The checkout could not be put back where it was: it holds code this process does not run.
ROLLBACK_FAILED = "rollback_failed"
UPDATED = "updated"
OUTCOMES: tuple[str, ...] = (
    DIRTY,
    PULL_FAILED,
    NOTHING_NEWER,
    SERVER_COMMIT_MISSING,
    INSTALL_FAILED,
    ROLLBACK_FAILED,
    UPDATED,
)

#: How long before an update that did not happen is tried again for the same server commit.
RETRY_SECONDS = 600.0
#: How long a pull and an install may take.
PULL_TIMEOUT_SECONDS = 300
INSTALL_TIMEOUT_SECONDS = 900
#: How many changed files a refusal names.
_NAMED_PATHS = 5

#: How long a process that was killed is waited for before it is left behind.
_KILLED_WAIT_SECONDS = 10
#: What a command that took too long, and one that could not be started, end with.
TIMED_OUT = 124
NOT_STARTED = 127
#: How ssh is run when nothing else says how: it asks for no password or passphrase.
_SSH_IN_BATCH_MODE = "ssh -oBatchMode=yes"

Run = Callable[..., "subprocess.CompletedProcess[str]"]


def update_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment git and the install step run in: nothing in it may ask a person anything.

    Nobody watches a worker's terminal. A remote that wants a name or a
    password must fail at once, not wait at a prompt or a Windows credential
    dialog: no terminal prompt, no Git Credential Manager dialog, an askpass
    program that answers nothing useful, and ssh in batch mode (only when the
    environment does not already say how ssh is run).
    """

    env = dict(child_environment() if base is None else base)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_ASKPASS"] = "echo"
    env["SSH_ASKPASS"] = "echo"
    if not env.get("GIT_SSH_COMMAND") and not env.get("GIT_SSH"):
        env["GIT_SSH_COMMAND"] = _SSH_IN_BATCH_MODE
    return env


def _kill_tree(proc: "subprocess.Popen[bytes]") -> None:
    """End a command and everything it started."""

    if os.name == "nt":
        process_windows.kill_tree(proc)
    else:
        try:
            # It leads its own session (``run_bounded``), so its group is its tree.
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=_KILLED_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def run_bounded(
    args: Sequence[str],
    *,
    cwd: Path | str,
    timeout: float,
    env: Mapping[str, str] | None = None,
) -> "subprocess.CompletedProcess[str]":
    """Run a command that can ask nothing and cannot outlast ``timeout``.

    Its input is empty, and its output goes to files, not pipes: a pipe is
    held open by whatever the command started (a credential helper, ssh),
    and reading it to its end after a timeout would wait for that too. On a
    timeout, or when this program is stopped meanwhile, the command's whole
    tree is ended; the answer then has the return code ``TIMED_OUT`` and
    what was written until then.
    """

    command = list(args)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:

        def text(stream: Any) -> str:
            stream.seek(0)
            return stream.read().decode("utf-8", errors="replace")

        try:
            proc = subprocess.Popen(  # noqa: S603 - git and this program's own interpreter
                command,
                cwd=str(cwd),
                env=dict(update_environment() if env is None else env),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                # Its own session on POSIX: no terminal to ask at, and a group to end.
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            return subprocess.CompletedProcess(command, NOT_STARTED, "", str(exc))
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            said = text(err).strip()
            return subprocess.CompletedProcess(
                command,
                TIMED_OUT,
                text(out),
                f"it took longer than {timeout:.0f} seconds and was ended" + (f": {said}" if said else ""),
            )
        except BaseException:
            _kill_tree(proc)
            raise
        return subprocess.CompletedProcess(command, returncode, text(out), text(err))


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
        run: Run = run_bounded,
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
        #: The server commits this checkout was said to be ahead of: said once.
        self._said_ahead: set[str] = set()
        self._environment: dict[str, str] | None = None

    # -- git and the install step ---------------------------------------------

    def _command(
        self, args: Sequence[str], timeout: float, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = dict(update_environment() if env is None else env)
        try:
            return self._run(list(args), cwd=self.checkout, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                list(args), TIMED_OUT, "", f"it took longer than {timeout:.0f} seconds"
            )
        except OSError as exc:
            return subprocess.CompletedProcess(list(args), NOT_STARTED, "", str(exc))

    def _git_environment(self) -> dict[str, str]:
        """``update_environment``, but a checkout that says how ssh is run keeps its say.

        ``GIT_SSH_COMMAND`` comes before git's ``core.sshCommand``: setting
        it would drop the key or the options a person configured there.
        """

        if self._environment is None:
            env = update_environment()
            if env.get("GIT_SSH_COMMAND") == _SSH_IN_BATCH_MODE:
                plain = {name: value for name, value in env.items() if name != "GIT_SSH_COMMAND"}
                configured = self._command(["git", "config", "--get", "core.sshCommand"], 60, plain)
                if configured.returncode == 0 and configured.stdout.strip():
                    env = plain
            self._environment = env
        return dict(self._environment)

    def _git(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        return self._command(["git", *args], timeout, self._git_environment())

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
        return (head.stdout.strip() or None) if head.returncode == 0 else None

    def _branch_words(self) -> str:
        """The checkout's branch and what it tracks, for a message."""

        branch = self._git("rev-parse", "--abbrev-ref", "HEAD")
        tracked = self._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
        name = branch.stdout.strip() if branch.returncode == 0 else ""
        remote = tracked.stdout.strip() if tracked.returncode == 0 else ""
        if not name or name == "HEAD":
            return "it is on no branch"
        return f"it is on the branch {name}" + (f", which tracks {remote}" if remote else "")

    def _put_back(self, commit: str) -> str | None:
        """Put the checkout back on ``commit``. ``None`` when it is there; otherwise what went wrong."""

        back = self._git("reset", "--keep", commit)
        now = self._head()
        if now == commit:
            return None
        why = _tail(back.stderr or back.stdout) if back.returncode != 0 else ""
        return f"{why or '`git reset --keep` did not move it'}; it is on {_short(now)}"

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
            # Newer than the server. It is looked at again after a while, for a
            # checkout a person moves meanwhile, but said once.
            if server_commit in self._said_ahead:
                return None
            self._said_ahead.add(server_commit)
        return outcome

    def _update(self, server: str) -> UpdateOutcome:
        running = self.running_commit

        def said(outcome: str, message: str, to: str | None = None) -> UpdateOutcome:
            return UpdateOutcome(outcome, message, server, running, to)

        before = self._head()
        if before is None:
            return said(
                PULL_FAILED,
                f"Not updated: git could not read the commit the checkout {self.checkout} is on.",
            )
        moved = before != running
        if self._contains(server):
            if not moved:
                return said(AHEAD, f"This worker's checkout already holds the server's commit {_short(server)}.")
            # The checkout was moved under this process (by hand, or by an update
            # that could not be undone): it runs older code than its checkout.
            failed = self._install_failure(before)
            if failed is not None:
                return said(
                    INSTALL_FAILED,
                    f"Not started again: this worker runs {_short(running)}, older code than its checkout "
                    f"{self.checkout}, which is on {_short(before)} and holds the server's commit "
                    f"{_short(server)}; the install step failed ({failed}). The checkout is left as it is.",
                )
            return said(
                UPDATED,
                f"The checkout {self.checkout} is on {_short(before)}, not on {_short(running)} which this "
                f"worker started from, and holds the server's commit {_short(server)}"
                + ("" if before == server else ", which it is ahead of")
                + "; starting again onto it.",
                before,
            )
        older = (
            f" This worker runs {_short(running)}, not the code of its checkout, which is on {_short(before)}."
            if moved
            else ""
        )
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
        if head is None or head == before:
            return said(
                NOTHING_NEWER,
                f"Not updated: the server runs {_short(server)}, and `git pull` brought nothing newer "
                f"to {self.checkout}: the server's commit is not on this checkout's branch "
                f"({self._branch_words()}).{older}",
            )

        def not_put_back(what: str, wrong: str) -> UpdateOutcome:
            return said(
                ROLLBACK_FAILED,
                f"NOT UPDATED, AND THE CHECKOUT IS NOT WHERE IT WAS: {what}, and {self.checkout} could "
                f"not be put back on {_short(before)}: {wrong}. This worker goes on running "
                f"{_short(running)}; put the checkout right by hand.",
            )

        if not self._contains(server):
            # The pull brought commits, but not the server's: another branch, a
            # fork, or a remote that does not have the server's commit yet.
            why = (
                f"`git pull` moved {self.checkout} to {_short(head)}, which does not hold the server's "
                f"commit {_short(server)}: {self._branch_words()}, and the server's commit is not there "
                "(another branch, a fork, or not pushed yet)"
            )
            wrong = self._put_back(before)
            if wrong is not None:
                return not_put_back(why, wrong)
            return said(
                SERVER_COMMIT_MISSING,
                f"Not updated: {why}. The checkout was put back on {_short(before)}.{older}",
            )
        failed = self._install_failure(head)
        if failed is not None:
            wrong = self._put_back(before)
            if wrong is not None:
                return not_put_back(f"the install step failed ({failed})", wrong)
            return said(
                INSTALL_FAILED,
                f"Not updated: the install step failed ({failed}); "
                f"the checkout was put back on {_short(before)}.{older}",
            )
        return said(
            UPDATED,
            f"Updated {self.checkout} from {_short(running)} to {_short(head)} "
            + (
                f"(the server runs {_short(server)})"
                if head == server
                else f"(ahead of the server, which runs {_short(server)})"
            )
            + "; starting again.",
            head,
        )

    def _install_failure(self, head: str) -> str | None:
        """Run the install step when ``head`` needs it. ``None`` when it did not fail; else why."""

        if not self._dependencies_changed(head):
            return None
        installed = self._command(
            [self._python, "-m", "pip", "install", "--quiet", "-e", str(self.checkout)],
            INSTALL_TIMEOUT_SECONDS,
        )
        if installed.returncode == 0:
            return None
        return _tail(installed.stderr or installed.stdout) or "no output"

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
