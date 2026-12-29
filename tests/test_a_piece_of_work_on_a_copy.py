"""One request, or one command, on a copy of the database (``foreman/domain/on_a_copy.py``, FOR-416).

What the API and the command line rest on: what a piece of work on a copy
writes is kept when it ends or not at all, git may only read, and off a copy
none of it does anything. That nothing reaches a real repository is in
``test_a_copy_leaves_the_repository.py``.
"""

from __future__ import annotations

import threading
from pathlib import Path

import psycopg
import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from copy_support import RealProject, copies, programs_started, rows
from foreman.api.app import LeavesTheRealRepositories
from foreman.api.context import open_store
from foreman.cli import main
from foreman.domain.childenv import run_clean
from foreman.domain.errors import DatabaseCopyError
from foreman.domain.models import Project
from foreman.domain.on_a_copy import COPY_REFUSAL, _only_reads, piece_of_work, refuse_on_a_copy
from foreman.store import ForemanStore


@pytest.fixture
def make_copy(postgres_server, tmp_path: Path):
    with copies(postgres_server, tmp_path, migrated=True) as make:
        yield make


@pytest.fixture
def copy(store: ForemanStore, make_copy) -> str:
    store.save_project(_project("kept"))
    return make_copy(store)


def _project(project_id: str) -> Project:
    return Project(id=project_id, name=project_id, repo_path=f"/nowhere/{project_id}", workflow_id="development")


def _projects(address: str) -> list[str]:
    with ForemanStore(address) as store:
        return sorted(project.id for project in store.list_projects())


# --- What it writes is kept when it ends, or not at all --------------------------------


def test_what_is_written_on_a_copy_is_kept_when_the_store_closes(copy: str) -> None:
    with piece_of_work():
        with ForemanStore(copy) as store:
            store.save_project(_project("one"))
            store.save_project(_project("two"))
            assert store.get_project("one") is not None
            assert _projects_beside(copy) == ["kept"], "nothing of it is seen before it ends"
    assert _projects(copy) == ["kept", "one", "two"]


def _projects_beside(address: str) -> list[str]:
    """As another process sees them."""

    with psycopg.connect(address) as connection:
        return sorted(row[0] for row in connection.execute("SELECT id FROM projects").fetchall())


def test_what_was_written_before_a_refusal_is_taken_back(copy: str) -> None:
    held = rows(copy)
    with piece_of_work() as work:
        with pytest.raises(DatabaseCopyError, match="real repositories"), ForemanStore(copy) as store:
            store.save_project(_project("one"))
            refuse_on_a_copy()
        assert work.refused
        # Also what is written after it, by code that caught the error and went on.
        with ForemanStore(copy) as store:
            store.save_project(_project("two"))
    assert rows(copy) == held


def test_transactions_keep_their_meaning_inside_it(copy: str) -> None:
    with piece_of_work(), ForemanStore(copy) as store:
        store.save_project(_project("one"))
        with pytest.raises(RuntimeError, match="changed my mind"), store.atomic():
            store.save_project(_project("two"))
            assert store.get_project("two") is not None
            raise RuntimeError("changed my mind")
        assert (store.get_project("one"), store.get_project("two")) != (None, None)
        assert store.get_project("two") is None

        with store.atomic(commit=False):
            store.save_project(_project("tried"))
        assert store.get_project("tried") is None

        # A statement that fails undoes itself alone, in a transaction and outside of one.
        with pytest.raises(psycopg.errors.IntegrityError):
            store._write(lambda c: c.execute("INSERT INTO projects (id) VALUES ('kept')"))
        with pytest.raises(psycopg.errors.UndefinedTable):
            store._connection.execute("SELECT * FROM no_such_table")
        with store.atomic():
            store.save_project(_project("three"))
    assert _projects(copy) == ["kept", "one", "three"]


def test_what_is_left_open_is_not_kept(copy: str) -> None:
    with piece_of_work():
        store = ForemanStore(copy)
        store.save_project(_project("one"))
        store._connection.execute("INSERT INTO copy_mark (made_at) VALUES (now())")
        store.close()
    assert _projects(copy) == ["kept", "one"]
    assert len(rows(copy)["copy_mark"]) == 1


def test_who_watches_a_copy_is_told_once_it_is_kept(copy: str) -> None:
    """The dashboard's live updates move by the notice of a commit."""

    def told(connection) -> int:
        return len(list(connection.notifies(timeout=0.3)))

    from foreman.store.postgres import CHANGE_CHANNEL

    with psycopg.connect(copy, autocommit=True) as watcher:
        watcher.execute(f'LISTEN "{CHANGE_CHANNEL}"')
        with piece_of_work(), ForemanStore(copy) as store:
            store.save_project(_project("one"))
            store.save_project(_project("two"))
            assert told(watcher) == 0
        assert told(watcher) == 1
        with piece_of_work() as work, ForemanStore(copy) as store:
            store.save_project(_project("three"))
            work.refused = True
        with piece_of_work(), ForemanStore(copy) as store:
            store.list_projects()
        assert told(watcher) == 0


# --- What git may do ---------------------------------------------------------------------


READING = [
    "status --porcelain", "diff main...HEAD -- a", "log -1 --format=%H", "show HEAD:a", "rev-parse HEAD",
    "-c core.quotePath=false diff --name-only", "-C /elsewhere ls-files", "worktree list --porcelain",
    "branch --show-current", "branch --list fix/*", "tag --list", "stash list", "symbolic-ref HEAD",
    "symbolic-ref --short refs/remotes/origin/HEAD", "config --get user.name", "config user.name",
    "remote get-url origin", "ls-remote origin", "merge-file -p a b c",
]
WRITING = [
    "commit -m x", "push origin main", "fetch origin", "worktree add x", "worktree prune", "worktree", "branch x",
    "branch -D x", "branch", "tag x", "stash", "stash pop", "symbolic-ref HEAD refs/heads/x", "symbolic-ref -d HEAD",
    "config user.name x", "config --unset user.name", "remote add x y", "update-ref refs/x HEAD", "gc", "checkout x",
    "reset --hard", "clean -fd", "merge x", "bundle create x HEAD", "hash-object -w a", "write-tree",
    "commit-tree x", "merge-file a b c", "read-tree HEAD", "diff --output=x", "log --output=x", "", "-C /elsewhere",
    "a-command-of-tomorrow",
]


@pytest.mark.parametrize("command", READING)
def test_git_reads_on_a_copy(command: str) -> None:
    assert _only_reads(command.split())


@pytest.mark.parametrize("command", WRITING)
def test_git_that_may_write_is_refused(command: str) -> None:
    """What is not known to read is taken to write."""

    assert not _only_reads(command.split())


def test_another_program_is_not_git() -> None:
    with piece_of_work(on_a_copy=True), programs_started() as started:
        with pytest.raises(DatabaseCopyError):
            run_clean(["gh", "pr", "create"])
        with pytest.raises(DatabaseCopyError):
            run_clean(["/usr/bin/git", "status"])
    assert started == []


# --- The API and the command line --------------------------------------------------------------


def test_a_route_that_goes_on_after_a_refusal_answers_with_it(copy: str) -> None:
    app = FastAPI()

    @app.post("/swallows")
    def swallows() -> dict[str, bool]:
        with open_store(copy) as store:
            store.save_project(_project("one"))
            try:
                refuse_on_a_copy()
            except DatabaseCopyError:
                pass
            store.save_project(_project("two"))
        return {"done": True}

    @app.post("/fails")
    def fails() -> None:
        try:
            refuse_on_a_copy()
        except DatabaseCopyError:
            raise KeyError("what was to be made") from None

    @app.post("/does")
    def does() -> dict[str, bool]:
        with open_store(copy) as store:
            store.save_project(_project("three"))
        return {"done": True}

    app.add_middleware(LeavesTheRealRepositories)
    client = TestClient(app)

    for route in ("/swallows", "/fails"):
        refused = client.post(route)
        assert (refused.status_code, refused.json()) == (409, {"error": COPY_REFUSAL, "code": "database_copy"})
    # A request is a piece of work of its own: the next one is not refused for it.
    assert client.post("/does").json() == {"done": True}
    assert _projects(copy) == ["kept", "three"]


@pytest.mark.parametrize(
    "command",
    [
        ["task", "cancel", "task-underway"],
        ["worktree", "prune", "project-1"],
        ["copies", "project-1"],
        ["init", "{repo}", "--name", "Real", "--spec", "docs/guide.md"],
    ],
    ids=lambda command: " ".join(command[:2]),
)
def test_a_command_on_a_copy_is_refused_as_the_dashboard_is(
    store: ForemanStore, make_copy, tmp_path: Path, capsys, command: list[str]
) -> None:
    real = RealProject(store, tmp_path / "real")
    address = make_copy(store)
    before, held = real.as_it_is(), rows(address)

    status = main([*(part.format(repo=real.repo) for part in command), "--db", address])

    said = capsys.readouterr()
    assert (status, said.err) == (1, f"foreman: {COPY_REFUSAL}\n"), said.out
    assert real.as_it_is() == before
    assert rows(address) == held


def test_a_command_that_stays_in_the_copy_is_done(store: ForemanStore, make_copy, tmp_path: Path, capsys) -> None:
    real = RealProject(store, tmp_path / "real")
    address = make_copy(store)
    before = real.as_it_is()

    for command in (
        ["backlog", "add", "project-1", "--title", "Filed"],
        ["task", "block", "task-underway", "--reason", "Wait."],
        ["db", "migrate"],
    ):
        assert main([*command, "--db", address]) == 0, capsys.readouterr().err
    assert real.as_it_is() == before
    with ForemanStore(address) as copied:
        assert "Filed" in [task.title for task in copied.list_tasks(project_id="project-1")]
        assert copied.get_task("task-underway").status == "blocked"


def test_a_thread_of_the_command_is_a_part_of_it(copy: str) -> None:
    """A thread started by hand knows nothing of the one that started it."""

    raised: list[BaseException] = []

    def beside() -> None:
        try:
            refuse_on_a_copy()
        except DatabaseCopyError as error:
            raised.append(error)

    with piece_of_work(whole_process=True) as command:
        with ForemanStore(copy):
            pass
        thread = threading.Thread(target=beside)
        thread.start()
        thread.join()
    assert raised and command.refused


# --- Off a copy --------------------------------------------------------------------------------


def test_off_a_copy_nothing_is_held_and_nothing_refused(database: str, store: ForemanStore, tmp_path: Path) -> None:
    with piece_of_work(whole_process=True) as work, ForemanStore(database) as live:
        live.save_project(_project("one"))
        assert _projects_beside(database) == ["one"], "each write is committed as it is made"
        refuse_on_a_copy()
        with programs_started() as started:
            run_clean(["git", "init", str(tmp_path / "made")], check=True, capture_output=True)
    assert started == [["git", "init", str(tmp_path / "made")]]
    assert not work.on_a_copy and not work.refused


def test_the_engine_that_makes_a_copy_is_not_on_it(store: ForemanStore, make_copy) -> None:
    """A review step of the live engine gets a copy: what the engine does goes on in the real repository."""

    store.save_project(_project("one"))
    with piece_of_work(whole_process=True) as engine:
        make_copy(store)
        refuse_on_a_copy()
    assert not engine.on_a_copy
