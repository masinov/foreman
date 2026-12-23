"""A test run in a tree with uncommitted changes is not the tests of the head (FOR-334, FOR-F203).

The test step marks such a run (``uncommitted``). The completion evidence and
the merge guard read the mark: the pass is that tree's, not the commit's, so
the merge step sends the task back through its test step.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from foreman.definitions.layers import project_definitions
from foreman.domain.actors import person_actor
from foreman.domain.merge_checks import PassOver
from foreman.domain.transitions import OVERRIDE, move_task
from foreman.engine.builtins.completion import merge_refusals
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
from foreman.repo.git import head_sha, run_git
from resume_support import make_store_project
from test_command_step import _commit, _task, _tree


def _project(tmp_path: Path, database: str, test_command: str):
    store, project, sprint, repo = make_store_project(
        tmp_path,
        database,
        settings={"test_command": test_command, "merge_approval": "auto"},
    )
    (repo / ".gitignore").write_text(".foreman/\n")
    run_git(repo, "add", ".gitignore")
    run_git(repo, "commit", "-m", "ignore the runtime context")
    task = _task(sprint, project, named_workflow="development")
    store.save_task(task)
    return store, project, task, repo


def _run(store, project, task, *, develop) -> list[str]:
    """Run the task with real built-in steps; the agent steps it visited."""

    definitions = project_definitions(store, project.id)
    orch = ForemanOrchestrator(store, roles=definitions.roles, workflows=definitions.workflows)
    visited: list[str] = []

    def fake_exec(**kwargs):
        step = kwargs["workflow_step"]
        visited.append(step)
        if step == "develop":
            develop(_tree(store, kwargs["task"]))
            return AgentExecutionResult(outcome="done", detail="built", status="completed", events=())
        return AgentExecutionResult(outcome="approve", detail="read", status="completed", events=())

    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec):
        assert orch.leases.acquire(task, project) is not None
        orch.run_task(project, store.get_task(task.id))
    return visited


def _test_facts(store, task) -> list:
    return [fact for fact in store.facts(task.id) if fact.name == "tests.result"]


def _unblock(store, task) -> None:
    Mutations(store, via="cli").unblock_task(store.get_task(task.id))


def test_a_pass_with_uncommitted_files_sends_the_task_back_to_its_tests(tmp_path: Path, database: str) -> None:
    # The tests pass only because of a file the developer never committed.
    store, project, task, repo = _project(tmp_path, database, "test -f helper.py")
    try:

        def leaves_a_file(tree: Path) -> None:
            _commit(tree, "feature.py")
            (tree / "helper.py").write_text("x = 1\n")

        _run(store, project, task, develop=leaves_a_file)
        blocked = store.get_task(task.id)
        assert blocked.status == "blocked" and "uncommitted changes" in blocked.blocked_reason
        assert blocked.completion_evidence.tests_status == "uncommitted"
        [dirty] = _test_facts(store, task)
        assert (dirty.value["exit_code"], dirty.value["uncommitted"]) == (0, True)

        # A person discards the file and unblocks the task at its merge.
        (_tree(store, task) / "helper.py").unlink()
        _unblock(store, task)
        visited = _run(store, project, task, develop=lambda tree: _commit(tree, "helper.py"))

        # The tests ran on the commit as it is, failed, and the developer fixed it.
        done = store.get_task(task.id)
        assert done.status == "done", done.blocked_reason
        assert visited == ["develop", "review"]
        _, clean, fixed = _test_facts(store, task)
        assert clean.subject.commit == dirty.subject.commit
        assert clean.value["exit_code"] == 1 and "uncommitted" not in clean.value
        assert fixed.value["exit_code"] == 0 and "uncommitted" not in fixed.value
        assert run_git(repo, "show", "main:helper.py").stdout
    finally:
        store.close()


def test_a_person_may_pass_over_tests_that_always_change_tracked_files(tmp_path: Path, database: str) -> None:
    # Running such tests again never gives a run of the commit alone.
    store, project, task, repo = _project(tmp_path, database, "echo rewritten > feature.py")
    try:
        _run(store, project, task, develop=lambda tree: _commit(tree, "feature.py"))
        run_git(_tree(store, task), "checkout", "--", "feature.py")
        # What a person's move to the merge is told, and may pass over by name.
        [(check, reason)] = merge_refusals(store, project, store.get_task(task.id))
        assert check == "proof"
        assert reason.startswith("Not merged: the tests ran with uncommitted changes.")

        head = head_sha(repo, f"refs/heads/{store.get_task(task.id).branch_name}")
        moved = store.get_task(task.id)
        move = move_task(
            moved, "merge", made_by=OVERRIDE, outcome="move", actor=person_actor("mia"),
            reason="The tests rewrite a stamp; read by hand.", subject=head,
            passed_over=(PassOver(check="proof", branch=moved.branch_name, commit=head).as_dict(),),
        )
        assert move is not None
        store.write_moves_alone([move])
        moved.pending_moves.clear()
        _unblock(store, task)
        assert _run(store, project, task, develop=pytest.fail) == []
        done = store.get_task(task.id)
        assert done.status == "done", done.blocked_reason
        assert len(_test_facts(store, task)) == 1
    finally:
        store.close()
