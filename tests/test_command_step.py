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
from foreman.domain.transitions import OVERRIDE, STEP, Transition
from foreman.engine import commands
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.repo.git import head_sha, run_git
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


def _project(tmp_path: Path, **settings):
    store, project, sprint, repo = make_store_project(tmp_path, settings=settings or None)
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


def test_a_command_step_without_a_command_is_refused_when_the_workflow_is_saved(tmp_path: Path) -> None:
    store, project, _, _ = _project(tmp_path)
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
    with pytest.raises(WorkflowLoadError, match="only a _builtin:command step sets once_per_commit"):
        load_workflow_text(
            _toml("true").replace('role = "developer"', 'role = "developer"\nonce_per_commit = true'),
            "checked.toml",
            available_role_ids=roles,
        )
    with pytest.raises(WorkflowLoadError, match="once_per_commit must be true or false"):
        load_workflow_text(
            _toml("true", extra='once_per_commit = "yes"'), "checked.toml", available_role_ids=roles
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
        _toml(command, extra="timeout_seconds = 600\nonce_per_commit = true"),
        "checked.toml",
        available_role_ids=roles,
    )
    step = workflow.get_step("lint")
    assert (step.command, step.timeout_seconds, step.once_per_commit) == (command, 600, True)

    again = load_workflow_text(workflow_text(workflow), "checked.toml", available_role_ids=roles)
    assert again.get_step("lint") == step
    # A step that names no timeout has none written.
    plain = load_workflow_text(_toml("true"), "checked.toml", available_role_ids=roles)
    assert "timeout_seconds" not in workflow_text(plain)
    # Nor is the default written: a command runs every time unless its step says otherwise.
    assert plain.get_step("lint").once_per_commit is False
    assert "once_per_commit" not in workflow_text(plain)


def test_the_editors_form_keeps_a_command_it_does_not_edit() -> None:
    base = _toml("make lint", extra="timeout_seconds = 90\nonce_per_commit = true")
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
    assert kept.get_step("lint").once_per_commit is True

    steps[1]["command"] = "make lint-all"
    text = workflow_text_from_fields(base, "checked", {"name": "Checked", "steps": steps})
    changed = load_workflow_text(text, "checked.toml", available_role_ids={"developer", "code_reviewer"})
    assert changed.get_step("lint").command == "make lint-all"
    assert changed.get_step("lint").once_per_commit is True
    # Said false in the form, it is left out of the text, as the default is.
    steps[1]["once_per_commit"] = False
    text = workflow_text_from_fields(base, "checked", {"name": "Checked", "steps": steps})
    assert "once_per_commit" not in text


# ---- a task through a workflow with a command step, on the server


def test_a_command_step_runs_in_the_tasks_tree_and_the_workflow_goes_on_when_it_succeeds(
    tmp_path: Path, capsys
) -> None:
    store, project, sprint, _ = _project(tmp_path)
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


def test_a_command_that_fails_sends_the_task_where_the_workflow_says(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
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

    def stop() -> None:
        raise Stopped()

    # Another task's process: its own group, as every step's command has.
    bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
    pid_file = tmp_path / "child.pid"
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
                    command=f"sleep 30 & echo $! > {pid_file}; wait",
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


# ---- a pass on the same commit is read, not produced again (ADR-0054 decision 5)

#: The step says its command's result depends only on the commit.
_ONCE = "once_per_commit = true"


def _again(tmp_path: Path, store, task) -> Path:
    """Another checkout of the finished task's branch, to send the step to by hand."""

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
        once_per_commit=True,
        event_recorder=lambda record: runner.persist_builtin_event(run, record, task=current),
    )


def _enters(store, project, task, step: str, made_by: str, move_id: str) -> None:
    store.write_moves_alone(
        [
            Transition(
                id=move_id,
                project_id=project.id,
                owner_kind="task",
                owner_id=task.id,
                from_step="develop",
                to_step=step,
                outcome="done" if made_by == STEP else "moved",
                made_by=made_by,
                at=now_text(),
                actor="alice" if made_by == OVERRIDE else None,
                reason="Run it again." if made_by == OVERRIDE else None,
            )
        ]
    )


def test_a_command_runs_every_time_unless_its_step_says_once_per_commit(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        # A deploy, say: what it does is the point, not what it shows of the commit.
        save_workflow(store, project.id, _toml(f"echo deployed >> {marker}"), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            if visit == 1:
                _commit(tree, "foreman_probe.py")

        _run(store, project, task, develop=develop, review=("deny", "approve"))

        assert marker.read_text().splitlines() == ["deployed", "deployed"]
        first, second = _results(store, task)
        assert first.subject.commit == second.subject.commit
        assert "reused_from" not in first.value and "reused_from" not in second.value
    finally:
        store.close()


def test_a_failure_after_a_pass_on_the_commit_retires_the_pass(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        flag = tmp_path / "broken"
        command = f"echo ran >> {marker} && test ! -e {flag}"
        save_workflow(store, project.id, _toml(command, extra=_ONCE), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)
        _run(store, project, task, develop=lambda tree, _: _commit(tree, "foreman_probe.py"))
        tree = _again(tmp_path, store, task)
        runs = iter(range(100))

        def run_step():
            # Each visit is a run of its own, recorded with its fact, as the engine's are.
            return _recorded_step(store, project, task, tree, command, f"visit-{next(runs)}")

        # A person has it run again, and this time it fails on the same commit.
        flag.write_text("x")
        _enters(store, project, task, "lint", OVERRIDE, "by-hand")
        assert run_step().outcome == "failure"
        # The engine comes back to the step with no new commit: the pass before
        # the failure is not what is known of the commit any more.
        _enters(store, project, task, "lint", STEP, "by-the-engine")
        again = run_step()
        assert again.outcome == "failure" and "not run again" not in again.detail
        assert marker.read_text().splitlines() == ["ran", "ran", "ran"]
        # Fixed outside the commit: it runs, passes, and that pass is read after.
        flag.unlink()
        assert "not run again" not in run_step().detail
        assert "not run again" in run_step().detail
        assert marker.read_text().splitlines() == ["ran", "ran", "ran", "ran"]
    finally:
        store.close()


def test_a_run_in_a_tree_with_uncommitted_changes_is_not_a_record_of_the_commit(
    tmp_path: Path,
) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        command = f"echo ran >> {marker} && test -f left_behind.py"
        save_workflow(store, project.id, _toml(command, extra=_ONCE), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            _commit(tree, "foreman_probe.py")
            # Left in the tree and never committed: the command passes because of it.
            (tree / "left_behind.py").write_text("x = 1\n")

        _run(store, project, task, develop=develop)

        [dirty] = _results(store, task)
        assert (dirty.value["exit_code"], dirty.value["uncommitted"]) == (0, True)
        # The same commit, without the file: the pass is not read, and it fails.
        tree = _again(tmp_path, store, task)
        runs = iter(range(100))
        clean = _recorded_step(store, project, task, tree, command, f"clean-{next(runs)}")
        assert clean.outcome == "failure" and "not run again" not in clean.detail
        # And a tree with a change of its own neither reads a record nor leaves one to read.
        (tree / "left_behind.py").write_text("x = 1\n")
        for _ in range(2):
            local = _recorded_step(store, project, task, tree, command, f"local-{next(runs)}")
            assert local.outcome == "success" and "not run again" not in local.detail
        assert marker.read_text().splitlines() == ["ran"] * 4
        assert [f.value.get("uncommitted", False) for f in _results(store, task)] == [
            True, False, True, True,
        ]  # fmt: skip
    finally:
        store.close()


def test_a_command_that_changes_tracked_files_is_not_a_record_of_the_commit(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        # A fixer: it rewrites a file git tracks, and leaves a report beside it.
        command = f"echo ran >> {marker} && echo fixed > foreman_probe.py && echo ok > report.txt"
        save_workflow(store, project.id, _toml(command, extra=_ONCE), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)

        _run(store, project, task, develop=lambda tree, _: _commit(tree, "foreman_probe.py"))

        [fixed] = _results(store, task)
        assert (fixed.value["exit_code"], fixed.value["uncommitted"]) == (0, True)
        # A clean tree at the same commit is not told it passed: the command runs there.
        tree = _again(tmp_path, store, task)
        ran = _recorded_step(store, project, task, tree, command, "clean-tree")
        assert ran.outcome == "success" and "not run again" not in ran.detail
        assert marker.read_text().splitlines() == ["ran", "ran"]
    finally:
        store.close()


def test_what_a_command_leaves_beside_the_tracked_files_does_not_mark_its_run(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        save_workflow(
            store, project.id, _toml("echo ok > report.txt", extra=_ONCE), changed_by="alice"
        )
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


def test_a_command_that_passed_on_a_commit_is_not_run_again_on_it(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        save_workflow(
            store,
            project.id,
            _toml(f"echo ran >> {marker} && test -f foreman_probe.py", extra=_ONCE),
            changed_by="alice",
        )
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            # The second visit answers the reviewer and changes nothing.
            if visit == 1:
                _commit(tree, "foreman_probe.py")

        visited = _run(store, project, task, develop=develop, review=("deny", "approve"))

        assert visited == ["develop", "review", "develop", "review"]
        assert store.get_task(task.id).status == "done"
        # Run once: the second visit read the first's record.
        assert marker.read_text().splitlines() == ["ran"]
        first, second = _results(store, task)
        assert "reused_from" not in first.value
        assert second.value["reused_from"] == {
            "run_id": first.run_id, "step": "lint", "at": first.at,
        }  # fmt: skip
        assert (second.value["exit_code"], second.value["timed_out"]) == (0, False)
        assert second.value["output_digest"] == first.value["output_digest"]
        assert second.subject.commit == first.subject.commit
        assert "not run again" in second.value["output_tail"]
        # Nothing was started for it.
        assert "engine.command_started" not in _kinds(store, task, second.run_id)
        runs = [r for r in store.list_runs(task_id=task.id) if r.role_id == "_builtin:command"]
        assert [r.outcome for r in runs] == ["success", "success"]
    finally:
        store.close()


def test_a_failure_is_never_read_from_the_record(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        # What it checks is not committed, so the commit is the same both times.
        save_workflow(
            store,
            project.id,
            _toml(f"echo ran >> {marker} && test -f .foreman/ok", extra=_ONCE),
            changed_by="alice",
        )
        task = _task(sprint, project)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            if visit == 1:
                _commit(tree, "foreman_probe.py")
            else:
                (tree / ".foreman").mkdir(exist_ok=True)
                (tree / ".foreman" / "ok").write_text("ok\n")

        assert _run(store, project, task, develop=develop) == ["develop", "develop", "review"]

        assert marker.read_text().splitlines() == ["ran", "ran"]
        first, second = _results(store, task)
        assert first.subject.commit == second.subject.commit
        assert (first.value["exit_code"], second.value["exit_code"]) == (1, 0)
        assert "reused_from" not in second.value
    finally:
        store.close()


def test_a_person_who_sends_the_task_to_the_step_has_it_run(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
    try:
        marker = tmp_path / "ran.log"
        command = f"echo ran >> {marker}"
        save_workflow(store, project.id, _toml(command, extra=_ONCE), changed_by="alice")
        task = _task(sprint, project)
        store.save_task(task)
        _run(store, project, task, develop=lambda tree, _: _commit(tree, "foreman_probe.py"))
        assert marker.read_text().splitlines() == ["ran"]
        done = store.get_task(task.id)
        tree = _again(tmp_path, store, task)

        def run_step():
            return BuiltinExecutor().execute(
                "_builtin:command",
                project=project,
                task=done,
                step_id="lint",
                carried_output=None,
                store=store,
                working_dir=tree,
                command=command,
                once_per_commit=True,
            )

        # The engine's own way back to the step reads the record.
        read = run_step()
        assert read.outcome == "success" and "not run again" in read.detail
        assert marker.read_text().splitlines() == ["ran"]
        # Another command on the same commit is not that record.
        other = BuiltinExecutor().execute(
            "_builtin:command", project=project, task=done, step_id="lint", carried_output=None,
            store=store, working_dir=tree, command=f"echo other >> {marker}", once_per_commit=True,
        )  # fmt: skip
        assert other.outcome == "success" and "not run again" not in other.detail

        # A person's move to the step asks for the step, not for its record.
        store.write_moves_alone(
            [
                Transition(
                    id="move-by-hand",
                    project_id=project.id,
                    owner_kind="task",
                    owner_id=task.id,
                    from_step="review",
                    to_step="lint",
                    outcome="moved",
                    made_by=OVERRIDE,
                    at=now_text(),
                    actor="alice",
                    reason="Run it again.",
                )
            ]
        )
        ran = run_step()
        assert ran.outcome == "success" and "not run again" not in ran.detail
        assert marker.read_text().splitlines() == ["ran", "other", "ran"]
    finally:
        store.close()


def test_the_test_step_reads_its_own_pass_on_the_same_commit_and_the_merge_accepts_it(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "tests.log"
    store, project, sprint, repo = _project(tmp_path, test_command=f"echo tested >> {marker}")
    try:
        task = _task(sprint, project, named_workflow=None)
        store.save_task(task)

        def develop(tree: Path, visit: int) -> None:
            if visit == 1:
                _commit(tree, "foreman_probe.py")

        visited = _run(store, project, task, develop=develop, review=("deny", "approve"))

        assert visited.count("develop") == 2
        done = store.get_task(task.id)
        # The merge read the test step's second record as the tests of the head.
        assert done.status == "done", done.blocked_reason
        assert marker.read_text().splitlines() == ["tested"]
        first, second = [f for f in store.facts(task.id) if f.name == "tests.result"]
        assert second.value["reused_from"]["run_id"] == first.run_id
        assert second.subject.commit == first.subject.commit
        assert (repo / "foreman_probe.py").exists()
    finally:
        store.close()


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
) -> None:
    store, project, sprint, repo = _project(tmp_path)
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


def test_a_check_that_fails_with_no_route_for_it_leaves_the_task_for_a_person(tmp_path: Path) -> None:
    store, project, sprint, _ = _project(tmp_path)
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
