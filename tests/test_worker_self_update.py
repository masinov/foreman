"""A worker that keeps its own checkout at the server's commit (``--self-update``).

These open no database and run on Windows too (the CI's worker job): the
checkouts are real git repositories in a temporary folder, and the install
step is a stand-in.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from foreman.domain.childenv import run_clean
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

    def __init__(self, returncode: int = 0) -> None:
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == FAKE_PYTHON:
            self.calls.append(list(args))
            return subprocess.CompletedProcess(args, self.returncode, "", "no such package")
        return run_clean(args, **kwargs)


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
