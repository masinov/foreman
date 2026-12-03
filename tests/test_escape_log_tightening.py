"""Regression tests for FOR-159: escape log tightening and schema migration 46."""

from __future__ import annotations

import pytest
from sqlite_reasons import OLD_SCHEMA
import tempfile
import unittest
from pathlib import Path

from foreman.domain.escapes import (
    MISSED_BY,
    NOT_ESCAPE,
    EscapeProgress,
    EscapeRow,
    EscapeStatus,
    escape_numbers,
)
from foreman.domain.findings import OPEN, Finding
from foreman.domain.models import Event, Project, Run, Sprint
from foreman.mutations import MutationError, Mutations
from foreman.services import Services
from foreman.services.escapes import review_findings_of_task
from foreman.store import ForemanStore, _SCHEMA_MIGRATIONS_DDL
from foreman.store.migrations import MIGRATIONS

from test_escape_log import EscapeCase, GitCase, _at, run_cli
from test_findings import ApiCase


class DuplicateReviewCatchTests(EscapeCase):
    def test_duplicate_from_introducing_review_or_review_sighting_clears_escape(self) -> None:
        task = self.merged_task("dup-src", at=_at(-3))

        # Case 1: duplicate finding itself came from the introducing task's review.
        person_report = self.report("Missing null check", path="a.py", introduced_by=task.task_key).finding
        reviewer = Mutations(
            self.store, via="engine", actor="review:code_reviewer", role="code_reviewer"
        )
        review_catch = reviewer.report_finding(
            self.project,
            title="Null pointer on empty input",
            severity="S3",
            path="b.py",
            source="review",
            reported_by="review:code_reviewer",
            found_task=task,
        ).finding
        self.person.mark_duplicate(review_catch, person_report)
        status1 = self.status(person_report)
        self.assertEqual(status1["kind"], NOT_ESCAPE)
        self.assertIn("own review", status1["reason"])

        # Case 2: duplicate has a finding.sighted review event from the introducing task.
        person_report2 = self.report("Slow query", path="c.py", introduced_by=task.task_key).finding
        dup2 = self.report("Slow query variant", path="d.py").finding
        self.person.mark_duplicate(dup2, person_report2)
        self.store.save_event(
            Event(
                id="evt-sight-dup",
                run_id=None,
                task_id=None,
                project_id="p1",
                finding_id=dup2.id,
                event_type="finding.sighted",
                timestamp=_at(0),
                payload={"source": "review", "found_task_key": task.task_key},
            )
        )
        status2 = self.status(person_report2)
        self.assertEqual(status2["kind"], NOT_ESCAPE)
        self.assertIn("own review", status2["reason"])


class VerifiedCheckTimingTests(GitCase):
    def test_check_requires_merge_strictly_after_report(self) -> None:
        early = self.merge("early-chk", {"tests/test_early.py": "def test_early(): pass\n"}, at=_at(-2))
        with self.assertRaisesRegex(MutationError, "strictly after"):
            self.person.record_check_added(self.finding, path="tests/test_early.py", task_key=early.task_key)
        self.assertIsNone(self.fresh(self.finding).check_kind)

        later = self.merge("late-chk", {"tests/test_late.py": "def test_late(): pass\n"}, at=_at(1))
        done = self.person.record_check_added(self.finding, path="tests/test_late.py", task_key=later.task_key)
        self.assertEqual(done.check_kind, "verified")
        self.assertEqual(done.check_task_key, later.task_key)


class AddEscapeReviewsTests(ApiCase, EscapeCase):
    def test_post_and_cli_add_return_reviews_of_introducing_task(self) -> None:
        task = self.merged_task("rev-add")
        self.store.save_run(
            Run(
                id="rv-add",
                task_id=task.id,
                project_id="p1",
                role_id="code_reviewer",
                workflow_step="review",
                agent_backend="claude_code",
                status="completed",
                outcome="deny",
                record={
                    "kind": "review_verdict",
                    "fields": {"criteria": [], "findings": [{"severity": "S1", "finding": "unchecked edge"}]},
                },
            )
        )
        made = self.call(
            "POST",
            "/projects/p1/findings",
            json={
                "title": "API bug",
                "severity": "S2",
                "requested_by": "mario",
                "introduced_by": task.task_key,
                "missed_by": "caught_by_review",
            },
        )
        self.assertEqual(made.status_code, 201, made.text)
        body = made.json()
        self.assertIn("reviews_of_introducing_task", body)
        self.assertEqual(len(body["reviews_of_introducing_task"]["reviews"]), 1)
        self.assertEqual(body["finding"]["escape"]["missed_by"], "caught_by_review")

        code, out, err = run_cli(
            self.db_path,
            "finding",
            "add",
            "p1",
            "--title",
            "CLI bug",
            "--severity",
            "S3",
            "--introduced-by",
            task.task_key,
            "--missed-by",
            "caught_by_review",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("unchecked edge", out)


class CaughtByReviewAndMigration46Tests(EscapeCase):
    def test_set_escape_caught_by_review_counts_in_by_missed_by(self) -> None:
        self.assertIn("caught_by_review", MISSED_BY)
        task = self.merged_task("cbr", at=_at(-2))
        finding = self.escape(task, missed_by="caught_by_review")
        self.assertEqual(self.fresh(finding).missed_by, "caught_by_review")
        numbers = Services(self.store).outcomes.numbers("p1")["escapes"]
        self.assertEqual(numbers["by_missed_by"]["caught_by_review"], 1)

    @pytest.mark.sqlite_only(OLD_SCHEMA)
    def test_upgrade_from_45_keeps_findings_indexes_and_allows_caught_by_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "m45.db"
            store = ForemanStore(db_path)
            store._connection.executescript(_SCHEMA_MIGRATIONS_DDL)
            store.migrate([m for m in MIGRATIONS if m[0] <= 45])
            store.save_project(Project(id="p1", name="P", repo_path=tmp, workflow_id="development"))
            store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
            store._connection.execute(
                "INSERT INTO tasks (id, sprint_id, project_id, title, task_key, created_at) "
                "VALUES ('t1', 's1', 'p1', 'T', 'FOR-1', '2026-11-01')"
            )
            store._connection.execute(
                "INSERT INTO findings (id, project_id, finding_key, title, severity, match_key, "
                "source, reported_by, introduced_by, missed_by, created_at) "
                "VALUES ('f1', 'p1', 'FOR-F1', 'Existing', 'S2', 'mk1', 'person', 'human:m', 'FOR-1', 'tests', '2026-11-02')"
            )
            store._connection.commit()
            store.close()

            reopened = ForemanStore(db_path)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.upgrade(), [v for v, _, _ in MIGRATIONS if v >= 46])
            self.assertEqual(reopened.upgrade(), [])

            kept = reopened.get_finding("f1")
            self.assertIsNotNone(kept)
            self.assertEqual(kept.title, "Existing")
            self.assertEqual(kept.missed_by, "tests")

            reopened._connection.execute(
                "UPDATE findings SET missed_by = 'caught_by_review' WHERE id = 'f1'"
            )
            self.assertEqual(reopened.get_finding("f1").missed_by, "caught_by_review")

            task_cols = {row[1] for row in reopened._connection.execute("PRAGMA table_info(tasks)")}
            self.assertIn("runs_pruned", task_cols)
            indexes = {
                row[0]
                for row in reopened._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'findings'"
                )
            }
            self.assertLessEqual({"idx_findings_introduced", "idx_findings_match"}, indexes)


class PrunedReviewsAndShareBoundTests(EscapeCase):
    def test_pruned_review_runs_mark_reviews_pruned_and_cli_says_so(self) -> None:
        task = self.merged_task("pruned", at=_at(-5), collected=True)
        self.store.save_run(
            Run(
                id="rv-old",
                task_id=task.id,
                project_id="p1",
                role_id="code_reviewer",
                workflow_step="review",
                agent_backend="claude_code",
                status="completed",
                outcome="approve",
                created_at="2026-01-01T00:00:00Z",
                completed_at="2026-01-01T00:05:00Z",
                record={"kind": "review_verdict", "fields": {"criteria": [], "findings": []}},
            )
        )
        deleted = self.store.prune_old_runs(project_id="p1", older_than="2026-06-01T00:00:00Z")
        self.assertEqual(deleted, 1)
        shown = review_findings_of_task(self.store, "p1", task.task_key)
        self.assertTrue(shown["task_exists"])
        self.assertTrue(shown["reviews_pruned"])
        self.assertEqual(shown["reviews"], [])

        code, out, err = run_cli(self.db_path, "finding", "reviews", "p1", task.task_key)
        self.assertEqual(code, 0, err)
        self.assertIn("pruned by retention", out)

    def test_escape_share_is_bounded_at_one(self) -> None:
        rows = [
            EscapeRow(
                finding=Finding(
                    id=f"f{n}",
                    project_id="p1",
                    finding_key=f"FOR-F{n}",
                    title=f"Bug {n}",
                    severity="S2",
                    detail="d",
                    evidence="e",
                    path="a.py",
                    match_key=f"mk{n}",
                    source="person",
                    reported_by="human:m",
                    introduced_by=f"FOR-{n}",
                    created_at="2026-11-02T00:00:00Z",
                ),
                state=OPEN,
                status=EscapeStatus("escape", "merged before"),
                progress=EscapeProgress(closed=False, waits_for=("fix", "check")),
            )
            for n in (1, 2)
        ]
        nums = escape_numbers(rows, merged_tasks=1)
        self.assertEqual(nums["tasks_with_an_escape"], 2)
        self.assertEqual(nums["share_of_merged_tasks"], 1.0)


if __name__ == "__main__":
    unittest.main()
