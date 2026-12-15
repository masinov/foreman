"""A workflow without a merge step is sound, and its tasks end without a merge (ADR-0053 decision 4).

ADR-0027's rules 4 and 5 hold for a workflow that has a merge step, told by
the step's role. A task that ends through a workflow without one is done with
no merge recorded, its branch kept as what it produced; the command line, the
board and the API say it ended without a merge. Nothing reaches the default
branch from it. The same task type through a workflow with a merge step is
still refused at the end without its merge.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import httpx

from foreman.cli import main
from foreman.definitions.layers import project_definitions, save_workflow
from foreman.domain.hand_merge import ENDED_WITHOUT_MERGE_EVENT, MERGE_EVENT
from foreman.domain.models import Task
from foreman.domain.outcome_numbers import outcome_numbers
from foreman.engine.builtins.base import BuiltinResult
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.repo.git import branch_exists, head_sha, run_git
from foreman.services.task_finish import task_finish
from foreman.services.workflow_reads import describe_workflow
from foreman.store import ForemanStore

from resume_support import make_store_project, now_text
from sign_in_support import signed_in_dashboard_app

#: The manual's example: an investigation whose product is a report and a branch.
INVESTIGATION = """\
[workflow]
id = "investigation"
name = "Investigation"
methodology = "development"

[[steps]]
id = "investigate"
role = "developer"

[[steps]]
id = "review"
role = "code_reviewer"

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "investigate"
trigger = "completion:done"
to = "review"

[[transitions]]
from = "review"
trigger = "completion:approve"
to = "done"

[[transitions]]
from = "review"
trigger = "completion:deny"
to = "investigate"
carry_output = true
"""


def _task(sprint, project, task_id: str, **fields) -> Task:
    fields.setdefault("task_type", "feature")
    return Task(
        id=task_id,
        sprint_id=sprint.id,
        project_id=project.id,
        title=task_id,
        acceptance_criteria="- A report says why",
        created_at=now_text(),
        **fields,
    )


def _project(tmp_path: Path, database: str):
    store, project, sprint, repo = make_store_project(tmp_path, database)
    # As a project Foreman set up: its runtime context is not committed.
    (repo / ".gitignore").write_text(".foreman/\n")
    run_git(repo, "add", ".gitignore")
    run_git(repo, "commit", "-m", "ignore the runtime context")
    return store, project, sprint, repo


def _run(store, project, task, *, reviewer: str = "approve") -> list[str]:
    """Run ``task`` through its workflow; the developer commits a report on its branch."""

    definitions = project_definitions(store, project.id)
    orch = ForemanOrchestrator(store, roles=definitions.roles, workflows=definitions.workflows)
    visited: list[str] = []

    def fake_exec(**kwargs):
        step = kwargs["workflow_step"]
        visited.append(step)
        if step in ("investigate", "develop"):
            tree = Path(store.get_task(kwargs["task"].id).worktree_path or kwargs["task"].worktree_path)
            (tree / "docs").mkdir(exist_ok=True)
            (tree / "docs" / "report.md").write_text("# Why the queue stalls\n\nBecause.\n")
            (tree / "foreman_probe.py").write_text("VALUE = 1\n")
            run_git(tree, "add", "docs/report.md", "foreman_probe.py")
            run_git(tree, "commit", "-m", "docs: the investigation's report")
            return AgentExecutionResult(outcome="done", detail="reported", status="completed", events=())
        return AgentExecutionResult(outcome=reviewer, detail="ok", status="completed", events=())

    builtins = orch.builtin_executor.execute

    def fake_builtin(role_id, **kwargs):
        if role_id == "_builtin:run_tests":
            return BuiltinResult(outcome="success", detail="ok")
        return builtins(role_id, **kwargs)

    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec), \
            patch.object(orch.builtin_executor, "execute", side_effect=fake_builtin):
        assert orch.leases.acquire(task, project) is not None
        orch.run_task(project, store.get_task(task.id))
    return visited


def _request(database: str, method: str, path: str) -> httpx.Response:
    app = signed_in_dashboard_app(database)

    async def call():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await client.request(method, path)

    return asyncio.run(call())


def test_a_task_ends_through_a_workflow_without_a_merge(tmp_path: Path, database: str, capsys) -> None:
    store, project, sprint, repo = _project(tmp_path, database)
    database = str(store.location)
    try:
        # Saved as sound: the save refuses a workflow that is not.
        save_workflow(store, project.id, INVESTIGATION, changed_by="alice")
        task = _task(sprint, project, "task-why", named_workflow="investigation")
        store.save_task(task)
        default_before = head_sha(repo, "refs/heads/main")

        assert _run(store, project, task) == ["investigate", "review"]

        done = store.get_task(task.id)
        assert done.status == "done", done.blocked_reason
        # No merge is recorded: no merge event, no merge run.
        assert store.latest_task_event(task.id, MERGE_EVENT) is None
        assert not [run for run in store.list_runs(task_id=task.id) if run.role_id == "_builtin:merge"]
        ended = store.latest_task_event(task.id, ENDED_WITHOUT_MERGE_EVENT)
        assert ended is not None
        # Its branch is kept as what it produced; its tree is reclaimed.
        assert done.branch_name and branch_exists(repo, done.branch_name)
        branch_head = head_sha(repo, f"refs/heads/{done.branch_name}")
        assert ended.payload["head_sha"] == branch_head
        assert ended.payload["branch"] == done.branch_name
        assert run_git(repo, "show", f"{branch_head}:docs/report.md").stdout.startswith("# Why the queue stalls")
        assert done.worktree_path is None

        # Nothing reached the default branch: it is where it was, and the
        # branch's commit is not in it.
        assert head_sha(repo, "refs/heads/main") == default_before
        assert run_git(repo, "merge-base", "--is-ancestor", branch_head, "main", check=False).returncode == 1
        assert not (repo / "docs" / "report.md").exists()

        # Never read as merged: how it finished, and the outcome numbers.
        finished = task_finish(store, done)
        assert finished is not None and finished["how"] == "ended_without_merge"
        assert finished["sha"] == branch_head
        counts = outcome_numbers(
            [done], store.list_runs(task_id=task.id), store.list_events(task_id=task.id)
        ).tasks
        assert (counts.merged, counts.ended_without_merge, counts.not_finished) == (0, 1, 0)
    finally:
        store.close()

    # The command line says it.
    assert main(["task", "show", task.id, "--db", database]) == 0
    shown = capsys.readouterr().out
    assert "Finished: ended without a merge" in shown
    assert "nothing was merged, and its branch is kept" in shown
    assert main(["task", "show", task.id, "--json", "--db", database]) == 0
    assert json.loads(capsys.readouterr().out)["task"]["finished"]["how"] == "ended_without_merge"

    # The API says it, for the task and on the sprint's board.
    one = _request(database, "GET", f"/api/v1/tasks/{task.id}")
    assert one.status_code == 200, one.text
    assert one.json()["finished"]["how"] == "ended_without_merge"
    assert one.json()["finished"]["sha"] == branch_head
    board = _request(database, "GET", f"/api/v1/sprints/{sprint.id}/tasks")
    assert board.status_code == 200, board.text
    row = next(each for each in board.json()["tasks"] if each["id"] == task.id)
    assert row["finished"]["how"] == "ended_without_merge"
    # What a workflow is described with: whether it merges, and what its merge requires.
    shipped = _request(database, "GET", f"/api/v1/projects/{project.id}/workflow")
    assert shipped.status_code == 200, shipped.text
    assert shipped.json()["merges"] is True and shipped.json()["requirements"]
    with ForemanStore(database) as again:
        definitions = project_definitions(again, project.id)
        described = describe_workflow(definitions.workflows["investigation"], definitions.roles)
    assert described["merges"] is False and described["requirements"] == []

    # Once its events are pruned, its instance still says it.
    with ForemanStore(database) as again:
        with again._connection:
            again._connection.execute("DELETE FROM events WHERE task_id = %s", (task.id,))
        assert task_finish(again, again.get_task(task.id))["how"] == "ended_without_merge"


def test_the_same_task_type_through_a_workflow_with_a_merge_is_refused_at_the_end_without_it(
    tmp_path: Path,
    database: str,
) -> None:
    store, project, sprint, repo = _project(tmp_path, database)
    try:
        save_workflow(store, project.id, INVESTIGATION, changed_by="alice")
        definitions = project_definitions(store, project.id)
        orch = ForemanOrchestrator(store, roles=definitions.roles, workflows=definitions.workflows)
        default_before = head_sha(repo, "refs/heads/main")

        outcomes = {}
        for task_id, named in (("task-merges", None), ("task-reports", "investigation")):
            task = _task(sprint, project, task_id, named_workflow=named)
            store.save_task(task)
            # A step has started: the task has its workflow, and a branch with a change.
            orch._pin_task_workflow(project, task)
            run_git(repo, "branch", f"feat/{task_id}", "main")
            run_git(repo, "worktree", "add", str(tmp_path / task_id), f"feat/{task_id}")
            (tmp_path / task_id / "engine_part.py").write_text("PART = 1\n")
            run_git(tmp_path / task_id, "add", "engine_part.py")
            run_git(tmp_path / task_id, "commit", "-m", "feat: a part")
            task.branch_name = f"feat/{task_id}"
            task.status = "in_progress"
            store.save_task(task)
            # The mark-done step, without the engine telling it: it asks the task's own workflow.
            result = orch.builtin_executor.execute(
                "_builtin:mark_done",
                project=project,
                task=task,
                step_id="done",
                carried_output=None,
                store=store,
                working_dir=tmp_path / task_id,
            )
            outcomes[task_id] = (result.outcome, task.status, result.detail)

        # With a merge step (the project's development workflow): refused, as today.
        outcome, status, detail = outcomes["task-merges"]
        assert (outcome, status) == ("blocked", "blocked")
        assert detail.startswith("Not merged:")
        # Without one: done, without a merge.
        assert outcomes["task-reports"][:2] == ("success", "done")
        assert outcomes["task-reports"][2] == "Task marked done without a merge."
        assert head_sha(repo, "refs/heads/main") == default_before
    finally:
        store.close()


def test_a_project_that_changes_nothing_still_holds_its_tasks_to_their_merge(tmp_path: Path, database: str) -> None:
    """The shipped workflow: a task without the proof is refused at its merge, never ended without one."""

    store, project, sprint, repo = _project(tmp_path, database)
    try:
        task = _task(sprint, project, "task-plain")
        store.save_task(task)
        default_before = head_sha(repo, "refs/heads/main")
        assert _run(store, project, task) == ["develop", "review"]
        held = store.get_task(task.id)
        # The faked tests recorded no result: the merge's guard refuses, as it always has.
        assert held.status == "blocked"
        assert (held.blocked_reason or "").startswith("Not merged:")
        assert store.latest_task_event(task.id, "engine.completion_guard") is not None
        assert store.latest_task_event(task.id, ENDED_WITHOUT_MERGE_EVENT) is None
        assert task_finish(store, held) is None
        assert head_sha(repo, "refs/heads/main") == default_before
    finally:
        store.close()


def test_the_manuals_investigation_is_saved_from_the_command_line_and_given_to_a_task(
    tmp_path: Path, database: str, capsys
) -> None:
    store, project, _, _ = _project(tmp_path, database)
    store.close()
    path = tmp_path / "investigation.toml"
    path.write_text(INVESTIGATION)
    assert main(["workflow", "set", "proj", "--file", str(path), "--db", database]) == 0
    assert main(["backlog", "add", "proj", "--title", "Why", "--workflow", "investigation", "--db", database]) == 0
    capsys.readouterr()

    # With a merge step, rule 4 still holds: a way round the merge is refused.
    merging = INVESTIGATION.replace('id = "investigation"', 'id = "shortcut"') + """
[[steps]]
id = "land"
role = "_builtin:merge"

[[transitions]]
from = "review"
trigger = "completion:steer"
to = "land"

[[transitions]]
from = "land"
trigger = "completion:success"
to = "done"
"""
    path.write_text(merging)
    assert main(["workflow", "set", "proj", "--file", str(path), "--db", database]) == 1
    refused = capsys.readouterr()
    assert "without a successful merge" in refused.out + refused.err
