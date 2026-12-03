"""Collecting and an agent's finding are each one write: a failed commit, a shutdown or a kill loses nothing.

The kills are real process deaths (``os._exit``) at every SQL statement and
around the commit, not mocked exceptions whose unwinding rolls back by itself.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest import mock

import foreman
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.domain.models import Run, Task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.engine.review_findings import COLLECTED_EVENT, FAILED_EVENT, ReviewFindings
from foreman.history.records import RunRecords
from foreman.mutations import Mutations
from foreman.notifications.delivery import NotificationDispatcher
from foreman.runner.process import EngineShutdown
from foreman.store import ForemanStore

from review_collecting_support import StoreCase, failing_commits


class ACollectingInsideACallersTransaction(StoreCase):
    def test_a_failure_inside_a_callers_transaction_keeps_nothing_of_the_collecting(self) -> None:
        task = self.merged(findings=[("S3", "One"), ("S3", "Two")])
        original, calls = ForemanStore.save_finding, {"n": 0}

        def second_fails(self_, finding):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full")
            return original(self_, finding)

        with mock.patch.object(ForemanStore, "save_finding", second_fails), self.store.atomic():
            self.collector.collect(self.project, task.task_key)
        self.assertFalse(self.store.review_collection("p1", task.task_key).collected)
        self.assertEqual(self.store.list_findings("p1"), [], "half of it stayed, beside a recorded failure")

    def test_an_agents_finding_whose_commit_fails_is_not_both_recorded_and_rejected(self) -> None:
        orchestrator = ForemanOrchestrator(self.store, roles=load_roles(default_roles_dir()), workflows={})
        task = self.store.save_task(Task(id="t9", sprint_id="s1", project_id="p1", title="T9"))
        run = orchestrator.records.create_running_run(
            task, role_id="developer", workflow_step="develop", agent_backend="claude_code")
        # The signal's own event is saved first (a commit of its own); the finding's block is the next.
        with failing_commits(1, skip=1):
            orchestrator.signals.persist_agent_event(
                run, task, self.project, "developer", AgentEventRecord("signal.finding", payload={
                    "title": "T", "severity": "S3", "detail": "d", "evidence": "e"}))
        recorded = len(self.store.list_findings("p1"))
        rejected = len([e for e in self.store.list_events(task_id="t9") if e.event_type == "signal.rejected"])
        self.assertEqual(recorded + rejected, 1, (recorded, rejected))


class CollectingUnderFailuresAndShutdowns(StoreCase):
    def test_a_collecting_whose_commit_fails_is_collected_once_and_not_recorded_as_failed(self) -> None:
        for fails in (1, 2):
            with self.subTest(fails=fails):
                task = self.merged(fails, [("S3", f"Kept {fails}")])
                with failing_commits(fails):
                    self.collector.collect(self.project, task.task_key)
                row = self.store.review_collection("p1", task.task_key)
                if row.failed:
                    self.collector.retry(self.project, task.task_key, self.person)
                self.collector.collect_waiting(self.project)
                mine = [f for f in self.store.list_findings("p1") if f.found_task_key == task.task_key]
                self.assertEqual(len(mine), 1)
                self.assertEqual(self.store.sighting_counts([mine[0].id]), {})
                self.assertEqual(len([e for e in self.lines(COLLECTED_EVENT) if e.task_id == task.id]), 1)
                self.assertTrue(self.store.review_collection("p1", task.task_key).collected)

    def test_a_shutdown_anywhere_in_collecting_propagates_and_leaves_it_waiting(self) -> None:
        for n, name in enumerate(("review_collection", "list_runs", "save_finding", "mark_review_collected"), 1):
            with self.subTest(name):
                task = self.merged(n, [("S3", f"Kept {n}")])
                with mock.patch.object(ForemanStore, name, side_effect=EngineShutdown("SIGTERM")), \
                        self.assertRaises(EngineShutdown):
                    self.collector.collect(self.project, task.task_key)
                self.assertTrue(self.store.review_collection("p1", task.task_key).waiting)
                self.assertEqual(self.lines(FAILED_EVENT), [])

    def test_the_engines_failure_never_overwrites_a_retry_that_succeeded(self) -> None:
        task = self.merged()
        original = Mutations.record_review_collection_failed

        def raced(self_, project, task_key, error, **kwargs):
            with ForemanStore(self_.store.location) as other:
                ReviewFindings(other, RunRecords(other, NotificationDispatcher(other))).retry(
                    project, task_key, Mutations(other, via="cli", actor="ada", role="human"))
            return original(self_, project, task_key, error, **kwargs)

        with mock.patch.object(Mutations, "record_review_collection_failed", raced):
            calls = {"n": 0}
            save = ForemanStore.save_finding

            def first_fails(self_, finding):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OSError("x")
                return save(self_, finding)

            with mock.patch.object(ForemanStore, "save_finding", first_fails):
                self.collector.collect(self.project, task.task_key)
        row = self.store.review_collection("p1", task.task_key)
        self.assertEqual((row.collected, row.collected_by, row.failed_at), (True, "ada", None))
        self.assertEqual(self.lines(FAILED_EVENT), [])
        self.assertEqual(len(self.lines(COLLECTED_EVENT)), 1)


class AKillAtEverySqlStatement(StoreCase):
    """One write, proved by a real process death (``os._exit``) at every SQL statement and around the commit.

    Not a mocked exception, whose unwinding runs the rollback itself.
    """

    SCRIPT = textwrap.dedent(
        """
        import os, sys
        from foreman.store import ForemanStore, base
        from foreman.engine.review_findings import ReviewFindings
        from foreman.engine.orchestrator import ForemanOrchestrator
        from foreman.engine.results import AgentEventRecord
        from foreman.definitions.roles import default_roles_dir, load_roles
        from foreman.history.records import RunRecords
        from foreman.notifications.delivery import NotificationDispatcher

        db, what, stop = sys.argv[1], sys.argv[2], int(sys.argv[3])
        store = ForemanStore(db)
        project = store.get_project("p1")
        seen = {"n": 0}

        def point():
            seen["n"] += 1
            if seen["n"] == stop:
                os._exit(9)

        def execute(self, *args):
            point()
            result = self._raw.execute(*args)
            point()
            return result

        def commit(self):
            point()
            self._raw.commit()
            point()

        records = RunRecords(store, NotificationDispatcher(store))
        if what == "agent":
            o = ForemanOrchestrator(store, roles=load_roles(default_roles_dir()), workflows={})
            task, run = store.get_task("t1"), store.get_run("dev1")
        base._Connection.execute = execute
        base._Connection.commit = commit
        if what == "collect":
            ReviewFindings(store, records).collect(project, store.get_task("t1").task_key)
        else:
            o.signals.apply(run, task, project, "developer", AgentEventRecord(
                "signal.finding", payload={"title": "T", "severity": "S3", "detail": "d", "evidence": "e"}))
        os._exit(0)
        """
    )

    def die_at(self, what: str, stop: int) -> int:
        root = str(Path(foreman.__file__).resolve().parent.parent)
        return subprocess.run(
            [sys.executable, "-B", "-c", self.SCRIPT, str(self.db), what, str(stop)],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in (root, os.environ.get("PYTHONPATH", "")) if p)}, capture_output=True, text=True, check=False,
        ).returncode

    def check(self, what: str, event_type: str, finish) -> None:
        stop, deaths = 0, {"before": 0, "after": 0}
        while True:
            stop += 1
            self.tearDown()
            self.doCleanups()
            self.setUp()
            self.merged()
            self.store.save_run(Run(id="dev1", task_id="t1", project_id="p1", role_id="developer",
                                    workflow_step="develop", agent_backend="claude_code", status="running"))
            code = self.die_at(what, stop)
            self.assertIn(code, (0, 9))
            findings, lines = len(self.store.list_findings("p1")), len(self.lines(event_type))
            self.assertEqual(findings, lines, f"killed at point {stop}: {findings} finding(s), {lines} line(s)")
            if code == 0:
                break
            deaths["after" if findings else "before"] += 1
            finish()
            self.assertEqual((len(self.store.list_findings("p1")), len(self.lines(event_type))), (1, 1),
                             f"after a kill at point {stop}")
        self.assertGreater(deaths["before"], 5)
        self.assertGreater(deaths["after"], 0)

    def test_a_collecting(self) -> None:
        self.check("collect", COLLECTED_EVENT, lambda: self.collector.collect_waiting(self.project))

    def test_an_agents_finding(self) -> None:
        def send_again() -> None:
            o = ForemanOrchestrator(self.store, roles=load_roles(default_roles_dir()), workflows={})
            o.signals.apply(self.store.get_run("dev1"), self.store.get_task("t1"), self.project, "developer",
                            AgentEventRecord("signal.finding", payload={
                                "title": "T", "severity": "S3", "detail": "d", "evidence": "e"}))

        self.check("agent", "engine.finding_reported", send_again)
