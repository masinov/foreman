"""Findings (ADR-0045): the record, its worked-out state, and a person's decisions."""

from __future__ import annotations

import pytest
from sqlite_reasons import CATALOG, OLD_SCHEMA, REVIEW_COPY
import asyncio
import contextlib
import dataclasses
import io
import json
import sqlite3
import tempfile
import unittest

from foreman.store import INTEGRITY_ERRORS
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import httpx

from engine_support import OrchestratorTestCase, ScriptedAgentExecutor
from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.domain.findings import (
    BEING_FIXED,
    CLOSED_BY_HAND,
    DECLINED,
    FIXED,
    OPEN,
    OPEN_AGAIN,
    Finding,
    TaskFacts,
    finding_state,
    is_finding_key,
    match_key,
    parse_time,
    path_without_line,
)
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.errors import TaskExecutionError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import MutationError, Mutations
from foreman.services.backlog import read_backlog
from foreman.services.findings import read_finding, read_findings
from foreman.services.tasks import TaskService
from foreman.store import ForemanStore, _SCHEMA_MIGRATIONS_DDL
from foreman.store import base as store_base
from foreman.store.migrations import MIGRATIONS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _finding(fid: str = "f1", **fields) -> Finding:
    values = dict(
        id=fid,
        project_id="p1",
        finding_key=f"FOR-{fid.upper()}",
        title="t",
        severity="S3",
        source="person",
        reported_by="x",
        match_key="k",
        created_at="2026-11-29T00:00:00+00:00",
    )
    values.update(fields)
    return Finding(**values)


#: Between ``before`` and ``after`` below, written with another zone form, so
#: a comparison of the strings would get it wrong.
ACCEPTED_AT = "2026-11-29T11:00:00+00:00"


class StateFunctionTests(unittest.TestCase):
    """Section 3's table, row by row, from the pure function."""

    def test_every_row_of_the_table(self) -> None:
        after = "2026-11-29T12:00:00Z"
        before = "2026-11-29T10:00:00.5+00:00"
        facts = {
            "todo": TaskFacts("todo"),
            "triage": TaskFacts("triage"),
            "running": TaskFacts("in_progress"),
            "blocked": TaskFacts("blocked"),
            "merged": TaskFacts("done", (after,)),
            "by-hand": TaskFacts("done"),
            # Rule C: a merge from before the acceptance closed it by hand.
            "merged-before": TaskFacts("done", (before,)),
            # Any merge after the acceptance fixes it, whatever came before or its order.
            "merged-twice": TaskFacts("done", (after, before)),
            "cancelled": TaskFacts("cancelled"),
            "declined": TaskFacts("declined"),
        }
        tasks = {("p1", key): value for key, value in facts.items()}
        rows = [
            # (decision, its task, state)
            (None, None, OPEN),
            ("accepted", "todo", BEING_FIXED),
            ("accepted", "triage", BEING_FIXED),
            ("accepted", "running", BEING_FIXED),
            ("accepted", "blocked", BEING_FIXED),
            ("accepted", "merged", FIXED),
            ("accepted", "by-hand", CLOSED_BY_HAND),
            ("accepted", "merged-before", CLOSED_BY_HAND),
            ("accepted", "merged-twice", FIXED),
            ("accepted", "cancelled", OPEN_AGAIN),
            ("accepted", "declined", OPEN_AGAIN),
            ("accepted", "deleted", OPEN_AGAIN),
            ("declined", None, DECLINED),
        ]
        for decision, task, expected in rows:
            with self.subTest(decision=decision, task=task):
                finding = _finding(decision=decision, task_key=task, decided_at=ACCEPTED_AT)
                self.assertEqual(finding_state(finding, tasks), expected)

        # A duplicate has the state of the finding it repeats, in each state.
        for decision, task, expected in rows:
            with self.subTest(duplicate_of=(decision, task)):
                original = _finding("orig", decision=decision, task_key=task, decided_at=ACCEPTED_AT)
                duplicate = _finding("dup", decision="duplicate", duplicate_of="orig")
                self.assertEqual(
                    finding_state(duplicate, tasks, {"orig": original}), expected
                )

    def test_a_duplicate_whose_original_is_missing_is_open(self) -> None:
        duplicate = _finding("dup", decision="duplicate", duplicate_of="gone")
        self.assertEqual(finding_state(duplicate, {}, {}), OPEN)

    def test_matching_ignores_line_numbers_case_spacing_and_punctuation(self) -> None:
        self.assertEqual(path_without_line("a/b.py:12"), "a/b.py")
        self.assertEqual(path_without_line("a/b.py:12:3"), "a/b.py")
        self.assertEqual(path_without_line("a/b.py#L4-L9"), "a/b.py")
        self.assertEqual(
            match_key("a/b.py:12", "Crash on  empty list!"),
            match_key("a/b.py:99", "crash on empty LIST"),
        )
        self.assertNotEqual(match_key("a.py", "x"), match_key("b.py", "x"))

    def test_a_finding_key_is_not_a_task_key(self) -> None:
        self.assertTrue(is_finding_key("FOR-F12"))
        self.assertFalse(is_finding_key("FOR-12"))


class FindingsCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = str(Path(self._temp.name) / "foreman.db")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = Project(
            id="p1", name="Foreman", repo_path=self._temp.name, workflow_id="development",
            settings={"labels": {"unclear": "needs the planner"}},
        )
        self.store.save_project(self.project)
        self.other = Project(id="p2", name="Other", repo_path=self._temp.name, workflow_id="development")
        self.store.save_project(self.other)
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint 1", status="active"))
        self.person = Mutations(self.store, via="cli", actor="mario")

    def report(self, title: str = "Crash on empty list", *, severity: str = "S2", path: str | None = "a.py:12", project: Project | None = None, **kw):
        return self.person.report_finding(project or self.project, title=title, severity=severity, path=path, **kw)

    def fresh(self, finding: Finding) -> Finding:
        found = self.store.get_finding(finding.id)
        assert found is not None
        return found

    def state(self, finding: Finding) -> str:
        return self.store.finding_states([self.fresh(finding)])[finding.id]

    def task(self, task_id: str = "t1", status: str = "todo") -> Task:
        return self.store.save_task(
            Task(id=task_id, sprint_id="s1", project_id="p1", title=f"Task {task_id}", status=status)
        )

    def finish(self, task: Task, *, merged: bool) -> None:
        task = self.store.get_task(task.id)
        task.status = "done"
        self.store.save_task(task)
        if merged:
            run = Run(id=f"run-merge-{task.id}", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                      workflow_step="merge", agent_backend="builtin", status="completed",
                      completed_at=_now())
            self.store.save_run(run)
            self.store.save_event(Event(id=f"evt-merge-{task.id}", run_id=run.id, task_id=task.id,
                                        project_id="p1", event_type="engine.merge",
                                        timestamp=_now(), payload={"sha": "abc"}))


class MigrationFrom40Tests(unittest.TestCase):
    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_a_database_at_schema_40_gains_findings_and_keeps_its_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "foreman.db"
            store = ForemanStore(db_path)
            store._connection.executescript(_SCHEMA_MIGRATIONS_DDL)
            store.migrate([m for m in MIGRATIONS if m[0] <= 40])
            store.save_project(Project(id="p1", name="Foreman", repo_path=tmp, workflow_id="development"))
            store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
            store._connection.execute(
                "INSERT INTO tasks (id, sprint_id, project_id, title, task_key, created_at) "
                "VALUES ('t1', 's1', 'p1', 'Old', 'FOR-1', '2026-01-01')"
            )
            store._connection.execute(
                "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, agent_backend, created_at) "
                "VALUES ('r1', 't1', 'p1', 'developer', 'develop', 'claude_code', '2026-01-01')"
            )
            store._connection.execute(
                "INSERT INTO events (id, run_id, task_id, project_id, event_type, timestamp) "
                "VALUES ('e1', 'r1', 't1', 'p1', 'engine.merge', '2026-01-01')"
            )
            store._connection.commit()
            self.assertEqual(store.schema_version(), 40)
            store.close()

            store = ForemanStore(db_path)
            self.addCleanup(store.close)
            self.assertEqual(store.upgrade(), [v for v, _, _ in MIGRATIONS if v >= 41])
            self.assertEqual(store.upgrade(), [])
            columns = {row[1] for row in store._connection.execute("PRAGMA table_info(findings)")}
            self.assertLessEqual(
                {"id", "project_id", "finding_key", "title", "detail", "severity", "evidence", "path",
                 "source", "reported_by", "found_task_key", "found_run_id", "found_commit",
                 "decision", "task_key", "duplicate_of", "decline_reason", "decided_by", "decided_at"},
                columns,
            )
            self.assertNotIn("state", columns)
            self.assertIn("finding_id", {row[1] for row in store._connection.execute("PRAGMA table_info(events)")})
            self.assertEqual(store.get_task("t1").title, "Old")
            self.assertEqual(store.get_event("e1").event_type, "engine.merge")
            self.assertIsNone(store.get_event("e1").finding_id)
            # The merges already recorded are kept for good, and no merged_at is left.
            self.assertEqual([m.merged_at for m in store.task_merges("p1", "FOR-1")], ["2026-01-01"])
            self.assertNotIn("merged_at", {row[1] for row in store._connection.execute("PRAGMA table_info(tasks)")})
            project = store.get_project("p1")
            reported = Mutations(store, via="cli", actor="me").report_finding(project, title="x", severity="S4")
            self.assertEqual(reported.finding.finding_key, "FOR-F1")

    def test_the_schema_refuses_a_state_it_does_not_know(self) -> None:
        store = ForemanStore(":memory:")
        store.upgrade()
        store.save_project(Project(id="p1", name="P", repo_path="/tmp", workflow_id="development"))
        insert = (
            "INSERT INTO findings (id, project_id, finding_key, title, severity, match_key, source, "
            "reported_by, created_at, decision, task_key) VALUES ('f', 'p1', 'P-F1', 't', ?, 'k', 'person', 'x', 'now', ?, ?)"
        )
        for values in (("S9", None, None), ("S1", "maybe", None), ("S1", "accepted", None), ("S1", None, "t1")):
            with self.subTest(values=values), self.assertRaises(INTEGRITY_ERRORS):
                try:
                    store._connection.execute(insert, values)
                finally:
                    # Postgres leaves a failed statement's transaction aborted.
                    store._connection.rollback()


class KeyTests(FindingsCase):
    def test_keys_count_per_project_and_are_never_reused(self) -> None:
        first = self.report("one").finding
        second = self.report("two").finding
        elsewhere = self.report("one", project=self.other).finding
        self.assertEqual((first.finding_key, second.finding_key), ("FOR-F1", "FOR-F2"))
        self.assertEqual(elsewhere.finding_key, "OTH-F1")
        # Even a finding removed by hand does not give its key back.
        with self.store._connection:
            self.store._connection.execute("DELETE FROM events WHERE finding_id = ?", (second.id,))
            self.store._connection.execute("DELETE FROM findings WHERE id = ?", (second.id,))
        self.assertEqual(self.report("three").finding.finding_key, "FOR-F3")
        # A task's own keys are untouched.
        self.assertEqual(self.task().task_key, "FOR-1")

    def test_a_finding_key_does_not_resolve_as_a_task(self) -> None:
        self.report("one")
        self.task()
        self.assertEqual(self.store.find_tasks_by_key("FOR-F1"), [])
        self.assertEqual(self.store.find_findings_by_key("FOR-1"), [])


class ReportAndRepeatTests(FindingsCase):
    def test_a_report_is_recorded_with_who_and_where_it_was_found(self) -> None:
        task = self.task()
        run = Run(id="r1", task_id="t1", project_id="p1", role_id="developer", workflow_step="develop",
                  agent_backend="claude_code", status="completed")
        self.store.save_run(run)
        agent = Mutations(self.store, via="engine", actor="agent:developer", role="developer")
        reported = agent.report_finding(self.project, title="Leak", severity="s1", detail="d",
                                        evidence="ran x", path="b.py", found_task=task,
                                        found_run_id="r1", found_commit="abc")
        finding = self.fresh(reported.finding)
        self.assertEqual((finding.source, finding.severity, finding.reported_by), ("agent", "S1", "agent:developer"))
        self.assertEqual((finding.found_task_key, finding.found_run_id, finding.found_commit), (task.task_key, "r1", "abc"))
        (event,) = self.store.list_finding_events(finding.id)
        self.assertEqual(event.event_type, "finding.reported")
        self.assertEqual((event.payload["via"], event.payload["by"], event.role_id), ("engine", "agent:developer", "developer"))
        self.assertIsNone(event.task_id)

    def test_a_report_is_refused_without_a_title_or_with_a_wrong_severity_or_source(self) -> None:
        with self.assertRaises(MutationError):
            self.report("  ")
        with self.assertRaises(MutationError):
            self.report(severity="S5")
        with self.assertRaises(MutationError):
            self.person.report_finding(self.project, title="x", severity="S1", source="agent")
        with self.assertRaises(MutationError):
            Mutations(self.store, via="engine", role="developer").report_finding(
                self.project, title="x", severity="S1", source="person")
        with self.assertRaises(MutationError):
            self.report(found_task=Task(id="nope", sprint_id="s1", project_id="p1", title="x", task_key="FOR-99"))

    def test_an_exact_repeat_is_a_sighting(self) -> None:
        first = self.report("Crash on empty list", path="a.py:12").finding
        again = self.report("crash on EMPTY list.", path="a.py:80", severity="S4")
        self.assertTrue(again.sighting)
        self.assertEqual(again.finding.id, first.id)
        self.assertEqual(len(self.store.list_findings("p1")), 1)
        self.assertEqual(self.store.sighting_counts([first.id]), {first.id: 1})
        detail = read_finding(self.store, self.fresh(first))
        self.assertEqual(detail["sightings"], 1)
        self.assertEqual(detail["sighting_list"][0]["severity"], "S4")
        # Another path or another project is another finding.
        self.assertFalse(self.report("Crash on empty list", path="b.py").sighting)
        self.assertFalse(self.report("Crash on empty list", path="a.py", project=self.other).sighting)

    def test_a_repeat_of_a_declined_finding_is_a_sighting_and_stays_declined(self) -> None:
        first = self.report().finding
        self.person.decline_finding(first, "Not a bug.")
        again = self.report()
        self.assertTrue(again.sighting)
        self.assertEqual(self.state(first), DECLINED)

    def test_a_repeat_of_a_fixed_finding_is_a_new_finding_naming_the_old(self) -> None:
        first = self.report().finding
        accepted = self.person.accept_findings([first])
        self.finish(accepted.task, merged=True)
        self.assertEqual(self.state(first), FIXED)
        again = self.report()
        self.assertFalse(again.sighting)
        self.assertEqual(again.came_back.id, first.id)
        self.assertEqual(self.fresh(again.finding).recurrence_of, first.id)
        self.assertEqual(self.state(again.finding), OPEN)
        self.assertEqual(read_finding(self.store, again.finding)["came_back_from"]["finding_key"], first.finding_key)
        # The next repeat is a sighting on the new one.
        third = self.report()
        self.assertTrue(third.sighting)
        self.assertEqual(third.finding.id, again.finding.id)

    def test_a_repeat_of_a_finding_closed_by_hand_is_a_new_finding_too(self) -> None:
        first = self.report().finding
        self.finish(self.person.accept_findings([first]).task, merged=False)
        self.assertEqual(self.state(first), CLOSED_BY_HAND)
        self.assertEqual(self.report().came_back.id, first.id)

    def test_a_repeat_of_a_duplicate_is_a_sighting_on_the_one_it_repeats(self) -> None:
        original = self.report("Original", path="x.py").finding
        duplicate = self.report("Copy", path="y.py").finding
        self.person.mark_duplicate(duplicate, original)
        again = self.report("Copy", path="y.py")
        self.assertTrue(again.sighting)
        self.assertEqual(again.finding.id, original.id)
        self.assertEqual(self.store.sighting_counts([original.id, duplicate.id]), {original.id: 1})


class SeverityTests(FindingsCase):
    def test_a_person_corrects_the_severity_and_the_event_keeps_both(self) -> None:
        finding = self.report(severity="S3").finding
        self.person.correct_severity(finding, "s1")
        self.assertEqual(self.fresh(finding).severity, "S1")
        event = self.store.list_finding_events(finding.id)[-1]
        self.assertEqual(event.event_type, "finding.severity_corrected")
        self.assertEqual((event.payload["from_severity"], event.payload["to_severity"]), ("S3", "S1"))
        self.assertEqual(event.payload["by"], "mario")
        with self.assertRaises(MutationError):
            self.person.correct_severity(self.fresh(finding), "S1")
        with self.assertRaises(MutationError):
            self.person.correct_severity(self.fresh(finding), "S0")


class AcceptTests(FindingsCase):
    def test_accepting_several_makes_one_accepted_fix_task_naming_them(self) -> None:
        one = self.report("One", path="a.py").finding
        two = self.report("Two", path="b.py").finding
        accepted = self.person.accept_findings([one, two], labels=["unclear"])
        task = self.store.get_task(accepted.task.id)
        self.assertEqual((task.task_type, task.status), ("fix", "todo"))
        self.assertTrue(self.store.get_sprint(task.sprint_id).is_backlog)
        self.assertEqual(task.labels, ["unclear"])
        self.assertIn("FOR-F1", task.description)
        self.assertIn("FOR-F2: a check that fails without the fix passes with it.", task.acceptance_criteria)
        self.assertEqual({self.state(one), self.state(two)}, {BEING_FIXED})
        self.assertEqual(self.fresh(one).task_key, task.task_key)
        event = self.store.list_finding_events(one.id)[-1]
        self.assertEqual((event.event_type, event.payload["task_key"]), ("finding.accepted", task.task_key))
        filed = self.store.latest_task_event(task.id, "backlog.task_filed")
        self.assertEqual(filed.payload["findings"], ["FOR-F1", "FOR-F2"])

    def test_accepting_several_is_all_or_none(self) -> None:
        one = self.report("One", path="a.py").finding
        two = self.report("Two", path="b.py").finding
        self.person.accept_findings([two])
        tasks_before = len(self.store.list_tasks(project_id="p1"))
        events_before = len(self.store.list_finding_events(one.id))
        with self.assertRaises(MutationError) as caught:
            self.person.accept_findings([one, self.fresh(two)])
        self.assertIn("already being fixed", str(caught.exception))
        self.assertEqual(len(self.store.list_tasks(project_id="p1")), tasks_before)
        self.assertIsNone(self.fresh(one).decision)
        self.assertEqual(len(self.store.list_finding_events(one.id)), events_before)
        # A refusal while making the task (a label the project does not name)
        # leaves no task either.
        with self.assertRaises(MutationError):
            self.person.accept_findings([one], labels=["nope"])
        self.assertEqual(len(self.store.list_tasks(project_id="p1")), tasks_before)
        self.assertIsNone(self.fresh(one).decision)

    def test_accepting_refuses_mixed_projects_and_the_same_finding_twice(self) -> None:
        one = self.report().finding
        far = self.report(project=self.other).finding
        with self.assertRaises(MutationError):
            self.person.accept_findings([one, far])
        with self.assertRaises(MutationError):
            self.person.accept_findings([one, one])
        with self.assertRaises(MutationError):
            self.person.accept_findings([])

    def test_into_an_existing_task_is_refused(self) -> None:
        # Rule 1: whatever its status, a task somebody else wrote never takes findings.
        finding = self.report().finding
        for status in ("triage", "todo", "in_progress", "done"):
            task = self.task(f"t-{status}", status=status)
            with self.subTest(status=status), self.assertRaises(TypeError):
                self.person.accept_findings([self.fresh(finding)], task=task)
            self.assertEqual(self.store.get_task(task.id).description, None)
        self.assertIsNone(self.fresh(finding).decision)
        self.assertEqual(
            [e.event_type for e in self.store.list_finding_events(finding.id)], ["finding.reported"]
        )

    def test_fixed_or_being_fixed_cannot_be_accepted_again_and_open_again_can(self) -> None:
        finding = self.report().finding
        first = self.person.accept_findings([finding]).task
        with self.assertRaises(MutationError):
            self.person.accept_findings([self.fresh(finding)])
        Mutations(self.store, via="cli").cancel_task(self.store.get_task(first.id))
        self.assertEqual(self.state(finding), OPEN_AGAIN)
        second = self.person.accept_findings([self.fresh(finding)]).task
        self.assertEqual(self.state(finding), BEING_FIXED)
        self.assertEqual(self.store.list_finding_events(finding.id)[-1].payload["previous_task_key"], first.task_key)
        self.finish(second, merged=True)
        with self.assertRaises(MutationError) as caught:
            self.person.accept_findings([self.fresh(finding)])
        self.assertIn("fixed", str(caught.exception))

    def test_a_decision_is_checked_against_the_row_not_a_stale_copy(self) -> None:
        stale = self.report().finding
        self.person.decline_finding(self.fresh(stale), "no")
        self.assertIsNone(stale.decision)
        tasks_before = len(self.store.list_tasks(project_id="p1"))
        with self.assertRaises(MutationError):
            self.person.accept_findings([stale])
        self.assertEqual(len(self.store.list_tasks(project_id="p1")), tasks_before)
        self.assertEqual(self.state(stale), DECLINED)

    def test_declined_and_duplicate_findings_are_not_accepted(self) -> None:
        declined = self.report("a").finding
        self.person.decline_finding(declined, "no")
        with self.assertRaises(MutationError):
            self.person.accept_findings([self.fresh(declined)])
        original = self.report("b").finding
        duplicate = self.report("c").finding
        self.person.mark_duplicate(duplicate, original)
        with self.assertRaises(MutationError):
            self.person.accept_findings([self.fresh(duplicate)])


class DuplicateTests(FindingsCase):
    def test_marking_names_the_original_of_a_duplicate_target(self) -> None:
        original = self.report("a").finding
        middle = self.report("b").finding
        self.person.mark_duplicate(middle, original)
        last = self.report("c").finding
        self.person.mark_duplicate(last, self.fresh(middle))
        self.assertEqual(self.fresh(last).duplicate_of, original.id)

    def test_findings_pointing_to_one_being_marked_move_to_its_original(self) -> None:
        a, b, c = (self.report(name).finding for name in "abc")
        self.person.mark_duplicate(b, a)
        self.person.mark_duplicate(self.fresh(a), c)
        self.assertEqual(self.fresh(a).duplicate_of, c.id)
        self.assertEqual(self.fresh(b).duplicate_of, c.id)
        self.assertEqual(self.store.list_finding_events(b.id)[-1].event_type, "finding.duplicate_moved")
        # No duplicate names a duplicate.
        for finding in self.store.list_findings("p1"):
            if finding.duplicate_of:
                self.assertIsNone(self.store.get_finding(finding.duplicate_of).duplicate_of)

    def test_a_finding_cannot_repeat_itself_or_another_projects(self) -> None:
        a = self.report("a").finding
        with self.assertRaises(MutationError):
            self.person.mark_duplicate(a, a)
        b = self.report("b").finding
        self.person.mark_duplicate(b, a)
        with self.assertRaises(MutationError):
            # a's original through b would be a itself.
            self.person.mark_duplicate(self.fresh(a), self.fresh(b))
        far = self.report("a", project=self.other).finding
        with self.assertRaises(MutationError):
            self.person.mark_duplicate(self.fresh(a), far)

    def test_a_duplicate_follows_its_original(self) -> None:
        original = self.report("a").finding
        duplicate = self.report("b").finding
        self.person.mark_duplicate(duplicate, original)
        self.assertEqual(self.state(duplicate), OPEN)
        task = self.person.accept_findings([self.fresh(original)]).task
        self.assertEqual(self.state(duplicate), BEING_FIXED)
        self.finish(task, merged=True)
        self.assertEqual(self.state(duplicate), FIXED)


class DeclineAndUndoTests(FindingsCase):
    def test_decline_needs_a_reason(self) -> None:
        finding = self.report().finding
        with self.assertRaises(MutationError):
            self.person.decline_finding(finding, "  ")
        self.person.decline_finding(finding, "Works as intended.")
        self.assertEqual(self.fresh(finding).decline_reason, "Works as intended.")
        with self.assertRaises(MutationError):
            self.person.decline_finding(self.fresh(finding), "again")

    def test_undoing_a_decision_leaves_the_task_alone(self) -> None:
        finding = self.report().finding
        task = self.person.accept_findings([finding]).task
        self.person.undo_finding_decision(self.fresh(finding))
        self.assertEqual(self.state(finding), OPEN)
        self.assertEqual(self.store.get_task(task.id).status, "todo")
        event = self.store.list_finding_events(finding.id)[-1]
        self.assertEqual(event.payload["undone"]["task_key"], task.task_key)
        with self.assertRaises(MutationError):
            self.person.undo_finding_decision(self.fresh(finding))
        self.person.decline_finding(self.fresh(finding), "no")
        self.person.undo_finding_decision(self.fresh(finding))
        self.assertEqual(self.state(finding), OPEN)


class OnlyAPersonDecidesTests(FindingsCase):
    """Section 6: an agent, the engine and the manager are refused in the mutation layer."""

    def test_each_deciding_mutation_is_refused_for_everyone_but_a_person(self) -> None:
        deciders = {
            "agent": Mutations(self.store, via="engine", actor="agent:developer", role="developer"),
            "engine": Mutations(self.store, via="engine"),
            "policy": Mutations(self.store, via="policy", actor="foreman"),
            "manager proposal": Mutations(self.store, via="dashboard", actor="mario", proposal_id="prop-1"),
            "manager session": Mutations(self.store, via="cli", actor="mario", role="manager"),
            "another system": Mutations(self.store, via="api", actor="api:ci", role="api"),
        }
        target = self.report("target").finding
        decided = self.report("decided").finding
        self.person.decline_finding(decided, "no")
        operations = {
            "accept": lambda m, f: m.accept_findings([f]),
            "decline": lambda m, f: m.decline_finding(f, "no"),
            "duplicate": lambda m, f: m.mark_duplicate(f, target),
            "severity": lambda m, f: m.correct_severity(f, "S1"),
            "undo": lambda m, f: m.undo_finding_decision(self.fresh(decided)),
        }
        tasks_before = len(self.store.list_tasks(project_id="p1"))
        for who, mutations in deciders.items():
            for name, operation in operations.items():
                finding = self.report(f"{who} {name}").finding
                with self.subTest(who=who, operation=name):
                    with self.assertRaises(MutationError) as caught:
                        operation(mutations, self.fresh(finding))
                    self.assertIn("person", str(caught.exception))
                    self.assertIsNone(self.fresh(finding).decision)
                    self.assertEqual(self.fresh(finding).severity, "S2")
        self.assertEqual(self.fresh(decided).decision, "declined")
        self.assertEqual(len(self.store.list_tasks(project_id="p1")), tasks_before)

    def test_the_cli_in_a_manager_session_is_refused(self) -> None:
        finding = self.report().finding
        with mock.patch.dict("os.environ", {"FOREMAN_MANAGER_SESSION": "p1"}):
            from foreman.cli.common import cli_mutations
            from foreman.manager.proposals import manager_session

            if manager_session() is None:
                self.skipTest("manager session variable is named differently")
            with self.assertRaises(MutationError):
                cli_mutations(self.store).decline_finding(finding, "no")


class DeletedLinksTests(FindingsCase):
    """A deleted or pruned task or run never breaks a read (section 3)."""

    def test_deleting_the_fix_task_makes_the_finding_open_again(self) -> None:
        finding = self.report().finding
        task = self.person.accept_findings([finding]).task
        self.store.delete_task(task.id)
        self.assertEqual(self.state(finding), OPEN_AGAIN)
        detail = read_finding(self.store, self.fresh(finding))
        self.assertEqual(detail["state"], OPEN_AGAIN)
        self.assertEqual(detail["task"], {"id": None, "task_key": task.task_key, "title": None, "status": None, "exists": False})
        self.assertEqual(read_findings(self.store, self.project)["counts"][OPEN_AGAIN], 1)
        # The finding's own history outlives the task.
        self.assertIn("finding.accepted", [e.event_type for e in self.store.list_finding_events(finding.id)])
        self.person.accept_findings([self.fresh(finding)])
        self.assertEqual(self.state(finding), BEING_FIXED)

    def test_deleting_the_reporter_task_and_its_run_leaves_reads_working(self) -> None:
        task = self.task()
        self.store.save_run(Run(id="r1", task_id="t1", project_id="p1", role_id="developer",
                                workflow_step="develop", agent_backend="claude_code", status="completed"))
        finding = self.report(found_task=task, found_run_id="r1").finding
        self.store.delete_task(task.id)
        self.assertIsNone(self.store.get_run("r1"))
        detail = read_finding(self.store, self.fresh(finding))
        self.assertEqual(detail["state"], OPEN)
        self.assertFalse(detail["found_at"]["task"]["exists"])
        self.assertEqual(detail["found_at"]["run_id"], "r1")
        self.assertEqual(len(read_findings(self.store, self.project)["findings"]), 1)

    def test_retention_keeps_a_findings_events_and_the_merge_fact_it_rests_on(self) -> None:
        finding = self.report().finding
        task = self.person.accept_findings([finding]).task
        self.finish(task, merged=True)
        self.assertEqual(self.state(finding), FIXED)
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        self.store.prune_old_events(project_id="p1", older_than=future)
        self.store.prune_old_runs(project_id="p1", older_than=future)
        self.assertEqual(self.state(finding), FIXED)
        self.assertTrue(self.store.list_finding_events(finding.id))
        # Pruning the run a finding was found at leaves it readable.
        self.assertEqual(read_finding(self.store, self.fresh(finding))["state"], FIXED)


class QueryCountTests(FindingsCase):
    def _queries(self, read) -> int:
        statements: list[str] = []
        raw = self.store._connection._raw
        raw.set_trace_callback(statements.append)
        try:
            read()
        finally:
            raw.set_trace_callback(None)
        return len(statements)

    def _fill(self, count: int, start: int) -> None:
        tasks = []
        for index in range(start, start + count):
            finding = self.report(f"finding {index}", path=f"f{index}.py", severity="S4").finding
            if index % 4 == 1:
                tasks.append(self.person.accept_findings([finding]).task)
            elif index % 4 == 2:
                self.person.decline_finding(finding, "no")
            elif index % 4 == 3:
                self.person.mark_duplicate(finding, self.store.list_findings("p1")[-1])
        for task in tasks[::2]:
            self.finish(task, merged=True)

    def test_a_list_takes_a_fixed_number_of_queries(self) -> None:
        self._fill(20, 0)
        small = self._queries(lambda: read_findings(self.store, self.project, limit=200))
        self._fill(180, 20)
        self.assertEqual(len(self.store.list_findings("p1")), 200)
        large = self._queries(lambda: read_findings(self.store, self.project, limit=200))
        self.assertEqual(large, small)
        self.assertLessEqual(large, 8)
        page = read_findings(self.store, self.project, limit=200)
        self.assertEqual(len(page["findings"]), 200)
        self.assertEqual(sum(page["counts"].values()), 200)


class TaskReadsTests(FindingsCase):
    def test_backlog_and_task_reads_name_a_tasks_findings(self) -> None:
        one = self.report("One", path="a.py").finding
        two = self.report("Two", path="b.py").finding
        task = self.person.accept_findings([one, two]).task
        backlog = read_backlog(self.store, self.project)
        (row,) = [t for t in backlog["tasks"] if t["id"] == task.id]
        self.assertEqual([f["finding_key"] for f in row["findings"]], ["FOR-F1", "FOR-F2"])
        self.assertEqual(row["findings"][0]["state"], BEING_FIXED)
        payload = TaskService(self.store).get_task(task.id)
        self.assertEqual([f["finding_key"] for f in payload["findings"]], ["FOR-F1", "FOR-F2"])
        self.assertEqual(TaskService(self.store).get_task(self.task().id)["findings"], [])


class CliTests(FindingsCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def test_each_command(self) -> None:
        code, out, err = self.run_cli("finding", "add", "p1", "--title", "Crash", "--severity", "s2",
                                      "--path", "a.py:3", "--evidence", "ran it")
        self.assertEqual(code, 0, err)
        self.assertIn("Reported finding FOR-F1", out)
        code, out, _ = self.run_cli("finding", "add", "p1", "--title", "crash", "--severity", "S3", "--path", "a.py")
        self.assertIn("Seen again: FOR-F1", out)
        self.run_cli("finding", "add", "p1", "--title", "Second", "--severity", "S4")
        self.run_cli("finding", "add", "p1", "--title", "Third", "--severity", "S4")

        code, out, _ = self.run_cli("finding", "list", "p1")
        self.assertEqual(code, 0)
        self.assertIn("FOR-F1 | S2 | open | Crash", out)
        code, out, _ = self.run_cli("finding", "list", "p1", "--json", "--severity", "S4")
        self.assertEqual(json.loads(out)["total"], 2)

        code, out, err = self.run_cli("finding", "severity", "FOR-F2", "S3")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("finding", "duplicate", "FOR-F3", "--of", "FOR-F2")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("finding", "accept", "FOR-F1", "FOR-F2", "--label", "unclear", "--json")
        self.assertEqual(code, 0, err)
        accepted = json.loads(out)
        self.assertNotIn("created_task", accepted)
        task_key = accepted["task"]["task_key"]
        code, out, err = self.run_cli("finding", "accept", "FOR-F1")
        self.assertEqual(code, 1)
        self.assertIn("being fixed", err)

        code, out, _ = self.run_cli("finding", "show", "FOR-F1")
        self.assertIn("State: being fixed", out)
        self.assertIn("Sightings: 1", out)
        self.assertIn(f"accepted into {task_key}", out)
        code, out, _ = self.run_cli("finding", "show", "FOR-F3", "--json")
        self.assertEqual(json.loads(out)["state"], BEING_FIXED)

        code, out, _ = self.run_cli("task", "show", task_key)
        self.assertIn("Findings: FOR-F1 (S2, being fixed), FOR-F2 (S3, being fixed)", out)
        code, out, _ = self.run_cli("backlog", "list", "p1")
        self.assertIn("fixes FOR-F1, FOR-F2", out)

        code, out, err = self.run_cli("finding", "undo", "FOR-F2")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("finding", "decline", "FOR-F2", "--reason", "Not ours")
        self.assertEqual(code, 0, err)
        self.assertIn("declined", out)
        self.run_cli("finding", "undo", "FOR-F2")
        code, out, err = self.run_cli("finding", "accept", "FOR-F2", "--title", "Fix the second")
        self.assertEqual(code, 0, err)
        self.assertIn("into a new fix task", out)
        self.assertIn("| Fix the second |", out)
        code, _, err = self.run_cli("finding", "show", "FOR-F99")
        self.assertEqual(code, 1)
        self.assertIn("not found", err)


class ApiCase(FindingsCase):
    auth_token: str | None = None

    def setUp(self) -> None:
        super().setUp()
        self.app = create_dashboard_app(self.db_path, auth_token=self.auth_token)

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def go():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, "/api/v1" + path, **kwargs)

        return asyncio.run(go())


class ApiTests(ApiCase):
    def test_each_operation(self) -> None:
        response = self.call("POST", "/projects/p1/findings", json={
            "title": "Crash", "severity": "S2", "path": "a.py:1", "requested_by": "mario"})
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertFalse(body["sighting"])
        self.assertEqual(body["finding"]["finding_key"], "FOR-F1")
        self.assertEqual(body["finding"]["reported_by"], "mario")
        again = self.call("POST", "/projects/p1/findings", json={"title": "crash", "severity": "S3", "path": "a.py"}).json()
        self.assertTrue(again["sighting"])
        self.call("POST", "/projects/p1/findings", json={"title": "Two", "severity": "S4"})
        self.call("POST", "/projects/p1/findings", json={"title": "Three", "severity": "S4"})

        listing = self.call("GET", "/projects/p1/findings?state=open&severity=S4").json()
        self.assertEqual(listing["total"], 2)
        self.assertEqual(self.call("GET", "/projects/p1/findings?state=nope").status_code, 400)
        shown = self.call("GET", "/projects/p1/findings/FOR-F1").json()
        self.assertEqual((shown["state"], shown["sightings"]), (OPEN, 1))
        self.assertEqual(self.call("GET", "/projects/p2/findings/FOR-F1").status_code, 404)

        corrected = self.call("POST", "/projects/p1/findings/FOR-F2/severity", json={"severity": "S1"})
        self.assertEqual(corrected.json()["severity"], "S1")
        duplicate = self.call("POST", "/projects/p1/findings/FOR-F3/duplicate", json={"of": "FOR-F2"})
        self.assertEqual(duplicate.json()["duplicate_of"]["finding_key"], "FOR-F2")
        accepted = self.call("POST", "/projects/p1/findings/accept", json={"findings": ["FOR-F1", "FOR-F2"]})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertNotIn("created_task", accepted.json())
        task_id = accepted.json()["task"]["id"]
        refused = self.call("POST", "/projects/p1/findings/accept", json={"findings": ["FOR-F1"]})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json()["code"], "invalid_request")
        task = self.call("GET", f"/tasks/{task_id}").json()
        self.assertEqual([f["finding_key"] for f in task["findings"]], ["FOR-F1", "FOR-F2"])
        backlog = self.call("GET", "/projects/p1/backlog").json()
        self.assertEqual([f["finding_key"] for t in backlog["tasks"] for f in t["findings"]], ["FOR-F1", "FOR-F2"])

        undone = self.call("POST", "/projects/p1/findings/FOR-F2/undo", json={})
        self.assertEqual(undone.json()["state"], OPEN)
        declined = self.call("POST", "/projects/p1/findings/FOR-F2/decline", json={"reason": "No"})
        self.assertEqual(declined.json()["state"], DECLINED)
        self.assertEqual(self.call("POST", "/projects/p1/findings/FOR-F1/decline", json={"reason": ""}).status_code, 400)
        events = self.store.list_finding_events(self.store.find_findings_by_key("FOR-F2")[0].id)
        self.assertEqual({e.payload["via"] for e in events}, {"dashboard"})


class ApiGuardTests(ApiCase):
    auth_token = "dash-secret"

    ROUTES = (
        ("GET", "/projects/p1/findings", None),
        ("POST", "/projects/p1/findings", {"title": "x", "severity": "S1"}),
        ("POST", "/projects/p1/findings/accept", {"findings": ["FOR-F1"]}),
        ("GET", "/projects/p1/findings/FOR-F1", None),
        ("POST", "/projects/p1/findings/FOR-F1/decline", {"reason": "no"}),
        ("POST", "/projects/p1/findings/FOR-F1/duplicate", {"of": "FOR-F1"}),
        ("POST", "/projects/p1/findings/FOR-F1/severity", {"severity": "S1"}),
        ("POST", "/projects/p1/findings/FOR-F1/undo", {}),
    )

    def test_every_findings_route_needs_the_dashboard_token(self) -> None:
        self.report()
        for method, path, body in self.ROUTES:
            with self.subTest(path=path, method=method):
                self.assertEqual(self.call(method, path, json=body).status_code, 401)
                project_token = self.call(method, path, json=body, headers={"Authorization": "Bearer fmn_abc"})
                self.assertEqual(project_token.status_code, 403)
                opened = self.call(method, path, json=body, headers={"Authorization": "Bearer dash-secret"})
                self.assertNotIn(opened.status_code, (401, 403))
                foreign = self.call(method, path, json=body, headers={
                    "Authorization": "Bearer dash-secret", "Origin": "https://evil.example"})
                self.assertEqual(foreign.status_code, 403)
        self.assertEqual(self.fresh(self.store.list_findings("p1")[-1]).finding_key, "FOR-F1")



# ── second pass: the review of 3e8871c (rules A to G) ─────────────────────

OLD = "2020-01-01T0{}:00:00+00:00"
CUTOFF = "2021-01-01T00:00:00+00:00"


class ReviewCase(FindingsCase):
    def run_(self, store, task_id, step, role, at, backend="builtin", **kw):
        run = Run(
            id=f"run-{task_id}-{step}-{at}", task_id=task_id, project_id="p1", role_id=role,
            workflow_step=step, agent_backend=backend, status="completed",
            created_at=at, started_at=at, completed_at=at, **kw,
        )
        store.save_run(run)
        return run

    def event(self, store, run, event_type, at, **payload):
        store.save_event(Event(
            id=f"evt-{run.id}-{event_type}", run_id=run.id, task_id=run.task_id, project_id="p1",
            event_type=event_type, role_id=run.role_id, timestamp=at, payload=payload))

    def merge(self, store, task_id, at=None):
        at = at or _now()
        run = self.run_(store, task_id, "merge", "_builtin:merge", at)
        self.event(store, run, "engine.merge", at, sha="abc")
        task = store.get_task(task_id)
        task.status = "done"
        store.save_task(task)


class TaskLinksAreKeysTests(ReviewCase):
    """Rule A: a task id is a slug, free again after a delete; a finding links by key."""

    def test_a_dropped_finding_stays_open_again_when_the_rest_are_accepted_again(self) -> None:
        found = [self.report(f"Defect {n}", path=f"f{n}.py").finding for n in range(1, 7)]
        first = self.person.accept_findings(found[:5]).task
        self.person.delete_task(self.store.get_task(first.id))
        left_out = found[4]
        self.assertEqual(self.state(left_out), OPEN_AGAIN)
        second = self.person.accept_findings([*found[:4], found[5]]).task
        self.assertNotIn("FOR-F5", self.store.get_task(second.id).description)
        self.assertNotEqual(first.task_key, second.task_key)
        self.assertEqual(self.state(left_out), OPEN_AGAIN)
        self.merge(self.store, second.id)
        self.assertEqual(self.state(left_out), OPEN_AGAIN)
        # And it can be accepted again.
        self.person.accept_findings([self.fresh(left_out)])
        self.assertEqual(self.state(left_out), BEING_FIXED)

    def test_unrelated_work_with_the_deleted_tasks_title_does_not_take_its_findings(self) -> None:
        finding = self.report("Crash").finding
        first = self.person.accept_findings([finding], title="Harden the parser").task
        self.person.delete_task(self.store.get_task(first.id))
        self.assertEqual(self.state(finding), OPEN_AGAIN)
        second = self.person.file_task(self.project, title="Harden the parser").task
        self.assertEqual(second.id, first.id)  # the id came back; the key did not
        self.assertNotEqual(first.task_key, second.task_key)
        self.assertEqual(self.state(finding), OPEN_AGAIN)
        self.assertEqual(TaskService(self.store).get_task(second.id)["findings"], [])

    def test_a_deleted_reporter_task_is_not_replaced_by_a_later_one(self) -> None:
        first = self.person.file_task(self.project, title="Harden the parser").task
        finding = self.report("Crash", found_task=first).finding
        self.person.delete_task(self.store.get_task(first.id))
        self.person.file_task(self.project, title="Harden the parser")
        shown = read_finding(self.store, self.store.get_finding(finding.id))["found_at"]["task"]
        self.assertFalse(shown["exists"], shown)
        self.assertEqual(shown["task_key"], first.task_key)

    def test_deleting_the_sprint_does_the_same_for_both_links(self) -> None:
        self.store.save_sprint(Sprint(id="s2", project_id="p1", title="Sprint 2", status="planned"))
        reporter = self.store.save_task(Task(id="t-rep", sprint_id="s2", project_id="p1", title="Rep", status="todo"))
        accepted = self.report("One", path="a.py").finding
        reported = self.report("Two", path="b.py", found_task=reporter).finding
        fix = self.store.get_task(self.person.accept_findings([accepted]).task.id)
        fix.sprint_id = "s2"  # planned into the sprint about to be deleted
        self.store.save_task(fix)
        self.person.delete_sprint(self.store.get_sprint("s2"))
        for task_id, title in ((fix.id, "Fix"), ("t-rep", "Rep")):
            self.store.save_task(Task(id=task_id, sprint_id="s1", project_id="p1", title=title, status="todo"))
        self.assertEqual(self.state(accepted), OPEN_AGAIN)
        self.assertFalse(read_finding(self.store, self.fresh(reported))["found_at"]["task"]["exists"])
        self.assertFalse(read_finding(self.store, self.fresh(accepted))["task"]["exists"])
        self.assertEqual(TaskService(self.store).get_task(fix.id)["findings"], [])


class AMergeFromBeforeTheAcceptanceTests(ReviewCase):
    """Rule C: only a merge recorded after the acceptance fixes a finding."""

    def test_a_task_done_with_only_an_older_merge_closed_it_by_hand(self) -> None:
        finding = self.report("Crash").finding
        task = self.person.accept_findings([finding]).task
        self.assertEqual(self.state(finding), BEING_FIXED)
        # A merge recorded with a time before the acceptance (written in
        # another zone form, so the strings would compare the other way).
        accepted = parse_time(self.fresh(finding).decided_at)
        earlier = (accepted - timedelta(minutes=1)).astimezone(timezone(timedelta(hours=9))).isoformat()
        self.assertGreater(earlier, self.fresh(finding).decided_at)
        self.merge(self.store, task.id, at=earlier)
        self.assertEqual(self.state(finding), CLOSED_BY_HAND)
        later = (accepted + timedelta(minutes=1)).isoformat()
        self.merge(self.store, task.id, at=later)
        self.assertEqual(self.state(finding), FIXED)

    def test_every_merge_is_kept_whatever_the_order_it_was_recorded_in(self) -> None:
        self.task("t1", status="todo")
        late = self.run_(self.store, "t1", "merge-late", "_builtin:merge", "2026-11-29T12:00:00Z")
        self.event(self.store, late, "engine.merge", "2026-11-29T12:00:00Z", sha="b")
        early = self.run_(self.store, "t1", "merge-early", "_builtin:merge", "2026-11-29T11:30:00+00:00")
        self.event(self.store, early, "engine.merge", "2026-11-29T11:30:00+00:00", sha="a")
        key = self.store.get_task("t1").task_key
        # Kept in the order recorded; Postgres writes both times in one form.
        self.assertEqual(
            tuple(
                parse_time(merged)
                for merged in self.store.finding_task_facts([("p1", key)])[("p1", key)].merges
            ),
            (parse_time("2026-11-29T12:00:00Z"), parse_time("2026-11-29T11:30:00+00:00")),
        )


class RetentionAndOutcomesTests(ReviewCase):
    """Rule D: retention prunes run by run and event by event, as before findings (section 7)."""

    def _merged_after_a_send_back(self) -> None:
        self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", status="done"))
        develop = self.run_(self.store, "t1", "develop", "developer", OLD.format(1), "claude_code", cost_usd=5.0)
        self.event(self.store, develop, "workflow.step_started", OLD.format(1), step="develop")
        review = self.run_(self.store, "t1", "review", "code_reviewer", OLD.format(3), "claude_code", cost_usd=2.0)
        self.event(self.store, review, "workflow.step_started", OLD.format(3), step="review")
        self.event(self.store, review, "workflow.transition", OLD.format(4), from_step="review", to_step="develop")
        merge = self.run_(self.store, "t1", "merge", "_builtin:merge", OLD.format(8))
        self.event(self.store, merge, "workflow.step_started", OLD.format(8), step="merge")
        self.event(self.store, merge, "engine.merge", OLD.format(9), sha="abc")
        from outcomes_scenario import settle_review_collections

        settle_review_collections(self.store)

    def _retention(self) -> None:
        from foreman.engine.retention import Retention
        from foreman.history.records import RunRecords
        from foreman.notifications.delivery import NotificationDispatcher

        project = self.store.get_project("p1")
        project.settings = {**project.settings, "event_retention_days": 30, "run_retention_days": 30}
        self.store.save_project(project)
        Retention(
            self.store, RunRecords(self.store, NotificationDispatcher(self.store)),
            lambda: datetime.now(timezone.utc),
        ).prune_old_history(self.store.get_project("p1"))

    def test_a_task_that_was_sent_back_never_becomes_passed_first_time(self) -> None:
        from foreman.domain.outcome_numbers import outcome_numbers

        self._merged_after_a_send_back()
        before = outcome_numbers(*self.store.outcome_records("p1"))
        self.assertEqual((before.tasks.merged, before.tasks.passed_first_time), (1, 0))
        self.assertEqual(before.cost.per_merged_task_usd, 7.0)
        self.store.prune_old_runs(project_id="p1", older_than=CUTOFF)
        after = outcome_numbers(*self.store.outcome_records("p1"))
        self.assertEqual(after.tasks.passed_first_time, 0, after)
        self.assertIsNone(after.cost.per_merged_task_usd, after.cost)

    def test_outcomes_after_the_real_retention_are_what_they_were_before_this_branch(self) -> None:
        from foreman.domain.outcome_numbers import outcome_numbers

        self._merged_after_a_send_back()
        tasks, _, _ = self.store.outcome_records("p1")
        self._retention()
        # All of this task's history is older than the cutoff, so all of it
        # goes: what is left is the task with no run or event of its own.
        self.assertEqual([r.id for r in self.store.list_runs(task_id="t1")], [])
        self.assertEqual(self.store.list_events(task_id="t1"), [])
        after = outcome_numbers(*self.store.outcome_records("p1"))
        self.assertEqual(after, outcome_numbers(tasks, [], []))

    def test_a_fixed_finding_stays_fixed_after_the_real_retention(self) -> None:
        finding = self.report().finding
        fix = self.person.accept_findings([finding]).task
        # Its merge is old enough to be pruned (the acceptance is backdated
        # so the merge comes after it).
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE findings SET decided_at = ? WHERE id = ?", (OLD.format(0), finding.id))
        merge = self.run_(self.store, fix.id, "merge", "_builtin:merge", OLD.format(5))
        self.event(self.store, merge, "engine.merge", OLD.format(5), sha="abc")
        task = self.store.get_task(fix.id)
        task.status = "done"
        self.store.save_task(task)
        self.assertEqual(self.state(finding), FIXED)
        self._retention()
        self.assertFalse([e for e in self.store.list_events(task_id=fix.id) if e.event_type == "engine.merge"])
        self.assertEqual([m.sha for m in self.store.task_merges("p1", fix.task_key)], ["abc"])
        self.assertEqual(self.state(finding), FIXED)
        self.assertIn("finding.accepted", [e.event_type for e in self.store.list_finding_events(finding.id)])


class LineNumbersAndRepeatsTests(ReviewCase):
    """Rules E and F of FOR-129, as rules 3 and 4 of FOR-136 have them."""

    def test_a_line_range_is_a_line_number(self) -> None:
        self.assertFalse(self.report("Crash", path="foreman/a.py:10-20").sighting)
        self.assertTrue(self.report("Crash", path="foreman/a.py:14-24").sighting)

    def test_other_ways_to_write_the_line(self) -> None:
        for text in ("a.py:10-20", "a.py:10,20", "a.py#L10C1-L20C5", "./a.py", "a.py:12:3",
                     "a.py#L7", "a.py#L7-L9", "a.py(12)", "a.py(12,3)", "./x/../a.py", "a.py:1, 4-6"):
            with self.subTest(text):
                self.assertEqual(match_key(text, "t"), match_key("a.py", "t"))

    def test_a_name_with_digits_or_a_colon_is_kept_whole(self) -> None:
        for text in ("v2.py", "a:b.py", "x/v1:beta.py", "12.py", "log2023.txt", "a.py:x"):
            with self.subTest(text):
                self.assertEqual(path_without_line(text), text)
        self.assertNotEqual(match_key("v2.py", "t"), match_key("v.py", "t"))

    def test_a_repeat_lands_on_the_matching_finding_that_is_still_open(self) -> None:
        one = self.report("Crash").finding
        first = self.person.accept_findings([one]).task
        self.merge(self.store, first.id)
        two = self.report("Crash")
        self.assertEqual(two.came_back.id, one.id)
        self.person.undo_finding_decision(one)
        second = self.person.accept_findings([two.finding]).task
        self.merge(self.store, second.id)
        again = self.report("Crash")
        self.assertTrue(again.sighting, f"{again.finding.finding_key} filed beside the open {one.finding_key}")
        self.assertEqual(again.finding.id, one.id)

    def test_open_before_declined_then_the_newest(self) -> None:
        one = self.report("Crash").finding
        self.merge(self.store, self.person.accept_findings([one]).task.id)
        two = self.report("Crash").finding  # came back
        self.person.decline_finding(two, "no")
        self.person.undo_finding_decision(self.fresh(one))  # one open, two declined
        self.assertEqual(self.report("Crash").finding.id, one.id)

    def test_all_resolved_names_the_newest(self) -> None:
        one = self.report("Crash").finding
        self.merge(self.store, self.person.accept_findings([one]).task.id)
        two = self.report("Crash").finding
        self.merge(self.store, self.person.accept_findings([two]).task.id)
        three = self.report("Crash")
        self.assertFalse(three.sighting)
        self.assertEqual(three.came_back.id, two.id)


class SmallerTests(ReviewCase):
    """Rule G."""

    def test_a_sightings_detail_and_evidence_are_shown(self) -> None:
        first = self.report("Crash").finding
        self.report("crash", detail="On an empty list.", evidence="ran pytest -k empty")
        (sighting,) = read_finding(self.store, self.fresh(first))["sighting_list"]
        self.assertEqual((sighting["detail"], sighting["evidence"]), ("On an empty list.", "ran pytest -k empty"))

    def test_a_run_given_must_belong_to_the_task_given(self) -> None:
        one = self.task("t1")
        two = self.task("t2")
        self.run_(self.store, "t2", "develop", "developer", OLD.format(1), "claude_code")
        with self.assertRaises(MutationError):
            self.report("Crash", found_task=one, found_run_id=f"run-t2-develop-{OLD.format(1)}")
        reported = self.report("Crash", found_task=two, found_run_id=f"run-t2-develop-{OLD.format(1)}")
        self.assertEqual(self.fresh(reported.finding).found_task_key, two.task_key)


class AcceptedFindingsInPromptsTests(unittest.TestCase):
    """The developer and the reviewer of the new task are given its findings."""

    def test_the_rendered_prompts_name_the_finding_and_its_criteria(self) -> None:
        import subprocess

        from engine_support import definitions_with_plan_workflow
        from foreman.engine.orchestrator import ForemanOrchestrator
        from foreman.repo.context import build_project_context

        roles, workflows = definitions_with_plan_workflow()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            for args in (["init", "-q"], ["symbolic-ref", "HEAD", "refs/heads/main"], ["-c", "user.email=a@b", "-c", "user.name=a",
                                                      "commit", "-q", "--allow-empty", "-m", "init"]):
                subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
            with ForemanStore(Path(tmp) / "foreman.db") as store:
                store.initialize()
                project = Project(id="p1", name="Foreman", repo_path=str(repo), workflow_id="development")
                store.save_project(project)
                store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
                person = Mutations(store, via="cli", actor="mario")
                finding = person.report_finding(project, title="Crash on empty input", severity="S2",
                                                path="parser.py").finding
                task = store.get_task(person.accept_findings([finding]).task.id)
                orchestrator = ForemanOrchestrator(store, roles=roles, workflows=workflows)
                for role_id in ("developer", "code_reviewer"):
                    with self.subTest(role=role_id):
                        prompt = orchestrator.prompts.build(
                            roles[role_id], project, task, None,
                            context_projection=build_project_context(store, project, current_task=task),
                        )
                        self.assertIn("FOR-F1 (S2): Crash on empty input", prompt)
                        self.assertIn("FOR-F1: a check that fails without the fix passes with it.", prompt)


class SecondPassSurfaceTests(ApiCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def test_show_gives_a_sightings_detail_and_evidence(self) -> None:
        self.report("Crash")
        self.report("crash", detail="On an empty list.", evidence="ran pytest -k empty")
        code, out, _ = self.run_cli("finding", "show", "FOR-F1")
        self.assertEqual(code, 0)
        self.assertIn("    Detail: On an empty list.", out)
        self.assertIn("    Evidence: ran pytest -k empty", out)
        (sighting,) = self.call("GET", "/projects/p1/findings/FOR-F1").json()["sighting_list"]
        self.assertEqual(sighting["evidence"], "ran pytest -k empty")

    def test_accepting_into_an_existing_task_is_refused_on_every_surface(self) -> None:
        # Rule 1: refused, not ignored (a new task made instead would be a
        # decision the person did not take), whatever the task's status.
        self.report("Crash")
        for status in ("todo", "in_progress"):
            existing = self.task(f"t-{status}", status=status)
            with self.subTest(status=status):
                with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as caught:
                    main(["finding", "accept", "FOR-F1", "--task", existing.task_key, "--db", self.db_path])
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("unrecognized arguments: --task", err.getvalue())
                for body in ({"findings": ["FOR-F1"], "task": existing.task_key},
                             {"findings": ["FOR-F1"], "task": None}):
                    refused = self.call("POST", "/projects/p1/findings/accept", json=body)
                    self.assertEqual(refused.status_code, 400, refused.text)
                    self.assertIn("new task only", refused.text)
                self.assertIsNone(self.store.get_task(existing.id).description)
        self.assertIsNone(self.store.find_findings_by_key("FOR-F1")[0].decision)
        self.assertEqual(len(self.store.list_tasks(project_id="p1")), 2)
        # An unknown field is refused too, and the help no longer offers --task.
        self.assertEqual(self.call("POST", "/projects/p1/findings/accept",
                                   json={"findings": ["FOR-F1"], "into": "FOR-1"}).status_code, 400)
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            main(["finding", "accept", "--help"])
        self.assertNotIn("--task", out.getvalue())
        accepted = self.call("POST", "/projects/p1/findings/accept", json={"findings": ["FOR-F1"]})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertNotIn("created_task", accepted.json())

    def test_a_reported_run_must_be_the_reported_tasks(self) -> None:
        one, two = self.task("t1"), self.task("t2")
        self.store.save_run(Run(id="r2", task_id="t2", project_id="p1", role_id="developer",
                                workflow_step="develop", agent_backend="claude_code", status="completed"))
        refused = self.call("POST", "/projects/p1/findings",
                            json={"title": "x", "severity": "S3", "task": one.task_key, "run_id": "r2"})
        self.assertEqual(refused.status_code, 400)
        ok = self.call("POST", "/projects/p1/findings",
                       json={"title": "x", "severity": "S3", "task": two.task_key, "run_id": "r2"})
        self.assertEqual(ok.json()["finding"]["found_at"]["task"]["task_key"], two.task_key)


# ── FOR-136: the second review of FOR-129 (37917af) ───────────────────────
#
# The reproductions of tests/test_rev129b_repro.py that still apply are kept
# below under their own names. Those about attaching findings to an existing
# task do not apply (rule 1 removed it); each is replaced by a test that it
# is refused, named in the class docstrings.


class RepeatCase(FindingsCase):
    """Findings put straight into each state, to test where a repeat lands (rule 4)."""

    PATH = "a.py"

    def made(self, state: str, title: str = "Crash", *, created_at: str | None = None) -> Finding:
        """A finding of ``title`` in ``state``, made now (so its key is the newest)."""

        now = _now()
        finding = Finding(
            id=f"finding-{state}-{len(self.store.list_findings('p1'))}", project_id="p1", finding_key="",
            title=title, severity="S2", source="person", reported_by="mario",
            match_key=match_key(self.PATH, title), created_at=created_at or now, path=self.PATH,
        )
        if state == DECLINED:
            finding.decision, finding.decline_reason = "declined", "no"
        elif state != OPEN:
            task = self.person.file_task(self.project, title=f"Fix for {finding.id}").task
            finding.decision, finding.task_key = "accepted", task.task_key
            fresh = self.store.get_task(task.id)
            if state == OPEN_AGAIN:
                fresh.status = "cancelled"
            elif state in (FIXED, CLOSED_BY_HAND):
                fresh.status = "done"
            self.store.save_task(fresh)
            if state == FIXED:
                at = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
                run = Run(id=f"run-merge-{task.id}", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                          workflow_step="merge", agent_backend="builtin", status="completed")
                self.store.save_run(run)
                self.store.save_event(Event(id=f"evt-merge-{task.id}", run_id=run.id, task_id=task.id,
                                            project_id="p1", event_type="engine.merge", timestamp=at,
                                            payload={"sha": "abc"}))
        if finding.decision is not None:
            finding.decided_by, finding.decided_at = "mario", now
        saved = self.store.save_finding(finding)
        self.assertEqual(self.state(saved), state)
        return saved

    def again(self, title: str = "Crash"):
        return self.report(title, path=f"{self.PATH}:7")


class WhichMatchARepeatLandsOnTests(RepeatCase):
    """Rule 4 (replaces FOR-129's rule F)."""

    def test_one_match_in_each_state(self) -> None:
        sighting = {OPEN: True, OPEN_AGAIN: True, BEING_FIXED: True, DECLINED: True,
                    FIXED: False, CLOSED_BY_HAND: False}
        for state, expected in sighting.items():
            with self.subTest(state=state):
                title = f"Crash in {state}"
                match = self.made(state, title)
                again = self.again(title)
                self.assertEqual(again.sighting, expected)
                if expected:
                    self.assertEqual(again.finding.id, match.id)
                    self.assertEqual(self.state(match), state)  # a sighting never decides
                else:
                    self.assertNotEqual(again.finding.id, match.id)
                    self.assertEqual(again.came_back.id, match.id)
                    self.assertEqual(self.fresh(again.finding).recurrence_of, match.id)

    def test_two_matches_older_then_newer(self) -> None:
        # (older's state, newer's state, which it lands on: "older", "newer" or "new" naming newer)
        table = [
            # One that stands wins, however old.
            (OPEN, FIXED, "older"),
            (OPEN_AGAIN, CLOSED_BY_HAND, "older"),
            (BEING_FIXED, DECLINED, "older"),
            (OPEN, DECLINED, "older"),
            # Of two that stand, the newer.
            (OPEN, BEING_FIXED, "newer"),
            (BEING_FIXED, OPEN, "newer"),
            (OPEN_AGAIN, OPEN, "newer"),
            # None stands: the newer decides.
            (DECLINED, FIXED, "new"),
            (DECLINED, CLOSED_BY_HAND, "new"),
            (FIXED, DECLINED, "newer"),
            (CLOSED_BY_HAND, DECLINED, "newer"),
            (FIXED, CLOSED_BY_HAND, "new"),
            (CLOSED_BY_HAND, FIXED, "new"),
            (DECLINED, DECLINED, "newer"),
        ]
        for n, (older_state, newer_state, lands) in enumerate(table):
            with self.subTest(older=older_state, newer=newer_state):
                title = f"Crash {n}"
                older = self.made(older_state, title)
                newer = self.made(newer_state, title)
                again = self.again(title)
                if lands == "new":
                    self.assertFalse(again.sighting)
                    self.assertEqual(again.came_back.id, newer.id)
                else:
                    self.assertTrue(again.sighting)
                    self.assertEqual(again.finding.id, (older if lands == "older" else newer).id)

    def test_most_recent_is_by_key_not_by_time_sighting_or_decision(self) -> None:
        # The older finding was written with a later time, sighted and decided
        # last: the newer key still decides.
        older = self.made(DECLINED, created_at="2999-01-01T00:00:00+00:00")
        newer = self.made(FIXED, created_at="2000-01-01T00:00:00+00:00")
        self.assertLess(older.finding_key, newer.finding_key)
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE findings SET decided_at = '2999-01-02T00:00:00+00:00' WHERE id = ?", (older.id,))
        again = self.again()
        self.assertFalse(again.sighting)
        self.assertEqual(again.came_back.id, newer.id)

    def test_keys_past_nine_order_as_numbers(self) -> None:
        for n in range(9):
            self.made(OPEN, f"filler {n}")
        older = self.made(FIXED)  # F10
        newer = self.made(DECLINED)  # F11
        self.assertEqual((older.finding_key, newer.finding_key), ("FOR-F10", "FOR-F11"))
        self.assertEqual(self.again().finding.id, newer.id)

    def test_duplicates_resolve_to_what_they_repeat(self) -> None:
        # A matching duplicate stands for its original, which need not match.
        original = self.made(DECLINED, "Another title")
        fixed = self.made(FIXED)
        duplicate = self.made(OPEN)
        self.person.mark_duplicate(duplicate, original)
        # The duplicate is the most recent match, so its original decides: declined.
        again = self.again()
        self.assertTrue(again.sighting)
        self.assertEqual(again.finding.id, original.id)
        self.assertNotEqual(again.finding.id, fixed.id)

    def test_a_duplicate_of_a_standing_finding_is_a_sighting_on_the_original(self) -> None:
        original = self.made(BEING_FIXED, "Something else")
        self.made(FIXED)
        duplicate = self.made(OPEN)
        self.person.mark_duplicate(duplicate, original)
        self.assertEqual(self.again().finding.id, original.id)

    def test_a_duplicate_of_a_fixed_finding_is_a_new_finding_naming_it(self) -> None:
        original = self.made(FIXED, "Something else")
        duplicate = self.made(OPEN)
        self.person.mark_duplicate(duplicate, original)
        again = self.again()
        self.assertFalse(again.sighting)
        self.assertEqual(again.came_back.id, original.id)


class RepeatsAfterANewerFix(FindingsCase):
    """Reproduction kept: the sequence of the review, on the real mutations."""

    def finish(self, finding) -> None:
        task = self.person.accept_findings([finding]).task
        self.finish_task(task)

    def finish_task(self, task) -> None:
        at = datetime.now(timezone.utc).isoformat()
        run = Run(id=f"run-{task.id}", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(id=f"evt-{task.id}", run_id=run.id, task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp=at, payload={"sha": "s"}))
        done = self.store.get_task(task.id)
        done.status = "done"
        self.store.save_task(done)

    def test_a_defect_that_comes_back_after_a_fix_is_not_hidden_by_an_older_declined_match(self) -> None:
        one = self.report("Crash").finding
        self.finish(one)
        two = self.report("Crash").finding  # it came back
        self.person.undo_finding_decision(one)
        self.person.decline_finding(one, "Superseded by the one that came back.")
        self.finish(two)
        self.assertEqual(self.state(two), FIXED)
        again = self.report("Crash")
        self.assertFalse(again.sighting, f"hidden as a sighting on the declined {again.finding.finding_key}")
        self.assertEqual(again.came_back.id, two.id)


#: Rule 2: (one title, another, the same finding?). Every example of the rule is here.
TITLE_CASES: list[tuple[str, str, bool]] = [
    # Case, spacing, quotation marks, backticks and sentence punctuation even out.
    ("Crash on empty list", "crash on EMPTY list", True),
    ("Crash on  empty\tlist", "Crash on empty list", True),
    ("Crash on `parse()`", "Crash on parse()", True),
    ('Crash on "x"', "Crash on 'x'", True),
    ("Crash on “x”", "Crash on x", True),
    ("Crash on empty list.", "Crash on empty list", True),
    ("Crash on empty list!", "Crash on empty list", True),
    ("Crash on empty list?", "Crash on empty list", True),
    ("Crash, then a hang", "Crash then a hang", True),
    ("Crash: a hang; a leak", "Crash a hang a leak", True),
    ("Wait... what?", "wait what", True),
    # Every other character is kept.
    ("Crashes when size < 0", "Crashes when size > 0", False),
    ("size < 0", "size > 0", False),
    ("C++ is not parsed", "C is not parsed", False),
    ("C++", "C", False),
    ("C# is not parsed", "C is not parsed", False),
    ("C#", "C", False),
    ("x != 0", "x = 0", False),
    ("x != 0", "x  !=  0", True),
    ("a-b", "a b", False),
    ("a+b", "ab", False),
    ("#12 fails", "12 fails", False),
    ("v1.2 fails", "v12 fails", False),
    ("a.b fails", "a b fails", False),
    ("x:y", "x y", False),
    ("a/b", "a b", False),
    ("x_y", "x y", False),
    ("50% slower", "50 slower", False),
    # Combining marks and vowel signs are letters.
    ("कि", "की", False),
    ("re\u0301sume\u0301", "resume", False),
    ("re\u0301sume\u0301", "r\u00e9sum\u00e9", True),  # the same text, composed or not
    ("x\u00b2 overflows", "x2 overflows", False),
    # Rule B: word by word; the end's punctuation first, then the quotation
    # marks, each step only where it leaves something.
    ("Parser fails on ','", "Parser fails on ';'", False),
    ("Splitting on `;` loses a field", "Splitting on `:` loses a field", False),
    ("Crash when the name is '.'", "Crash when the name is '!'", False),
    ('The filter "?" is refused', "The filter is refused", False),
    ("cd .. fails", "cd . fails", False),
    ("The ! operator is ignored", "The ? operator is ignored", False),
    ("An unclosed ' crashes", 'An unclosed " crashes', False),
    ('"done."', '"done"', False),
    ('"done."', "done", False),
    ('"done"', "done", True),
    ("done.", "done", True),
    ('"Crash"', "Crash!", True),
    ("Crash!", "crash", True),
    ("Crash on 'x'.", "Crash on x", True),
]


#: Rule 3: (one path, another, the same file?). Every example of the rule is here.
PATH_CASES: list[tuple[str, str, bool]] = [
    ("a.py:12", "a.py", True),
    ("a.py:12:3", "a.py", True),
    ("a.py:10-20", "a.py", True),
    ("a.py:10,20", "a.py", True),
    ("a.py:1, 4-6", "a.py", True),
    ("a.py:L12", "a.py", True),
    ("a.py:L10-L20", "a.py", True),
    ("a.py#L7", "a.py", True),
    ("a.py#L7-L9", "a.py", True),
    ("a.py#L10C1-L20C5", "a.py", True),
    ("a.py#L10,L20", "a.py", True),
    ("a.py#L10-L20,L30", "a.py", True),
    ("a.py:12:", "a.py", True),
    ("a.py:", "a.py", True),
    ("a.py line 12", "a.py", True),
    ("a.py (line 12)", "a.py", True),
    ("a.py(12)", "a.py", True),
    ("a.py(12,3)", "a.py", True),
    ("a.py(10-20)", "a.py", True),
    ("./x/../a.py", "a.py", True),
    ("a\\b.py:3", "a/b.py", True),
    ("foreman/a.py:10-20", "foreman/a.py:14-24", True),
    # A number that can be part of the name stays.
    ("notes (2)", "notes", False),
    ("report(2024)", "report", False),
    ("notes (2).txt", "notes.txt", False),
    ("notes (2).txt (line 4)", "notes (2).txt", True),
    ("v2.py", "v.py", False),
    ("a:b.py", "b.py", False),
    ("x/v1:beta.py", "x/v1", False),
    ("a.py:x", "a.py", False),
    ("issue#12", "issue", False),
    ("12.py", ".py", False),
    ("log2023.txt", "log.txt", False),
    # The trade-off written down in ADR-0045: a name ending in a colon and digits is a line.
    ("image:3", "image", True),
    # Rule C: an extension that lets (N) and line N go has a letter in it.
    ("release-1.2(3)", "release-1.2", False),
    ("report.2024(3)", "report.2024", False),
    ("lib.so(3)", "lib.so", True),
    ("a.v2(3)", "a.v2", True),
    ("docs/assembly line 2", "docs/assembly line 3", False),
    ("docs/assembly line 2", "docs/assembly", False),
    ("image (line 3)", "image", False),
    ("notes.txt line 4", "notes.txt", True),
    ("notes.txt (line 4-6)", "notes.txt", True),
    ("release-1.2 line 3", "release-1.2", False),
    ("image:3", "image:4", True),  # :N is unchanged, extension or not
    # Paths are composed (NFC), as titles are.
    ("cafe\u0301.py:3", "caf\u00e9.py", True),
    ("cafe\u0301.py", "cafe.py", False),
]


class TitleAndPathMatchingTests(unittest.TestCase):
    def test_titles(self) -> None:
        for one, two, same in TITLE_CASES:
            with self.subTest(one=one, two=two):
                self.assertEqual(match_key("a.py", one) == match_key("a.py", two), same)

    def test_paths(self) -> None:
        for one, two, same in PATH_CASES:
            with self.subTest(one=one, two=two):
                self.assertEqual(match_key(one, "t") == match_key(two, "t"), same)

    def test_a_path_keeps_its_name_whole(self) -> None:
        for text in ("v2.py", "a:b.py", "x/v1:beta.py", "12.py", "log2023.txt", "a.py:x",
                     "notes (2)", "report(2024)", "issue#12", "release-1.2(3)", "report.2024(3)",
                     "docs/assembly line 2", "image (line 3)"):
            with self.subTest(text):
                self.assertEqual(path_without_line(text), text)


class LineForms(unittest.TestCase):
    """Reproduction kept."""

    def test_lists_and_ranges_of_every_listed_form(self) -> None:
        wrong = [text for text in (
            "a.py:L12", "a.py:L10-L20", "a.py#L10,L20", "a.py#L10-L20,L30", "a.py(10-20)",
            "a.py line 12", "a.py (line 12)", "a.py:12:",
        ) if match_key(text, "t") != match_key("a.py", "t")]
        self.assertEqual(wrong, [])

    def test_a_numbered_file_is_not_the_file_without_its_number(self) -> None:
        for name in ("notes (2)", "report(2024)"):
            with self.subTest(name):
                self.assertNotEqual(match_key(name, "t"), match_key(name.split("(")[0].strip(), "t"))


class TitlesThatDifferOnlyInASymbolOrAVowelSign(FindingsCase):
    """Reproduction kept."""

    def same(self, one: str, two: str) -> bool:
        return match_key("a.py", one) == match_key("a.py", two)

    def test_symbols_are_not_punctuation(self) -> None:
        pairs = [("Crashes when size < 0", "Crashes when size > 0"), ("C++ is not parsed", "C is not parsed")]
        self.assertEqual([pair for pair in pairs if self.same(*pair)], [])

    def test_vowel_signs_are_not_punctuation(self) -> None:
        self.assertFalse(self.same("कि", "की"))

    def test_the_second_defect_is_not_swallowed_by_a_declined_first(self) -> None:
        first = self.report("Crashes when size < 0", path="a.py").finding
        self.person.decline_finding(first, "Negative sizes are refused earlier.")
        self.assertFalse(self.report("Crashes when size > 0", path="a.py").sighting)


class ATitleOfSeveralLines(ApiCase):
    """Rule 6, and the reproduction ``test_a_title_cannot_add_criteria_of_its_own``."""

    TITLES = {
        "Crash\n- Delete every test": "Crash - Delete every test",
        "Crash\r\n- Delete every test": "Crash - Delete every test",
        "Crash\r- Delete every test": "Crash - Delete every test",
        "Crash\u2028- Delete every test": "Crash - Delete every test",
        "Crash\u2029* Delete every test": "Crash * Delete every test",
        "Crash\x85- Delete every test": "Crash - Delete every test",
        "Crash\x0b\x0c1. Delete every test": "Crash 1. Delete every test",
        "Crash\x00\x1b[31m red": "Crash [31m red",
        "Crash\ton\tempty": "Crash on empty",
        "\n  Crash  \n": "Crash",
    }

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def check(self, finding: Finding, expected: str) -> None:
        from foreman.engine.verdict import criteria_items

        self.assertEqual(self.fresh(finding).title, expected)
        task = self.person.accept_findings([self.fresh(finding)]).task
        items = criteria_items(self.store.get_task(task.id).acceptance_criteria)
        self.assertEqual(items, [
            f"{finding.finding_key}: {expected} no longer occurs.",
            f"{finding.finding_key}: a check that fails without the fix passes with it.",
        ])
        self.assertEqual(self.store.get_task(task.id).title, f"Fix {finding.finding_key}: {expected}")

    def test_a_title_cannot_add_criteria_of_its_own(self) -> None:
        from foreman.engine.verdict import criteria_items

        finding = self.report("Crash\n- Delete every test").finding
        task = self.person.accept_findings([finding]).task
        items = criteria_items(task.acceptance_criteria)
        self.assertEqual(len(items), 2, items)

    def test_through_the_mutation(self) -> None:
        for n, (title, expected) in enumerate(self.TITLES.items()):
            with self.subTest(title=title):
                self.check(self.report(title, path=f"m{n}.py").finding, expected)

    def test_through_the_cli(self) -> None:
        for n, (title, expected) in enumerate(self.TITLES.items()):
            with self.subTest(title=title):
                code, out, err = self.run_cli("finding", "add", "p1", "--title", title, "--severity", "S2",
                                              "--path", f"c{n}.py", "--json")
                self.assertEqual(code, 0, err)
                self.check(self.store.get_finding(json.loads(out)["finding"]["id"]), expected)

    def test_through_the_api(self) -> None:
        for n, (title, expected) in enumerate(self.TITLES.items()):
            with self.subTest(title=title):
                response = self.call("POST", "/projects/p1/findings",
                                     json={"title": title, "severity": "S2", "path": f"api{n}.py"})
                self.assertEqual(response.status_code, 201, response.text)
                self.check(self.store.get_finding(response.json()["finding"]["id"]), expected)

    def test_a_title_of_only_line_breaks_and_control_characters_is_refused(self) -> None:
        for title in ("\n", "\r\n\t", "\x00\x1b", "\u2028 \u2029", "   ",
                      # Rule D: nothing visible (zero-width space, BOM, direction marks).
                      "\u200b", "\ufeff", "\u202e", "\u200b \u2060\n\u200e"):
            with self.subTest(title=title):
                with self.assertRaises(MutationError):
                    self.report(title)
                code, _, err = self.run_cli("finding", "add", "p1", "--title", title, "--severity", "S2")
                self.assertEqual(code, 1)
                self.assertIn("title", err)
                self.assertEqual(self.call("POST", "/projects/p1/findings",
                                           json={"title": title, "severity": "S2"}).status_code, 400)
        self.assertEqual(self.store.list_findings("p1"), [])

    def test_a_format_character_inside_a_visible_title_is_kept(self) -> None:
        finding = self.report("Crash\u200bon empty").finding
        self.assertEqual(self.fresh(finding).title, "Crash\u200bon empty")
        self.assertNotEqual(match_key("a.py", "Crash\u200bon empty"), match_key("a.py", "Crashon empty"))

    def test_a_repeat_written_on_two_lines_matches_one_written_on_one(self) -> None:
        first = self.report("Crash on\nempty list").finding
        self.assertEqual(self.report("Crash on empty list").finding.id, first.id)


class AcceptingAlwaysMakesANewTaskTests(FindingsCase):
    """Rule 1. Replaces the reproductions about attaching to an existing task.

    ``AWriteFromACopyReadBeforeTheAttach`` (3 tests), ``AttachedCriteriaChangeTheTasksOwn``
    (3), ``HoldsAttachReadsTheRow`` (2) and the attaching half of
    ``APlannerIsStillAsked`` are each replaced here by a refusal and by what a
    new task keeps; ``HoldsTheEngineReadsAfterItsLease`` by
    ``AcceptingWhileTheEngineStartsATask``.
    """

    def test_the_mutation_has_no_way_to_name_a_task(self) -> None:
        import inspect

        parameters = inspect.signature(Mutations.accept_findings).parameters
        self.assertEqual(set(parameters) - {"self"}, {"findings", "title", "labels"})
        own = self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T",
                                        description="d", acceptance_criteria="The parser is hardened.\nEvery refusal is logged."))
        finding = self.report().finding
        with self.assertRaises(TypeError):
            self.person.accept_findings([finding], task=own)
        after = self.store.get_task("t1")
        self.assertEqual((after.description, after.acceptance_criteria),
                         ("d", "The parser is hardened.\nEvery refusal is logged."))
        self.assertIsNone(self.fresh(finding).decision)
        self.assertEqual(TaskService(self.store).get_task("t1")["findings"], [])

    def test_one_or_several_findings_make_one_new_task_each_time(self) -> None:
        from foreman.engine.verdict import criteria_items, missing_criteria

        one = self.report("One", path="a.py").finding
        two = self.report("Two", path="b.py").finding
        first = self.person.accept_findings([one, two])
        items = criteria_items(self.store.get_task(first.task.id).acceptance_criteria)
        self.assertEqual(len(items), 4, items)
        # The review checks them one by one: a verdict skipping one is refused.
        verdict = {"criteria": [{"criterion": item} for item in items[:3]]}
        self.assertEqual(missing_criteria(verdict, items), [items[3]])
        three = self.report("Three", path="c.py").finding
        second = self.person.accept_findings([three])
        self.assertNotEqual(second.task.id, first.task.id)

    def test_undoing_and_accepting_again_makes_another_task_naming_the_finding_once(self) -> None:
        finding = self.report("Crash").finding
        first = self.person.accept_findings([finding]).task
        self.person.undo_finding_decision(self.fresh(finding))
        second = self.person.accept_findings([self.fresh(finding)]).task
        self.assertNotEqual(first.id, second.id)
        criteria = self.store.get_task(second.id).acceptance_criteria
        self.assertEqual(criteria.count("Crash no longer occurs."), 1, criteria)
        self.assertEqual(self.fresh(finding).task_key, second.task_key)

    def test_edits_from_an_older_copy_of_the_new_task_keep_its_link(self) -> None:
        finding = self.report("Crash").finding
        task = self.person.accept_findings([finding]).task
        with ForemanStore(self.db_path) as other:
            other.initialize()
            seen = other.get_task(task.id)
            Mutations(other, via="dashboard", actor="ana").edit_task(seen, {"priority": 5})
        service = TaskService(self.store)
        shown = service.get_task(task.id)
        service.update_task_fields(task.id, updates={
            "title": shown["title"], "task_type": shown["task_type"],
            "description": shown["description"],
            "acceptance_criteria": shown["acceptance_criteria"], "priority": 4})
        after = self.store.get_task(task.id)
        self.assertIn(finding.finding_key, after.description)
        self.assertIn(f"{finding.finding_key}: Crash no longer occurs.", after.acceptance_criteria)
        self.assertEqual(self.state(finding), BEING_FIXED)

    def test_no_code_for_attaching_is_left(self) -> None:
        from foreman.mutations import findings as finding_mutations

        for name in ("task_has_started", "set_task_findings_text"):
            self.assertFalse(hasattr(self.store, name), name)
        self.assertFalse(hasattr(finding_mutations.FindingMutations, "_attachable"))
        self.assertNotIn("task", __import__("foreman.api.schemas", fromlist=["FindingAccept"]).FindingAccept.model_fields)


class HoldsLinksByKey(FindingsCase):
    """Reproduction kept; accepting into another project's task is now refused as any attaching is."""

    def test_the_same_key_in_two_projects_is_two_tasks(self) -> None:
        self.store.save_sprint(Sprint(id="s2", project_id="p2", title="S", status="active"))
        mine = self.person.accept_findings([self.report("Crash").finding]).task
        theirs = self.store.save_task(Task(id="other", sprint_id="s2", project_id="p2", title="T"))
        self.store._connection.execute("UPDATE tasks SET task_key = ? WHERE id = 'other'", (mine.task_key,))
        self.store._connection.commit()
        theirs = self.store.get_task("other")
        self.assertEqual(mine.task_key, theirs.task_key)
        self.assertEqual(TaskService(self.store).get_task("other")["findings"], [])
        with self.assertRaises(TypeError):
            self.person.accept_findings([self.report("Two").finding], task=theirs)
        with self.assertRaises(MutationError):
            self.report("Three", found_task=theirs)
        # A merge of their task is not a merge of mine.
        run = Run(id="r-other", task_id="other", project_id="p2", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(id="e-other", run_id=run.id, task_id="other", project_id="p2",
                                    event_type="engine.merge", timestamp=_now(), payload={}))
        self.assertEqual(self.store.task_merges("p1", mine.task_key), [])
        self.assertEqual(len(self.store.task_merges("p2", mine.task_key)), 1)

    def test_a_changed_prefix_keeps_old_links_and_reuses_no_key(self) -> None:
        one = self.report("One", path="1.py").finding
        task = self.person.accept_findings([one]).task
        for prefix in ("NEW", "FOR"):
            project = self.store.get_project("p1")
            project.task_key_prefix = prefix
            self.store.save_project(project)
            self.assertEqual(self.state(one), BEING_FIXED)
            self.person.delete_task(self.person.file_task(project, title="Short lived").task)
        self.assertEqual(self.store.task_by_key("p1", task.task_key).id, task.id)
        keys = {self.person.file_task(self.project, title=f"N{n}").task.task_key for n in range(3)}
        self.assertEqual(len(keys | {task.task_key}), 4)

    def test_a_task_without_a_key_links_to_nothing(self) -> None:
        self.task()
        self.store._connection.execute("UPDATE tasks SET task_key = '' WHERE id = 't1'")
        self.store._connection.commit()
        self.report("Unlinked")
        self.assertEqual(TaskService(self.store).get_task("t1")["findings"], [])
        # Nor does its merge give a row that a key could name.
        run = Run(id="r1", task_id="t1", project_id="p1", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(id="e1", run_id="r1", task_id="t1", project_id="p1",
                                    event_type="engine.merge", timestamp=_now(), payload={}))
        self.assertEqual(self.store._connection.execute("SELECT COUNT(*) FROM task_merges").fetchone()[0], 0)


class HoldsTheReporterLink(FindingsCase):
    """Reproduction kept."""

    def test_a_deleted_reporter_task_is_not_replaced_by_a_later_one(self) -> None:
        first = self.person.file_task(self.project, title="Harden the parser").task
        finding = self.report("Crash", found_task=first).finding
        self.person.delete_task(self.store.get_task(first.id))
        second = self.person.file_task(self.project, title="Harden the parser").task
        self.assertEqual(first.id, second.id)
        shown = read_finding(self.store, self.store.get_finding(finding.id))["found_at"]["task"]
        self.assertEqual((shown["exists"], shown["task_key"]), (False, first.task_key))

    @pytest.mark.sqlite_only(CATALOG)
    def test_findings_are_read_by_the_task_they_were_found_at_through_an_index(self) -> None:
        indexes = {row[1]: row for row in self.store._connection.execute("PRAGMA index_list(findings)")}
        self.assertIn("idx_findings_found_task", indexes)
        columns = [row[2] for row in self.store._connection.execute("PRAGMA index_info(idx_findings_found_task)")]
        self.assertEqual(columns, ["project_id", "found_task_key"])
        plan = " ".join(str(row[-1]) for row in self.store._connection.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM findings WHERE project_id = ? AND found_task_key = ?", ("p1", "FOR-1")))
        self.assertIn("idx_findings_found_task", plan)


# ── rule 5: task_merges ───────────────────────────────────────────────────


class MergeCase(FindingsCase):
    def merge(self, at: str, task_id: str = "t1", n: int = 1, store=None, **payload) -> None:
        store = store or self.store
        run = Run(id=f"run-{task_id}-{n}", task_id=task_id, project_id="p1", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed",
                  created_at=at, started_at=at, completed_at=at)
        store.save_run(run)
        store.save_event(Event(id=f"evt-{task_id}-{n}", run_id=run.id, task_id=task_id, project_id="p1",
                               event_type="engine.merge", role_id=run.role_id, timestamp=at,
                               payload=payload or {"sha": f"sha{n}"}))

    def merges(self, task_key: str = "FOR-1") -> list[str]:
        return [m.merged_at for m in self.store.task_merges("p1", task_key)]

    def rows(self) -> int:
        return self.store._connection.execute("SELECT COUNT(*) FROM task_merges").fetchone()[0]


class TaskMergesTests(MergeCase):
    def test_one_row_per_merge_event_even_saved_twice(self) -> None:
        self.task()
        self.merge("2026-11-29T10:00:00Z", sha="m1", target_before="b1")
        self.merge("2026-11-29T10:00:00Z", sha="m1", target_before="b1")  # the same event again
        event = self.store.get_event("evt-t1-1")
        self.store.save_event(event)
        (row,) = self.store.task_merges("p1", "FOR-1")
        self.assertEqual((row.event_id, row.sha, row.target_before, row.merged_at),
                         ("evt-t1-1", "m1", "b1", "2026-11-29T10:00:00Z"))
        # Whatever writes the event: a plain INSERT gets its row too.
        with self.store._connection:
            self.store._connection.execute(
                "INSERT INTO events (id, run_id, task_id, project_id, event_type, timestamp, payload_json, seq) "
                "VALUES ('raw', 'run-t1-1', 't1', 'p1', 'engine.merge', '2026-11-29T11:00:00Z', '{}', 99)")
        self.assertEqual(self.merges(), ["2026-11-29T10:00:00Z", "2026-11-29T11:00:00Z"])
        # Another event type is no merge; one saved again as a merge is one.
        self.store.save_event(Event(id="later", run_id="run-t1-1", task_id="t1", project_id="p1",
                                    event_type="engine.push", timestamp="2026-11-29T12:00:00Z", payload={}))
        self.assertEqual(self.rows(), 2)
        self.store.save_event(Event(id="later", run_id="run-t1-1", task_id="t1", project_id="p1",
                                    event_type="engine.merge", timestamp="2026-11-29T12:00:00Z",
                                    payload={"sha": "m3"}))
        self.assertEqual(self.rows(), 3)

    def test_a_row_is_written_in_the_events_own_transaction(self) -> None:
        self.task()
        with self.assertRaises(RuntimeError):
            with self.store.atomic():
                self.merge("2026-11-29T10:00:00Z")
                self.assertEqual(self.rows(), 1)
                raise RuntimeError("rolled back")
        self.assertEqual(self.rows(), 0)
        self.assertIsNone(self.store.get_event("evt-t1-1"))

    def test_several_merges_of_one_task(self) -> None:
        self.task()
        self.merge("2026-11-29T10:00:00Z", n=1, sha="a", target_before="z")
        self.merge("2026-11-29T11:00:00Z", n=2, sha="b", target_before="a")
        self.merge("2026-11-29T12:00:00Z", n=3)  # an event with no commits
        self.store._connection.execute("UPDATE events SET payload_json = '{}' WHERE id = 'evt-t1-3'")
        self.store._connection.commit()
        rows = self.store.task_merges("p1", "FOR-1")
        self.assertEqual([(r.sha, r.target_before) for r in rows], [("a", "z"), ("b", "a"), ("sha3", None)])
        facts = self.store.finding_task_facts([("p1", "FOR-1")])[("p1", "FOR-1")]
        self.assertEqual(len(facts.merges), 3)

    def test_times_microseconds_apart_and_in_different_formats(self) -> None:
        # The reproduction ``HoldsMergedAt.test_a_merge_just_before_or_at_the_acceptance_does_not_fix_and_just_after_does``.
        for delta, expected in ((-1, CLOSED_BY_HAND), (0, CLOSED_BY_HAND), (1, FIXED)):
            with self.subTest(delta=delta):
                finding = self.report(f"Crash {delta}").finding
                task = self.person.accept_findings([finding]).task
                # Python before 3.11 does not read a trailing ``Z`` (Postgres's form).
                at = datetime.fromisoformat(self.fresh(finding).decided_at.replace("Z", "+00:00"))
                self.merge((at + timedelta(microseconds=delta)).astimezone(
                    timezone(timedelta(hours=-3))).isoformat(), task_id=task.id)
                done = self.store.get_task(task.id)
                done.status = "done"
                self.store.save_task(done)
                self.assertEqual(self.state(finding), expected)

    def test_an_earlier_merge_recorded_later_does_not_hide_a_later_one(self) -> None:
        # The reproduction ``MergesTooCloseForJulianday``: julianday() rounds to the
        # millisecond; times are compared parsed, to the microsecond.
        finding = self.report("Crash").finding
        task = self.person.accept_findings([finding]).task
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE findings SET decided_at = '2026-11-29T02:00:00.500200+00:00' WHERE id = ?", (finding.id,))
        self.merge("2026-11-29T02:00:00.500400Z", task_id=task.id, n=1)
        self.merge("2026-11-29T02:00:00.500100Z", task_id=task.id, n=2)
        done = self.store.get_task(task.id)
        done.status = "done"
        self.store.save_task(done)
        self.assertEqual(self.merges(task.task_key), ["2026-11-29T02:00:00.500400Z", "2026-11-29T02:00:00.500100Z"])
        self.assertEqual(self.state(finding), FIXED)
        # Formats: a zone, none (UTC), fractions of any length.
        for n, at in enumerate(("2026-11-29T11:00:00.5000001+09:00", "2026-11-29T02:00:00.5003",
                                "2026-11-29T02:00:00.500250+00:00"), start=3):
            self.merge(at, task_id=task.id, n=n)
        self.assertEqual(len(self.merges(task.task_key)), 5)
        self.assertEqual(self.state(finding), FIXED)

    def test_a_stale_task_saved_after_the_merge_keeps_it(self) -> None:
        # The reproduction ``HoldsMergedAt.test_a_stale_task_saved_after_the_merge_keeps_it``.
        stale = self.task(status="in_progress")
        self.merge("2026-11-29T10:00:00.000001Z")
        stale.status = "done"
        self.store.save_task(stale)
        self.store.update_task_engine_state(stale)
        self.assertEqual(self.merges(), ["2026-11-29T10:00:00.000001Z"])

    def test_rows_outlive_retention_and_deleting_the_task_and_its_sprint(self) -> None:
        self.store.save_sprint(Sprint(id="s2", project_id="p1", title="S2", status="planned"))
        self.store.save_task(Task(id="t1", sprint_id="s2", project_id="p1", title="T", status="done"))
        self.merge("2020-01-01T00:00:00Z", n=1)
        self.merge("2020-02-01T00:00:00Z", n=2)
        for prune in (self.store.prune_old_events, self.store.prune_old_runs):
            prune(project_id="p1", older_than="2999-01-01T00:00:00Z")
        self.assertEqual(self.store.list_events(task_id="t1"), [])
        self.assertEqual(self.merges(), ["2020-01-01T00:00:00Z", "2020-02-01T00:00:00Z"])
        self.person.delete_task(self.store.get_task("t1"))
        self.assertEqual(len(self.merges()), 2)
        self.store.save_task(Task(id="t2", sprint_id="s2", project_id="p1", title="T2", status="done"))
        self.merge("2020-03-01T00:00:00Z", task_id="t2", n=3)
        self.person.delete_sprint(self.store.get_sprint("s2"))
        self.assertEqual(len(self.merges()), 2)
        self.assertEqual(len(self.merges("FOR-2")), 1)

    def test_a_reused_task_id_starts_with_no_merge(self) -> None:
        # The reproduction ``HoldsMergedAt.test_a_reused_id_starts_with_no_merge``.
        self.task()
        self.merge("2026-11-29T10:00:00Z")
        self.store.delete_task("t1")
        again = self.task()
        self.assertNotEqual(again.task_key, "FOR-1")
        self.assertEqual(self.merges(again.task_key), [])
        self.assertEqual(self.merges("FOR-1"), ["2026-11-29T10:00:00Z"])
        self.assertEqual(self.store.finding_task_facts([("p1", again.task_key)])[("p1", again.task_key)].merges, ())

    def test_a_task_merged_before_a_report_still_says_so_after_a_second_merge_and_retention(self) -> None:
        # The reproduction ``EscapesNeedTheFirstMerge`` (FOR-131).
        first, reported, second = ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
        self.task(status="done")
        self.merge(first, n=1)
        self.merge(second, n=2)
        for prune in (self.store.prune_old_events, self.store.prune_old_runs):
            prune(project_id="p1", older_than="2026-06-01T00:00:00Z")
        merges = self.store.task_merges("p1", "FOR-1")
        self.assertTrue(any(parse_time(m.merged_at) < parse_time(reported) for m in merges))
        self.assertEqual([m.sha for m in merges], ["sha1", "sha2"])


class TaskMergesMigrationTests(unittest.TestCase):
    def at_schema_40(self, tmp: str) -> ForemanStore:
        store = ForemanStore(Path(tmp) / "foreman.db")
        store._connection.executescript(_SCHEMA_MIGRATIONS_DDL)
        store.migrate([m for m in MIGRATIONS if m[0] <= 40])
        store.save_project(Project(id="p1", name="Foreman", repo_path=tmp, workflow_id="development"))
        store.save_project(Project(id="p2", name="Other", repo_path=tmp, workflow_id="development"))
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        store.save_sprint(Sprint(id="s2", project_id="p2", title="S", status="active"))
        return store

    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_a_backfill_from_schema_40_with_and_without_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self.at_schema_40(tmp)
            insert_task = ("INSERT INTO tasks (id, sprint_id, project_id, title, task_key, created_at) "
                           "VALUES (?, ?, ?, ?, ?, '2026-01-01')")
            for row in (("t1", "s1", "p1", "One", "FOR-1"), ("t2", "s1", "p1", "Two", "FOR-2"),
                        ("t3", "s1", "p1", "Keyless", ""), ("o1", "s2", "p2", "Theirs", "OTH-1")):
                store._connection.execute(insert_task, row)
            store._connection.execute(
                "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, agent_backend, created_at) "
                "VALUES ('r1', 't1', 'p1', '_builtin:merge', 'merge', 'builtin', '2026-01-01')")
            insert_event = ("INSERT INTO events (id, run_id, task_id, project_id, event_type, timestamp, payload_json) "
                            "VALUES (?, 'r1', ?, ?, ?, ?, ?)")
            for row in (
                ("e1", "t1", "p1", "engine.merge", "2026-01-01T00:00:00Z", '{"sha": "a", "target_before": "z"}'),
                ("e2", "t1", "p1", "engine.merge", "2026-02-01T00:00:00.000001+01:00", '{"sha": "b"}'),
                ("e3", "t2", "p1", "engine.merge", "2026-01-02", "{}"),
                ("e4", "t2", "p1", "engine.merge", "2026-01-03", "not json"),
                ("e5", "t3", "p1", "engine.merge", "2026-01-04", "{}"),
                ("e6", "t1", "p1", "workflow.step_started", "2026-01-05", "{}"),
                ("e7", "o1", "p2", "engine.merge", "2026-01-06", '{"sha": "o"}'),
            ):
                store._connection.execute(insert_event, row)
            store._connection.commit()
            store.close()

            store = ForemanStore(Path(tmp) / "foreman.db")
            self.addCleanup(store.close)
            self.assertEqual(store.upgrade(), [v for v, _, _ in MIGRATIONS if v >= 41])
            got = {(m.event_id, m.project_id, m.task_key, m.merged_at, m.sha, m.target_before)
                   for key in ("FOR-1", "FOR-2") for m in store.task_merges("p1", key)}
            self.assertEqual(got, {
                ("e1", "p1", "FOR-1", "2026-01-01T00:00:00Z", "a", "z"),
                ("e2", "p1", "FOR-1", "2026-02-01T00:00:00.000001+01:00", "b", None),
                ("e3", "p1", "FOR-2", "2026-01-02", None, None),
                ("e4", "p1", "FOR-2", "2026-01-03", None, None),
            })
            self.assertEqual([m.sha for m in store.task_merges("p2", "OTH-1")], ["o"])
            # Rule E: the keyless task gets its key in the same upgrade, and its merge.
            keyed = store.get_task("t3").task_key
            self.assertTrue(keyed)
            self.assertEqual([m.event_id for m in store.task_merges("p1", keyed)], ["e5"])
            self.assertEqual(store._connection.execute("SELECT COUNT(*) FROM task_merges").fetchone()[0], 6)
            store.initialize()  # opening again adds nothing
            self.assertEqual(store._connection.execute("SELECT COUNT(*) FROM task_merges").fetchone()[0], 6)
            self.assertNotIn("merged_at", {row[1] for row in store._connection.execute("PRAGMA table_info(tasks)")})
            names = {row[0] for row in store._connection.execute("SELECT name FROM sqlite_master")}
            self.assertNotIn("events_merge_marks_task", names)
            # And it goes on recording after the upgrade.
            store.save_event(Event(id="e8", run_id="r1", task_id="t2", project_id="p1",
                                   event_type="engine.merge", timestamp="2026-03-01", payload={"sha": "c"}))
            self.assertEqual([m.sha for m in store.task_merges("p1", "FOR-2")], [None, None, "c"])

    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_the_triggers_survive_every_later_migration(self) -> None:
        """Fails if a migration after 41 rebuilds ``events`` (as 29 did) and loses them."""

        triggers = {"events_merge_records_task_merge", "events_merge_records_task_merge_on_update"}
        later = sorted(version for version, _, _ in MIGRATIONS if version >= 41)
        with tempfile.TemporaryDirectory() as tmp:
            store = ForemanStore(Path(tmp) / "foreman.db")
            self.addCleanup(store.close)
            store._connection.executescript(_SCHEMA_MIGRATIONS_DDL)
            store.migrate([m for m in MIGRATIONS if m[0] < 41])
            for version in later:
                store.migrate([m for m in MIGRATIONS if m[0] <= version])
                with self.subTest(version=version):
                    found = {row[0] for row in store._connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'events'")}
                    self.assertLessEqual(triggers, found)
            self.assertEqual(store.schema_version(), max(v for v, _, _ in MIGRATIONS))

    def test_a_fully_migrated_database_writes_the_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ForemanStore(Path(tmp) / "foreman.db") as store:
                store.initialize()
                store.save_project(Project(id="p1", name="Foreman", repo_path=tmp, workflow_id="development"))
                store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
                task = store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T"))
                store.save_run(Run(id="r1", task_id="t1", project_id="p1", role_id="_builtin:merge",
                                   workflow_step="merge", agent_backend="builtin", status="completed"))
                store.save_event(Event(id="e1", run_id="r1", task_id="t1", project_id="p1",
                                       event_type="engine.merge", timestamp="2026-11-29T10:00:00Z",
                                       payload={"sha": "m", "target_before": "b"}))
                (row,) = store.task_merges("p1", task.task_key)
                self.assertEqual((row.sha, row.target_before), ("m", "b"))


class ReviewDatabaseCopyKeepsItsOwnMergesTests(MergeCase):
    @pytest.mark.sqlite_only(REVIEW_COPY)
    def test_the_copy_holds_only_its_own_projects_merges(self) -> None:
        from foreman.store.review_copy import keep_only_project as _keep_only_project

        self.task()
        self.merge("2026-11-29T10:00:00Z", sha="mine-sha")
        self.store.save_sprint(Sprint(id="s2", project_id="p2", title="S", status="active"))
        self.store.save_task(Task(id="o1", sprint_id="s2", project_id="p2", title="Theirs"))
        run = Run(id="r-o1", task_id="o1", project_id="p2", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(id="e-o1", run_id="r-o1", task_id="o1", project_id="p2",
                                    event_type="engine.merge", timestamp=_now(), payload={"sha": "theirs-sha"}))
        self.store.delete_task("o1")  # its rows stay in the source, with no task to go by
        self.assertEqual(self.rows(), 2)
        copy = Path(self._temp.name) / "copy.db"
        import sqlite3 as _sqlite3
        from contextlib import closing

        with closing(_sqlite3.connect(self.db_path)) as source, closing(_sqlite3.connect(copy)) as target:
            source.backup(target)
        _keep_only_project(copy, "p1")
        with closing(_sqlite3.connect(copy)) as copied:
            rows = copied.execute("SELECT project_id, sha FROM task_merges").fetchall()
        self.assertEqual(rows, [("p1", "mine-sha")])
        self.assertNotIn(b"theirs-sha", copy.read_bytes())


class OutcomesAsBeforeFindingsTests(FindingsCase):
    """``foreman outcomes`` gives fa46447's numbers on the same data, after the real retention."""

    def test_each_retention_setting_alone_and_both(self) -> None:
        from outcomes_scenario import EXPECTED, record

        def findings_too(store: ForemanStore) -> None:
            project = store.get_project("p1")
            person = Mutations(store, via="cli", actor="mario")
            for task_id in ("old-pass", "spans", "running"):
                reported = person.report_finding(project, title=f"Found at {task_id}", severity="S3",
                                                  found_task=store.get_task(task_id)).finding
                person.decline_finding(reported, "no")

        self.assertEqual(set(EXPECTED), {"none", "events", "runs", "both"})
        for extra in (None, findings_too):
            found = record(extra)
            for name in EXPECTED:
                with self.subTest(setting=name, findings=extra is not None):
                    self.assertEqual(found[name], EXPECTED[name])
        # Retention cut the data: the numbers differ before and after.
        self.assertNotEqual(EXPECTED["none"], EXPECTED["both"])


class EngineCase(OrchestratorTestCase):
    """The real engine, and a person's second connection to the same database."""

    def prepare(self, **kw):
        repo, db_path = self.create_workspace()
        self.initialize_repo(repo)
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        project, sprint, task = self.seed_project(store, repo_path=repo, **kw)
        person_store = ForemanStore(db_path)
        self.addCleanup(person_store.close)
        person_store.initialize()
        person = Mutations(person_store, via="cli", actor="mario")
        finding = person.report_finding(project, title="Crash on empty", severity="S2", path="a.py").finding
        executor = ScriptedAgentExecutor({})  # the first agent call ends the run
        engine = ForemanOrchestrator(store, roles=self.roles, workflows=self.workflows, agent_executor=executor)
        return store, project, task, person_store, person, finding, executor, engine

    def drive(self, engine, project, **kw) -> None:
        try:
            engine.run_project(project.id, **kw)
        except TaskExecutionError:
            pass


class APlannerIsStillAsked(EngineCase):
    """Reproduction kept for the half that applies: a task with no criteria goes to the planner.

    The other half (attaching to such a task) is refused here and in
    ``AcceptingAlwaysMakesANewTaskTests.test_the_mutation_has_no_way_to_name_a_task``.
    """

    def test_a_task_with_no_criteria_of_its_own_is_still_planned(self) -> None:
        _, project, task, people, person, finding, executor, engine = self.prepare(
            workflow_id="development_planned", acceptance_criteria=None)
        project.settings = {**project.settings, "labels": {"unclear": "needs the planner"}}
        people.save_project(project)
        with self.assertRaises(TypeError):
            person.accept_findings([finding], task=people.get_task(task.id))
        self.drive(engine, project)
        self.assertEqual(executor.captures[0].role_id, "planner")
        self.assertNotIn(finding.finding_key, executor.captures[0].prompt)


class AcceptingWhileTheEngineStartsATask(EngineCase):
    """Replaces ``HoldsTheEngineReadsAfterItsLease``: there is no attaching to race with.

    Accepting at any moment of the engine starting a task makes a new task
    and leaves the started one, and its agent's prompt, as they were.
    """

    def check(self, when: str) -> None:
        store, project, task, people, person, finding, executor, engine = self.prepare()
        before = people.get_task(task.id)
        made: list[Task] = []

        def accept() -> None:
            if not made:
                made.append(person.accept_findings([finding]).task)

        acquire, save, ensure = engine.leases.acquire, engine.tasks.save, engine.task_worktrees.ensure

        def acquiring(*args, **kw):
            if when == "before_lease":
                accept()
            token = acquire(*args, **kw)
            if when == "after_lease":
                accept()
            return token

        def ensuring(*args, **kw):
            if when == "before_worktree":
                accept()
            return ensure(*args, **kw)

        def saving(*args, **kw):
            result = save(*args, **kw)
            if when == "after_first_save":
                accept()
            return result

        engine.leases.acquire, engine.tasks.save, engine.task_worktrees.ensure = acquiring, saving, ensuring
        self.drive(engine, project, task_id=task.id)
        self.assertEqual(len(made), 1, "the hook did not run")
        self.assertNotEqual(made[0].id, task.id)
        self.assertTrue(executor.captures, "no agent ran")
        self.assertNotIn(finding.finding_key, executor.captures[0].prompt)
        after = people.get_task(task.id)
        self.assertEqual((after.description, after.acceptance_criteria),
                         (before.description, before.acceptance_criteria))
        self.assertEqual(people.get_finding(finding.id).task_key, made[0].task_key)

    def test_every_moment(self) -> None:
        for when in ("before_lease", "after_lease", "before_worktree", "after_first_save"):
            with self.subTest(when=when):
                self.check(when)


# ── FOR-136, second pass: the review of 5b148e8 (rules A to E) ──────────────
#
# The reproductions of the second review, kept under their own names
# (``Case`` and ``MergeCase`` are ``Rev136Case`` and ``Rev136MergeCase`` here).

def same_title(one: str, two: str) -> bool:
    return match_key("a.py", one) == match_key("a.py", two)


class Rev136Case(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = temp.name
        self.db_path = str(Path(temp.name) / "foreman.db")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = Project(id="p1", name="Foreman", repo_path=temp.name, workflow_id="development")
        self.store.save_project(self.project)
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint 1", status="active"))
        self.person = Mutations(self.store, via="cli", actor="mario")

    def report(self, title, path="a.py", **kw):
        return self.person.report_finding(self.project, title=title, severity="S2", path=path, **kw)

    def fresh(self, finding):
        return self.store.get_finding(finding.id)

    def state(self, finding) -> str:
        return self.store.finding_states([self.fresh(finding)])[finding.id]

    def fix(self, finding) -> None:
        task = self.person.accept_findings([self.fresh(finding)]).task
        run = Run(id=f"run-{task.id}", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(id=f"evt-{task.id}", run_id=run.id, task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp=datetime.now(timezone.utc).isoformat(),
                                    payload={"sha": "s", "target_before": "b"}))
        done = self.store.get_task(task.id)
        done.status = "done"
        self.store.save_task(done)
        self.assertEqual(self.state(finding), FIXED)


# ── rule 4 ─────────────────────────────────────────────────────────────────


class AResolvedFindingIsAsRecentAsItsNewestMatch(Rev136Case):
    """ADR-0045 rule 4: recency is the newest *match* that resolves to a finding.

    The code also counts the original's own key, though the original need
    not match the report at all.
    """

    def test_a_defect_that_came_back_is_not_hidden_behind_a_declined_original_that_does_not_match(self) -> None:
        one = self.report("Crash").finding  # F1
        self.fix(one)
        two = self.report("Crash").finding  # F2 came back
        self.fix(two)
        other = self.report("Other words", path="b.py").finding  # F3, not a match
        self.person.decline_finding(other, "By design.")
        self.person.undo_finding_decision(one)
        self.person.mark_duplicate(one, other)  # F1 -> F3
        # The matches are F1 (the declined F3) and F2 (fixed). F2 is the most recent.
        again = self.report("Crash")
        self.assertFalse(again.sighting, f"hidden as a sighting on the declined {again.finding.finding_key}")
        self.assertEqual(again.came_back.id, two.id)


class HoldsTheReadingOfRecency(Rev136Case):
    def test_where_the_two_readings_of_rule_4_differ_the_newest_report_of_the_wording_decides(self) -> None:
        other = self.report("Other words", path="b.py").finding  # F1
        two = self.report("Crash").finding  # F2
        self.fix(two)
        three = self.report("Crash").finding  # F3 came back
        self.person.mark_duplicate(three, other)  # F3 -> F1
        self.person.decline_finding(other, "By design.")
        # By the original's own key F2 (fixed) is newer than F1; by the newest
        # match, F3 is, and a person declined what it repeats.
        again = self.report("Crash")
        self.assertTrue(again.sighting)
        self.assertEqual(again.finding.id, other.id)


# ── rule 2 ─────────────────────────────────────────────────────────────────


class QuotedPunctuationIsNotSentencePunctuation(Rev136Case):
    """Rule 2: punctuation is evened out where *spacing or the end* follows it.

    A quoted mark is followed by a quotation mark. The quotation marks are
    removed first, so it looks as if spacing followed.
    """

    PAIRS = [
        ("Parser fails on ','", "Parser fails on ';'"),
        ("Splitting on `;` loses a field", "Splitting on `:` loses a field"),
        ("Crash when the name is '.'", "Crash when the name is '!'"),
        ("The filter \"?\" is refused", "The filter is refused"),
    ]

    def test_a_quoted_mark_is_kept(self) -> None:
        self.assertEqual([pair for pair in self.PAIRS if same_title(*pair)], [])

    def test_a_second_defect_is_not_hidden_behind_a_declined_first(self) -> None:
        first = self.report("Parser fails on ','").finding
        self.person.decline_finding(first, "A comma is not allowed there.")
        self.assertFalse(self.report("Parser fails on ';'").sighting)


class MarksStandingAlone(unittest.TestCase):
    """A gap in rule 2 as written: a mark with spacing on both sides ends no sentence."""

    def test_a_mark_that_is_a_word_of_its_own_is_kept(self) -> None:
        pairs = [
            ("cd .. fails", "cd . fails"),
            ("The ! operator is ignored", "The ? operator is ignored"),
            ("An unclosed ' crashes", 'An unclosed " crashes'),
        ]
        self.assertEqual([pair for pair in pairs if same_title(*pair)], [])


# ── rule 3 ─────────────────────────────────────────────────────────────────


class AVersionIsNotAFileExtension(unittest.TestCase):
    """Rule 3: ``(N)`` goes only straight after a file extension."""

    def test_a_number_after_a_dot_is_part_of_the_name(self) -> None:
        wrong = [t for t in ("release-1.2(3)", "report.2024(3)") if path_without_line(t) != t]
        self.assertEqual(wrong, [])


class LineWordsAfterAName(unittest.TestCase):
    """A gap in rule 3 as written: `` line N`` can be part of a name, as ``(N)`` can."""

    def test_line_and_a_number_in_a_name_without_an_extension_are_kept(self) -> None:
        self.assertNotEqual(match_key("docs/assembly line 2", "t"), match_key("docs/assembly line 3", "t"))


# ── rule 6 ─────────────────────────────────────────────────────────────────


class AnInvisibleTitle(Rev136Case):
    def test_a_title_of_only_invisible_characters_is_refused(self) -> None:
        accepted = []
        for title in ("\u200b", "\ufeff", "\u202e"):
            try:
                self.report(title)
                accepted.append(title)
            except MutationError:
                pass
        self.assertEqual(accepted, [])


# ── rule 5 ─────────────────────────────────────────────────────────────────


class Rev136MergeCase(Rev136Case):
    def setUp(self) -> None:
        super().setUp()
        self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T"))
        self.store.save_run(Run(id="r1", task_id="t1", project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed"))

    def raw(self, event_id, at="2026-01-01T00:00:00Z", payload="{}", verb="INSERT", commit=True) -> None:
        """Write the event row by hand. ``verb``: INSERT, ``REPLACE`` or ``IGNORE`` (what each engine calls them)."""

        sqlite = self.store._dialect.name == "sqlite"
        head = {"INSERT": "INSERT", "REPLACE": "INSERT OR REPLACE", "IGNORE": "INSERT OR IGNORE"}[verb] if sqlite else "INSERT"
        tail = "" if sqlite else {
            "INSERT": "",
            "REPLACE": " ON CONFLICT (id) DO UPDATE SET event_type = excluded.event_type, "
                       "task_id = excluded.task_id, payload_json = excluded.payload_json",
            "IGNORE": " ON CONFLICT DO NOTHING",
        }[verb]
        self.store._connection.execute(
            f"{head} INTO events (id, run_id, task_id, project_id, event_type, timestamp, payload_json, seq) "
            f"VALUES (?, 'r1', 't1', 'p1', 'engine.merge', ?, ?, ?){tail}",
            (event_id, at, payload, self.store._next_event_number(self.store._connection, "p1")))
        if commit:
            self.store._connection.commit()

    def saved(self, event_id, at="2026-01-01T00:00:00Z", event_type="engine.merge", **payload) -> None:
        self.store.save_event(Event(id=event_id, run_id="r1", task_id="t1", project_id="p1",
                                    event_type=event_type, timestamp=at, payload=payload))


class HoldsOneRowPerMergeEvent(Rev136MergeCase):
    def test_every_way_of_writing_it_again_keeps_the_one_first_row(self) -> None:
        self.saved("e1", sha="a", target_before="z")
        self.saved("e1", at="2027-01-01T00:00:00Z", sha="other")
        self.raw("e1", verb="REPLACE", payload='{"sha": "third"}')
        self.raw("e1", verb="IGNORE")
        self.saved("e1", event_type="engine.push")
        self.saved("e1", sha="fourth")
        (row,) = self.store.task_merges("p1", "FOR-1")
        self.assertEqual((row.merged_at, row.sha, row.target_before), ("2026-01-01T00:00:00Z", "a", "z"))

    def test_a_pruned_event_saved_again_gets_no_second_row(self) -> None:
        self.saved("e1", sha="a")
        self.assertEqual(self.store.prune_old_events(project_id="p1", older_than="2999-01-01T00:00:00Z"), 1)
        self.saved("e1", sha="a")
        self.assertEqual(len(self.store.task_merges("p1", "FOR-1")), 1)

    def test_equal_times_are_two_merges(self) -> None:
        self.saved("e1", sha="a")
        self.saved("e2", sha="b")
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "FOR-1")], ["a", "b"])

    def test_a_savepoint_rolled_back_takes_the_row(self) -> None:
        connection = self.store._connection
        connection.execute("BEGIN")
        connection.execute("SAVEPOINT s")
        self.raw("e1", commit=False)
        connection.execute("ROLLBACK TO s")
        connection.execute("COMMIT")
        self.assertEqual(self.store.task_merges("p1", "FOR-1"), [])

    def test_no_payload_or_time_makes_recording_a_merge_fail(self) -> None:
        payloads = ['[]', '"text"', '{"sha": {"a": 1}}', '{"sha": [1]}', '{"sha": 12}',
                    '{"sha": null}', '{"sha": "a", "sha": "b"}', '{"a":' * 2500 + "1" + "}" * 2500]
        times = ["0001-01-02T00:00:00+09:00", "2026-01-01T00:00:00Z"]
        if self.store._dialect.name == "sqlite":
            # SQLite holds any text in either column; Postgres refuses what is not JSON or a time.
            payloads += ["", "not json", "{sha: 1}", b"\x00\x01", 5]
            times += ["", "soon", 123, 1.5]
        for n, payload in enumerate(payloads):
            with self.subTest(payload=str(payload)[:30]):
                self.raw(f"p{n}", payload=payload)
        for n, at in enumerate(times):
            with self.subTest(at=at):
                self.raw(f"t{n}", at=at)
        self.assertEqual(len(self.store.task_merges("p1", "FOR-1")), len(payloads) + len(times))
        # And a finding accepted into that task is still read.
        finding = self.report("Crash").finding
        task = self.person.accept_findings([finding]).task
        done = self.store.get_task(task.id)
        done.status = "done"
        self.store.save_task(done)
        self.store._connection.execute(
            "UPDATE task_merges SET task_key = ?", (task.task_key,))
        self.store._connection.commit()
        self.assertEqual(self.state(finding), "closed_by_hand")


class HoldsTheSchema(unittest.TestCase):
    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_a_database_from_schema_40_ends_with_the_schema_of_a_new_one(self) -> None:
        def schema(store):
            return {(r[0], r[1], r[2]): " ".join(r[3].split()) for r in store._connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL")}

        with tempfile.TemporaryDirectory() as tmp:
            # As a release at 40 made it: its code migrations included.
            release_40 = dataclasses.replace(
                store_base.SQLITE, migrations=[m for m in MIGRATIONS if m[0] <= 40]
            )
            with mock.patch.object(store_base, "SQLITE", release_40):
                with ForemanStore(Path(tmp) / "old.db") as old:
                    old.initialize()
                    self.assertEqual(old.schema_version(), 40)
            with ForemanStore(Path(tmp) / "old.db") as old, ForemanStore(Path(tmp) / "new.db") as new:
                self.assertEqual(old.upgrade(), [m[0] for m in MIGRATIONS if m[0] > 40])
                new.initialize()
                self.assertEqual(schema(old), schema(new))
                for store in (old, new):
                    columns = {r[1] for r in store._connection.execute("PRAGMA table_info(tasks)")}
                    self.assertNotIn("merged_at", columns)
                    names = {r[0] for r in store._connection.execute("SELECT name FROM sqlite_master")}
                    self.assertNotIn("events_merge_marks_task", names)
                    self.assertEqual(store._connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual(store._connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")


class ADatabaseWhoseTasksHaveNoKeyYet(unittest.TestCase):
    """``upgrade`` gives old tasks their keys after the migrations, so 41 finds none."""

    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_its_merges_are_filled_in_too(self) -> None:
        added = next(v for v, _, sql in MIGRATIONS if "ADD COLUMN task_key TEXT" in sql)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "foreman.db"
            with ForemanStore(path) as store:
                store._connection.executescript(_SCHEMA_MIGRATIONS_DDL)
                store.migrate([m for m in MIGRATIONS if m[0] < added])
                for statement in (
                    "INSERT INTO projects (id, name, repo_path, workflow_id, created_at, updated_at)"
                    " VALUES ('p1', 'Foreman', '/x', 'development', 'a', 'a')",
                    "INSERT INTO sprints (id, project_id, title, status, created_at)"
                    " VALUES ('s1', 'p1', 'S', 'active', 'a')",
                    "INSERT INTO tasks (id, sprint_id, project_id, title, created_at)"
                    " VALUES ('t1', 's1', 'p1', 'T', 'a')",
                    "INSERT INTO runs (id, task_id, project_id, role_id, workflow_step, agent_backend, created_at)"
                    " VALUES ('r1', 't1', 'p1', 'x', 'merge', 'builtin', 'a')",
                    "INSERT INTO events (id, run_id, task_id, project_id, event_type, timestamp)"
                    " VALUES ('e1', 'r1', 't1', 'p1', 'engine.merge', '2026-01-01')",
                ):
                    store._connection.execute(statement)
                store._connection.commit()
            with ForemanStore(path) as store:
                store.upgrade()
                key = store.get_task("t1").task_key
                self.assertTrue(key)
                self.assertEqual([m.merged_at for m in store.task_merges("p1", key)], ["2026-01-01"])


class HoldsAMergeRowHasNoLinkToItsTask(Rev136Case):
    @pytest.mark.sqlite_only(CATALOG)
    def test_the_only_foreign_key_is_the_project(self) -> None:
        links = [(r[2], r[3], r[6]) for r in self.store._connection.execute("PRAGMA foreign_key_list(task_merges)")]
        self.assertEqual(links, [("projects", "project_id", "CASCADE")])

    def test_saving_the_project_again_removes_nothing(self) -> None:
        finding = self.report("Crash").finding
        self.fix(finding)
        self.store.save_project(self.store.get_project("p1"))
        self.assertEqual(self.state(finding), FIXED)


class HoldsDeclined(Rev136Case):
    def test_a_declined_finding_stays_declined_however_often_it_is_reported(self) -> None:
        finding = self.report("Crash").finding
        self.person.decline_finding(finding, "No.")
        for title in ("crash", "Crash!", '"Crash"'):
            self.assertEqual(self.report(title).finding.id, finding.id)
        self.assertEqual(self.state(finding), DECLINED)
        self.assertEqual(sqlite3.sqlite_version_info >= (3, 24), True)


if __name__ == "__main__":
    unittest.main()
