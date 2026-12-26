"""A command step runs the command its workflow names and records what it ran (ADR-0053 decision 4).

`_builtin:command` is an ordinary step: it ends with `success` (the command
ended with 0) or `failure` (anything else, a timeout included), the workflow
routes on them, and its result is a fact the engine ran (`command.result`).
The test step is the same implementation with the project's `test_command`
and the test report. Neither runs a command again on a commit it has already
passed on (ADR-0054 decision 5), unless a person sent the task to the step.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from foreman.cli import main
from foreman.definitions.layers import DefinitionError, project_definitions, save_workflow
from foreman.definitions.workflows import (
    WorkflowLoadError,
    load_workflow_text,
    workflow_text,
)
from foreman.domain.facts import ENGINE_RAN
from foreman.domain.models import Project, Run, Task
from foreman.engine import commands
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.repo.git import head_sha, merge_bases, run_git
from foreman.services.definition_forms import workflow_text_from_fields

from resume_support import init_git_repo, make_store_project, now_text


def _toml(command: str, *, extra: str = "") -> str:
    """Develop, run ``command``, review, end: the command's failure goes back to the developer."""

    return f"""\
[workflow]
id = "checked"
name = "Checked"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"

[[steps]]
id = "lint"
role = "_builtin:command"
command = {json.dumps(command)}
{extra}

[[steps]]
id = "review"
role = "code_reviewer"

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "lint"

[[transitions]]
from = "lint"
trigger = "completion:success"
to = "review"

[[transitions]]
from = "lint"
trigger = "completion:failure"
to = "develop"
carry_output = true

[[transitions]]
from = "review"
trigger = "completion:approve"
to = "done"

[[transitions]]
from = "review"
trigger = "completion:deny"
to = "develop"
carry_output = true
"""


def _project(tmp_path: Path, database: str, **settings):
    store, project, sprint, repo = make_store_project(tmp_path, database, settings=settings or None)
    (repo / ".gitignore").write_text(".foreman/\n")
    run_git(repo, "add", ".gitignore")
    run_git(repo, "commit", "-m", "ignore the runtime context")
    return store, project, sprint, repo


def _task(sprint, project, task_id: str = "task-checked", **fields) -> Task:
    fields.setdefault("task_type", "feature")
    fields.setdefault("named_workflow", "checked")
    return Task(
        id=task_id,
        sprint_id=sprint.id,
        project_id=project.id,
        title=task_id,
        acceptance_criteria="- It is checked",
        created_at=now_text(),
        **fields,
    )


def _tree(store, task) -> Path:
    return Path(store.get_task(task.id).worktree_path)


def _commit(tree: Path, name: str, text: str = "VALUE = 1\n") -> None:
    (tree / name).write_text(text)
    run_git(tree, "add", name)
    run_git(tree, "commit", "-m", f"feat: {name}")


def _run(store, project, task, *, develop, review=("approve",)) -> list[str]:
    """Run ``task`` through its workflow with real built-in steps; the agent steps visited.

    ``develop`` is called with the worktree and the number of the visit;
    ``review`` gives the reviewer's outcomes in order.
    """

    definitions = project_definitions(store, project.id)
    orch = ForemanOrchestrator(store, roles=definitions.roles, workflows=definitions.workflows)
    visited: list[str] = []
    reviews = list(review)

    def fake_exec(**kwargs):
        step = kwargs["workflow_step"]
        visited.append(step)
        if step == "develop":
            develop(_tree(store, kwargs["task"]), visited.count("develop"))
            return AgentExecutionResult(outcome="done", detail="built", status="completed", events=())
        return AgentExecutionResult(
            outcome=reviews.pop(0), detail="read", status="completed", events=()
        )

    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec):
        assert orch.leases.acquire(task, project) is not None
        orch.run_task(project, store.get_task(task.id))
    return visited


def _results(store, task) -> list:
    return [fact for fact in store.facts(task.id) if fact.name == "command.result"]


def _kinds(store, task, run_id: str) -> list[str]:
    return [event.event_type for event in store.list_events(run_id=run_id)]


# ---- the workflow's text


def test_a_command_step_without_a_command_is_refused_when_the_workflow_is_saved(tmp_path: Path, database: str) -> None:
    store, project, _, _ = _project(tmp_path, database)
    try:
        text = _toml("true").replace('command = "true"\n', "")
        with pytest.raises(DefinitionError, match="names the command it runs"):
            save_workflow(store, project.id, text, changed_by="alice")
        with pytest.raises(DefinitionError, match="names the command it runs"):
            save_workflow(
                store, project.id, _toml("true").replace('"true"', '"  "'), changed_by="alice"
            )
        saved = save_workflow(store, project.id, _toml("true"), changed_by="alice")
        assert saved.get_step("lint").command == "true"
    finally:
        store.close()


def test_only_a_command_step_names_a_command_or_its_timeout() -> None:
    roles = {"developer", "code_reviewer"}
    with pytest.raises(WorkflowLoadError, match="only a _builtin:command step names a command"):
        load_workflow_text(
            _toml("true").replace('role = "developer"', 'role = "developer"\ncommand = "ls"'),
            "checked.toml",
            available_role_ids=roles,
        )
    with pytest.raises(WorkflowLoadError, match="only a _builtin:command step names a timeout_seconds"):
        load_workflow_text(
            _toml("true").replace('role = "developer"', 'role = "developer"\ntimeout_seconds = 5'),
            "checked.toml",
            available_role_ids=roles,
        )
    for bad in ("-1", "true", '"60"', "1.5"):
        with pytest.raises(WorkflowLoadError, match="timeout_seconds is a whole number"):
            load_workflow_text(
                _toml("true", extra=f"timeout_seconds = {bad}"), "checked.toml", available_role_ids=roles
            )
    with pytest.raises(WorkflowLoadError, match="command is one line"):
        load_workflow_text(
            _toml("true").replace('command = "true"', 'command = "true\\nfalse"'),
            "checked.toml",
            available_role_ids=roles,
        )


def test_a_command_step_is_written_back_with_its_command_and_timeout() -> None:
    roles = {"developer", "code_reviewer"}
    command = 'pytest tests/unit -q --junitxml="$OUT/unit.xml"'
    workflow = load_workflow_text(
        _toml(command, extra="timeout_seconds = 600"), "checked.toml", available_role_ids=roles
    )
    step = workflow.get_step("lint")
    assert (step.command, step.timeout_seconds) == (command, 600)

    again = load_workflow_text(workflow_text(workflow), "checked.toml", available_role_ids=roles)
    assert again.get_step("lint") == step
    # A step that names no timeout has none written.
    plain = load_workflow_text(_toml("true"), "checked.toml", available_role_ids=roles)
    assert "timeout_seconds" not in workflow_text(plain)


def test_the_editors_form_keeps_a_command_it_does_not_edit() -> None:
    base = _toml("make lint", extra="timeout_seconds = 90")
    steps = [
        {"id": "develop", "role": "developer", "then": {"done": {"to": "lint"}}},
        {
            "id": "lint",
            "role": "_builtin:command",
            "then": {"success": {"to": "review"}, "failure": {"to": "develop"}},
        },
        {
            "id": "review",
            "role": "code_reviewer",
            "then": {"approve": {"to": "done"}, "deny": {"to": "develop"}},
        },
        {"id": "done", "role": "_builtin:mark_done", "then": {}},
    ]
    text = workflow_text_from_fields(base, "checked", {"name": "Checked", "steps": steps})
    kept = load_workflow_text(text, "checked.toml", available_role_ids={"developer", "code_reviewer"})
    assert (kept.get_step("lint").command, kept.get_step("lint").timeout_seconds) == ("make lint", 90)

    steps[1]["command"] = "make lint-all"
    text = workflow_text_from_fields(base, "checked", {"name": "Checked", "steps": steps})
    changed = load_workflow_text(text, "checked.toml", available_role_ids={"developer", "code_reviewer"})
    assert changed.get_step("lint").command == "make lint-all"

    # Explicit timeout_seconds: 0 is preserved, and explicit None clears a prior timeout.
    steps[1]["timeout_seconds"] = 0
    zero_text = workflow_text_from_fields(base, "checked", {"name": "Checked", "steps": steps})
    zero = load_workflow_text(zero_text, "checked.toml", available_role_ids={"developer", "code_reviewer"})
    assert zero.get_step("lint").timeout_seconds == 0

    steps[1]["timeout_seconds"] = None
    cleared_text = workflow_text_from_fields(base, "checked", {"name": "Checked", "steps": steps})
    cleared = load_workflow_text(cleared_text, "checked.toml", available_role_ids={"developer", "code_reviewer"})
    assert cleared.get_step("lint").timeout_seconds is None


def test_command_step_loader_errors_name_their_step_field_and_keep_their_message(
    tmp_path: Path, database: str
) -> None:
    from foreman.services.definitions import DefinitionService
    from foreman.services.errors import InvalidRequestError

    store, project, _, _ = _project(tmp_path, database)
    try:
        service = DefinitionService(store)
        missing_cmd_toml = (
            '[workflow]\nid = "bad_cmd"\nname = "Bad Cmd"\n\n'
            '[[steps]]\nid = "lint"\nrole = "_builtin:command"\n\n'
            '[[steps]]\nid = "done"\nrole = "_builtin:mark_done"\n\n'
            '[[transitions]]\nfrom = "lint"\ntrigger = "completion:success"\nto = "done"\n'
        )
        with pytest.raises(InvalidRequestError) as exc_info:
            service.save_project_definition(project.id, "workflow", "bad_cmd", {"text": missing_cmd_toml})
        assert exc_info.value.field == "steps.lint.command"
        assert "a _builtin:command step names the command it runs" in str(exc_info.value)

        bad_timeout_toml = (
            '[workflow]\nid = "bad_to"\nname = "Bad Timeout"\n\n'
            '[[steps]]\nid = "lint"\nrole = "_builtin:command"\ncommand = "true"\ntimeout_seconds = -1\n\n'
            '[[steps]]\nid = "done"\nrole = "_builtin:mark_done"\n\n'
            '[[transitions]]\nfrom = "lint"\ntrigger = "completion:success"\nto = "done"\n'
        )
        with pytest.raises(InvalidRequestError) as to_exc:
            service.save_project_definition(project.id, "workflow", "bad_to", {"text": bad_timeout_toml})
        assert to_exc.value.field == "steps.lint.timeout_seconds"
        assert "timeout_seconds is a whole number of seconds" in str(to_exc.value)
    finally:
        store.close()


# ---- a task through a workflow with a command step, on the server


def test_a_command_step_runs_in_the_tasks_tree_and_the_workflow_goes_on_when_it_succeeds(
    tmp_path: Path, database: str, capsys
) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        save_workflow(
            store, project.id, _toml("echo checked && test -f foreman_probe.py"), changed_by="alice"
        )
        task = _task(sprint, project)
        store.save_task(task)

        visited = _run(store, project, task, develop=lambda tree, _: _commit(tree, "foreman_probe.py"))

        assert visited == ["develop", "review"]
        done = store.get_task(task.id)
        assert done.status == "done", done.blocked_reason
        [fact] = _results(store, task)
        assert (fact.level, fact.step, fact.actor) == (ENGINE_RAN, "lint", "_builtin:command")
        assert fact.value["command"] == "echo checked && test -f foreman_probe.py"
        assert (fact.value["exit_code"], fact.value["timed_out"]) == (0, False)
        assert isinstance(fact.value["duration_seconds"], float)
        assert fact.value["output_digest"].startswith("sha256:")
        assert len(fact.value["output_digest"]) == len("sha256:") + 64
        assert fact.value["output_tail"] == "checked"
        # Its subject is the commit it ran on: the branch's head.
        assert fact.subject.commit == head_sha(tmp_path / "repo", f"refs/heads/{done.branch_name}")
        # The whole output is kept with the run, as the test step's is.
        [run] = [r for r in store.list_runs(task_id=task.id) if r.role_id == "_builtin:command"]
        assert (run.outcome, run.workflow_step) == ("success", "lint")
        assert run.commit_sha == fact.subject.commit
        kinds = _kinds(store, task, run.id)
        assert "engine.command_started" in kinds and "engine.command_output" in kinds
        [ran] = [e for e in store.list_events(run_id=run.id) if e.event_type == "engine.command_run"]
        assert ran.payload["stdout"] == "checked"
        # Not the tests: no test run is on record for the task.
        assert not [f for f in store.facts(task.id) if f.name == "tests.result"]
        # The command line carries it: the timeline shows the step with its fact.
        capsys.readouterr()
        assert main(["task", "timeline", task.id, "--db", str(store.location)]) == 0
        shown = capsys.readouterr().out
        assert "command.result" in shown and "echo checked && test -f foreman_probe.py" in shown
    finally:
        store.close()


def test_a_command_that_fails_sends_the_task_where_the_workflow_says(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        save_workflow(store, project.id, _toml("test -f fixed.txt"), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            _commit(tree, "foreman_probe.py" if visit == 1 else "fixed.txt")

        assert _run(store, project, task, develop=develop) == ["develop", "develop", "review"]

        assert store.get_task(task.id).status == "done"
        first, second = _results(store, task)
        assert (first.value["exit_code"], second.value["exit_code"]) == (1, 0)
        assert first.subject.commit != second.subject.commit
        outcomes = [
            r.outcome for r in store.list_runs(task_id=task.id) if r.role_id == "_builtin:command"
        ]
        assert sorted(outcomes) == ["failure", "success"]
    finally:
        store.close()


# ---- how a command ends


def _repo_project(tmp_path: Path) -> tuple[Project, Path]:
    repo = tmp_path / "plain"
    init_git_repo(repo)
    return Project(id="p", name="p", repo_path=str(repo), workflow_id="development"), repo


def test_a_command_that_passes_its_time_limit_fails_and_is_recorded_as_a_timeout(tmp_path: Path) -> None:
    project, repo = _repo_project(tmp_path)
    started = time.monotonic()

    result = BuiltinExecutor().execute(
        "_builtin:command",
        project=project,
        task=Task(id="t", sprint_id="s", project_id="p", title="t"),
        step_id="lint",
        carried_output=None,
        working_dir=repo,
        command="echo before && sleep 30",
        timeout_seconds=1,
    )

    assert time.monotonic() - started < 15
    assert result.outcome == "failure"
    assert result.detail.startswith("Command timed out after 1s and was killed.")
    [ran] = [e for e in result.events if e.event_type == "engine.command_run"]
    assert (ran.payload["timed_out"], ran.payload["exit_code"], ran.payload["passed"]) == (True, None, False)
    assert ran.payload["stdout"] == "before"
    assert ran.payload["head_sha"] == head_sha(repo)


def test_a_stop_ends_the_command_and_what_it_started_and_nothing_else(tmp_path: Path) -> None:
    project, repo = _repo_project(tmp_path)

    class Stopped(Exception):
        pass

    pid_file = tmp_path / "child.pid"

    def stop() -> None:
        # Once the command has started its child and said which: a tick may come
        # before the shell has got that far. If it never does, the command's own
        # time limit ends it and no Stopped is raised.
        if pid_file.exists() and pid_file.read_text().endswith("\n"):
            raise Stopped()

    # Another task's process: its own group, as every step's command has.
    bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        with patch("foreman.engine.commands.TICK_SECONDS", 0.2):
            with pytest.raises(Stopped):
                BuiltinExecutor().execute(
                    "_builtin:command",
                    project=project,
                    task=Task(id="t", sprint_id="s", project_id="p", title="t"),
                    step_id="lint",
                    carried_output=None,
                    working_dir=repo,
                    # The first sleep outlasts the first tick, as a slow machine does.
                    command=f"sleep 0.5; sleep 30 & echo $! > {pid_file}; wait",
                    timeout_seconds=60,
                    interrupt_poll=stop,
                )
        child = int(pid_file.read_text().strip())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _alive(child):
            time.sleep(0.05)
        assert not _alive(child), "what the command started outlived the Stop"
        assert bystander.poll() is None, "a Stop ended a process that was not the command's"
    finally:
        bystander.kill()
        bystander.wait()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A process that ended and was not yet reaped still answers.
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_a_step_that_reaches_the_executor_with_no_command_waits_for_a_person(tmp_path: Path) -> None:
    project, repo = _repo_project(tmp_path)
    result = BuiltinExecutor().execute(
        "_builtin:command",
        project=project,
        task=Task(id="t", sprint_id="s", project_id="p", title="t"),
        step_id="lint",
        carried_output=None,
        working_dir=repo,
    )
    assert result.outcome == "blocked"
    assert "names no command" in result.detail


# ---- a step that is entered runs, and its record says what it ran on (ADR-0054 decision 5)


def _again(tmp_path: Path, store, task) -> Path:
    """Another checkout of the finished task's commit."""

    tree = tmp_path / "again"
    # Detached: the task's own tree may still hold the branch.
    branch = store.get_task(task.id).branch_name
    run_git(tmp_path / "repo", "worktree", "add", "-q", "--detach", str(tree), branch)
    return tree


def _recorded_step(store, project, task, tree: Path, command: str, run_id: str):
    """The command step on a run of its own, each event saved with its fact, as the engine does."""

    run = Run(
        id=run_id,
        task_id=task.id,
        project_id=project.id,
        role_id="_builtin:command",
        workflow_step="lint",
        agent_backend="builtin",
        status="running",
        created_at=now_text(),
    )
    store.save_run(run)
    runner = ForemanOrchestrator(store).runner
    current = store.get_task(task.id)
    return BuiltinExecutor().execute(
        "_builtin:command",
        project=project,
        task=current,
        step_id="lint",
        carried_output=None,
        store=store,
        working_dir=tree,
        command=command,
        event_recorder=lambda record: runner.persist_builtin_event(run, record, task=current),
    )


def test_a_command_step_that_is_entered_runs_whatever_is_on_record(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        marker = tmp_path / "ran.log"
        save_workflow(store, project.id, _toml(f"echo ran >> {marker}"), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            # The second visit answers the reviewer and changes nothing.
            if visit == 1:
                _commit(tree, "foreman_probe.py")

        _run(store, project, task, develop=develop, review=("deny", "approve"))

        # The same commit both times, a pass on record the second time: it ran.
        assert marker.read_text().splitlines() == ["ran", "ran"]
        first, second = _results(store, task)
        assert first.subject.commit == second.subject.commit
        assert (first.value["exit_code"], second.value["exit_code"]) == (0, 0)
        for run_id in (first.run_id, second.run_id):
            assert "engine.command_started" in _kinds(store, task, run_id)
    finally:
        store.close()


def test_the_test_step_that_is_entered_runs_whatever_is_on_record(tmp_path: Path, database: str) -> None:
    marker = tmp_path / "tests.log"
    store, project, sprint, repo = _project(tmp_path, database, test_command=f"echo tested >> {marker}")
    try:
        task = _task(sprint, project, named_workflow=None)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            if visit == 1:
                _commit(tree, "foreman_probe.py")

        visited = _run(store, project, task, develop=develop, review=("deny", "approve"))

        assert visited.count("develop") == 2
        done = store.get_task(task.id)
        assert done.status == "done", done.blocked_reason
        assert marker.read_text().splitlines() == ["tested", "tested"]
        first, second = [f for f in store.facts(task.id) if f.name == "tests.result"]
        assert second.subject.commit == first.subject.commit
        assert (repo / "foreman_probe.py").exists()
    finally:
        store.close()


def test_a_run_in_a_tree_with_uncommitted_changes_says_so(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        command = "test -f left_behind.py"
        save_workflow(store, project.id, _toml(command), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            _commit(tree, "foreman_probe.py")
            # Left in the tree and never committed: the command passes because of it.
            (tree / "left_behind.py").write_text("x = 1\n")

        _run(store, project, task, develop=develop)

        [dirty] = _results(store, task)
        # A pass of that tree, not of the commit it names.
        assert (dirty.value["exit_code"], dirty.value["uncommitted"]) == (0, True)
        # The commit as it is: no mark, and the truth about it.
        tree = _again(tmp_path, store, task)
        clean = _recorded_step(store, project, task, tree, command, "clean")
        assert clean.outcome == "failure"
        last = _results(store, task)[-1]
        assert last.subject.commit == dirty.subject.commit
        assert last.value["exit_code"] == 1 and "uncommitted" not in last.value
    finally:
        store.close()


def test_a_command_that_changes_tracked_files_is_not_a_record_of_the_commit(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        # A fixer: it rewrites a file git tracks, and leaves a report beside it.
        command = "echo fixed > foreman_probe.py && echo ok > report.txt"
        save_workflow(store, project.id, _toml(command), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        _run(store, project, task, develop=lambda tree, _: _commit(tree, "foreman_probe.py"))

        [fixed] = _results(store, task)
        assert (fixed.value["exit_code"], fixed.value["uncommitted"]) == (0, True)
    finally:
        store.close()


def test_what_a_command_leaves_beside_the_tracked_files_does_not_mark_its_run(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        save_workflow(store, project.id, _toml("echo ok > report.txt"), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)
        _run(store, project, task, develop=lambda tree, _: _commit(tree, "foreman_probe.py"))
        [left] = _results(store, task)
        assert left.value["exit_code"] == 0 and "uncommitted" not in left.value
    finally:
        store.close()


def test_a_tree_git_cannot_read_is_not_taken_for_its_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_git_repo(repo)
    assert commands.is_the_commit(repo)
    (repo / ".git" / "index").write_bytes(b"not an index")
    assert commands.head_of(repo)
    assert not commands.is_the_commit(repo)


def test_a_start_that_cannot_be_recorded_ends_the_command(tmp_path: Path) -> None:
    started: list = []

    class Kept(commands.ServerCommands):
        def start(self, request):
            handle = super().start(request)
            started.append(handle)
            return handle

    def refuses() -> None:
        raise RuntimeError("the record could not be written")

    with pytest.raises(RuntimeError, match="could not be written"):
        commands.run_to_end(
            Kept(),
            commands.CommandRequest(command="sleep 30", working_dir=tmp_path, timeout_seconds=60),
            on_started=refuses,
            on_output=lambda _: None,
        )
    [handle] = started
    # Ended, not left running with nobody reading it.
    assert handle.proc.wait(timeout=5) != 0


# ---- a workflow that is only a command: a check of the default branch as it is


_ONLY_A_CHECK = """\
[workflow]
id = "check_only"
name = "Check only"
methodology = "development"

[[steps]]
id = "suite"
role = "_builtin:command"
command = {command}

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "suite"
trigger = "completion:success"
to = "done"
"""


def test_a_task_whose_workflow_is_one_command_checks_the_default_branch_and_ends(
    tmp_path: Path,
    database: str,
) -> None:
    store, project, sprint, repo = _project(tmp_path, database)
    try:
        save_workflow(
            store,
            project.id,
            _ONLY_A_CHECK.format(command=json.dumps("test -f README.md && git rev-parse HEAD")),
            changed_by="alice",
        )
        task = _task(sprint, project, "task-check", named_workflow="check_only")
        store.save_task(task)

        assert _run(store, project, task, develop=lambda *_: None) == []

        done = store.get_task(task.id)
        assert done.status == "done", done.blocked_reason
        [fact] = _results(store, task)
        # It ran on what the default branch holds: no agent changed anything.
        assert fact.subject.commit == head_sha(repo, "refs/heads/main")
        assert fact.value["output_tail"] == head_sha(repo, "refs/heads/main")
    finally:
        store.close()


def test_a_check_that_fails_with_no_route_for_it_leaves_the_task_for_a_person(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        save_workflow(
            store, project.id, _ONLY_A_CHECK.format(command=json.dumps("echo broken && false")), changed_by="alice"
        )
        task = _task(sprint, project, "task-check", named_workflow="check_only")
        store.save_task(task)

        assert _run(store, project, task, develop=lambda *_: None) == []

        stopped = store.get_task(task.id)
        assert stopped.status == "blocked"
        assert stopped.blocked_reason == "No transition for 'failure' at 'suite'"
        [fact] = _results(store, task)
        assert (fact.value["exit_code"], fact.value["output_tail"]) == (1, "broken")
    finally:
        store.close()


# ---- FOREMAN_TASK_BASE on the server


def _recorded_builtin(
    store,
    project,
    task,
    tree: Path,
    *,
    role: str,
    step_id: str,
    run_id: str,
    command: str | None = None,
    merges: bool | None = None,
):
    """Run ``_builtin:command`` or ``_builtin:run_tests`` with events and facts persisted as the engine does."""

    run = Run(
        id=run_id,
        task_id=task.id,
        project_id=project.id,
        role_id=role,
        workflow_step=step_id,
        agent_backend="builtin",
        status="running",
        created_at=now_text(),
    )
    store.save_run(run)
    runner = ForemanOrchestrator(store).runner
    current = store.get_task(task.id)
    return BuiltinExecutor().execute(
        role,
        project=project,
        task=current,
        step_id=step_id,
        carried_output=None,
        store=store,
        working_dir=tree,
        command=command,
        merges=merges,
        event_recorder=lambda record: runner.persist_builtin_event(run, record, task=current),
    )


def test_server_test_and_command_steps_receive_task_base_after_default_branch_moves(
    tmp_path: Path,
    database: str,
) -> None:
    probe = 'echo "BASE=${FOREMAN_TASK_BASE:-UNSET}"; git diff --name-only "$FOREMAN_TASK_BASE" HEAD'
    store, project, sprint, repo = _project(tmp_path, database, test_command=probe)
    try:
        base_sha = head_sha(repo, "refs/heads/main")
        assert base_sha
        tree = tmp_path / "task-tree"
        run_git(repo, "worktree", "add", "-q", "-b", "feat/task-base", str(tree), "main")
        _commit(tree, "task_work.py", "X = 1\n")

        # Advance the default branch after the task branched off.
        _commit(repo, "on_main.py", "M = 1\n")
        main_head = head_sha(repo, "refs/heads/main")
        assert main_head and main_head != base_sha

        task = _task(sprint, project, "task-base", branch_name="feat/task-base", worktree_path=str(tree))
        store.save_task(task)

        # A command step runs on the branch as it is, so FOREMAN_TASK_BASE is the branch point.
        cmd_result = _recorded_builtin(
            store, project, task, tree, role="_builtin:command", step_id="lint", run_id="run-cmd", command=probe
        )
        # The test step brings a behind branch up to date first, so FOREMAN_TASK_BASE moves
        # to the merged default branch head and the diff still names only the task's own file.
        test_result = _recorded_builtin(
            store, project, task, tree, role="_builtin:run_tests", step_id="test", run_id="run-test"
        )

        assert cmd_result.outcome == "success", cmd_result.detail
        assert test_result.outcome == "success", test_result.detail

        [cmd_fact] = [f for f in store.facts(task.id) if f.name == "command.result"]
        [test_fact] = [f for f in store.facts(task.id) if f.name == "tests.result"]
        assert cmd_fact.value["task_base"] == base_sha
        assert cmd_fact.value["output_tail"].splitlines() == [f"BASE={base_sha}", "task_work.py"]
        assert test_fact.value["task_base"] == main_head
        assert test_fact.value["output_tail"].splitlines() == [f"BASE={main_head}", "task_work.py"]
    finally:
        store.close()


def test_no_single_base_leaves_task_base_unset_and_still_runs_the_command(
    tmp_path: Path, make_database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even if an outer process exported FOREMAN_TASK_BASE, it must not leak.
    monkeypatch.setenv("FOREMAN_TASK_BASE", "stale-outer-base")
    check_unset = 'if [ -z "${FOREMAN_TASK_BASE+x}" ]; then echo UNSET; else echo "LEAK=$FOREMAN_TASK_BASE"; exit 2; fi'

    # 1. Default branch cannot be read.
    store, project, sprint, repo = _project(tmp_path / "missing", make_database(), test_command=check_unset)
    try:
        project.default_branch = "no-such-branch"
        store.save_project(project)
        task = _task(sprint, project, "task-missing")
        store.save_task(task)

        for role, step_id, run_id, cmd, fact_name in (
            ("_builtin:run_tests", "test", "r1", None, "tests.result"),
            ("_builtin:command", "lint", "r2", check_unset, "command.result"),
        ):
            res = _recorded_builtin(store, project, task, repo, role=role, step_id=step_id, run_id=run_id, command=cmd)
            assert res.outcome == "success", res.detail
            [fact] = [f for f in store.facts(task.id) if f.name == fact_name]
            assert fact.value["output_tail"] == "UNSET"
            assert "task_base" not in fact.value
    finally:
        store.close()

    # 2. Unrelated histories (orphan branch shares no ancestor with main).
    store, project, sprint, repo = _project(tmp_path / "orphan", make_database(), test_command=check_unset)
    try:
        orphan_tree = tmp_path / "orphan-tree"
        run_git(repo, "worktree", "add", "-q", "--detach", str(orphan_tree), "main")
        run_git(orphan_tree, "checkout", "--orphan", "feat/orphan")
        run_git(orphan_tree, "rm", "-rf", "--quiet", ".")
        _commit(orphan_tree, "alone.txt", "orphan\n")
        assert merge_bases(orphan_tree, "refs/heads/main", "HEAD") == []

        task = _task(sprint, project, "task-orphan", branch_name="feat/orphan", worktree_path=str(orphan_tree))
        store.save_task(task)

        for role, step_id, run_id, cmd, fact_name in (
            ("_builtin:run_tests", "test", "r1", None, "tests.result"),
            ("_builtin:command", "lint", "r2", check_unset, "command.result"),
        ):
            res = _recorded_builtin(
                store,
                project,
                task,
                orphan_tree,
                role=role,
                step_id=step_id,
                run_id=run_id,
                command=cmd,
                merges=False,
            )
            assert res.outcome == "success", res.detail
            [fact] = [f for f in store.facts(task.id) if f.name == fact_name]
            assert fact.value["output_tail"] == "UNSET"
            assert "task_base" not in fact.value
    finally:
        store.close()

    # 3. Several merge bases (criss-cross merge).
    store, project, sprint, repo = _project(tmp_path / "crisscross", make_database(), test_command=check_unset)
    try:
        cross_tree = tmp_path / "cross-tree"
        run_git(repo, "worktree", "add", "-q", "-b", "feat/cross", str(cross_tree), "main")
        _commit(repo, "a1.txt", "a1\n")
        a1 = head_sha(repo, "refs/heads/main")
        _commit(cross_tree, "b1.txt", "b1\n")
        b1 = head_sha(cross_tree, "HEAD")
        assert a1 and b1
        run_git(repo, "merge", "--no-ff", "-m", "merge b1 into main", b1)
        run_git(cross_tree, "merge", "--no-ff", "-m", "merge a1 into cross", a1)
        assert len(merge_bases(cross_tree, "refs/heads/main", "HEAD")) == 2

        task = _task(sprint, project, "task-cross", branch_name="feat/cross", worktree_path=str(cross_tree))
        store.save_task(task)

        for role, step_id, run_id, cmd, fact_name in (
            ("_builtin:run_tests", "test", "r1", None, "tests.result"),
            ("_builtin:command", "lint", "r2", check_unset, "command.result"),
        ):
            res = _recorded_builtin(
                store,
                project,
                task,
                cross_tree,
                role=role,
                step_id=step_id,
                run_id=run_id,
                command=cmd,
                merges=False,
            )
            assert res.outcome == "success", res.detail
            [fact] = [f for f in store.facts(task.id) if f.name == fact_name]
            assert fact.value["output_tail"] == "UNSET"
            assert "task_base" not in fact.value
    finally:
        store.close()
