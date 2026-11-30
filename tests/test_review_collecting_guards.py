"""Collecting never fails a merge, whatever it meets: also an ordinary exception.

An error that is not a database error (a log that cannot be written, a bug)
is caught where collecting meets it: at both announcements of a line, and
where a start reads what waits.
"""

from __future__ import annotations

import unittest
from unittest import mock

from foreman.domain.models import Event, Run, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.engine.review_findings import COLLECTED_EVENT, FAILED_EVENT, ReviewFindings
from foreman.history.records import RunRecords
from foreman.store import ForemanStore

import outcomes_scenario
from engine_support import OrchestratorTestCase
from review_collecting_support import EngineCase, StoreCase, verdict_run


def announcing_fails(event_type: str, exc: Exception):
    """``RunRecords.announce`` raising ``exc`` for one kind of line."""

    original = RunRecords.announce

    def announce(self_, event, *args, **kwargs):
        if event.event_type == event_type:
            raise exc
        return original(self_, event, *args, **kwargs)

    return mock.patch.object(RunRecords, "announce", announce)


class AnnouncingALineNeverUndoesIt(EngineCase):
    def run_it(self) -> Task:
        self.seed()
        self.orchestrator({1: self.developer(), 2: self.reviewer([("S3", "Kept")])}).run_project(self.project.id)
        task = self.store.get_task("task-1")
        self.assertEqual(task.status, "done", "the merge landed, and nothing raised after it")
        return task

    def test_after_the_findings_are_collected(self) -> None:
        with announcing_fails(COLLECTED_EVENT, RuntimeError("the log is full")):
            task = self.run_it()
        row = self.store.review_collection(self.project.id, task.task_key)
        self.assertTrue(row.collected, row)
        self.assertFalse(row.failed, "committed findings are never recorded as a failure")
        self.assertEqual(list(self.collected()), ["Kept"])
        self.assertEqual(len(self.events(COLLECTED_EVENT)), 1, "the line is saved; only its notice was lost")
        self.assertEqual(self.events(FAILED_EVENT), [])

    def test_after_a_failure_is_recorded(self) -> None:
        with announcing_fails(FAILED_EVENT, RuntimeError("the log is full")), \
                mock.patch.object(ForemanStore, "save_finding", mock.Mock(side_effect=ValueError("odd"))):
            task = self.run_it()
        row = self.store.review_collection(self.project.id, task.task_key)
        self.assertTrue(row.failed, row)
        self.assertEqual(len(self.events(FAILED_EVENT)), 1)

    def test_after_a_retry(self) -> None:
        with mock.patch.object(ForemanStore, "save_finding", mock.Mock(side_effect=ValueError("odd"))):
            task = self.run_it()
        self.assertTrue(self.store.review_collection(self.project.id, task.task_key).failed)
        from foreman.mutations import Mutations

        with announcing_fails(COLLECTED_EVENT, RuntimeError("the log is full")):
            collected = ReviewFindings(self.store, RunRecords(self.store, mock.Mock())).retry(
                self.project, task.task_key, Mutations(self.store, via="cli", actor="ada", role="human"))
        self.assertEqual(len(collected.results), 1)
        self.assertTrue(self.store.review_collection(self.project.id, task.task_key).collected)


class AnAgentsFindingSurvivesItsAnnouncementFailing(OrchestratorTestCase):
    def test_an_ordinary_error_announcing_the_line_keeps_the_finding_and_its_line(self) -> None:
        repo_path, db_path = self.create_workspace()
        self.initialize_repo(repo_path)
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, _, task = self.seed_project(store, repo_path=repo_path)
        orchestrator = ForemanOrchestrator(store, roles=self.roles, workflows=self.workflows)
        run = orchestrator.records.create_running_run(
            task, role_id="developer", workflow_step="develop", agent_backend="claude_code")
        with announcing_fails("engine.finding_reported", RuntimeError("the log is full")):
            orchestrator.signals.persist_agent_event(
                run, task, project, "developer", AgentEventRecord("signal.finding", payload={
                    "title": "T", "severity": "S3", "detail": "d", "evidence": "e"}))
        self.assertEqual(len(store.list_findings(project.id)), 1)
        lines = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.finding_reported"]
        self.assertEqual(len(lines), 1)
        self.assertEqual([e for e in store.list_events(task_id=task.id) if e.event_type == "signal.rejected"], [])


class ReadingWhatWaitsAtAStart(EngineCase):
    def test_an_ordinary_error_stops_nothing_and_loses_nothing(self) -> None:
        task = self.seed()
        task.status = "done"
        self.store.save_task(task)
        task = self.store.get_task(task.id)
        at, later = "2026-04-01T00:00:00Z", "2026-04-01T01:00:00Z"
        self.store.save_run(verdict_run(task, "rv", "code_reviewer", "review", at, "Kept"))
        self.store.save_run(Run(id="mr", task_id=task.id, project_id=task.project_id, role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at=later, completed_at=later))
        self.store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id=task.project_id,
                                    event_type="engine.merge", timestamp=later, payload={"sha": "m"}))
        waiting = mock.Mock(side_effect=RuntimeError("not a database error"))
        with mock.patch.object(ForemanStore, "waiting_review_collections", waiting):
            self.orchestrator({}).run_project(self.project.id)
        waiting.assert_called()
        self.assertEqual(self.collected(), {})
        self.assertTrue(self.store.review_collection(self.project.id, task.task_key).waiting)
        self.orchestrator({}).run_project(self.project.id)
        self.assertEqual(list(self.collected()), ["Kept"])


class TheScenarioRunsOnStoresWithoutCollecting(StoreCase):
    """``outcomes_scenario`` is also run on the code of fa46447, which has no collecting."""

    def test_a_store_that_cannot_wait_for_collecting_has_nothing_to_settle(self) -> None:
        class OlderStore:
            pass

        outcomes_scenario.settle_review_collections(OlderStore())

    def test_a_store_with_a_merge_waiting_is_settled(self) -> None:
        task = self.merged()
        self.assertTrue(self.store.review_collection("p1", task.task_key).waiting)
        outcomes_scenario.settle_review_collections(self.store)
        self.assertTrue(self.store.review_collection("p1", task.task_key).collected)


if __name__ == "__main__":
    unittest.main()
