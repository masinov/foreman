"""An engine whose code on disk moves on: it keeps what it started with, and restarts between tasks (FOR-F211)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import foreman
from foreman import data
from foreman.definitions.roles import load_roles
from foreman.definitions.workflows import load_workflows
from foreman.engine.resident import ResidentEngine
from foreman.engine.resident import new_code
from foreman.engine.resident.new_code import CodeWatch, NewCode, ask_new_code
from foreman.engine.results import ProjectRunResult
from foreman.notifications.notice import notice_for
from foreman.program_code import package_tree
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore
from test_serve import _executed, _FakeClock, _idle, _seed_project, _StubOrchestrator


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=T", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A git checkout with a ``foreman`` folder and a document beside it."""

    repo = tmp_path / "program"
    (repo / "foreman").mkdir(parents=True)
    (repo / "foreman" / "code.py").write_text("one\n", encoding="utf-8")
    (repo / "README.md").write_text("one\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    return repo


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "commit", "-qam", text.strip())


# --- What the process started with ------------------------------------------


def test_the_shipped_definitions_are_the_ones_the_process_started_with(monkeypatch) -> None:
    """The crash of 9 and 15 December: a merge put a file on disk that the running code cannot read."""

    before = set(load_workflows())

    def moved_on(self: Path, *args: object, **kwargs: object) -> str:
        if self.parent in (data.ROLES_DIR, data.WORKFLOWS_DIR):
            return 'id = "from_newer_code"\n[unknown]\n'
        return original(self, *args, **kwargs)

    original = Path.read_text
    monkeypatch.setattr(Path, "read_text", moved_on)
    monkeypatch.setattr(Path, "glob", lambda self, pattern: iter([self / "newer.toml"]))
    assert "developer" in load_roles()
    assert set(load_workflows()) == before


def test_another_directory_is_read_from_disk_each_time(tmp_path: Path) -> None:
    (tmp_path / "a.toml").write_text("one", encoding="utf-8")
    assert data.definition_files(tmp_path) == [tmp_path / "a.toml"]
    (tmp_path / "a.toml").write_text("two", encoding="utf-8")
    assert data.definition_text(tmp_path / "a.toml") == "two"


# --- Seeing newer code ------------------------------------------------------


def test_only_a_commit_that_changes_the_package_whole_on_disk_is_newer_code(checkout: Path) -> None:
    started = package_tree(checkout)
    assert started
    watch = CodeWatch(checkout, started, would_start=lambda: "")
    assert watch.look() is None

    _commit(checkout, "README.md", "two\n")
    assert watch.look() is None, "a document is not code"

    (checkout / "foreman" / "code.py").write_text("half an edit\n", encoding="utf-8")
    assert watch.look() is None, "files that are no commit's are not run"

    _commit(checkout, "foreman/code.py", "two\n")
    found = watch.look()
    assert found is not None and found.ready and found.tree == package_tree(checkout)


def test_a_refusal_stands_for_a_minute_and_newer_code_is_asked_at_once(checkout: Path) -> None:
    clock, asked = _FakeClock(), []
    answers = ["the database is older", "still older", "", ]

    def would_start() -> str:
        asked.append(clock.now)
        return answers.pop(0)

    watch = CodeWatch(
        checkout, package_tree(checkout) or "", would_start=would_start, monotonic=clock.monotonic
    )
    _commit(checkout, "foreman/code.py", "two\n")
    first, again = watch.look(), watch.look()
    assert first is not None and first == again and first.refusal == "the database is older"
    assert asked == [0.0]
    _commit(checkout, "foreman/code.py", "three\n")
    second = watch.look()
    assert second is not None and second.refusal == "still older"
    clock.now = new_code.RECHECK_SECONDS + 1
    third = watch.look()
    assert third is not None and third.ready


def test_ready_code_is_asked_once_while_tasks_end_and_again_only_to_restart(checkout: Path) -> None:
    """A pass with several places looks each second: it must not start a program each time."""

    clock, asked = _FakeClock(), []
    watch = CodeWatch(
        checkout, package_tree(checkout) or "", monotonic=clock.monotonic,
        would_start=lambda: asked.append(clock.now) or "",  # type: ignore[func-returns-value]
    )
    _commit(checkout, "foreman/code.py", "two\n")
    for _ in range(5):
        found = watch.look()
        assert found is not None and found.ready
        clock.now += 600
    assert asked == [0.0]
    assert watch.look(to_restart=True) and watch.look(to_restart=True)
    assert asked == [0.0, 3000.0]


def test_an_engine_started_over_edits_restarts_onto_the_first_whole_commit(checkout: Path, monkeypatch) -> None:
    monkeypatch.setattr(new_code, "program_checkout", lambda: checkout)
    monkeypatch.setattr(new_code, "ask_new_code", lambda arguments: "")
    (checkout / "foreman" / "code.py").write_text("an edit\n", encoding="utf-8")
    watch = new_code.watch_this_program(["serve", "p"])
    assert watch is not None and watch.look() is None
    _commit(checkout, "foreman/code.py", "an edit\n")
    assert watch.look() is not None
    monkeypatch.setattr(new_code, "program_checkout", lambda: None)
    assert new_code.watch_this_program(["serve", "p"]) is None


def test_the_new_codes_refusal_is_its_last_line_without_a_password(monkeypatch) -> None:
    def answers(returncode: int, stderr: str):
        return lambda *a, **k: subprocess.CompletedProcess(a, returncode, "", stderr)

    monkeypatch.setattr(new_code.subprocess, "run", answers(0, "a warning\n"))
    assert ask_new_code(["serve", "p", "--check"]) == ""
    monkeypatch.setattr(
        new_code.subprocess, "run", answers(78, "x\npostgresql://u:hunter2@h/db is older; migrate\n")
    )
    said = ask_new_code(["serve", "p", "--check"])
    assert "is older; migrate" in said and "hunter2" not in said
    monkeypatch.setattr(new_code.subprocess, "run", answers(3, ""))
    assert "exit code 3" in ask_new_code(["serve", "p", "--check"])

    def hangs(*args: object, **kwargs: object):
        raise subprocess.TimeoutExpired("foreman", 60)

    monkeypatch.setattr(new_code.subprocess, "run", hangs)
    assert "did not end" in ask_new_code(["serve", "p", "--check"])


# --- What the engine does ---------------------------------------------------


class _Watch:
    """Newer code that appears after so many looks."""

    def __init__(self, *found: NewCode | None) -> None:
        self._found = list(found)

    def look(self, *, to_restart: bool = False) -> NewCode | None:
        return self._found.pop(0) if len(self._found) > 1 else self._found[0]


def _resident(database: str, tmp_path: Path, orchestrator: object, watch: _Watch) -> ResidentEngine:
    store = ForemanStore(database)
    store.initialize()
    if store.get_project("project-1") is None:
        _seed_project(store, str(tmp_path), tasks=1)
    clock = _FakeClock()
    return ResidentEngine(
        store=store, project_id="project-1", orchestrator=orchestrator,  # type: ignore[arg-type]
        sleep=clock.sleep, monotonic=clock.monotonic, code_watch=watch,  # type: ignore[arg-type]
    )


def test_the_engine_ends_between_passes_to_start_again_with_ready_code(database: str, tmp_path: Path) -> None:
    orchestrator = _StubOrchestrator([_executed("task-1"), _executed("task-2")])
    engine = _resident(database, tmp_path, orchestrator, _Watch(None, NewCode("b")))
    result = engine.run()
    engine.store.close()
    assert (result.stop_reason, result.exit_code, result.passes) == ("new_code", 0, 1)
    assert [kind for kind, _ in orchestrator.engine_events] == ["engine.new_code"]


def test_ready_code_ends_a_pass_between_two_tasks(database: str, tmp_path: Path) -> None:
    engine = _resident(database, tmp_path, _StubOrchestrator([]), _Watch(NewCode("b")))
    assert engine._has_something_waiting() is True
    engine.store.close()


def test_a_refused_code_is_told_once_and_the_engine_goes_on(database: str, tmp_path: Path) -> None:
    orchestrator = _StubOrchestrator([_executed("task-1"), _executed("task-2"), EngineShutdown("SIGTERM")])
    refused = NewCode("b", "the database is older: run `foreman db migrate`")
    engine = _resident(database, tmp_path, orchestrator, _Watch(refused))
    result = engine.run()
    engine.store.close()
    assert (result.stop_reason, result.passes) == ("stopped", 3)
    ((kind, payload),) = orchestrator.engine_events
    assert kind == "engine.attention_needed"
    assert payload["trigger"] == "new_code_refused" and "foreman db migrate" in payload["reason"]


def test_a_single_pass_does_not_look_for_newer_code(database: str, tmp_path: Path) -> None:
    engine = _resident(database, tmp_path, _StubOrchestrator([_idle()]), _Watch(NewCode("b")))
    result = engine.run(once=True)
    engine.store.close()
    assert result.stop_reason == "once"


@pytest.mark.parametrize("continues", [True, False])
def test_a_shutdown_sent_during_the_restart_is_obeyed_by_the_engine_that_goes_on(
    database: str, tmp_path: Path, continues: bool
) -> None:
    orchestrator = _StubOrchestrator([EngineShutdown("SIGTERM")])
    engine = _resident(database, tmp_path, orchestrator, _Watch(None))
    engine._continues = continues
    command = engine.store.enqueue_engine_command(
        project_id="project-1", command="shutdown", requested_by="t"
    )
    result = engine.run()
    (kept,) = [c for c in engine.store.list_engine_commands("project-1") if c.id == command.id]
    engine.store.close()
    assert (result.passes, kept.status) == ((0, "completed") if continues else (1, "rejected"))


@pytest.mark.parametrize("asked_for_during_the_pass", [True, False])
def test_a_request_a_yielded_pass_did_not_start_waits_for_the_next(
    database: str, tmp_path: Path, asked_for_during_the_pass: bool
) -> None:
    """Taken by the pass while it ran, or what the pass was started for: either is kept."""

    class _Yielding(_StubOrchestrator):
        def run_project(self, project_id, *, task_id=None, maintenance=True):
            if asked_for_during_the_pass:
                _ask()
                engine._drain_commands()
                assert engine._take_place_run_request() == "task-1"
            return super().run_project(project_id, task_id=task_id, maintenance=maintenance)

    def _ask() -> None:
        engine.store.enqueue_engine_command(
            project_id="project-1", command="run_task", task_id="task-1", requested_by="t"
        )

    yielded = ProjectRunResult(
        project_id="project-1", executed_task_ids=("x",), blocked_task_ids=(), stop_reason="yielded"
    )
    orchestrator = _Yielding([yielded])
    engine = _resident(database, tmp_path, orchestrator, _Watch(None, NewCode("b")))
    if not asked_for_during_the_pass:
        _ask()
    result = engine.run()
    (kept,) = engine.store.list_engine_commands("project-1")
    engine.store.close()
    assert orchestrator.targets == [None if asked_for_during_the_pass else "task-1"]
    assert (result.stop_reason, kept.status) == ("new_code", "acknowledged")


def test_the_notice_says_what_happened_and_the_command_to_ask(database: str, tmp_path: Path) -> None:
    from foreman.domain.models import Event

    with ForemanStore(database) as store:
        store.initialize()
        project = _seed_project(store, str(tmp_path), tasks=1)
    event = Event(
        id="e", run_id=None, task_id=None, project_id=project.id, role_id="_engine",
        event_type="engine.attention_needed",
        payload={"trigger": "new_code_refused", "reason": "The new code says: older"},
    )
    notice = notice_for(event=event, project=project, task=None)
    assert "Foreman was updated" in notice.headline and notice.reason == "The new code says: older"
    assert notice.command == "foreman serve project-1 --check"


def test_with_several_places_nothing_new_starts_and_the_running_task_ends(
    database: str, tmp_path: Path
) -> None:
    from test_parallel_tasks import _engine, _HeldRunner, _in_background, _seed, _until

    runner = _HeldRunner()
    with ForemanStore(database) as seeding:
        seeding.initialize()
        _seed(seeding, tmp_path, ["Task A", "Task B", "Task C"])
    store, orchestrator = _engine(database, runner)
    code_changed = threading.Event()
    orchestrator.new_code_waits = code_changed.is_set
    try:
        thread, outcome = _in_background(orchestrator.run_project, "p")
        _until(lambda: runner.has_started("Task A") and runner.has_started("Task B"))
        code_changed.set()
        runner.release("Task A")
        runner.release("Task B")
        thread.join(timeout=120)
        assert not thread.is_alive()
        result = outcome.get("result")
        assert isinstance(result, ProjectRunResult), outcome
        assert result.stop_reason == "yielded"
        assert sorted(result.executed_task_ids) == ["tA", "tB"]
        assert not runner.has_started("Task C")
        third = store.get_task("tC")
        assert third is not None and third.status == "todo"
    finally:
        store.close()


# --- The real program -------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="exec keeps the process id only where there is an exec")
def test_a_real_engine_restarts_in_place_onto_a_definition_its_old_code_cannot_read(
    database: str, tmp_path: Path
) -> None:
    """A copy of Foreman runs; its checkout gets a definition and the code that knows it."""

    program = tmp_path / "program"
    shutil.copytree(
        Path(foreman.__file__).parent, program / "foreman",
        ignore=shutil.ignore_patterns("__pycache__", "dashboard_frontend_dist"),
    )
    (program / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    _git(program, "init", "-q")
    _git(program, "add", ".")
    _git(program, "commit", "-qm", "one")
    with ForemanStore(database) as store:
        store.initialize()
        _seed_project(store, str(tmp_path), tasks=1)

    log = tmp_path / "engine.log"
    env = {**os.environ, "FOREMAN_DB": database, "PYTHONPATH": str(program)}
    with log.open("w") as out:
        engine = subprocess.Popen(
            [sys.executable, "-m", "foreman", "serve", "project-1", "--poll-seconds", "0.2"],
            cwd=program, env=env, stdout=out, stderr=subprocess.STDOUT,
        )

    def seen(event: str) -> int:
        lines = [line for line in log.read_text().splitlines() if line.startswith("{")]
        return sum(json.loads(line)["event"] == event for line in lines)

    def until(event: str, count: int) -> None:
        deadline = time.monotonic() + 60
        while seen(event) < count:
            assert engine.poll() is None, log.read_text()[-2000:]
            assert time.monotonic() < deadline, log.read_text()[-2000:]
            time.sleep(0.1)

    try:
        until("serve.idle", 1)
        # Broken code first: the engine says so and goes on with what it has.
        roles = program / "foreman" / "definitions" / "roles.py"
        good = roles.read_text(encoding="utf-8")
        _commit(program, "foreman/definitions/roles.py", "this is not python\n")
        until("serve.new_code_refused", 1)
        assert seen("serve.started") == 1
        # Then code that reads a definition the first code would refuse.
        role = program / "foreman" / "data" / "roles" / "developer.toml"
        role.write_text('from_newer_code = "yes"\n' + role.read_text(encoding="utf-8"), encoding="utf-8")
        _commit(program, "foreman/definitions/roles.py", good + "\n# knows from_newer_code\n")
        until("serve.started", 2)
        assert engine.poll() is None, "the same process id goes on"
        assert seen("serve.crashed") == 0
    finally:
        engine.send_signal(signal.SIGTERM)
        assert engine.wait(timeout=30) == 0
