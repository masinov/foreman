"""An interrupted built-in step is finished from its record (FOR-F133, FOR-F134, FOR-F141, FOR-F142).

A built-in step that changes something outside the database (the merge lands
a commit on the default branch; ``done`` removes the task's worktree) can be
interrupted between that change and the task's closing write. What it did is
recognised from its record, or from git when the record was never written, and
is not done again; what it announces or removes follows its closing write.
"""

from __future__ import annotations

import contextlib
import subprocess
from pathlib import Path
from unittest import mock

import test_workflow_gates as gates_tests
from test_facts_written_with_records import _Flow
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.builtins.done import MarkDoneStep
from foreman.engine.builtins.merge import MergeStep
from foreman.engine.errors import TaskExecutionError
from foreman.engine.workflow_runner import builtin_steps
from foreman.mutations import Mutations
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class _Finished(_Flow):
    def _recovered_and_run(self, store: ForemanStore, repo: Path, project) -> None:
        fresh = self._orchestrator(store, repo)
        fresh.recovery.recover_orphaned_tasks(project.id)
        fresh.run_project(project.id)

    def assert_merged_once(self, store: ForemanStore, repo: Path, task) -> None:
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "done", stored.blocked_reason)
        merges = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]
        self.assertEqual(len(merges), 1, [e.payload for e in merges])
        self.assertNotIn("carried_by", merges[0].payload)
        landed = [f for f in store.facts(task.id) if f.name == "merge.landed"]
        self.assertEqual(len(landed), 1)
        out_of_merge = [
            (m.outcome, m.to_step) for m in store.transitions(task.id) if m.from_step == "merge"
        ]
        self.assertEqual(out_of_merge, [("success", "done")])
        [move] = [m for m in store.transitions(task.id) if m.from_step == "merge"]
        head = _git(repo, "rev-parse", f"refs/heads/{stored.branch_name}")
        self.assertEqual((move.subject, merges[0].payload["branch_head"]), (head, head))
        merge_commits = _git(repo, "rev-list", "--merges", "--first-parent", "main").split()
        self.assertEqual(len(merge_commits), 1)
        self.assertEqual(merges[0].payload["sha"], merge_commits[0])
        self.assertEqual(landed[0].subject.commit, merge_commits[0])
        self.assertEqual(len([e for e in store.list_events(task_id=task.id) if e.event_type == "task.completed"]), 1)


class AMergeThatLandedIsNotMergedAgain(_Finished):
    def test_stopped_after_the_merge_landed_before_its_event_then_recovered(self) -> None:
        """FOR-F142: the commit is on the default branch and nothing on record says so."""

        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo)
        real_merge = MergeStep._merge
        landed: list[bool] = []

        def merge_then_flag(step, **kwargs):
            result = real_merge(step, **kwargs)
            landed.append(result.outcome == "success")
            return result

        def shutdown_once_merged() -> None:
            if landed and landed[-1]:
                landed.clear()
                raise EngineShutdown("SIGTERM after the merge landed")

        with mock.patch.object(MergeStep, "_merge", merge_then_flag), mock.patch.object(
            builtin_steps.process, "raise_if_shutting_down", shutdown_once_merged
        ), self.assertRaises((EngineShutdown, TaskExecutionError)):
            self._orchestrator(store, repo).run_project(project.id)

        stopped = self._orchestrator(store, repo)
        stopped.leases.release(store.get_task(task.id), project)
        stored = store.get_task(task.id)
        self.assertEqual((stored.status, stored.workflow_current_step), ("in_progress", "merge"))
        self.assertEqual([e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"], [])
        self.assertEqual(len(_git(repo, "rev-list", "--merges", "main").split()), 1)

        # The merge's run is left running, as a stopped engine leaves it: once
        # it is stale, the engine started again fails it and resumes the task.
        fresh = self._orchestrator(store, repo)
        stale = store.list_runs(task_id=task.id, status="running")
        self.assertEqual([run.workflow_step for run in stale], ["merge"])
        fresh.recovery.recover_stale_running_runs(project, store.get_task(task.id), stale)
        fresh.run_project(project.id)
        self.assert_merged_once(store, repo, task)
        [merge] = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]
        self.assertTrue(merge.payload.get("recovered"))
        self.assertEqual(len(store.task_merges(project.id, store.get_task(task.id).task_key)), 1)

    def test_stopped_after_the_merge_event_before_the_move_then_recovered(self) -> None:
        """FOR-F134: the step ran again answered ``updated`` and went back to test."""

        store, repo, project, task = self._stopped_after("merge")
        self._recovered_and_run(store, repo, project)
        self.assert_merged_once(store, repo, task)
        # The run that finished the step wrote no merge: its move names the one on record, and what it rested on.
        move = next(m for m in store.transitions(task.id) if (m.from_step, m.outcome) == ("merge", "success"))
        facts = {fact.id: fact for fact in store.facts(task.id)}
        named = [facts[ref["id"]] for ref in move.rested_on if ref["kind"] == "fact"]
        self.assertEqual(
            [fact.name for fact in named], ["merge.landed", "tests.result", "review.verdict", "merge.guard"]
        )
        self.assertNotEqual(named[0].run_id, move.run_id)

    def test_a_merge_of_another_head_is_not_this_heads_merge(self) -> None:
        """The earlier merge is matched by the branch head, not by the task alone."""

        store, repo, project, task = self._stopped_after("merge")
        stored = store.get_task(task.id)
        merged_head = _git(repo, "rev-parse", f"refs/heads/{stored.branch_name}")
        from foreman.engine.builtins.merge import merge_already_landed

        self.assertIsNotNone(merge_already_landed(store, project, stored))

        # The default branch moves, and the branch is brought up to date: its
        # head is not the one merged.
        (repo / "other.txt").write_text("another task's work\n", encoding="utf-8")
        _git(repo, "add", "other.txt")
        _git(repo, "commit", "-m", "other work")
        worktree = Path(stored.worktree_path)
        _git(worktree, "merge", "--no-edit", "main")
        self.assertNotEqual(_git(repo, "rev-parse", f"refs/heads/{stored.branch_name}"), merged_head)
        self.assertIsNone(merge_already_landed(store, project, stored))

        # The step goes on as it does today: tested and reviewed again first,
        # not finished on the earlier merge.
        fresh = ForemanOrchestrator(
            store, agent_runners={"claude_code": gates_tests._ScriptedRunner([gates_tests._reviewer_sees_tests_then_approves])}
        )
        fresh.recovery.recover_orphaned_tasks(project.id)
        with contextlib.suppress(TaskExecutionError, IndexError):
            fresh.run_project(project.id)
        out_of_merge = [(m.outcome, m.to_step) for m in store.transitions(task.id) if m.from_step == "merge"]
        self.assertEqual(out_of_merge[0], ("updated", "test"), out_of_merge)


class ADoneStepAnnouncesAfterItsClosingWrite(_Finished):
    def _run_with_done_hook(self, hook):
        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo)
        real = MarkDoneStep._mark_done

        def mark_done(step, **kwargs):
            result = real(step, **kwargs)
            hook(store, task)
            return result

        with mock.patch.object(MarkDoneStep, "_mark_done", mark_done):
            with contextlib.suppress(TaskExecutionError, RuntimeError):
                self._orchestrator(store, repo).run_project(project.id)
        return store, repo, project, task

    def test_a_task_cancelled_while_its_done_step_works_is_not_announced_and_keeps_its_worktree(self) -> None:
        def cancel(store, task):
            # The cancel's own removal of the tree is held back, so that what
            # is left is what the done step did to it. A cancel is refused
            # while the engine holds the task (FOR-F198); the engine's own
            # guard is what is checked here, so this one passes the hold by.
            with (
                mock.patch.object(Mutations, "_discard_worktree", return_value=(None, None)),
                mock.patch.object(ForemanStore, "hold_task_for_change"),
            ):
                Mutations(store, via="cli", actor="olga").cancel_task(store.get_task(task.id))

        store, _, _, task = self._run_with_done_hook(cancel)
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "cancelled")
        events = [e.event_type for e in store.list_events(task_id=task.id)]
        self.assertNotIn("task.completed", events)
        self.assertNotIn("engine.worktree_removed", events)
        self.assertTrue(stored.worktree_path and Path(stored.worktree_path).is_dir())

    def test_a_done_step_run_again_after_an_error_announces_once(self) -> None:
        # An engine error after the done step's work, before its closing write.
        store, repo, project, task = self._stopped_after("done")
        stored = store.get_task(task.id)
        self.assertEqual((stored.status, stored.workflow_current_step), ("in_progress", "done"))
        events = [e.event_type for e in store.list_events(task_id=task.id)]
        self.assertNotIn("task.completed", events)
        self.assertTrue(Path(stored.worktree_path).is_dir())

        self._recovered_and_run(store, repo, project)
        stored = store.get_task(task.id)
        self.assertEqual(stored.status, "done", stored.blocked_reason)
        events = [e.event_type for e in store.list_events(task_id=task.id)]
        self.assertEqual(events.count("task.completed"), 1)
        self.assertEqual(events.count("engine.worktree_removed"), 1)
        self.assertIsNone(stored.worktree_path)
        # The announcement is the done step's, written with its closing move.
        [completed] = [e for e in store.list_events(task_id=task.id) if e.event_type == "task.completed"]
        [closing] = [m for m in store.transitions(task.id) if m.from_step == "done"]
        self.assertEqual(completed.run_id, closing.run_id)


class AGatesPauseIsWrittenWithItsWait(_Finished):
    def test_an_engine_stopped_after_a_gate_parked_the_task_has_told_of_the_wait(self) -> None:
        """The pause (what a person is told of) is in the transaction that parks the task."""

        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo, settings={"merge_approval": "human"})
        orchestrator = self._orchestrator(store, repo)
        real = orchestrator.records.complete_run

        def stopped_at_the_gate(run, **kwargs):
            if run.role_id == "_builtin:human_gate":
                raise EngineShutdown("SIGTERM once the gate parked the task")
            return real(run, **kwargs)

        with mock.patch.object(orchestrator.records, "complete_run", stopped_at_the_gate):
            with self.assertRaises((EngineShutdown, TaskExecutionError)):
                orchestrator.run_project(project.id)
        stored = store.get_task(task.id)
        self.assertEqual((stored.status, stored.workflow_current_step), ("blocked", "merge_approval"))
        paused = [e for e in store.list_events(task_id=task.id) if e.event_type == "workflow.paused"]
        self.assertEqual([(e.payload["step"], e.payload["reason"]) for e in paused], [("merge_approval", "human_gate")])
