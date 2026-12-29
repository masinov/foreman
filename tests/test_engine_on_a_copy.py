"""No engine or worker starts on a copy of the database (FOR-411).

A copy keeps each project's real repository path and settings, so an engine on
it would work in the real checkout. Every way to start one is tried here on a
copy ``make_review_copy`` made, beside a project whose checkout is compared,
file by file, before and after. The copies are made on the tests' own server, so
these run where no container can be started (a review's sandbox);
``test_review_database_copy.py`` makes them in a container.
"""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.cli.common import EXIT_SCHEMA_REFUSED
from foreman.domain.errors import DatabaseCopyError
from foreman.domain.models import Project, Sprint, Task
from foreman.domain.people import hash_secret
from foreman.domain.workers import mint_worker_credential
from foreman.engine.lock import EngineLock
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.resident.serve import serve_project
from foreman.mutations import workers
from foreman.store import ForemanStore
from foreman.store.base import COPY_MARK_TABLE
from foreman.store.review_copy import _mark_as_copy, copy_failure, make_review_copy
from foreman.worker import (
    Worker,
    WorkerState,
    WorkerStopped,
    remove_worker_state,
    write_worker_state,
)
from sign_in_support import signed_in_dashboard_app
from test_workers import _call_through, _queue, _Runner

ROOT = Path(__file__).resolve().parent.parent
SENTENCE = (
    "No engine or worker runs on a copy of the database: its projects name the real repositories."
)


class _TestServerContainer:
    """The container a copy is made in, played by the tests' own server."""

    socket_dir = None

    def __init__(self, server) -> None:
        self.server = server

    def ensure_running(self) -> None:
        pass

    def create_database(self, _prefix: str) -> SimpleNamespace:
        name, address = self.server.new_database(migrated=False)
        return SimpleNamespace(role=name, address=address)

    def drop(self, login: SimpleNamespace) -> None:
        self.server.drop(login.role)

    def release(self) -> None:
        pass


@pytest.fixture
def make_copy(postgres_server, tmp_path: Path):
    """Copies a store's database as a review's or a preview's is copied; dropped when the test ends."""

    made = []

    def make(store: ForemanStore) -> str:
        directory = tmp_path / f"review-{len(made)}"
        copy = make_review_copy(
            store, None, directory, container_factory=lambda: _TestServerContainer(postgres_server)
        )
        assert copy is not None, copy_failure(directory)
        made.append(copy)
        return copy.location

    yield make
    for copy in made:
        copy.drop()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The project's real checkout, with what an engine rewrites: its context, and another task's worktree."""

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "checkout", "-b", "main")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    (repo / "README.md").write_text("# The real project\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: initial commit")
    context = repo / ".foreman"
    context.mkdir()
    for name in ("context.md", "status.md"):
        (context / name).write_text(f"the live engine's {name}\n", encoding="utf-8")
    _git(repo, "worktree", "add", "-b", "fix/other", str(context / "worktrees" / "OTHER"))
    return repo


@pytest.fixture
def live(store: ForemanStore, checkout: Path) -> ForemanStore:
    """The live database: a project with work an engine would take at once."""

    store.save_project(
        Project(
            id="project-1", name="Real", repo_path=str(checkout), workflow_id="development",
            default_branch="main", settings={"test_command": "true", "merge_approval": "auto"},
        )
    )
    store.save_sprint(Sprint(id="sprint-1", project_id="project-1", title="S", status="active"))
    store.save_task(
        Task(id="task-1", sprint_id="sprint-1", project_id="project-1", title="Waiting work", status="todo")
    )
    return store


@pytest.fixture
def copy(live: ForemanStore, make_copy) -> str:
    return make_copy(live)


def _files(root: Path) -> dict[str, tuple[int, str]]:
    """Every file under ``root``, git's own too, with when it was written and what it holds."""

    return {
        str(path.relative_to(root)): (
            path.lstat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "",
        )
        for path in sorted(root.rglob("*"))
    }


def _rows(address: str) -> dict[str, int]:
    """What an engine writes to the database first."""

    with ForemanStore(address) as store:
        return {
            table: store._connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("leases", "runs", "engine_commands")
        }


NOTHING = {"leases": 0, "runs": 0, "engine_commands": 0}


# --- The mark ------------------------------------------------------------------------


def test_a_copy_says_it_is_one_and_the_live_database_does_not(live: ForemanStore, make_copy) -> None:
    tables = live._table_names()
    with ForemanStore(make_copy(live)) as copy:
        assert copy.is_copy()
        with pytest.raises(DatabaseCopyError) as refused:
            copy.refuse_on_a_copy()
        assert str(refused.value) == SENTENCE
        # What a copy is made for still works: its schema is the code's, its rows are there.
        copy.check_schema()
        assert copy.get_task("task-1").title == "Waiting work"
        # A copy of a copy has a mark of its own, not the other's beside it.
        with ForemanStore(make_copy(copy)) as second:
            assert second.is_copy()
            assert second._connection.execute(f"SELECT count(*) FROM {COPY_MARK_TABLE}").fetchone()[0] == 1

    # Nothing of it is left in the live database, which has no table to hold it.
    assert not live.is_copy()
    live.refuse_on_a_copy()
    assert live._table_names() == tables
    assert COPY_MARK_TABLE not in tables


def test_the_live_database_cannot_be_marked(live: ForemanStore) -> None:
    with pytest.raises(RuntimeError, match="already holds a project"):
        _mark_as_copy(live._connection)
    assert not live.is_copy()


def test_a_copy_that_cannot_be_marked_is_not_made(live: ForemanStore, postgres_server, tmp_path: Path) -> None:
    with mock.patch("foreman.store.review_copy._mark_as_copy", side_effect=RuntimeError("no mark")):
        made = make_review_copy(
            live, None, tmp_path / "r", container_factory=lambda: _TestServerContainer(postgres_server)
        )
    assert made is None
    assert "no mark" in (copy_failure(tmp_path / "r") or "")


# --- The dashboard and the API ---------------------------------------------------------


@pytest.mark.parametrize("prefix", ["/api/v1", "/api"])
@pytest.mark.parametrize("body", [{}, {"task_id": "task-1"}], ids=["start-worker", "run-next"])
def test_the_dashboard_on_a_copy_starts_nothing(copy: str, checkout: Path, prefix: str, body: dict) -> None:
    client = TestClient(signed_in_dashboard_app(copy), base_url="https://testserver")
    before = _files(checkout)

    with mock.patch("subprocess.Popen") as started:
        answer = client.post(f"{prefix}/projects/project-1/agent/start", json=body)

    assert answer.status_code == 409
    # The envelope every refusal has: the page shows its sentence.
    assert answer.json() == {"error": SENTENCE, "code": "database_copy"}
    started.assert_not_called()
    assert _files(checkout) == before
    assert _rows(copy) == NOTHING


def test_the_dashboard_on_the_live_database_still_starts_one(live: ForemanStore) -> None:
    client = TestClient(signed_in_dashboard_app(live.location), base_url="https://testserver")

    with mock.patch("subprocess.Popen") as started:
        started.return_value.pid = 4242
        answer = client.post("/api/v1/projects/project-1/agent/start", json={})

    assert answer.status_code == 200 and answer.json()["spawned"] is True
    assert started.call_args.args[0][1:] == ["serve", "project-1"]


# --- The programs ------------------------------------------------------------------------


@pytest.fixture
def foreman(tmp_path: Path):
    """Run ``foreman`` as a process, with a ``claude`` that notes that it was started."""

    programs = tmp_path / "programs"
    programs.mkdir()
    noted = tmp_path / "agent-started"
    claude = programs / "claude"
    claude.write_text(f"#!/bin/sh\necho started >> '{noted}'\nexit 1\n", encoding="utf-8")
    claude.chmod(0o755)

    def run(address: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "foreman", *args],
            cwd=ROOT, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
            env={
                **os.environ,
                "FOREMAN_DATABASE_URL": address,
                "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
            },
        )

    run.agent_started = noted
    return run


@pytest.mark.parametrize(
    "command",
    [
        ("serve", "project-1"),
        ("serve", "project-1", "--once"),
        ("serve", "project-1", "--check"),
        ("run", "project-1"),
        ("run", "project-1", "--task", "task-1"),
    ],
    ids=" ".join,
)
def test_an_engine_refuses_to_run_on_a_copy(copy: str, checkout: Path, foreman, command: tuple[str, ...]) -> None:
    before = _files(checkout)

    ended = foreman(copy, *command)

    # The status systemd does not start a unit again for: a restart would not help.
    assert ended.returncode == EXIT_SCHEMA_REFUSED, ended.stderr
    assert ended.stderr.strip() == SENTENCE
    assert ended.stdout == ""
    assert not foreman.agent_started.exists()
    assert _files(checkout) == before
    assert _rows(copy) == NOTHING


@pytest.mark.parametrize("command", ["serve", "run"])
def test_a_copy_at_another_schema_is_refused_as_a_copy(
    copy: str, checkout: Path, foreman, command: str
) -> None:
    """The refusal of a schema is written to ``serve.log``, in the project's real checkout."""

    with ForemanStore(copy) as held:
        held._connection.execute(
            "INSERT INTO schema_migrations (version, description, applied_at) VALUES (99999, 'later', now())"
        )
    before = _files(checkout)

    ended = foreman(copy, command, "project-1")

    assert ended.stderr.strip() == SENTENCE
    assert _files(checkout) == before


def test_the_same_engine_runs_on_the_live_database(live: ForemanStore, checkout: Path, foreman) -> None:
    """What the tests above look at does change when an engine runs."""

    before = _files(checkout)

    foreman(live.location, "run", "project-1", "--task", "task-1")

    assert foreman.agent_started.exists()
    assert _files(checkout) != before
    assert _rows(live.location)["leases"] > 0


@pytest.mark.parametrize(
    "start",
    [
        lambda store: serve_project(store=store, project_id="project-1", once=True),
        lambda store: ForemanOrchestrator(store).run_project("project-1"),
        lambda store: EngineLock(store=store, project_id="project-1", holder_id="me").acquire(),
        lambda store: ForemanOrchestrator(store).leases.acquire(
            store.get_task("task-1"), store.get_project("project-1")
        ),
    ],
    ids=["serve_project", "run_project", "engine lock", "task lease"],
)
def test_the_engine_itself_refuses_a_copy(copy: str, checkout: Path, start) -> None:
    """Whoever starts it, past the command line's own check."""

    before = _files(checkout)
    with ForemanStore(copy) as held, pytest.raises(DatabaseCopyError):
        start(held)
    assert _files(checkout) == before
    assert _rows(copy) == NOTHING


# --- A worker ------------------------------------------------------------------------------


def test_a_worker_stops_at_a_server_on_a_copy(copy: str, checkout: Path) -> None:
    """It has the server's address and no database's: the server says it, and the worker does not ask again."""

    credential = mint_worker_credential()
    with ForemanStore(copy) as held:
        added = workers.add_worker(held, name="box", actor="tests")
        with pytest.raises(DatabaseCopyError):
            workers.enrol_worker(held, added.enrol_token)
        # One the copy knows all the same, and a step it could take.
        assert held.enrol_worker(
            added.worker.id, enrol_hash=added.worker.enrol_hash, credential_hash=hash_secret(credential),
            at="2026-12-29T00:00:00Z",
        )
        following = _queue(held, held.get_project("project-1"), held.get_task("task-1"))
        [step] = held._connection.execute("SELECT id, state FROM worker_steps").fetchall()
        before = _files(checkout)
        harness = _Runner(lambda _config: iter(()))
        call = _call_through(create_dashboard_app(copy))
        worker = Worker("https://testserver", credential, runners={"claude_code": harness}, call=call)

        with pytest.raises(WorkerStopped) as stopped:
            worker.run(once=True)

        assert str(stopped.value) == SENTENCE
        # Nor when it asks for the step by name.
        assert worker.run_step(step["id"]) is False
        assert harness.configs == []
        assert held.get_worker_step(step["id"]).state == step["state"]
        assert _files(checkout) == before
        following.close()


def test_the_worker_program_refuses_a_server_on_a_copy(copy: str, checkout: Path, foreman, tmp_path: Path) -> None:
    """``foreman worker enrol`` and ``foreman worker run``, at a dashboard that serves the copy."""

    with ForemanStore(copy) as held:
        token = workers.add_worker(held, name="box", actor="tests").enrol_token
    before = _files(checkout)
    with _serving(copy) as server:
        enrolled = foreman(copy, "worker", "enrol", "--server", server, "--token", token, "--no-setup")
        # A machine enrolled at the live server, whose address now serves a copy.
        write_worker_state(
            WorkerState(server=server, credential=mint_worker_credential(), name="box", worker_id="w", shared_disk=True)
        )
        try:
            ran = foreman(copy, "worker", "run")
        finally:
            remove_worker_state()

    assert (enrolled.returncode, enrolled.stderr.strip()) == (1, f"foreman: {SENTENCE}")
    assert ran.returncode == 1
    assert ran.stderr.strip().splitlines()[-1] == f"foreman: {SENTENCE}"
    assert not foreman.agent_started.exists()
    assert _files(checkout) == before
    assert _rows(copy) == NOTHING


@contextmanager
def _serving(address: str):
    """A dashboard on ``address``, on a port of this machine; its address."""

    import uvicorn

    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_dashboard_app(address), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the dashboard did not start"
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(30)
