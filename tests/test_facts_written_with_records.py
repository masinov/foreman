"""Facts are written with what they record (FOR-F113, FOR-F114, FOR-F119, FOR-F121).

A fact of something that happened is written in the transaction that writes
the record of its happening: a merge's with its ``engine.merge`` event, the
tests' with their ``engine.test_run``, what an agent's step changed with its
``engine.step_changes``, a review's with its ``engine.review_recorded``, a
developer's report with its run. None waits in memory for the step's closing
write, so an engine that stops, an error after the step, or a cancel in
between loses none. An engine's fact comes only from a record the engine
itself made: a worker's stream may not carry an ``engine.*`` type.
"""

from __future__ import annotations

import contextlib
import unittest
from pathlib import Path
from unittest import mock


import test_workflow_gates as gates_tests
from test_hand_merge import HandMergeCase
from foreman.domain.facts import AGENT_SAID, ENGINE_RAN, ENGINE_SAW, PERSON_SAID, FactError
from foreman.domain.models import Event, Run
from foreman.engine.errors import TaskExecutionError
from foreman.engine.evidence import EvidenceBuilder
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.workflow_runner import WorkflowRunner
from foreman.engine.workflow_runner import base as runner_base
from foreman.mutations import MutationError, Mutations
from foreman.mutations import workers
from foreman.repo.git import GitError
from foreman.runner.base import AgentEvent
from foreman.store import ForemanStore
from foreman.store.facts import FactStore


def _names(store: ForemanStore, task_id: str) -> list[tuple[str, str, str]]:
    return [(fact.step or "", fact.name, fact.level) for fact in store.facts(task_id)]


class _Flow(unittest.TestCase):
    """The development workflow end to end, with the merge gate's scripted agents."""

    _workspace = gates_tests.MergeGateFlowTests._workspace
    _developer = gates_tests.MergeGateFlowTests._developer
    _seed = gates_tests.MergeGateFlowTests._seed

    def _orchestrator(self, store: ForemanStore, repo: Path, developer=None) -> ForemanOrchestrator:
        return ForemanOrchestrator(
            store,
            agent_runners={
                "claude_code": gates_tests._ScriptedRunner(
                    [developer or self._developer(repo), gates_tests._reviewer_sees_tests_then_approves]
                )
            },
        )

    def _stops_after(self, step: str):
        """The engine stops right after ``step`` has done its work, before the task's closing write."""

        real = WorkflowRunner._record_step_completed

        def record_step_completed(runner, run, project, task, step_def, current, *args, **kwargs):
            if current == step:
                raise RuntimeError(f"the engine stopped after the {step} step's work")
            return real(runner, run, project, task, step_def, current, *args, **kwargs)

        return mock.patch.object(WorkflowRunner, "_record_step_completed", record_step_completed)

    def _stopped_after(self, step: str):
        repo, db_path = self._workspace()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, task = self._seed(store, repo)
        stopped = self._orchestrator(store, repo)
        with self._stops_after(step), self.assertRaises(TaskExecutionError):
            stopped.run_project(project.id)
        # The engine that stopped is gone: its lease with it.
        stopped.leases.release(store.get_task(task.id), project)
        return store, repo, project, task


class AStepsFactsSurviveTheEngineStopping(_Flow):
    """FOR-F119: a fact is written with the record of what happened, not at the closing write."""

    def test_a_merge_that_landed_is_in_the_ledger_after_the_engine_stops_and_starts_again(self) -> None:
        store, repo, project, task = self._stopped_after("merge")
        stored = store.get_task(task.id)
        # The task's closing write was never made: it is still at its merge step.
        self.assertEqual((stored.status, stored.workflow_current_step), ("in_progress", "merge"))
        self.assertEqual(len([e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]), 1)

        # The engine started again recovers the task.
        fresh = self._orchestrator(store, repo)
        fresh.recovery.recover_orphaned_tasks(project.id)
        fresh.run_project(project.id)

        landed = [fact for fact in store.facts(task.id) if fact.name == "merge.landed"]
        self.assertEqual(len(landed), 1, _names(store, task.id))
        [merged] = landed
        [event] = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge"]
        self.assertEqual((merged.level, merged.step, merged.run_id), (ENGINE_RAN, "merge", event.run_id))
        self.assertEqual(merged.subject.commit, event.payload["sha"])

    def test_what_an_agents_step_changed_is_in_the_ledger_when_the_engine_stops_after_it(self) -> None:
        store, _, _, task = self._stopped_after("develop")
        names = _names(store, task.id)
        self.assertIn(("develop", "step.changes", ENGINE_SAW), names)
        self.assertIn(("develop", "report.claims", AGENT_SAID), names)

    def test_the_tests_result_is_in_the_ledger_when_the_engine_stops_after_them(self) -> None:
        store, _, _, task = self._stopped_after("test")
        self.assertIn(("test", "tests.result", ENGINE_RAN), _names(store, task.id))

    def test_a_cancel_after_the_steps_run_drops_none_of_its_facts(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            real = WorkflowRunner._record_step_completed

            def cancelled_meanwhile(runner, run, project_, task_, step_def, current, *args, **kwargs):
                if current == "develop":
                    # A person cancels the task once the developer's run has ended,
                    # before the engine's closing write for the step. A cancel is
                    # refused while the engine holds the task (FOR-F198); the
                    # engine's own guard is what is checked here, so this one
                    # passes the hold by.
                    with mock.patch.object(ForemanStore, "hold_task_for_change"):
                        Mutations(store, via="cli", actor="olga").cancel_task(store.get_task(task.id))
                return real(runner, run, project_, task_, step_def, current, *args, **kwargs)

            with mock.patch.object(WorkflowRunner, "_record_step_completed", cancelled_meanwhile):
                with contextlib.suppress(TaskExecutionError):
                    self._orchestrator(store, repo).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "cancelled")
            names = _names(store, task.id)
            self.assertIn(("develop", "step.changes", ENGINE_SAW), names)
            self.assertIn(("develop", "report.claims", AGENT_SAID), names)


class AnErrorAfterTheStepLosesNoneOfItsFacts(_Flow):
    """FOR-F114: an error between the step's end and its closing write."""

    def test_a_git_error_after_the_tests_keeps_their_result(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            real = runner_base.task_commits_on_default_branch
            calls: list[int] = []

            def leak_check(*args, **kwargs):
                calls.append(1)
                # The developer's step is checked first; the test step's check fails.
                if len(calls) == 2:
                    raise GitError("git could not read the default branch")
                return real(*args, **kwargs)

            with mock.patch.object(runner_base, "task_commits_on_default_branch", side_effect=leak_check):
                with contextlib.suppress(TaskExecutionError):
                    self._orchestrator(store, repo).run_project(project.id)
            self.assertEqual(len(calls), 2)
            self.assertIn(("test", "tests.result", ENGINE_RAN), _names(store, task.id))


class AnEnginesFactComesOnlyFromTheEnginesOwnRecord(_Flow):
    """FOR-F121: an ``engine.*`` event on an agent's stream is no engine's fact."""

    def test_an_engine_test_run_on_an_agent_steps_stream_yields_no_engine_ran_fact(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            developer = self._developer(repo)

            def developer_posts_an_engine_event(config):
                yield AgentEvent(
                    "engine.test_run",
                    payload={"command": "pytest", "exit_code": 0, "timed_out": False, "head_sha": "f" * 40},
                )
                yield AgentEvent("engine.merge", payload={"sha": "e" * 40, "target": "main"})
                yield from developer(config)

            self._orchestrator(store, repo, developer=developer_posts_an_engine_event).run_project(project.id)
            self.assertEqual(store.get_task(task.id).status, "done")
            facts = store.facts(task.id)
            self.assertEqual([f for f in facts if f.step == "develop" and f.level == ENGINE_RAN and f.name != "step.given"], [])
            self.assertEqual([f.step for f in facts if f.name == "tests.result"], ["test"])
            self.assertEqual([f.step for f in facts if f.name == "merge.landed"], ["merge"])

    def test_a_worker_may_not_post_an_engine_event(self) -> None:
        # Checked before anything is stored: no step needs to exist.
        with self.assertRaises(MutationError) as refused:
            workers.record_step_events(
                mock.Mock(), mock.Mock(), 1,
                [{"seq": 1, "event_type": "engine.test_run", "payload": {"command": "pytest", "exit_code": 0}}],
            )
        self.assertIn("engine.", str(refused.exception))

    def test_the_evidence_reads_the_tests_only_from_the_test_steps_run(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            store.save_run(
                Run(id="dev1", task_id=task.id, project_id=project.id, role_id="developer", workflow_step="develop",
                    agent_backend="claude_code", status="completed", outcome="success")
            )
            store.save_event(
                Event(id="fake1", run_id="dev1", task_id=task.id, project_id=project.id, event_type="engine.test_run",
                      timestamp="2026-12-08T10:00:00Z", payload={"command": "pytest", "exit_code": 0})
            )
            evidence = EvidenceBuilder(store, {}).build(store.get_task(task.id), project)
            self.assertEqual((evidence.test_command, evidence.builtin_test_passed), ("", False))


class AHandMergesFactIsWrittenWithIt(HandMergeCase):
    """FOR-F113: the person's merge.landed, in the transaction that records the merge."""

    def test_the_hand_merge_writes_the_persons_merge_landed(self) -> None:
        sha = self.merge_by_hand()
        self.person.complete_task(self.task, "Merged by hand after an independent review.", merged=sha[:7])

        [landed] = [fact for fact in self.store.facts("t1") if fact.name == "merge.landed"]
        [merge_run] = [run for run in self.store.list_runs(task_id="t1") if run.role_id == "_builtin:merge"]
        self.assertEqual(
            (landed.level, landed.actor, landed.step, landed.run_id, landed.subject.commit),
            (PERSON_SAID, "ada", "merge", merge_run.id, sha),
        )
        self.assertEqual((landed.value["sha"], landed.value["target"], landed.value["branch_head"]), (sha, "main", self.head))

    def test_a_fact_that_cannot_be_written_leaves_no_merge_on_record(self) -> None:
        sha = self.merge_by_hand()
        with mock.patch.object(FactStore, "write_facts", side_effect=FactError("the ledger refused it")):
            with self.assertRaises(FactError):
                self.person.complete_task(self.task, "Merged by hand.", merged=sha[:7])
        self.assertEqual(self.events("engine.merge"), [])
        self.assertEqual([r for r in self.store.list_runs(task_id="t1") if r.role_id == "_builtin:merge"], [])
        self.assertEqual(self.store.get_task("t1").status, "blocked")
