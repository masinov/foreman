"""The moves ledger is whole (ADR-0053 decisions 2 and 3).

A built-in step's status and its move are one write (FOR-F116): an error
between the step's result and its move leaves neither on record, or both.
Every move of a task through the development workflow, and every fact of its
steps, names the commit it is about (FOR-F117).
"""

from __future__ import annotations

import contextlib
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import test_workflow_gates as gates_tests
from foreman.engine.errors import TaskExecutionError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.workflow_runner import WorkflowRunner
from foreman.mutations import Mutations
from foreman.repo.git import GitMergeResult
from foreman.store import ForemanStore


def _is_commit(repo: Path, sha: str | None) -> bool:
    if not sha:
        return False
    found = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, capture_output=True
    )
    return found.returncode == 0


class _Flow(unittest.TestCase):
    """The development workflow end to end, with the merge gate's scripted agents."""

    # The merge gate's flows (``test_workflow_gates.py``), borrowed without their tests.
    _workspace = gates_tests.MergeGateFlowTests._workspace
    _developer = gates_tests.MergeGateFlowTests._developer
    _seed = gates_tests.MergeGateFlowTests._seed
    _paused_at_merge_gate = gates_tests.MergeGateFlowTests._paused_at_merge_gate

    def _orchestrator(self, store: ForemanStore, repo: Path) -> ForemanOrchestrator:
        return ForemanOrchestrator(
            store,
            agent_runners={
                "claude_code": gates_tests._ScriptedRunner(
                    [self._developer(repo), gates_tests._reviewer_sees_tests_then_approves]
                )
            },
        )

    def assert_every_move_and_fact_names_a_commit(self, store: ForemanStore, repo: Path, task_id: str) -> None:
        moves = store.transitions(task_id)
        self.assertTrue(moves)
        for move in moves:
            self.assertTrue(
                _is_commit(repo, move.subject),
                f"move {move.from_step} -> {move.to_step} ({move.outcome}) names {move.subject!r}",
            )
        facts = store.facts(task_id)
        self.assertTrue(facts)
        for fact in facts:
            self.assertTrue(
                _is_commit(repo, fact.subject.commit),
                f"fact {fact.name} at {fact.step} names {fact.subject.as_dict()!r}",
            )


class EveryMoveAndFactNamesItsCommit(_Flow):
    """FOR-F117."""

    def test_a_task_through_the_development_workflow(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            self._orchestrator(store, repo).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")

            self.assert_every_move_and_fact_names_a_commit(store, repo, task.id)
            moves = {(m.from_step, m.to_step): m for m in store.transitions(task.id)}
            developed = moves[("develop", "test")].subject
            # The built-ins' moves are about the commit the developer left,
            # which is the one tested and merged.
            for edge in (("test", "review"), ("merge", "done"), ("done", None)):
                self.assertEqual(moves[edge].subject, developed, edge)

    def test_a_gates_block_and_its_end(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            _, task, orchestrator = self._paused_at_merge_gate(store, repo)
            Mutations(store, via="cli", actor="olga").decide_gate(
                store.get_task(task.id), "approve", "looked at it"
            )
            orchestrator.run_project(task.project_id)
            self.assertEqual(store.get_task(task.id).status, "done")

            names = {fact.name for fact in store.facts(task.id)}
            self.assertTrue({"block.started", "block.ended"} <= names, names)
            self.assert_every_move_and_fact_names_a_commit(store, repo, task.id)

    def test_a_merge_that_blocks(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            refused = GitMergeResult(success=False, detail="The merge was refused.", refused=True)
            with mock.patch("foreman.engine.builtins.merge.merge_branch", return_value=refused):
                self._orchestrator(store, repo).run_project(project.id)
            blocked = store.get_task(task.id)
            self.assertEqual(blocked.status, "blocked", blocked.blocked_reason)

            names = {fact.name for fact in store.facts(task.id)}
            self.assertIn("block.started", names)
            self.assert_every_move_and_fact_names_a_commit(store, repo, task.id)


class BuiltinStatusAndMoveAreOneWrite(_Flow):
    """FOR-F116: an error between a built-in step's result and its move."""

    def _fails_after(self, step: str):
        real = WorkflowRunner._record_step_completed

        def record_step_completed(runner, run, project, task, step_def, current, *args, **kwargs):
            if current == step:
                raise RuntimeError(f"lost after the {step} step's result")
            return real(runner, run, project, task, step_def, current, *args, **kwargs)

        return mock.patch.object(WorkflowRunner, "_record_step_completed", record_step_completed)

    def _crash_after(self, step: str, *, merge: GitMergeResult | None = None):
        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo)
        crashed = self._orchestrator(store, repo)
        with contextlib.ExitStack() as patches:
            patches.enter_context(self._fails_after(step))
            if merge is not None:
                patches.enter_context(mock.patch("foreman.engine.builtins.merge.merge_branch", return_value=merge))
            with self.assertRaises(TaskExecutionError):
                crashed.run_project(project.id)
        # The engine that crashed is gone: its lease with it.
        crashed.leases.release(store.get_task(task.id), project)
        return store, repo, project, task

    def assert_neither_or_both(self, store: ForemanStore, task_id: str, step: str, status: str) -> None:
        stored = store.get_task(task_id)
        left = [m for m in store.transitions(task_id) if m.from_step == step]
        if left:
            self.assertEqual(stored.status, status)
        else:
            # Neither: the task is still at the step, as recovery finds it.
            self.assertEqual(
                (stored.status, stored.workflow_current_step), ("in_progress", step), stored.blocked_reason
            )

    def test_the_done_step(self) -> None:
        store, repo, project, task = self._crash_after("done")
        self.assert_neither_or_both(store, task.id, "done", "done")

        # The engine started again finishes it, with its closing move.
        fresh = self._orchestrator(store, repo)
        fresh.recovery.recover_orphaned_tasks(project.id)
        fresh.run_project(project.id)
        self.assertEqual(store.get_task(task.id).status, "done")
        closing = [m for m in store.transitions(task.id) if m.from_step == "done"]
        self.assertEqual([(m.to_step, m.outcome) for m in closing], [(None, "success")])

    def test_a_merge_that_blocks(self) -> None:
        refused = GitMergeResult(success=False, detail="The merge was refused.", refused=True)
        store, _, _, task = self._crash_after("merge", merge=refused)
        self.assert_neither_or_both(store, task.id, "merge", "blocked")
