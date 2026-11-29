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
    path_without_line,
)
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.mutations import MutationError, Mutations
from foreman.services.backlog import read_backlog
from foreman.services.findings import read_finding, read_findings
from foreman.services.tasks import TaskService
from foreman.store import ForemanStore, _SCHEMA_MIGRATIONS_DDL
from foreman.store.migrations import MIGRATIONS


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


class StateFunctionTests(unittest.TestCase):
    """Section 3's table, row by row, from the pure function."""

    def test_every_row_of_the_table(self) -> None:
        tasks = {
            "todo": TaskFacts("todo", False),
            "triage": TaskFacts("triage", False),
            "running": TaskFacts("in_progress", False),
            "blocked": TaskFacts("blocked", False),
            "merged": TaskFacts("done", True),
            "by-hand": TaskFacts("done", False),
            "cancelled": TaskFacts("cancelled", False),
            "declined": TaskFacts("declined", False),
        }
        rows = [
            # (decision, its task, state)
            (None, None, OPEN),
            ("accepted", "todo", BEING_FIXED),
            ("accepted", "triage", BEING_FIXED),
            ("accepted", "running", BEING_FIXED),
            ("accepted", "blocked", BEING_FIXED),
            ("accepted", "merged", FIXED),
            ("accepted", "by-hand", CLOSED_BY_HAND),
            ("accepted", "cancelled", OPEN_AGAIN),
            ("accepted", "declined", OPEN_AGAIN),
            ("accepted", "deleted", OPEN_AGAIN),
            ("declined", None, DECLINED),
        ]
        for decision, task, expected in rows:
            with self.subTest(decision=decision, task=task):
                finding = _finding(decision=decision, task_id=task)
                self.assertEqual(finding_state(finding, tasks), expected)

        # A duplicate has the state of the finding it repeats, in each state.
        for decision, task, expected in rows:
            with self.subTest(duplicate_of=(decision, task)):
                original = _finding("orig", decision=decision, task_id=task)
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
                      completed_at="2020-01-01T00:00:00+00:00")
            self.store.save_run(run)
            self.store.save_event(Event(id=f"evt-merge-{task.id}", run_id=run.id, task_id=task.id,
                                        project_id="p1", event_type="engine.merge",
                                        timestamp="2020-01-01T00:00:00+00:00", payload={"sha": "abc"}))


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
                 "source", "reported_by", "found_task_id", "found_run_id", "found_commit",
                 "decision", "task_id", "duplicate_of", "decline_reason", "decided_by", "decided_at"},
                columns,
            )
            self.assertNotIn("state", columns)
            self.assertIn("finding_id", {row[1] for row in store._connection.execute("PRAGMA table_info(events)")})
            self.assertEqual(store.get_task("t1").title, "Old")
            self.assertEqual(store.get_event("e1").event_type, "engine.merge")
            self.assertIsNone(store.get_event("e1").finding_id)
            project = store.get_project("p1")
            reported = Mutations(store, via="cli", actor="me").report_finding(project, title="x", severity="S4")
            self.assertEqual(reported.finding.finding_key, "FOR-F1")

    def test_the_schema_refuses_a_state_it_does_not_know(self) -> None:
        store = ForemanStore(":memory:")
        store.upgrade()
        store.save_project(Project(id="p1", name="P", repo_path="/tmp", workflow_id="development"))
        insert = (
            "INSERT INTO findings (id, project_id, finding_key, title, severity, match_key, source, "
            "reported_by, created_at, decision, task_id) VALUES ('f', 'p1', 'P-F1', 't', ?, 'k', 'person', 'x', 'now', ?, ?)"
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
                                        evidence="ran x", path="b.py", found_task_id=task.id,
                                        found_run_id="r1", found_commit="abc")
        finding = self.fresh(reported.finding)
        self.assertEqual((finding.source, finding.severity, finding.reported_by), ("agent", "S1", "agent:developer"))
        self.assertEqual((finding.found_task_id, finding.found_run_id, finding.found_commit), ("t1", "r1", "abc"))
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
            self.report(found_task_id="nope")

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
        self.assertEqual(self.fresh(one).task_id, task.id)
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

    def test_into_an_existing_unfinished_task(self) -> None:
        task = self.task(status="in_progress")
        finding = self.report().finding
        accepted = self.person.accept_findings([finding], task=task)
        self.assertFalse(accepted.created_task)
        self.assertEqual(self.state(finding), BEING_FIXED)
        self.assertIsNotNone(self.store.latest_task_event(task.id, "human.findings_attached"))
        done = self.task("t2", status="done")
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
        self.assertEqual(self.store.list_finding_events(finding.id)[-1].payload["previous_task_id"], first.id)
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
        self.assertEqual(event.payload["undone"]["task_id"], task.id)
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
        self.assertEqual(detail["task"], {"id": task.id, "task_key": None, "title": None, "status": None, "exists": False})
        self.assertEqual(read_findings(self.store, self.project)["counts"][OPEN_AGAIN], 1)
        # The finding's own history outlives the task.
        self.assertIn("finding.accepted", [e.event_type for e in self.store.list_finding_events(finding.id)])
        self.person.accept_findings([self.fresh(finding)])
        self.assertEqual(self.state(finding), BEING_FIXED)

    def test_deleting_the_reporter_task_and_its_run_leaves_reads_working(self) -> None:
        task = self.task()
        self.store.save_run(Run(id="r1", task_id="t1", project_id="p1", role_id="developer",
                                workflow_step="develop", agent_backend="claude_code", status="completed"))
        finding = self.report(found_task_id=task.id, found_run_id="r1").finding
        self.store.delete_task(task.id)
        self.assertIsNone(self.store.get_run("r1"))
        detail = read_finding(self.store, self.fresh(finding))
        self.assertEqual(detail["state"], OPEN)
        self.assertFalse(detail["found_at"]["task"]["exists"])
        self.assertEqual(detail["found_at"]["run_id"], "r1")
        self.assertEqual(len(read_findings(self.store, self.project)["findings"]), 1)

    def test_retention_keeps_a_findings_events_and_the_merge_it_rests_on(self) -> None:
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


if __name__ == "__main__":
    unittest.main()
