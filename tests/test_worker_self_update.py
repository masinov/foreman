"""A worker that keeps its own checkout at the server's commit (``--self-update``).

These open no database and run on Windows too (the CI's worker job): the
checkouts are real git repositories in a temporary folder, and the install
step is a stand-in.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from foreman.mutations import workers as worker_mutations
from foreman.program_code import checkout_commit, program_checkout
from foreman.worker import Worker, autostart
from foreman.worker import selfupdate
from foreman.worker.selfupdate import SelfUpdate, restart_program

FAKE_PYTHON = "fake-python-for-the-install-step"


def git(path: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=path,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def commit_file(clone: Path, name: str, text: str) -> str:
    (clone / name).write_text(text, encoding="utf-8")
    git(clone, "add", name)
    git(clone, "commit", "-q", "-m", f"change {name}")
    git(clone, "push", "-q", "origin", "HEAD:main")
    return git(clone, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path: Path) -> dict[str, Path]:
    """A remote, the clone its commits are made in (the server's side), and the worker's checkout."""

    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    upstream = tmp_path / "upstream"
    git(tmp_path, "clone", "-q", str(origin), str(upstream))
    git(upstream, "checkout", "-q", "-b", "main")
    commit_file(upstream, "pyproject.toml", "[project]\nname = 'x'\n")
    commit_file(upstream, "code.py", "one = 1\n")
    worker = tmp_path / "worker"
    git(tmp_path, "clone", "-q", str(origin), str(worker))
    return {"origin": origin, "upstream": upstream, "worker": worker}


class Installs:
    """The install step, as a stand-in: what it was run with, and how it ends."""

    def __init__(self, returncode: int = 0, *, reset_fails: bool = False) -> None:
        self.returncode = returncode
        self.reset_fails = reset_fails
        self.calls: list[list[str]] = []
        #: Every git command, with the environment and the keywords it was run with.
        self.git: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == FAKE_PYTHON:
            self.calls.append(list(args))
            return subprocess.CompletedProcess(args, self.returncode, "", "no such package")
        self.git.append((list(args), dict(kwargs)))
        if self.reset_fails and args[:2] == ["git", "reset"]:
            return subprocess.CompletedProcess(args, 1, "", "fatal: the index is locked")
        return selfupdate.run_bounded(args, **kwargs)


def updater(checkout: Path, installs: Installs | None = None, **kwargs: Any) -> SelfUpdate:
    return SelfUpdate(
        checkout,
        git(checkout, "rev-parse", "HEAD"),
        python=FAKE_PYTHON,
        run=installs or Installs(),
        **kwargs,
    )


# --- Looking at the server's commit -----------------------------------------------


def test_a_worker_behind_the_server_pulls_and_says_it_must_start_again(repos) -> None:
    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")
    installs = Installs()
    update = updater(worker, installs)
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")

    outcome = update.consider(server)

    assert outcome is not None and outcome.updated
    assert outcome.from_commit == before and outcome.to_commit == server
    assert git(worker, "rev-parse", "HEAD") == server
    assert "starting again" in outcome.message and server[:10] in outcome.message
    # Only the code changed: an editable install reads it without the install step.
    assert installs.calls == []
    assert outcome.to_dict()["outcome"] == "updated"


def test_the_install_step_runs_when_the_dependencies_changed(repos) -> None:
    worker = repos["worker"]
    installs = Installs()
    update = updater(worker, installs)
    server = commit_file(repos["upstream"], "pyproject.toml", "[project]\nname = 'x'\nversion = '2'\n")

    outcome = update.consider(server)

    assert outcome is not None and outcome.updated
    assert installs.calls == [[FAKE_PYTHON, "-m", "pip", "install", "--quiet", "-e", str(worker)]]


def test_a_failed_install_step_puts_the_checkout_back(repos) -> None:
    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")
    update = updater(worker, Installs(returncode=1))
    server = commit_file(repos["upstream"], "pyproject.toml", "[project]\nname = 'y'\n")

    outcome = update.consider(server)

    assert outcome is not None and outcome.outcome == "install_failed" and not outcome.updated
    assert "no such package" in outcome.message and "put back" in outcome.message
    assert git(worker, "rev-parse", "HEAD") == before
    assert git(worker, "status", "--porcelain") == ""


def test_a_worker_on_the_server_s_commit_does_nothing(repos) -> None:
    worker = repos["worker"]
    update = updater(worker)
    running = git(worker, "rev-parse", "HEAD")

    outcome = update.consider(running)

    assert outcome is not None and outcome.outcome == "up_to_date"
    assert not outcome.reported and not outcome.updated
    # A server that names no commit (not a checkout, or an older server): nothing.
    assert update.consider(None) is None


def test_a_worker_ahead_of_the_server_stays_and_does_not_look_again(repos) -> None:
    worker = repos["worker"]
    server = git(worker, "rev-parse", "HEAD")
    (worker / "code.py").write_text("one = 3\n", encoding="utf-8")
    git(worker, "commit", "-q", "-am", "the worker's own")
    update = updater(worker)

    outcome = update.consider(server)

    assert outcome is not None and outcome.outcome == "ahead" and not outcome.reported
    assert update.consider(server) is None


def test_a_checkout_with_local_changes_is_left_alone(repos) -> None:
    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")
    (worker / "code.py").write_text("one = 'mine'\n", encoding="utf-8")
    clock = {"now": 0.0}
    update = updater(worker, monotonic=lambda: clock["now"])
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")

    outcome = update.consider(server)

    assert outcome is not None and outcome.outcome == "dirty" and outcome.reported
    assert "local changes" in outcome.message and "code.py" in outcome.message
    assert git(worker, "rev-parse", "HEAD") == before
    assert (worker / "code.py").read_text(encoding="utf-8") == "one = 'mine'\n"
    # Not looked at again at every poll ...
    clock["now"] = 60.0
    assert update.consider(server) is None
    # ... but after a while, and a person has undone the change by then.
    git(worker, "checkout", "--", "code.py")
    clock["now"] = selfupdate.RETRY_SECONDS + 1
    again = update.consider(server)
    assert again is not None and again.updated


def test_an_untracked_file_does_not_stop_an_update(repos) -> None:
    worker = repos["worker"]
    (worker / "notes.txt").write_text("mine\n", encoding="utf-8")
    update = updater(worker)
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")

    outcome = update.consider(server)

    assert outcome is not None and outcome.updated
    assert (worker / "notes.txt").is_file()


def test_a_failed_pull_leaves_the_checkout_and_says_why(repos) -> None:
    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")
    # The worker's branch went another way: a fast-forward is not possible.
    (worker / "other.py").write_text("two = 2\n", encoding="utf-8")
    git(worker, "add", "other.py")
    git(worker, "commit", "-q", "-m", "another way")
    diverged = git(worker, "rev-parse", "HEAD")
    update = updater(worker)

    outcome = update.consider(server)

    assert outcome is not None and outcome.outcome == "pull_failed" and outcome.reported
    assert "git pull --ff-only" in outcome.message
    assert git(worker, "rev-parse", "HEAD") == diverged != before
    assert git(worker, "status", "--porcelain") == ""


def test_a_remote_that_cannot_be_reached_is_a_failed_pull(repos, tmp_path: Path) -> None:
    worker = repos["worker"]
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")
    git(worker, "remote", "set-url", "origin", str(tmp_path / "gone.git"))

    outcome = updater(worker).consider(server)

    assert outcome is not None and outcome.outcome == "pull_failed"


def test_a_server_commit_the_branch_does_not_have_is_nothing_newer(repos) -> None:
    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")

    outcome = updater(worker).consider("0123456789abcdef0123456789abcdef01234567")

    assert outcome is not None and outcome.outcome == "nothing_newer"
    assert git(worker, "rev-parse", "HEAD") == before


# --- Git can ask nobody anything, and cannot outlast its time -------------------------


def test_git_is_run_so_that_it_can_ask_nobody_anything(repos, monkeypatch) -> None:
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.delenv("GIT_SSH", raising=False)
    installs = Installs()
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")

    outcome = updater(repos["worker"], installs).consider(server)

    assert outcome is not None and outcome.updated
    pulls = [kwargs for args, kwargs in installs.git if args[:2] == ["git", "pull"]]
    assert len(pulls) == 1
    env = pulls[0]["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "never"
    assert env["GIT_ASKPASS"] == "echo"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    # Bounded, and through the runner that gives it no input: never ``subprocess.run``'s keywords.
    assert set(pulls[0]) == {"cwd", "timeout", "env"}


def test_a_person_s_own_ssh_command_is_kept(repos, monkeypatch) -> None:
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i /keys/mine")
    assert selfupdate.update_environment()["GIT_SSH_COMMAND"] == "ssh -i /keys/mine"
    monkeypatch.delenv("GIT_SSH_COMMAND")
    monkeypatch.setenv("GIT_SSH", "plink")
    assert "GIT_SSH_COMMAND" not in selfupdate.update_environment()
    monkeypatch.delenv("GIT_SSH")

    # The checkout's own ``core.sshCommand`` is kept too: the variable would come before it.
    worker = repos["worker"]
    git(worker, "config", "core.sshCommand", "ssh -i /keys/mine")
    installs = Installs()
    updater(worker, installs).consider(commit_file(repos["upstream"], "code.py", "one = 2\n"))
    pulls = [kwargs for args, kwargs in installs.git if args[:2] == ["git", "pull"]]
    assert pulls and "GIT_SSH_COMMAND" not in pulls[0]["env"]
    assert pulls[0]["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_a_command_gets_no_input(tmp_path: Path) -> None:
    done = selfupdate.run_bounded(
        [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], cwd=tmp_path, timeout=60
    )

    assert done.returncode == 0 and done.stdout.strip() == "''"


def _gone(pid: int) -> bool:
    if os.name == "nt":
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
        )
        return str(pid) not in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:
        # Ended, and not yet collected by whoever it was handed to.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def test_a_command_that_takes_too_long_is_ended_with_what_it_started(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    # It starts a process of its own that holds its output open, as a credential helper does.
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
        "print('asking for a password', file=sys.stderr, flush=True)\n"
        "time.sleep(120)\n"
    )
    started = time.monotonic()

    done = selfupdate.run_bounded([sys.executable, "-c", script, str(pid_file)], cwd=tmp_path, timeout=5)

    assert time.monotonic() - started < 60
    assert done.returncode == selfupdate.TIMED_OUT
    assert "longer than 5 seconds" in done.stderr and "asking for a password" in done.stderr
    grandchild = int(pid_file.read_text())
    deadline = time.monotonic() + 20
    while not _gone(grandchild) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _gone(grandchild)


def test_a_pull_that_takes_too_long_is_a_failed_pull(repos) -> None:
    class Slow(Installs):
        def __call__(self, args, **kwargs):
            if args[:2] == ["git", "pull"]:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return super().__call__(args, **kwargs)

    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")

    outcome = updater(worker, Slow()).consider(commit_file(repos["upstream"], "code.py", "one = 2\n"))

    assert outcome is not None and outcome.outcome == "pull_failed" and "longer than" in outcome.message
    assert git(worker, "rev-parse", "HEAD") == before


# --- The pull must bring the server's commit ---------------------------------------------


def on_another_branch(repos) -> str:
    """Put the worker's checkout on a branch of its own that the remote moves; the commit it is on."""

    upstream, worker = repos["upstream"], repos["worker"]
    git(upstream, "checkout", "-q", "-b", "other")
    git(upstream, "push", "-q", "origin", "other")
    git(worker, "fetch", "-q", "origin")
    git(worker, "checkout", "-q", "-b", "other", "--track", "origin/other")
    before = git(worker, "rev-parse", "HEAD")
    (upstream / "other.py").write_text("two = 2\n", encoding="utf-8")
    git(upstream, "add", "other.py")
    git(upstream, "commit", "-q", "-m", "on the other branch")
    git(upstream, "push", "-q", "origin", "other")
    git(upstream, "checkout", "-q", "main")
    return before


def test_a_pull_that_does_not_bring_the_server_s_commit_is_undone(repos) -> None:
    worker = repos["worker"]
    before = on_another_branch(repos)
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")
    update = updater(worker)

    outcome = update.consider(server)

    assert outcome is not None and outcome.outcome == "server_commit_missing"
    assert outcome.reported and not outcome.updated
    assert "branch other" in outcome.message and "origin/other" in outcome.message
    assert "put back" in outcome.message and server[:10] in outcome.message
    assert git(worker, "rev-parse", "HEAD") == before
    assert git(worker, "status", "--porcelain") == ""
    assert not (worker / "other.py").exists()


def test_a_checkout_that_cannot_be_put_back_is_said_loudly_and_not_started_again(repos) -> None:
    worker = repos["worker"]
    before = on_another_branch(repos)
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")

    outcome = updater(worker, Installs(reset_fails=True)).consider(server)

    assert outcome is not None and outcome.outcome == "rollback_failed"
    assert outcome.reported and not outcome.updated
    assert "NOT WHERE IT WAS" in outcome.message and "index is locked" in outcome.message
    assert before[:10] in outcome.message
    assert git(worker, "rev-parse", "HEAD") != before


def test_a_failed_install_whose_checkout_cannot_be_put_back_does_not_start_again(repos) -> None:
    worker = repos["worker"]
    before = git(worker, "rev-parse", "HEAD")
    server = commit_file(repos["upstream"], "pyproject.toml", "[project]\nname = 'y'\n")
    clock = {"now": 0.0}
    update = updater(worker, Installs(returncode=1, reset_fails=True), monotonic=lambda: clock["now"])

    outcome = update.consider(server)

    assert outcome is not None and outcome.outcome == "rollback_failed" and not outcome.updated
    assert "no such package" in outcome.message and "could not be put back" in outcome.message
    assert git(worker, "rev-parse", "HEAD") == server != before
    # Later it holds the server's commit, but its install step still fails: never started again.
    clock["now"] = selfupdate.RETRY_SECONDS + 1
    again = update.consider(server)
    assert again is not None and again.outcome == "install_failed" and not again.updated
    assert "older code than its checkout" in again.message


def test_a_pull_that_goes_past_the_server_s_commit_says_it_is_ahead(repos) -> None:
    worker = repos["worker"]
    server = commit_file(repos["upstream"], "code.py", "one = 2\n")
    newest = commit_file(repos["upstream"], "code.py", "one = 3\n")

    outcome = updater(worker).consider(server)

    assert outcome is not None and outcome.updated and outcome.to_commit == newest
    assert "ahead of the server" in outcome.message and server[:10] in outcome.message


# --- A checkout moved under the running program ----------------------------------------


def test_a_checkout_moved_by_hand_onto_the_server_s_commit_starts_the_worker_again(repos) -> None:
    worker = repos["worker"]
    installs = Installs()
    update = updater(worker, installs)
    started_from = update.running_commit
    server = commit_file(repos["upstream"], "pyproject.toml", "[project]\nname = 'x'\nversion = '2'\n")
    git(worker, "pull", "-q", "--ff-only")  # a person, at the worker's machine

    outcome = update.consider(server)

    assert outcome is not None and outcome.updated and outcome.reported
    assert outcome.from_commit == started_from and outcome.to_commit == server
    assert "starting again" in outcome.message and started_from[:10] in outcome.message
    # What it needs was installed before it starts again; nothing was pulled.
    assert installs.calls == [[FAKE_PYTHON, "-m", "pip", "install", "--quiet", "-e", str(worker)]]
    assert not [args for args, _ in installs.git if args[:2] == ["git", "pull"]]


def test_a_checkout_moved_after_it_was_ahead_is_still_noticed(repos) -> None:
    worker = repos["worker"]
    server = git(worker, "rev-parse", "HEAD")
    clock = {"now": 0.0}
    update = updater(worker, monotonic=lambda: clock["now"])
    update.running_commit = commit_file(repos["upstream"], "code.py", "one = 2\n")
    git(worker, "pull", "-q", "--ff-only")
    # It runs what its checkout is on, which is ahead of the server: said once.
    assert update.consider(server).outcome == "ahead"
    clock["now"] = selfupdate.RETRY_SECONDS + 1
    assert update.consider(server) is None

    commit_file(repos["upstream"], "code.py", "one = 3\n")
    git(worker, "pull", "-q", "--ff-only")
    clock["now"] = 2 * selfupdate.RETRY_SECONDS + 2
    outcome = update.consider(server)

    assert outcome is not None and outcome.updated and "which it is ahead of" in outcome.message


# --- What the server keeps ---------------------------------------------------------------


def test_the_server_keeps_a_report_as_one_line_without_control_characters() -> None:
    class Store:
        kept: dict[str, Any] = {}

        def record_worker_self_update(self, worker_id: str, report: dict[str, Any]) -> None:
            Store.kept = report

    class TheWorker:
        id = "w1"

    kept = worker_mutations.record_self_update(
        Store(),
        TheWorker(),
        {
            "outcome": "pull_failed",
            "message": "Not updated:\x1b[2J\x1b]0;owned\x07 it failed\r\nsecond\u2028line\x9b31m",
            "server_commit": "abc\x1b[31m",
            "from_commit": "a" * 40,
        },
    )

    assert kept == Store.kept
    assert kept["message"] == "Not updated: [2J ]0;owned  it failed second line 31m"
    assert kept["server_commit"] == "abc [31m"
    assert all(ch.isprintable() for ch in kept["message"] + kept["server_commit"])
    # The outcomes a worker reports are the ones the server accepts.
    assert set(selfupdate.OUTCOMES) == set(worker_mutations.SELF_UPDATE_OUTCOMES)


# --- The worker's loop ---------------------------------------------------------------


class Server:
    """The worker protocol's answers: no step, the server's commit, and what was reported."""

    def __init__(self, commit: str | None, step: dict[str, Any] | None = None) -> None:
        self.commit = commit
        self.step = step
        self.reports: list[dict[str, Any]] = []
        self.paths: list[str] = []

    def __call__(self, server, method, path, body=None, token=None, *, timeout=30.0):
        self.paths.append(path)
        if path == "/worker/poll":
            step, self.step = self.step, None
            return {"step": step, "server_code": {"version": "0.1.0", "commit": self.commit}}
        if path == "/worker/self-update":
            self.reports.append(dict(body))
            return {"self_update": body}
        raise AssertionError(f"not expected here: {path}")


class Looks:
    """A stand-in for ``SelfUpdate``: what it was asked, and what it answers."""

    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.asked: list[str | None] = []

    def consider(self, server_commit: str | None):
        self.asked.append(server_commit)
        return selfupdate.UpdateOutcome(self.outcome, f"it was {self.outcome}", server_commit or "", "abc", "def")


def run_briefly(worker: Worker, seconds: float = 0.5) -> None:
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    thread.join(seconds)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


def test_an_idle_worker_that_updated_tells_the_server_and_ends_its_loop(repos) -> None:
    worker_checkout = repos["worker"]
    server = Server(commit_file(repos["upstream"], "code.py", "one = 2\n"))
    worker = Worker(
        "https://server", "fmw_x", runners={}, call=server, poll_seconds=0.01,
        self_update=updater(worker_checkout),
    )

    assert worker.run(threading.Event()) == 0

    assert worker.restart_wanted
    assert git(worker_checkout, "rev-parse", "HEAD") == server.commit
    assert [report["outcome"] for report in server.reports] == ["updated"]
    assert server.reports[0]["to_commit"] == server.commit


def test_a_worker_that_did_not_update_says_so_and_goes_on_waiting(repos) -> None:
    looks = Looks("dirty")
    server = Server("f" * 40)
    worker = Worker(
        "https://server", "fmw_x", runners={}, call=server, poll_seconds=0.01, self_update=looks
    )

    run_briefly(worker)

    assert not worker.restart_wanted
    assert looks.asked and set(looks.asked) == {"f" * 40}
    assert server.reports and {report["outcome"] for report in server.reports} == {"dirty"}


def test_a_worker_up_to_date_tells_the_server_nothing(repos) -> None:
    looks = Looks("up_to_date")
    server = Server("f" * 40)
    worker = Worker(
        "https://server", "fmw_x", runners={}, call=server, poll_seconds=0.01, self_update=looks
    )

    run_briefly(worker, 0.2)

    assert looks.asked and server.reports == [] and not worker.restart_wanted


def test_a_worker_never_updates_while_a_step_runs_or_when_it_is_stopped() -> None:
    looks = Looks("updated")
    worker = Worker(
        "https://server", "fmw_x", runners={}, call=Server("f" * 40), poll_seconds=0.01,
        self_update=looks,
    )
    worker.server_commit = "f" * 40
    worker._in_a_step.set()
    assert worker._updated_between_steps() is False
    assert looks.asked == []

    stopped = Worker(
        "https://server", "fmw_x", runners={}, call=Server("f" * 40), poll_seconds=0.01,
        self_update=looks, stopped=lambda: True,
    )
    run_briefly(stopped, 0.2)
    assert looks.asked == [] and not stopped.restart_wanted


def test_without_the_flag_a_worker_never_looks() -> None:
    server = Server("f" * 40)
    worker = Worker("https://server", "fmw_x", runners={}, call=server, poll_seconds=0.01)

    run_briefly(worker, 0.2)

    assert server.reports == [] and not worker.restart_wanted
    assert worker.server_commit == "f" * 40


# --- Starting again, and at login ----------------------------------------------------


def test_starting_again_replaces_the_process_on_linux(monkeypatch) -> None:
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(selfupdate.os, "execv", lambda path, args: calls.append((path, list(args))))

    restart_program(["worker", "run", "--self-update"], python="/venv/bin/python", windows=False)

    assert calls == [("/venv/bin/python", ["/venv/bin/python", "-m", "foreman", "worker", "run", "--self-update"])]


def test_starting_again_on_windows_waits_for_the_new_program(monkeypatch) -> None:
    started: list[list[str]] = []

    class Child:
        waits = 0

        def __init__(self, command) -> None:
            started.append(list(command))

        def wait(self) -> int:
            Child.waits += 1
            if Child.waits == 1:
                raise KeyboardInterrupt  # Ctrl-C reaches both; this one waits on.
            return 3

    monkeypatch.setattr(selfupdate.subprocess, "Popen", Child)

    code = restart_program(["worker", "run", "--self-update"], python=r"C:\v\python.exe", windows=True)

    assert code == 3 and Child.waits == 2
    assert started == [[r"C:\v\python.exe", "-m", "foreman", "worker", "run", "--self-update"]]


def test_the_login_start_can_carry_the_flag() -> None:
    program = Path("/opt/foreman/venv/bin/foreman")
    assert "worker run --self-update" in autostart.autostart_text(program, windows=False, self_update=True)
    assert "worker run --self-update\r\n" in autostart.autostart_text(program, windows=True, self_update=True)
    assert "--self-update" not in autostart.autostart_text(program, windows=False)


def test_this_program_knows_its_own_checkout() -> None:
    checkout = program_checkout()
    # The tests run from the repository's checkout.
    assert checkout is not None and (checkout / "foreman" / "__init__.py").is_file()
    assert checkout_commit(checkout)


def test_a_package_inside_another_repository_is_not_its_checkout(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    package = tmp_path / "venv" / "lib" / "foreman"
    package.mkdir(parents=True)

    assert program_checkout(package) is None
