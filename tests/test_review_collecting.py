"""Collecting a review's findings at the merge: never touches the merge, loses nothing, can be retried.

ADR-0045 section 2, rules 1 to 5 (FOR-142, the review of FOR-130). The first
five classes are the review's reproductions, kept as regression tests; the
two kills in ``ActivityAcrossACrash`` now land after the commit at
``RunRecords.announce``, where the line is logged and notified, since the
line itself is written in the change's transaction.
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from foreman.domain.findings import (
    FALLBACK_REVIEW_TITLE,
    collectable_verdicts,
    review_items,
    review_title,
)
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.domain.text import clean_incoming, without_lone_surrogates
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentEventRecord
from foreman.engine.review_findings import COLLECTED_EVENT, FAILED_EVENT, ReviewFindings
from foreman.history.records import RunRecords
from foreman.mutations import MutationError, Mutations
from foreman.mutations.findings import FindingMutations
from foreman.notifications.delivery import NotificationDispatcher
from foreman.runner.base import AgentEvent
from foreman.runner.signals import extract_signal_events
from foreman.store import ForemanStore

from engine_support import DEV_REPORT, SEEDED_CRITERIA, OrchestratorTestCase, ScriptedNativeRunner


def verdict(decision: str, findings) -> str:
    record = {
        "criteria": [{"criterion": SEEDED_CRITERIA, "status": "judgement", "evidence": "scripted",
                      "ran": [], "read": [], "from_report": False}],
        "findings": [{"severity": s, "finding": t} for s, t in findings],
    }
    return "```foreman-record\n" + json.dumps(record) + "\n```\n" + decision


def message(text: str) -> AgentEvent:
    return AgentEvent("agent.message", payload={"text": text, "phase": "result"})


def completed(session: str = "s") -> AgentEvent:
    return AgentEvent("agent.completed", payload={"session_id": session, "cost_usd": 0.0})


def verdict_run(task: Task, run_id: str, findings, *, at: str, step: str = "review",
                outcome: str = "approve", role: str = "code_reviewer") -> Run:
    return Run(
        id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
        agent_backend="claude_code", status="completed", outcome=outcome, commit_sha="c1",
        record={"kind": "review_verdict", "fields": {
            "criteria": [], "findings": [{"severity": s, "finding": t} for s, t in findings]}},
        created_at=at, completed_at=at,
    )


def work_run(task: Task, run_id: str, *, at: str, step: str = "develop", role: str = "developer",
             commit: str | None = "c2") -> Run:
    return Run(
        id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
        agent_backend="claude_code", status="completed", outcome="done", commit_sha=commit,
        record={"kind": "developer_report", "fields": {}}, created_at=at, completed_at=at,
    )


def builtin_run(task: Task, run_id: str, *, at: str, step: str, role: str, outcome: str) -> Run:
    return Run(
        id=run_id, task_id=task.id, project_id=task.project_id, role_id=role, workflow_step=step,
        agent_backend="builtin", status="completed", outcome=outcome, created_at=at, completed_at=at,
    )


@contextlib.contextmanager
def only_while_collecting(target, name: str, side_effect):
    """Patch ``target.name`` with ``side_effect`` only while a collecting runs (``ReviewFindings.collect``)."""

    original_collect = ReviewFindings.collect

    def collect(self_, project, task_key):
        with mock.patch.object(target, name, side_effect):
            return original_collect(self_, project, task_key)

    with mock.patch.object(ReviewFindings, "collect", collect):
        yield


def raising_on(original, exc, *, when=lambda *a, **k: True):
    def patched(self_, *args, **kwargs):
        if when(*args, **kwargs):
            raise exc
        return original(self_, *args, **kwargs)
    return patched


def event_of(event_type: str):
    return lambda event, *a, **k: getattr(event, "event_type", None) == event_type


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.db_path = self.tmp / "f.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.store.save_project(
            Project(id="p1", name="P", repo_path=str(self.repo), workflow_id="development"))
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.collector = ReviewFindings(self.store, RunRecords(self.store, NotificationDispatcher(self.store)))
        self.person = Mutations(self.store, via="cli", actor="ada", role="human")
        self.agent = Mutations(self.store, via="engine", actor="agent:developer", role="developer")

    def merged(self, n: int, findings, *, runs=()) -> Task:
        at = f"2026-11-{n:02d}T00:00:00Z"
        task = self.store.save_task(Task(id=f"t{n}", sprint_id="s1", project_id="p1", title=f"T{n}",
                                         status="done", created_at=at))
        self.store.save_run(verdict_run(task, f"rv{n}", findings, at=at))
        for run in runs:
            self.store.save_run(run)
        later = f"2026-11-{n:02d}T01:00:00Z"
        run = Run(id=f"mr{n}", task_id=task.id, project_id="p1", role_id="_builtin:merge", workflow_step="merge",
                  agent_backend="builtin", status="completed", outcome="success", created_at=later, completed_at=later)
        self.store.save_run(run)
        self.store.save_event(Event(id=f"me{n}", run_id=run.id, task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp=later, payload={"sha": "m"}))
        return task

    def details(self) -> list[str]:
        return [f.detail or "" for f in self.store.list_findings("p1")]

    def titles(self) -> list[str]:
        return [f.title for f in self.store.list_findings("p1")]

    def lines(self, event_type: str = COLLECTED_EVENT) -> list[Event]:
        return [e for e in self.store.list_events(project_id="p1") if e.event_type == event_type]

    def row(self, task: Task):
        return self.store.review_collection("p1", task.task_key)


# ── the review's reproductions ───────────────────────────────────────────


class OneOddFindingDoesNotLoseTheRest(StoreCase):
    def check(self, odd: str) -> None:
        task = self.merged(1, [("S3", "A good finding"), ("S4", odd)])
        self.collector.collect(self.project, task.task_key)
        row = self.store.review_collection("p1", task.task_key)
        self.assertIsNone(row.failed_at, row.error)
        self.assertIn("A good finding", self.details())
        self.assertEqual(len(self.store.list_findings("p1")), 2)

    def test_a_first_line_that_is_only_a_bullet(self) -> None:
        self.check("1. \nThe cache never expires.")

    def test_half_of_a_surrogate_pair(self) -> None:
        # json.loads accepts "\ud83d" alone (a cut emoji); record_json keeps it escaped, so the verdict is saved.
        self.check("The label is cut: \ud83d")


class EngineCase(OrchestratorTestCase):
    def setUp(self) -> None:
        self.repo_path, db_path = self.create_workspace()
        self.db_path = db_path
        self.initialize_repo(self.repo_path)
        self.write_text(self.repo_path / "docs" / "notes.md", "base\n")
        self.commit_all(self.repo_path, "docs: base")
        self.store = ForemanStore(db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()

    def seed(self, workflow_id: str = "development", **settings) -> Task:
        project, _, task = self.seed_project(self.store, repo_path=self.repo_path, workflow_id=workflow_id)
        project.settings["completion_guard_enabled"] = False
        project.settings.update(settings)
        self.project = self.store.save_project(project)
        return task

    def developer(self, text: str = "branch\n"):
        def handler(config):
            tree = Path(config.working_dir)
            self.write_text(tree / "docs" / "notes.md", text)
            self.write_text(tree / "ready.txt", "ready\n")
            self.commit_all(tree, "docs: update")
            return (message("Did it.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))
        return handler

    def reviewer(self, findings, decision: str = "APPROVE"):
        return lambda config: (message(verdict(decision, findings)), completed("rev"))

    def orchestrator(self, handlers) -> ForemanOrchestrator:
        return ForemanOrchestrator(self.store, roles=self.roles, workflows=self.workflows,
                                   agent_runners={"claude_code": ScriptedNativeRunner(handlers)})

    def events(self, event_type: str, task_id: str = "task-1") -> list[Event]:
        return [e for e in self.store.list_events(task_id=task_id) if e.event_type == event_type]

    def collector(self) -> ReviewFindings:
        return ReviewFindings(self.store, RunRecords(self.store, NotificationDispatcher(self.store)))

    def person(self) -> Mutations:
        return Mutations(self.store, via="cli", actor="ada", role="human")


class CollectingNeverFailsTheMerge(EngineCase):
    def run_it(self):
        error = None
        try:
            self.orchestrator({1: self.developer(), 2: self.reviewer([("S3", "Kept")])}).run_project(self.project.id)
        except Exception as exc:  # noqa: BLE001
            error = exc
        task = self.store.get_task("task-1")
        merged = len(self.store.task_merges(self.project.id, task.task_key))
        self.assertEqual(merged, 1, "the merge itself landed")
        self.assertIsNone(error, f"the merge landed, then its step raised: {error!r} (serve blocks the task for this)")
        self.assertEqual(task.status, "done")
        return task

    def test_an_error_reading_what_waits(self) -> None:
        self.seed()
        with mock.patch.object(ForemanStore, "review_collection", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.run_it()

    def test_an_error_writing_the_collected_event(self) -> None:
        # The line is written in the collecting's transaction now (rule 4): an error saving it
        # rolls the collecting back, and the failure is recorded.
        self.seed()
        with only_while_collecting(ForemanStore, "save_event", raising_on(
                ForemanStore.save_event, sqlite3.OperationalError("database is locked"),
                when=event_of(COLLECTED_EVENT))):
            task = self.run_it()
        row = self.store.review_collection(self.project.id, task.task_key)
        self.assertTrue(row.failed, row)
        self.assertEqual(self.store.list_findings(self.project.id), [])

    # Every read and write of the collecting, the failure's record included (acceptance criterion 2).

    INJECTIONS = (
        ("review_collection", ForemanStore, "review_collection"),
        ("task_by_key", ForemanStore, "task_by_key"),
        ("list_runs", ForemanStore, "list_runs"),
        ("findings_matching", ForemanStore, "findings_matching"),
        ("save_finding", ForemanStore, "save_finding"),
        ("save_event", ForemanStore, "save_event"),
        ("mark_review_collected", ForemanStore, "mark_review_collected"),
        ("get_event", ForemanStore, "get_event"),
        ("get_run", ForemanStore, "get_run"),
        ("the collecting mutation", FindingMutations, "collect_review_findings"),
    )
    # Recording the failure is reached only when the collecting fails: the two tests
    # below inject an error there too, together with one in the collecting.

    def test_an_error_at_each_read_and_write_leaves_the_task_done_and_later_nothing_lost_or_repeated(self) -> None:
        for label, target, name in self.INJECTIONS:
            with self.subTest(label):
                self.tearDown_store()
                self.setUp()
                self.seed()
                with only_while_collecting(target, name, mock.Mock(side_effect=sqlite3.OperationalError(label))):
                    task = self.run_it()
                self.assert_recoverable(task)

    def test_the_failure_record_failing_too_leaves_it_waiting(self) -> None:
        self.seed()
        boom = sqlite3.OperationalError("disk I/O error")

        def collect(self_, project, task_key):
            with mock.patch.object(ForemanStore, "save_finding", mock.Mock(side_effect=boom)), \
                    mock.patch.object(ForemanStore, "mark_review_collection_failed", mock.Mock(side_effect=boom)):
                return original(self_, project, task_key)

        original = ReviewFindings.collect
        with mock.patch.object(ReviewFindings, "collect", collect):
            task = self.run_it()
        self.assertTrue(self.store.review_collection(self.project.id, task.task_key).waiting)
        self.assertEqual(self.events(FAILED_EVENT), [])
        self.assert_recoverable(task)

    def test_an_error_writing_the_failures_line_leaves_it_waiting(self) -> None:
        self.seed()
        boom = sqlite3.OperationalError("disk I/O error")

        def collect(self_, project, task_key):
            with mock.patch.object(ForemanStore, "save_finding", mock.Mock(side_effect=boom)), \
                    mock.patch.object(ForemanStore, "save_event", raising_on(
                        ForemanStore.save_event, boom, when=event_of(FAILED_EVENT))):
                return original(self_, project, task_key)

        original = ReviewFindings.collect
        with mock.patch.object(ReviewFindings, "collect", collect):
            task = self.run_it()
        row = self.store.review_collection(self.project.id, task.task_key)
        self.assertTrue(row.waiting, "the failure and its line are one write: neither landed")
        self.assert_recoverable(task)

    def test_the_failures_line_says_how_to_retry(self) -> None:
        self.seed()
        with only_while_collecting(ForemanStore, "save_finding", mock.Mock(side_effect=ValueError("odd"))):
            task = self.run_it()
        (line,) = self.events(FAILED_EVENT)
        self.assertEqual(line.payload["retry"], f"foreman finding collect {task.task_key}")
        self.assertIn("ValueError: odd", line.payload["error"])

    def assert_recoverable(self, task: Task) -> None:
        """Later, by the next start or a person's retry: one finding, one line, never again."""

        row = self.store.review_collection(self.project.id, task.task_key)
        self.assertFalse(row.collected, row)
        if row.failed:
            self.collector().retry(self.project, task.task_key, self.person())
        else:
            self.collector().collect_waiting(self.project)
        self.assertEqual([f.title for f in self.store.list_findings(self.project.id)], ["Kept"])
        self.assertEqual(len(self.events(COLLECTED_EVENT)), 1)
        with self.assertRaises(MutationError):
            self.collector().retry(self.project, task.task_key, self.person())
        self.collector().collect_waiting(self.project)
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)
        self.assertEqual(len(self.events(COLLECTED_EVENT)), 1)

    def tearDown_store(self) -> None:
        self.store.close()


class ActivityAcrossACrash(EngineCase):
    def test_a_kill_after_the_collecting_commits_keeps_its_activity_line(self) -> None:
        self.seed()
        original = RunRecords.announce

        def killed(self_, event, **kwargs):
            if event.event_type == COLLECTED_EVENT:
                raise KeyboardInterrupt("killed between the commit and the log")
            return original(self_, event, **kwargs)

        with mock.patch.object(RunRecords, "announce", killed), self.assertRaises(KeyboardInterrupt):
            self.orchestrator({1: self.developer(), 2: self.reviewer([("S3", "Kept")])}).run_project(self.project.id)
        ReviewFindings(self.store, RunRecords(self.store, NotificationDispatcher(self.store))).collect_waiting(self.project)
        self.assertEqual([f.title for f in self.store.list_findings(self.project.id)], ["Kept"])
        self.assertEqual(len(self.events(COLLECTED_EVENT)), 1)

    def test_a_kill_after_an_agents_finding_commits_keeps_its_activity_line(self) -> None:
        self.seed()
        orchestrator = self.orchestrator({})
        task = self.store.get_task("task-1")
        payload = {"title": "T", "severity": "S3", "detail": "d", "evidence": "e"}

        def send() -> None:
            run = orchestrator.records.create_running_run(
                task, role_id="developer", workflow_step="develop", agent_backend="claude_code")
            orchestrator.signals.persist_agent_event(
                run, task, self.project, "developer", AgentEventRecord("signal.finding", payload=dict(payload)))

        original = RunRecords.announce

        def killed(self_, event, **kwargs):
            if event.event_type == "engine.finding_reported":
                raise KeyboardInterrupt("killed between the commit and the log")
            return original(self_, event, **kwargs)

        with mock.patch.object(RunRecords, "announce", killed), self.assertRaises(KeyboardInterrupt):
            send()
        send()  # the resumed step sends it again
        self.assertEqual(len(self.store.list_findings(self.project.id)), 1)
        self.assertEqual(len(self.events("engine.finding_reported")), 1)


class WaitingAcrossRetention(EngineCase):
    def test_a_start_collects_what_waits_before_it_prunes_the_verdicts(self) -> None:
        # Left waiting (a kill, or a failure that could not itself be recorded), the task done since,
        # and the engine next started after run_retention_days.
        task = self.seed(run_retention_days=1)
        task.status = "done"
        self.store.save_task(task)
        task = self.store.get_task(task.id)
        at, later = "2026-04-01T00:00:00Z", "2026-04-01T01:00:00Z"
        self.store.save_run(verdict_run(task, "rv", [("S3", "Kept")], at=at))
        self.store.save_run(Run(id="mr", task_id=task.id, project_id=task.project_id, role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at=later, completed_at=later))
        self.store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id=task.project_id,
                                    event_type="engine.merge", timestamp=later, payload={"sha": "m"}))
        self.assertTrue(self.store.review_collection(task.project_id, task.task_key).waiting)
        self.orchestrator({}).run_project(self.project.id)
        self.assertEqual([f.title for f in self.store.list_findings(self.project.id)], ["Kept"])


class StaleApprovalOfAnotherStep(EngineCase):
    def test_an_escalated_review_of_an_earlier_round_is_not_collected(self) -> None:
        """development_tiered: round 1 triage escalates and the frontier reviewer approves; the merge
        conflicts; the work is redone; round 2 triage approves by itself. The frontier approval judged
        code that did not land (ADR-0045 section 2 says why collecting is at the merge)."""

        self.seed("development_tiered", merge_approval="human")

        def resolve(config):
            tree = Path(config.working_dir)
            subprocess.run(["git", "merge", "main"], cwd=tree, capture_output=True, check=False)
            self.write_text(tree / "docs" / "notes.md", "rewritten\n")
            self.commit_all(tree, "docs: redo")
            return (message("Redone.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))

        orchestrator = self.orchestrator({
            1: self.developer(),
            2: self.reviewer([], "ESCALATE: unsure"),
            3: self.reviewer([("S3", "Round one: about code that was redone")]),
            4: resolve,
            5: self.reviewer([("S4", "Round two: about what landed")]),
        })
        orchestrator.run_project(self.project.id)
        self.write_text(self.repo_path / "docs" / "notes.md", "main moves\n")
        self.commit_all(self.repo_path, "docs: main moves")
        orchestrator.resume_human_gate("task-1", outcome="approve")
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        self.assertEqual([f.title for f in self.store.list_findings(self.project.id)],
                         ["Round two: about what landed"])


# ── rule 1 at a start: one task's error stops nothing else ───────────────


class AStartWithTwoTasksWaiting(EngineCase):
    def waiting_task(self, task_id: str, title: str) -> Task:
        task = self.store.save_task(Task(id=task_id, sprint_id=self.sprint_id, project_id=self.project.id,
                                         title=task_id, status="done", created_at="2026-04-01T00:00:00Z"))
        at, later = "2026-04-01T00:10:00Z", "2026-04-01T01:00:00Z"
        self.store.save_run(verdict_run(task, f"rv-{task_id}", [("S3", title)], at=at))
        self.store.save_run(Run(id=f"mr-{task_id}", task_id=task.id, project_id=task.project_id,
                                role_id="_builtin:merge", workflow_step="merge", agent_backend="builtin",
                                status="completed", outcome="success", created_at=later, completed_at=later))
        self.store.save_event(Event(id=f"me-{task_id}", run_id=f"mr-{task_id}", task_id=task.id,
                                    project_id=task.project_id, event_type="engine.merge", timestamp=later,
                                    payload={"sha": "m"}))
        return self.store.get_task(task.id)

    def setUp(self) -> None:
        super().setUp()
        seeded = self.seed(run_retention_days=1)
        self.sprint_id = seeded.sprint_id
        seeded.status = "done"
        self.store.save_task(seeded)
        self.first = self.waiting_task("t-a", "Of the first")
        self.second = self.waiting_task("t-b", "Of the second")
        # An old run of a task with nothing to collect, which retention prunes.
        self.store.save_run(builtin_run(seeded, "old-gate", at="2026-04-01T00:00:00Z", step="merge_approval",
                                        role="_builtin:human_gate", outcome="approve"))

    def test_an_error_collecting_one_collects_the_other_and_the_pass_goes_on(self) -> None:
        for failure_too in (False, True):
            with self.subTest(failure_record_fails=failure_too):
                if failure_too:
                    self.store.close()
                    self.setUp()
                first_key = self.first.task_key

                def broken_task_by_key(self_, project_id, task_key):
                    if task_key == first_key:
                        raise sqlite3.OperationalError("disk I/O error")
                    return original(self_, project_id, task_key)

                original = ForemanStore.task_by_key
                patches = [mock.patch.object(ForemanStore, "task_by_key", broken_task_by_key)]
                if failure_too:
                    patches.append(mock.patch.object(ForemanStore, "mark_review_collection_failed",
                                                     mock.Mock(side_effect=sqlite3.OperationalError("locked"))))
                with contextlib.ExitStack() as stack:
                    for patch in patches:
                        stack.enter_context(patch)
                    self.orchestrator({}).run_project(self.project.id)
                self.assertEqual([f.title for f in self.store.list_findings(self.project.id)], ["Of the second"])
                first = self.store.review_collection(self.project.id, first_key)
                self.assertEqual((first.failed, first.waiting), (not failure_too, failure_too))
                self.assertTrue(self.store.review_collection(self.project.id, self.second.task_key).collected)
                # The maintenance pass went on: retention ran, and kept the first task's verdict.
                self.assertIsNone(self.store.get_run("old-gate"))
                self.assertIsNotNone(self.store.get_run("rv-t-a"))
                # Later, nothing lost or repeated.
                if failure_too:
                    self.orchestrator({}).run_project(self.project.id)
                else:
                    self.collector().retry(self.project, first_key, self.person())
                self.assertEqual(sorted(f.title for f in self.store.list_findings(self.project.id)),
                                 ["Of the first", "Of the second"])
                for key in (first_key, self.second.task_key):
                    row = self.store.review_collection(self.project.id, key)
                    self.assertEqual((row.collected, row.reported), (True, 1))
                if not failure_too:
                    # Retention prunes a collected task's old runs, its merge run's line with
                    # them; the retry's line is on a run nothing has pruned since.
                    self.assertEqual(len(self.events(COLLECTED_EVENT, "t-a")), 1)

    def test_waiting_collections_are_collected_before_retention_runs(self) -> None:
        order: list[str] = []
        from foreman.engine.retention import Retention

        collect_waiting, prune = ReviewFindings.collect_waiting, Retention.prune_old_history

        def tracked_collect(self_, project):
            order.append("collect")
            return collect_waiting(self_, project)

        def tracked_prune(self_, project, **kwargs):
            order.append("prune")
            return prune(self_, project, **kwargs)

        with mock.patch.object(ReviewFindings, "collect_waiting", tracked_collect), \
                mock.patch.object(Retention, "prune_old_history", tracked_prune):
            self.orchestrator({}).run_project(self.project.id)
        self.assertEqual(order, ["collect", "prune"])


# ── rule 2: every item, and text made safe as it comes in ────────────────


class EveryItemIsCollected(StoreCase):
    def test_unusual_items_beside_ordinary_ones(self) -> None:
        odd = [
            ("S3", "An ordinary finding"),
            ("S4", "- "),                           # only a bullet
            ("S4", "1.\n2)\n* \nThe real line"),    # bullets and numbers, then text
            ("S3", "\u200b\u200d\ufeff \t"),        # only invisible characters
            ("S4", "Cut emoji: \ud83d"),            # half of a surrogate pair
            ("S3", ""),                             # empty
            ("S4", "Another ordinary one"),
        ]
        task = self.merged(1, odd)
        result = self.collector.collect(self.project, task.task_key)
        self.assertIsNotNone(result)
        self.assertTrue(self.row(task).collected, self.row(task))
        self.assertEqual(len(result.results), len(odd))
        titles = self.titles()
        self.assertIn("An ordinary finding", titles)
        self.assertIn("Another ordinary one", titles)
        self.assertIn("The real line", titles)
        self.assertIn("Cut emoji: \ufffd", titles)
        self.assertIn(FALLBACK_REVIEW_TITLE, titles)
        # Three have no visible line: one finding and two sightings of it (an exact repeat).
        self.assertEqual(sum(1 for r in result.results if r.sighting), 2)
        (line,) = self.lines()
        self.assertEqual(line.payload["count"], len(odd))

    def test_review_title(self) -> None:
        cases = {
            "- Fix it": "Fix it",
            "1. \nThe cache never expires.": "The cache never expires.",
            "1.\nNext": "Next",
            "\u2022 Bulleted": "Bulleted",
            "1.5 seconds is too slow": "1.5 seconds is too slow",
            "-": FALLBACK_REVIEW_TITLE,
            "": FALLBACK_REVIEW_TITLE,
            "\u200b": FALLBACK_REVIEW_TITLE,
            "x\ud83d": "x\ufffd",
        }
        for text, title in cases.items():
            with self.subTest(text=text):
                self.assertEqual(review_title(text), title)

    def test_review_items_keep_every_s3_and_s4(self) -> None:
        task = Task(id="t", sprint_id="s1", project_id="p1", title="T")
        run = verdict_run(task, "r", [("S1", "serious"), ("S3", ""), ("s4", "x\ud83d"), ("S2", "y")], at="2026-11-01")
        self.assertEqual(review_items(run), [("S3", ""), ("S4", "x\ufffd")])

    def test_text_coming_in_is_cleaned_for_verdicts_and_signals(self) -> None:
        self.assertEqual(without_lone_surrogates("a\ud83d\ude00\ud83d"), "a\U0001F600\ufffd")
        self.assertEqual(clean_incoming({"k\udc00": ["\ud83d", 1, None]}), {"k\ufffd": ["\ufffd", 1, None]})
        line = 'FOREMAN_SIGNAL: {"type": "finding", "title": "Cut \\ud83d", "severity": "S3", "detail": "d", "evidence": "e"}'
        _, (event,) = extract_signal_events(line)
        self.assertEqual(event.payload["title"], "Cut \ufffd")
        from foreman.definitions.records import read_record
        from foreman.definitions.roles import load_role
        from foreman.definitions import roles as role_defs
        role = load_role(Path(role_defs.__file__).parent.parent / "data" / "roles" / "code_reviewer.toml")
        text = verdict("APPROVE", [("S3", "Cut \ud83d")])  # json.dumps writes it as an escape
        fields, problem = read_record(role.completion.record, text)
        self.assertIsNone(problem)
        self.assertEqual(fields["findings"][0]["finding"], "Cut \ufffd")


class NothingToCollectAddsNoLine(StoreCase):
    def test_a_merge_with_nothing_to_collect_adds_no_activity_line(self) -> None:
        task = self.merged(1, [("S1", "Serious, not collected")])
        result = self.collector.collect(self.project, task.task_key)
        self.assertEqual(result.results, ())
        self.assertTrue(self.row(task).collected)
        self.assertEqual(self.lines(), [])

    def test_a_merged_task_with_no_task_row_left_is_collected_as_nothing(self) -> None:
        task = self.merged(1, [("S3", "x")])
        self.store.delete_task(task.id)
        self.assertEqual(self.collector.collect(self.project, task.task_key).results, ())
        self.assertEqual(self.lines(), [])


# ── rule 2: a person retries ─────────────────────────────────────────────


class Retrying(StoreCase):
    def failed(self, n: int = 1, findings=(("S3", "Kept"),)) -> Task:
        task = self.merged(n, list(findings))
        with mock.patch.object(ForemanStore, "mark_review_collected", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.assertIsNone(self.collector.collect(self.project, task.task_key))
        self.assertTrue(self.row(task).failed)
        return task

    def test_after_a_failure(self) -> None:
        task = self.failed()
        (failure,) = self.lines(FAILED_EVENT)
        collected = self.collector.retry(self.project, task.task_key, self.person)
        self.assertEqual(self.titles(), ["Kept"])
        row = self.row(task)
        self.assertTrue(row.collected)
        self.assertEqual(row.collected_by, "ada")
        self.assertIsNotNone(row.failed_at, "the failure stays as history")
        (line,) = self.lines()
        self.assertEqual(line.payload["retried_by"], "ada")
        self.assertEqual(line.run_id, failure.run_id)
        self.assertEqual(collected.retried_by, "ada")

    def test_while_waiting(self) -> None:
        task = self.merged(1, [("S3", "Kept")])
        self.collector.retry(self.project, task.task_key, self.person)
        self.assertEqual(self.titles(), ["Kept"])
        self.assertIsNone(self.collector.collect(self.project, task.task_key))
        self.assertEqual(len(self.store.list_findings("p1")), 1)

    def test_after_success_is_refused(self) -> None:
        task = self.merged(1, [("S3", "Kept")])
        self.collector.collect(self.project, task.task_key)
        with self.assertRaisesRegex(MutationError, "already collected"):
            self.collector.retry(self.project, task.task_key, self.person)
        self.assertEqual(len(self.store.list_findings("p1")), 1)
        self.assertEqual(len(self.lines()), 1)

    def test_a_retry_with_nothing_to_collect_still_says_who_did_it(self) -> None:
        task = self.failed(findings=[("S2", "not collected")])
        self.collector.retry(self.project, task.task_key, self.person)
        (line,) = self.lines()
        self.assertEqual((line.payload["count"], line.payload["retried_by"]), (0, "ada"))

    def test_a_task_not_merged_is_refused(self) -> None:
        task = self.store.save_task(Task(id="open", sprint_id="s1", project_id="p1", title="Open"))
        with self.assertRaisesRegex(MutationError, "no merge"):
            self.collector.retry(self.project, task.task_key, self.person)
        with self.assertRaisesRegex(MutationError, "Unknown task"):
            self.collector.retry(self.project, "P-999", self.person)

    def test_refused_for_anyone_but_a_person(self) -> None:
        task = self.failed()
        others = {
            "the engine": Mutations(self.store, via="engine", actor="engine", role="_builtin:merge"),
            "an agent": Mutations(self.store, via="engine", actor="agent:developer", role="developer"),
            "an agent as human": Mutations(self.store, via="cli", actor="agent:developer", role="human"),
            "the manager": Mutations(self.store, via="cli", actor="ada", role="manager"),
            "a proposal": Mutations(self.store, via="dashboard", actor="ada", role="human", proposal_id="prop-1"),
            "a policy": Mutations(self.store, via="policy", actor="policy", role="human"),
        }
        for who, mutations in others.items():
            with self.subTest(who), self.assertRaisesRegex(MutationError, "Only a person"):
                self.collector.retry(self.project, task.task_key, mutations)
        self.assertEqual(self.store.list_findings("p1"), [])
        self.assertTrue(self.row(task).failed)

    def test_twice_at_once(self) -> None:
        task = self.failed()
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def retry() -> None:
            store = ForemanStore(self.db_path)
            try:
                collector = ReviewFindings(store, RunRecords(store, NotificationDispatcher(store)))
                barrier.wait()
                collector.retry(store.get_project("p1"), task.task_key,
                                Mutations(store, via="cli", actor="ada", role="human"))
                outcomes.append("collected")
            except MutationError:
                outcomes.append("refused")
            finally:
                store.close()

        threads = [threading.Thread(target=retry) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), ["collected", "refused"])
        self.assertEqual(self.titles(), ["Kept"])
        self.assertEqual(len(self.lines()), 1)

    def test_after_retention_ran_in_between(self) -> None:
        task = self.failed()
        other = self.merged(2, [("S3", "Of the other")])
        self.collector.collect(self.project, other.task_key)
        cutoff = datetime.now(timezone.utc).isoformat()
        self.store.prune_old_runs(project_id="p1", older_than=cutoff)
        self.store.prune_old_events(project_id="p1", older_than=cutoff)
        self.assertIsNotNone(self.store.get_run("rv1"), "a failed collecting's verdicts are kept")
        self.assertIsNone(self.store.get_run("rv2"), "a collected one's are not")
        self.collector.retry(self.project, task.task_key, self.person)
        self.assertEqual(sorted(self.titles()), ["Kept", "Of the other"])
        (line,) = [e for e in self.lines() if e.task_id == task.id]
        self.assertEqual(line.run_id, "mr1", "found by the task's merge run once the merge event is pruned")


class RetentionKeepsWhatACollectingNeeds(StoreCase):
    def test_each_state(self) -> None:
        waiting = self.merged(1, [("S3", "a")])
        failed = self.merged(2, [("S3", "b")])
        self.store.mark_review_collection_failed("p1", failed.task_key, at="2026-11-02T02:00:00Z", error="x")
        collected = self.merged(3, [("S3", "c")])
        self.collector.collect(self.project, collected.task_key)
        retried = self.merged(4, [("S3", "d")])
        self.store.mark_review_collection_failed("p1", retried.task_key, at="2026-11-04T02:00:00Z", error="x")
        self.collector.retry(self.project, retried.task_key, self.person)
        self.store.prune_old_runs(project_id="p1", older_than=datetime.now(timezone.utc).isoformat())
        kept = {run.task_id for run in self.store.list_runs(project_id="p1")}
        self.assertEqual(kept, {waiting.id, failed.id})


class RetryingThroughTheCliAndTheApi(StoreCase):
    def run_cli(self, *argv: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        from foreman.cli import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict("os.environ", env or {}):
            code = main([*argv, "--db", str(self.db_path)])
        return code, out.getvalue(), err.getvalue()

    def mark_failed(self, task: Task) -> None:
        self.store.mark_review_collection_failed("p1", task.task_key, at="2026-11-01T02:00:00Z", error="x")

    def test_the_cli(self) -> None:
        task = self.merged(1, [("S3", "Kept"), ("S4", "Also")])
        self.mark_failed(task)
        code, _, err = self.run_cli("finding", "collect", task.task_key, env={"FOREMAN_MANAGER_SESSION": "p1"})
        self.assertEqual(code, 1)
        self.assertIn("refused", err)
        code, out, err = self.run_cli("finding", "collect", task.task_key)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Collected 2 finding(s) from {task.task_key}'s review", out)
        code, _, err = self.run_cli("finding", "collect", task.task_key, "--json")
        self.assertEqual(code, 1)
        self.assertIn("already collected", err)
        self.assertTrue(self.row(task).collected_by)
        other = self.merged(2, [("S3", "Third")])
        code, out, err = self.run_cli("finding", "collect", other.task_key, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual([item["title"] for item in json.loads(out)["findings"]], ["Third"])

    def test_the_api(self) -> None:
        import asyncio

        import httpx

        from foreman.api.app import create_dashboard_app

        app = create_dashboard_app(str(self.db_path))

        def call(body):
            async def go():
                transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
                async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                    return await client.post("/api/v1/projects/p1/findings/collect", json=body)
            return asyncio.run(go())

        task = self.merged(1, [("S3", "Kept")])
        self.mark_failed(task)
        response = call({"task": task.task_key, "requested_by": "ada"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["reported"], body["retried_by"]), (1, "ada"))
        self.assertEqual(call({"task": task.task_key}).status_code, 400)
        self.assertEqual(call({"task": "P-999"}).status_code, 404)
        self.assertEqual(call({"task": task.task_key, "into": "x"}).status_code, 400)
        self.assertEqual(self.titles(), ["Kept"])
        self.assertEqual(self.row(task).collected_by, "ada")


# ── rule 3: only reviews of the final work count ─────────────────────────


class OnlyTheFinalWork(unittest.TestCase):
    task = Task(id="t", sprint_id="s", project_id="p", title="T", created_at="2026-11-01T00:00:00Z")
    MERGED = "2026-11-20T00:00:00Z"

    def chosen(self, runs) -> list[str]:
        return [run.id for run in collectable_verdicts(runs, merged_at=self.MERGED,
                                                        task_created_at=self.task.created_at)]

    def at(self, n: int) -> str:
        return f"2026-11-{n:02d}T00:00:00Z"

    def test_one_review_step_over_several_rounds(self) -> None:
        t = self.task
        runs = [
            work_run(t, "dev1", at=self.at(2)),
            verdict_run(t, "rev1", [("S3", "a")], at=self.at(3)),
            work_run(t, "dev2", at=self.at(4)),
            verdict_run(t, "rev2", [("S3", "b")], at=self.at(5), outcome="deny"),
            work_run(t, "dev3", at=self.at(6)),
            verdict_run(t, "rev3", [("S3", "c")], at=self.at(7)),
        ]
        self.assertEqual(self.chosen(runs), ["rev3"])
        # Approved twice with nothing between: the last approval.
        runs.append(verdict_run(t, "rev4", [("S3", "d")], at=self.at(8)))
        self.assertEqual(self.chosen(runs), ["rev4"])

    def test_a_stale_approval_of_another_step_is_dropped_even_when_it_did_not_run_again(self) -> None:
        t = self.task
        runs = [
            work_run(t, "dev1", at=self.at(2)),
            verdict_run(t, "tri1", [], at=self.at(3), step="triage", outcome="escalate", role="triage_reviewer"),
            verdict_run(t, "front1", [("S3", "old")], at=self.at(4), step="review", role="frontier_reviewer"),
            builtin_run(t, "merge1", at=self.at(5), step="merge", role="_builtin:merge", outcome="conflict"),
            work_run(t, "dev2", at=self.at(6)),
            verdict_run(t, "tri2", [("S4", "new")], at=self.at(7), step="triage", role="triage_reviewer"),
        ]
        self.assertEqual(self.chosen(runs), ["tri2"])

    def test_a_branch_update_by_foreman_and_no_new_work_drops_nothing(self) -> None:
        t = self.task
        runs = [
            work_run(t, "dev1", at=self.at(2)),
            verdict_run(t, "rev1", [("S3", "a")], at=self.at(3)),
            verdict_run(t, "sec1", [("S4", "b")], at=self.at(4), step="security", role="security_reviewer"),
            builtin_run(t, "gate1", at=self.at(5), step="merge_approval", role="_builtin:human_gate", outcome="approve"),
            builtin_run(t, "merge1", at=self.at(6), step="merge", role="_builtin:merge", outcome="updated"),
            builtin_run(t, "test2", at=self.at(7), step="test", role="_builtin:run_tests", outcome="success"),
            builtin_run(t, "merge2", at=self.at(8), step="merge", role="_builtin:merge", outcome="success"),
        ]
        self.assertEqual(self.chosen(runs), ["rev1", "sec1"])

    def test_a_branch_step_that_changed_nothing_still_counts(self) -> None:
        t = self.task
        runs = [
            work_run(t, "dev1", at=self.at(2)),
            verdict_run(t, "rev1", [("S3", "a")], at=self.at(3)),
            work_run(t, "dev2", at=self.at(4), commit=None),
        ]
        self.assertEqual(self.chosen(runs), [])
        runs.append(verdict_run(t, "rev2", [("S3", "b")], at=self.at(5)))
        self.assertEqual(self.chosen(runs), ["rev2"])

    def test_a_planner_is_work_and_a_reviewer_run_without_a_record_is_not(self) -> None:
        t = self.task
        planner = work_run(t, "plan1", at=self.at(4), step="plan", role="planner")
        planner.record = {"kind": "plan", "fields": {}}
        silent_review = Run(id="rev-silent", task_id="t", project_id="p", role_id="code_reviewer",
                            workflow_step="review", agent_backend="claude_code", status="completed",
                            outcome="approve", created_at=self.at(6), completed_at=self.at(6))
        runs = [
            work_run(t, "dev1", at=self.at(2)),
            verdict_run(t, "rev1", [("S3", "a")], at=self.at(3)),
            planner,
            verdict_run(t, "rev2", [("S3", "b")], at=self.at(5)),
            silent_review,
        ]
        self.assertEqual(self.chosen(runs), ["rev2"])

    def test_runs_after_the_merge_are_not_work(self) -> None:
        t = self.task
        runs = [
            work_run(t, "dev1", at=self.at(2)),
            verdict_run(t, "rev1", [("S3", "a")], at=self.at(3)),
            work_run(t, "dev-after", at="2026-11-25T00:00:00Z"),
        ]
        self.assertEqual(self.chosen(runs), ["rev1"])


class OneReviewStepOverRoundsThroughTheEngine(EngineCase):
    def test_a_person_sends_an_approved_round_back(self) -> None:
        self.seed("development", merge_approval="human")
        orchestrator = self.orchestrator({
            1: self.developer("one\n"),
            2: self.reviewer([("S3", "Round one")]),
            3: self.developer("two\n"),
            4: self.reviewer([("S4", "Round two")]),
        })
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="deny", note="Redo it.")
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        self.assertEqual([f.title for f in self.store.list_findings(self.project.id)], ["Round two"])

    def tiered(self, fourth):
        """development_tiered: triage escalates, the frontier reviewer approves, a person decides."""

        self.seed("development_tiered", merge_approval="human")
        return self.orchestrator({
            1: self.developer(),
            2: self.reviewer([], "ESCALATE: unsure"),
            3: self.reviewer([("S3", "Frontier, round one")]),
            4: fourth,
            5: self.reviewer([("S4", "Triage, round two")]),
        })

    def test_foreman_updating_the_branch_drops_no_approval(self) -> None:
        orchestrator = self.tiered(self.reviewer([("S4", "Triage, round two")]))
        orchestrator.run_project(self.project.id)
        # The default branch moves on a file the task did not touch: the merge updates the branch.
        self.write_text(self.repo_path / "docs" / "other.md", "main moves\n")
        self.commit_all(self.repo_path, "docs: main moves")
        orchestrator.resume_human_gate("task-1", outcome="approve")
        steps = [r.workflow_step for r in self.store.list_runs(task_id="task-1")]
        self.assertIn("triage", steps[steps.index("merge"):], "the update went back to test and triage")
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        self.assertEqual(sorted(f.title for f in self.store.list_findings(self.project.id)),
                         ["Frontier, round one", "Triage, round two"])

    def test_a_work_step_that_changed_nothing_still_drops_the_earlier_approval(self) -> None:
        def nothing(config):
            return (message("Nothing to change.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("dev"))

        orchestrator = self.tiered(nothing)
        orchestrator.run_project(self.project.id)
        head = self.git(self.repo_path, "rev-parse", self.store.get_task("task-1").branch_name).stdout
        orchestrator.resume_human_gate("task-1", outcome="deny", note="Look again.")
        self.assertEqual(
            self.git(self.repo_path, "rev-parse", self.store.get_task("task-1").branch_name).stdout, head,
            "the second develop step committed nothing")
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        self.assertEqual([f.title for f in self.store.list_findings(self.project.id)], ["Triage, round two"])


# ── rule 4: a kill at each point leaves one finding and one line ──────────


class AKillAtEachPoint(StoreCase):
    def kill_at(self, target, name, when=lambda *a, **k: True):
        original = getattr(target, name)

        def killed(self_, *args, **kwargs):
            if when(*args, **kwargs):
                raise KeyboardInterrupt(f"killed at {name}")
            return original(self_, *args, **kwargs)

        return mock.patch.object(target, name, killed)

    POINTS = (
        ("making the finding", ForemanStore, "save_finding", None),
        ("the finding's own event", ForemanStore, "save_event", "finding.reported"),
        ("marking it collected", ForemanStore, "mark_review_collected", None),
        ("the Activity line", ForemanStore, "save_event", COLLECTED_EVENT),
        ("announcing the line, after the commit", RunRecords, "announce", COLLECTED_EVENT),
    )

    def test_a_collecting(self) -> None:
        for n, (label, target, name, event_type) in enumerate(self.POINTS, start=1):
            with self.subTest(label):
                task = self.merged(n, [("S3", f"Kept {n}")])
                when = (lambda event, *a, _t=event_type, **k: event.event_type == _t) if event_type else (lambda *a, **k: True)
                with self.kill_at(target, name, when), self.assertRaises(KeyboardInterrupt):
                    self.collector.collect(self.project, task.task_key)
                self.collector.collect_waiting(self.project)
                mine = [f for f in self.store.list_findings("p1") if f.found_task_key == task.task_key]
                self.assertEqual([f.title for f in mine], [f"Kept {n}"])
                self.assertEqual(len([e for e in self.lines() if e.task_id == task.id]), 1)

    AGENT_POINTS = (
        ("making the finding", ForemanStore, "save_finding", None),
        ("the finding's own event", ForemanStore, "save_event", "finding.reported"),
        ("the Activity line", ForemanStore, "save_event", "engine.finding_reported"),
        ("announcing the line, after the commit", RunRecords, "announce", "engine.finding_reported"),
    )


class AKillAroundAnAgentsFinding(EngineCase):
    def test_each_point(self) -> None:
        self.seed()
        orchestrator = self.orchestrator({})
        task = self.store.get_task("task-1")
        for n, (label, target, name, event_type) in enumerate(AKillAtEachPoint.AGENT_POINTS, start=1):
            with self.subTest(label):
                payload = {"title": f"Defect {n}", "severity": "S3", "detail": "d", "evidence": "e"}
                run = orchestrator.records.create_running_run(
                    task, role_id="developer", workflow_step="develop", agent_backend="claude_code")

                def send() -> None:
                    orchestrator.signals.persist_agent_event(
                        run, task, self.project, "developer",
                        AgentEventRecord("signal.finding", payload=dict(payload)))

                original = getattr(target, name)

                def killed(self_, *args, _o=original, _t=event_type, **kwargs):
                    if _t is None or getattr(args[0], "event_type", None) == _t:
                        raise KeyboardInterrupt(f"killed at {label}")
                    return _o(self_, *args, **kwargs)

                with mock.patch.object(target, name, killed), self.assertRaises(KeyboardInterrupt):
                    send()
                send()  # the resumed step sends it again
                send()  # and once more: the same signal is recorded once
                mine = [f for f in self.store.list_findings(self.project.id) if f.title == f"Defect {n}"]
                self.assertEqual(len(mine), 1)
                lines = [e for e in self.events("engine.finding_reported") if e.payload["title"] == f"Defect {n}"]
                self.assertEqual(len(lines), 1)

    def test_a_sightings_line_is_written_with_it(self) -> None:
        self.seed()
        orchestrator = self.orchestrator({})
        task = self.store.get_task("task-1")
        for step in ("develop", "review"):
            run = orchestrator.records.create_running_run(
                task, role_id="developer", workflow_step=step, agent_backend="claude_code")
            orchestrator.signals.persist_agent_event(
                run, task, self.project, "developer",
                AgentEventRecord("signal.finding", payload={"title": "Same", "severity": "S3",
                                                            "detail": "d", "evidence": "e"}))
        self.assertEqual(len(self.events("engine.finding_reported")), 1)
        self.assertEqual(len(self.events("engine.finding_sighted")), 1)


if __name__ == "__main__":
    unittest.main()
