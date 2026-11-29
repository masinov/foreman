"""Findings (ADR-0045): the record, its worked-out state, and a person's decisions."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import httpx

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
from foreman.mutations import MutationError, Mutations
from foreman.services.backlog import read_backlog
from foreman.services.findings import read_finding, read_findings
from foreman.services.tasks import TaskService
from foreman.store import ForemanStore, _SCHEMA_MIGRATIONS_DDL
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
            "merged": TaskFacts("done", after),
            "by-hand": TaskFacts("done"),
            # Rule C: a merge from before the acceptance closed it by hand.
            "merged-before": TaskFacts("done", before),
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
            self.assertEqual(store.upgrade(), [41])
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
            # The merges already recorded are kept on their task.
            merged = store._connection.execute("SELECT merged_at FROM tasks WHERE id = 't1'").fetchone()[0]
            self.assertEqual(merged, "2026-01-01")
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
            with self.subTest(values=values), self.assertRaises(sqlite3.IntegrityError):
                store._connection.execute(insert, values)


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
        self.assertTrue(accepted.created_task)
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

    def test_into_an_existing_task_that_has_not_started(self) -> None:
        task = self.task(status="todo")
        finding = self.report().finding
        accepted = self.person.accept_findings([finding], task=task)
        self.assertFalse(accepted.created_task)
        self.assertEqual(self.state(finding), BEING_FIXED)
        self.assertIsNotNone(self.store.latest_task_event(task.id, "human.findings_attached"))
        done = self.task("t2", status="in_progress")
        with self.assertRaises(MutationError):
            self.person.accept_findings([self.report("other").finding], task=done)
        with self.assertRaises(MutationError):
            self.person.accept_findings([self.report("third").finding], task=self.task("t3"), labels=["unclear"])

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
            "accept into a task": lambda m, f: m.accept_findings([f], task=self.task("tx")),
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
        # Only the task the "accept into a task" cases made exists.
        self.assertEqual(len(self.store.list_tasks(project_id="p1")), tasks_before + 1)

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
        self.assertTrue(accepted["created_task"])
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
        task = self.task("t9")
        self.run_cli("finding", "undo", "FOR-F2")
        code, out, err = self.run_cli("finding", "accept", "FOR-F2", "--task", task.task_key)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Task: {task.task_key}", out)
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
        self.assertTrue(accepted.json()["created_task"])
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
        first = self.person.file_task(self.project, title="Harden the parser").task
        self.person.accept_findings([finding], task=first)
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
        fix = self.store.save_task(Task(id="t-fix", sprint_id="s2", project_id="p1", title="Fix", status="todo"))
        reporter = self.store.save_task(Task(id="t-rep", sprint_id="s2", project_id="p1", title="Rep", status="todo"))
        accepted = self.report("One", path="a.py").finding
        reported = self.report("Two", path="b.py", found_task=reporter).finding
        self.person.accept_findings([accepted], task=fix)
        self.person.delete_sprint(self.store.get_sprint("s2"))
        for task_id, title in (("t-fix", "Fix"), ("t-rep", "Rep")):
            self.store.save_task(Task(id=task_id, sprint_id="s1", project_id="p1", title=title, status="todo"))
        self.assertEqual(self.state(accepted), OPEN_AGAIN)
        self.assertFalse(read_finding(self.store, self.fresh(reported))["found_at"]["task"]["exists"])
        self.assertFalse(read_finding(self.store, self.fresh(accepted))["task"]["exists"])
        self.assertEqual(TaskService(self.store).get_task("t-fix")["findings"], [])


class AttachOnlyToANotStartedTaskTests(ReviewCase):
    """Rule B: --task takes a triage or todo task that never ran a step, checked in the transaction."""

    def assert_refused(self, finding: Finding, task: Task) -> None:
        events = len(self.store.list_finding_events(finding.id))
        with self.assertRaises(MutationError) as caught:
            self.person.accept_findings([finding], task=task)
        self.assertIn("new task", str(caught.exception))
        self.assertIsNone(self.fresh(finding).decision)
        self.assertEqual(len(self.store.list_finding_events(finding.id)), events)

    def test_a_task_the_engine_merged_after_the_caller_read_it(self) -> None:
        finding = self.report("Crash").finding
        self.task("t1", status="todo")
        seen = self.store.get_task("t1")  # what the CLI or the API resolved
        with ForemanStore(self.db_path) as engine:
            engine.initialize()
            self.merge(engine, "t1")  # the engine merges it meanwhile
        self.assert_refused(finding, seen)

    def test_a_task_that_started_after_the_caller_read_it(self) -> None:
        finding = self.report("Crash").finding
        seen = self.task("t1", status="todo")
        started = self.store.get_task("t1")
        started.status = "in_progress"
        started.started_at = _now()
        self.store.save_task(started)
        self.assert_refused(finding, seen)

    def test_a_task_an_engine_holds(self) -> None:
        finding = self.report("Crash").finding
        seen = self.task("t1", status="todo")
        self.assertIsNotNone(self.store.acquire_lease(
            project_id="p1", resource_type="task", resource_id="t1", holder_id="engine-1",
            lease_token="tok",
        ))
        self.assertTrue(self.store.task_has_started("t1"))
        self.assert_refused(finding, seen)

    def test_a_task_deleted_after_the_caller_read_it(self) -> None:
        finding = self.report("Crash").finding
        seen = self.task("t1", status="todo")
        self.store.delete_task("t1")
        self.assert_refused(finding, seen)
        # Nor does a new task that took its id stand in for it.
        self.task("t1", status="todo")
        self.assert_refused(finding, seen)

    def test_a_reopened_task_has_started(self) -> None:
        self.task("t1", status="in_progress")
        started = self.store.get_task("t1")
        started.started_at = _now()
        self.store.save_task(started)
        self.merge(self.store, "t1")
        finding = self.report("Found after the merge").finding
        self.person.reopen_task(self.store.get_task("t1"))
        self.assertEqual(self.store.get_task("t1").status, "todo")
        self.assert_refused(finding, self.store.get_task("t1"))

    def test_finished_blocked_and_running_tasks_are_refused(self) -> None:
        finding = self.report("Crash").finding
        for status in ("in_progress", "blocked", "done", "cancelled", "declined"):
            with self.subTest(status=status):
                self.assert_refused(finding, self.task(f"t-{status}", status=status))

    def test_the_task_says_which_findings_it_now_has_to_fix(self) -> None:
        self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", status="todo",
                                  description="d", acceptance_criteria="c"))
        finding = self.report("Crash").finding
        self.person.accept_findings([finding], task=self.store.get_task("t1"))
        task = self.store.get_task("t1")
        self.assertTrue(task.description.startswith("d\n\n"))
        self.assertIn(f"## {finding.finding_key} (S2): Crash", task.description)
        self.assertTrue(task.acceptance_criteria.startswith("c\n"))
        self.assertIn(f"- {finding.finding_key}: Crash no longer occurs.", task.acceptance_criteria)
        self.assertIn(
            f"- {finding.finding_key}: a check that fails without the fix passes with it.",
            task.acceptance_criteria,
        )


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

    def test_a_merged_and_reopened_task_cannot_take_findings(self) -> None:
        self.task("t1", status="in_progress")
        self.merge(self.store, "t1")
        finding = self.report("Found after the merge").finding
        self.person.reopen_task(self.store.get_task("t1"))
        with self.assertRaises(MutationError):
            self.person.accept_findings([finding], task=self.store.get_task("t1"))
        self.assertIsNone(self.fresh(finding).decision)

    def test_a_merge_is_kept_on_the_task_from_the_newest_merge_by_time(self) -> None:
        self.task("t1", status="todo")
        late = self.run_(self.store, "t1", "merge-late", "_builtin:merge", "2026-11-29T12:00:00Z")
        self.event(self.store, late, "engine.merge", "2026-11-29T12:00:00Z", sha="b")
        early = self.run_(self.store, "t1", "merge-early", "_builtin:merge", "2026-11-29T11:30:00+00:00")
        self.event(self.store, early, "engine.merge", "2026-11-29T11:30:00+00:00", sha="a")
        key = self.store.get_task("t1").task_key
        self.assertEqual(self.store.finding_task_facts([("p1", key)])[("p1", key)].merged_at, "2026-11-29T12:00:00Z")


class RetentionAndOutcomesTests(ReviewCase):
    """Rule D: retention prunes a task's history whole, as before this branch."""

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
        # Before this branch the whole old history went: what is left is the
        # task with no run or event of its own to count.
        self.assertEqual([r.id for r in self.store.list_runs(task_id="t1")], [])
        self.assertEqual(self.store.list_events(task_id="t1"), [])
        after = outcome_numbers(*self.store.outcome_records("p1"))
        self.assertEqual(after, outcome_numbers(tasks, [], []))

    def test_a_fixed_finding_stays_fixed_after_the_real_retention(self) -> None:
        finding = self.report().finding
        self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", status="todo"))
        self.person.accept_findings([finding], task=self.store.get_task("t1"))
        # Its merge is old enough to be pruned (the acceptance is backdated
        # so the merge comes after it).
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE findings SET decided_at = ? WHERE id = ?", (OLD.format(0), finding.id))
        merge = self.run_(self.store, "t1", "merge", "_builtin:merge", OLD.format(5))
        self.event(self.store, merge, "engine.merge", OLD.format(5), sha="abc")
        task = self.store.get_task("t1")
        task.status = "done"
        self.store.save_task(task)
        self.assertEqual(self.state(finding), FIXED)
        self._retention()
        self.assertFalse([e for e in self.store.list_events(task_id="t1") if e.event_type == "engine.merge"])
        self.assertEqual(self.state(finding), FIXED)
        self.assertIn("finding.accepted", [e.event_type for e in self.store.list_finding_events(finding.id)])


class LineNumbersAndRepeatsTests(ReviewCase):
    """Rules E and F."""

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


class AttachedFindingsInPromptsTests(unittest.TestCase):
    """Rule B: the developer and the reviewer are given what was attached."""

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
                store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="Harden it",
                                     status="todo", description="Harden the parser.",
                                     acceptance_criteria="The parser is hardened."))
                person = Mutations(store, via="cli", actor="mario")
                finding = person.report_finding(project, title="Crash on empty input", severity="S2",
                                                path="parser.py").finding
                person.accept_findings([finding], task=store.get_task("t1"))
                task = store.get_task("t1")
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

    def test_accepting_into_a_started_task_is_refused_on_every_surface(self) -> None:
        self.report("Crash")
        started = self.task("t1", status="in_progress")
        code, _, err = self.run_cli("finding", "accept", "FOR-F1", "--task", started.task_key)
        self.assertEqual(code, 1)
        self.assertIn("new task", err)
        refused = self.call("POST", "/projects/p1/findings/accept",
                            json={"findings": ["FOR-F1"], "task": started.task_key})
        self.assertEqual(refused.status_code, 400)
        waiting = self.task("t2", status="todo")
        accepted = self.call("POST", "/projects/p1/findings/accept",
                             json={"findings": ["FOR-F1"], "task": waiting.task_key})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertIn("FOR-F1", self.store.get_task("t2").description)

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

if __name__ == "__main__":
    unittest.main()
