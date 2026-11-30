"""The escape log (ADR-0045 section 5): whether a finding is an escape, the verified check, closing, numbers."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from foreman.cli import main
from foreman.domain.escapes import (
    CANNOT_TELL,
    ESCAPE,
    NOT_ESCAPE,
    EscapeFacts,
    escape_progress,
    escape_status,
)
from foreman.domain.findings import CLOSED_BY_HAND, FIXED, OPEN, OPEN_AGAIN, Finding
from foreman.domain.models import Event, Project, Run, Task
from foreman.mutations import MutationError, Mutations
from foreman.mutations.findings import UNSET
from foreman.services import Services
from foreman.services.escapes import read_escapes, review_findings_of_task
from foreman.services.findings import read_finding

from test_findings import ApiCase, FindingsCase, _finding


def _at(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


class EscapeRuleTests(unittest.TestCase):
    """The one pure function (``escape_status``), as a table."""

    REPORTED = "2026-11-29T12:00:00+00:00"

    def test_the_rule(self) -> None:
        before_report = "2026-11-29T10:00:00+00:00"
        after_report = "2026-11-29T14:00:00Z"
        table = [
            ("reported before the merge", {}, EscapeFacts(merges=(after_report,)), NOT_ESCAPE),
            ("reported after the merge", {}, EscapeFacts(merges=(before_report,)), ESCAPE),
            ("no recorded merge", {}, EscapeFacts(), NOT_ESCAPE),
            (
                "any merge is earlier, not only the first or the last",
                {},
                EscapeFacts(merges=(after_report, before_report, after_report)),
                ESCAPE,
            ),
            (
                "collected from that task's own review",
                {"source": "review", "found_task_key": "FOR-1"},
                EscapeFacts(merges=(before_report,), collection="collected"),
                NOT_ESCAPE,
            ),
            (
                "collected from another task's review",
                {"source": "review", "found_task_key": "FOR-2"},
                EscapeFacts(merges=(before_report,), collection="collected"),
                ESCAPE,
            ),
            (
                "a sighting from that task's own review, on a finding someone else reported",
                {"source": "person"},
                EscapeFacts(
                    merges=(before_report,),
                    collection="collected",
                    reviews_that_saw=frozenset({"FOR-1"}),
                ),
                NOT_ESCAPE,
            ),
            (
                "a sighting from another task's review",
                {"source": "person"},
                EscapeFacts(
                    merges=(before_report,),
                    collection="collected",
                    reviews_that_saw=frozenset({"FOR-2"}),
                ),
                ESCAPE,
            ),
            (
                "its review's collecting still waits",
                {},
                EscapeFacts(merges=(before_report,), collection="waiting"),
                CANNOT_TELL,
            ),
            (
                "its review's collecting failed",
                {},
                EscapeFacts(merges=(before_report,), collection="failed"),
                CANNOT_TELL,
            ),
            (
                "a task with no collecting record (merged before collecting began)",
                {},
                EscapeFacts(merges=(before_report,), collection=None),
                ESCAPE,
            ),
        ]
        for name, fields, facts, expected in table:
            with self.subTest(name):
                finding = _finding(introduced_by="FOR-1", created_at=self.REPORTED, **fields)
                self.assertEqual(escape_status(finding, facts).kind, expected)

    def test_no_task_named_is_no_escape_and_says_why(self) -> None:
        status = escape_status(_finding(created_at=self.REPORTED), EscapeFacts())
        self.assertEqual(status.kind, NOT_ESCAPE)
        self.assertIn("no task is named", status.reason)

    def test_the_reasons_say_why(self) -> None:
        finding = _finding(introduced_by="FOR-1", created_at=self.REPORTED)
        self.assertIn("no recorded merge", escape_status(finding, EscapeFacts()).reason)
        self.assertIn(
            "before any merge",
            escape_status(finding, EscapeFacts(merges=("2026-11-30T00:00:00+00:00",))).reason,
        )
        own = _finding(introduced_by="FOR-1", created_at=self.REPORTED, source="review", found_task_key="FOR-1")
        self.assertIn(
            "own review",
            escape_status(own, EscapeFacts(merges=("2026-11-01T00:00:00+00:00",))).reason,
        )
        waiting = escape_status(
            finding, EscapeFacts(merges=("2026-11-01T00:00:00+00:00",), collection="waiting")
        )
        self.assertIn("cannot tell", waiting.reason)

    def test_closed_only_when_fixed_or_closed_by_hand_and_the_check_is_recorded(self) -> None:
        recorded = _finding(check_kind="person", check_note="n")
        bare = _finding()
        for state, finding, closed, waits in [
            (FIXED, recorded, True, ()),
            (CLOSED_BY_HAND, recorded, True, ()),
            (FIXED, bare, False, ("check",)),
            (OPEN, recorded, False, ("fix",)),
            (OPEN_AGAIN, recorded, False, ("fix",)),
            (OPEN, bare, False, ("fix", "check")),
        ]:
            with self.subTest(state=state, check=finding.check_kind):
                progress = escape_progress(finding, state)
                self.assertEqual((progress.closed, progress.waits_for), (closed, waits))


class EscapeCase(FindingsCase):
    """A project with a task that merged, and findings reported after it."""

    def merged_task(self, task_id: str = "a", *, at: str | None = None, sha: str = "abc",
                    before: str | None = "def", collected: bool = True) -> Task:
        """A task that merged; by default its review's findings were collected (nothing to wait for)."""

        task = self.store.get_task(self.task(task_id, status="done").id)
        run = Run(id=f"run-{task_id}", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                  workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(
            id=f"evt-merge-{task_id}-{at}", run_id=run.id, task_id=task.id, project_id="p1",
            event_type="engine.merge", timestamp=at or _at(-2),
            payload={"sha": sha, "target_before": before},
        ))
        if collected:
            self.store.mark_review_collected("p1", task.task_key, at=_at(-1), reported=0, sighted=0)
        return self.store.get_task(task.id)

    def escape(self, task: Task, title: str = "Crash on empty list", **fields) -> Finding:
        reported = self.report(title, introduced_by=task.task_key, **fields)
        return reported.finding

    def status(self, finding: Finding):
        return read_finding(self.store, self.fresh(finding))["escape"]


class SettingTests(EscapeCase):
    def test_set_on_a_new_finding_and_later(self) -> None:
        task = self.merged_task()
        finding = self.report("Crash", introduced_by=task.task_key, missed_by="tests",
                              missing_check="A test that feeds an empty list").finding
        escape = self.status(finding)
        self.assertEqual(escape["kind"], ESCAPE)
        self.assertTrue(escape["is_escape"])
        self.assertEqual(escape["missed_by"], "tests")
        self.assertEqual(escape["waits_for"], ["fix", "check"])

        later = self.report("Other", path="b.py").finding
        self.assertIsNone(self.status(later)["kind"])
        done = self.person.set_escape(later, introduced_by=task.task_key, missed_by="review")
        self.assertTrue(done.status.is_escape)
        self.person.set_escape(later, missing_check="  a review rule\non two lines ")
        self.assertEqual(self.fresh(later).missing_check, "a review rule on two lines")
        types = [e.event_type for e in self.store.list_finding_events(later.id)]
        self.assertEqual(types.count("finding.escape_set"), 2)

    def test_refusals(self) -> None:
        task = self.merged_task()
        finding = self.report().finding
        with self.assertRaisesRegex(MutationError, "Unknown missed-by"):
            self.person.set_escape(finding, missed_by="luck")
        with self.assertRaisesRegex(MutationError, "not a task of p1"):
            self.person.set_escape(finding, introduced_by="FOR-999")
        with self.assertRaisesRegex(MutationError, "at least one"):
            self.person.set_escape(finding)
        with self.assertRaisesRegex(MutationError, "limit"):
            self.person.set_escape(finding, missing_check="x" * 301)
        for who in (Mutations(self.store, via="engine"),
                    Mutations(self.store, via="engine", actor="agent:dev", role="developer")):
            with self.assertRaisesRegex(MutationError, "Only a person"):
                who.set_escape(finding, introduced_by=task.task_key)
        self.assertIsNone(self.fresh(finding).introduced_by)

    def test_a_repeat_carrying_escape_fields_is_refused_and_records_nothing(self) -> None:
        task = self.merged_task()
        first = self.report().finding
        with self.assertRaisesRegex(MutationError, "repeats FOR-F1"):
            self.report(introduced_by=task.task_key)
        self.assertEqual(self.store.sighting_counts([first.id]), {})

    def test_not_an_escape_is_allowed_and_says_why(self) -> None:
        task = self.task("early", status="done")  # no merge recorded
        finding = self.report().finding
        done = self.person.set_escape(finding, introduced_by=task.task_key)
        self.assertEqual(done.status.kind, NOT_ESCAPE)
        self.assertTrue(any("no recorded merge" in note for note in done.notes))
        escape = self.status(finding)
        self.assertFalse(escape["is_escape"])
        self.assertIn("no recorded merge", escape["reason"])

    def test_a_deleted_introducing_task_still_makes_an_escape_by_its_key(self) -> None:
        task = self.merged_task()
        key = task.task_key
        finding = self.escape(task)
        self.store.delete_task(task.id)
        self.assertEqual(self.status(finding)["kind"], ESCAPE)
        # Its key can be named after it was deleted, while its merges are kept.
        other = self.report("Other", path="c.py").finding
        self.person.set_escape(other, introduced_by=key)
        self.assertEqual(self.status(other)["kind"], ESCAPE)

    def test_a_deleted_task_whose_title_is_used_again_is_another_task(self) -> None:
        old = self.merged_task("same-title")
        old_key = old.task_key
        finding = self.escape(old)
        self.store.delete_task(old.id)
        again = self.task("same-title", status="done")  # same id and title, a new key, no merge
        self.assertNotEqual(again.task_key, old_key)
        self.assertEqual(self.status(finding)["kind"], ESCAPE)
        self.assertEqual(self.fresh(finding).introduced_by, old_key)
        newer = self.report("Newer", path="d.py").finding
        self.person.set_escape(newer, introduced_by=again.task_key)
        self.assertEqual(self.status(newer)["kind"], NOT_ESCAPE)

    def test_a_task_that_merged_again_after_the_report_is_an_escape_by_its_earlier_merge(self) -> None:
        task = self.merged_task("twice", at=_at(-3))
        finding = self.escape(task)
        self.store.save_event(Event(
            id="evt-merge-twice-2", run_id="run-twice", task_id=task.id, project_id="p1",
            event_type="engine.merge", timestamp=_at(1), payload={"sha": "x", "target_before": "y"}))
        self.assertEqual(self.status(finding)["kind"], ESCAPE)

    def test_reported_before_the_only_merge_is_no_escape(self) -> None:
        task = self.merged_task("late", at=_at(5))
        self.assertEqual(self.status(self.escape(task))["kind"], NOT_ESCAPE)

    def test_a_waiting_or_failed_collecting_is_cannot_tell(self) -> None:
        task = self.merged_task("waits", collected=False)
        finding = self.escape(task)
        collection = self.store.review_collection("p1", task.task_key)
        self.assertIsNotNone(collection)
        self.assertEqual(self.status(finding)["kind"], CANNOT_TELL)
        self.assertFalse(self.status(finding)["is_escape"])
        self.store.mark_review_collection_failed("p1", task.task_key, at=_at(0), error="boom")
        self.assertEqual(self.status(finding)["kind"], CANNOT_TELL)
        self.store.mark_review_collected("p1", task.task_key, at=_at(0), reported=0, sighted=0, after_failure=True)
        self.assertEqual(self.status(finding)["kind"], ESCAPE)

    def test_a_review_sighting_of_the_finding_from_that_task_means_a_check_caught_it(self) -> None:
        task = self.merged_task("seen")
        self.store.mark_review_collected("p1", task.task_key, at=_at(-1), reported=0, sighted=1)
        finding = self.escape(task)
        self.assertEqual(self.status(finding)["kind"], ESCAPE)
        self.store.save_event(Event(
            id="evt-sighted", run_id=None, task_id=None, project_id="p1", finding_id=finding.id,
            event_type="finding.sighted", timestamp=_at(0),
            payload={"source": "review", "found_task_key": task.task_key}))
        escape = self.status(finding)
        self.assertEqual(escape["kind"], NOT_ESCAPE)
        self.assertIn("own review", escape["reason"])


class ReviewsShownTests(EscapeCase):
    def test_every_finding_of_every_review_is_shown_whatever_the_verdict_and_severity(self) -> None:
        task = self.merged_task("rev")
        for number, (outcome, severity) in enumerate([("deny", "S1"), ("steer", "S2"), ("approve", "S4")]):
            self.store.save_run(Run(
                id=f"rv{number}", task_id=task.id, project_id="p1", role_id="reviewer",
                workflow_step="review", agent_backend="claude_code", status="completed",
                outcome=outcome, record={"kind": "review_verdict", "fields": {
                    "criteria": [], "findings": [{"severity": severity, "finding": f"text {number}"}]}}))
        shown = review_findings_of_task(self.store, "p1", task.task_key)
        self.assertEqual([r["decision"] for r in shown["reviews"]], ["deny", "steer", "approve"])
        self.assertEqual([r["findings"][0]["severity"] for r in shown["reviews"]], ["S1", "S2", "S4"])
        finding = self.report().finding
        payload = Services(self.store).findings.set_escape(
            "p1", finding.finding_key, introduced_by=task.task_key, requested_by="mario")
        self.assertEqual(len(payload["reviews_of_introducing_task"]["reviews"]), 3)

    def test_a_deleted_task_has_no_reviews_left_to_show(self) -> None:
        task = self.merged_task("gone")
        self.store.delete_task(task.id)
        shown = review_findings_of_task(self.store, "p1", task.task_key)
        self.assertFalse(shown["task_exists"])

    def test_the_cli_prints_them_when_the_task_is_set(self) -> None:
        task = self.merged_task("cli")
        self.store.save_run(Run(
            id="rvc", task_id=task.id, project_id="p1", role_id="reviewer", workflow_step="review",
            agent_backend="claude_code", status="completed", outcome="deny",
            record={"kind": "review_verdict", "fields": {
                "criteria": [], "findings": [{"severity": "S1", "finding": "empty lists crash"}]}}))
        finding = self.report().finding
        code, out, err = run_cli(self.db_path, "finding", "escape", finding.finding_key,
                                 "--introduced-by", task.task_key, "--missed-by", "review")
        self.assertEqual(code, 0, err)
        self.assertIn("empty lists crash", out)
        self.assertIn("deny", out)
        self.assertIn("Foreman does not decide by matching", out)


class AcceptingTests(EscapeCase):
    def test_accepting_an_escape_puts_its_missing_check_in_the_tasks_criteria(self) -> None:
        task = self.merged_task()
        finding = self.escape(task, missing_check="A test that feeds an empty list")
        accepted = self.person.accept_findings([finding])
        criteria = self.store.get_task(accepted.task.id).acceptance_criteria
        self.assertIn(
            f"- {finding.finding_key}: add the check that would have caught it: "
            "A test that feeds an empty list", criteria)
        self.assertTrue(any("is a criterion of the new task" in note for note in accepted.notes))

    def test_a_finding_that_is_not_an_escape_adds_no_criterion_and_says_so(self) -> None:
        task = self.task("nomerge", status="done")
        finding = self.report().finding
        self.person.set_escape(finding, introduced_by=task.task_key, missing_check="a test")
        accepted = self.person.accept_findings([finding])
        self.assertNotIn("a test", self.store.get_task(accepted.task.id).acceptance_criteria)
        self.assertTrue(any("not counted as an escape" in note for note in accepted.notes))

    def test_a_finding_that_becomes_an_escape_after_it_was_accepted_changes_no_criteria(self) -> None:
        task = self.merged_task()
        finding = self.report("Later").finding
        accepted = self.person.accept_findings([finding])
        before = self.store.get_task(accepted.task.id).acceptance_criteria
        done = self.person.set_escape(
            finding, introduced_by=task.task_key, missing_check="a regression test")
        self.assertEqual(self.store.get_task(accepted.task.id).acceptance_criteria, before)
        self.assertTrue(any("criteria are not changed" in note for note in done.notes))

    def test_an_escape_whose_review_is_unsettled_says_it_is_not_counted(self) -> None:
        task = self.merged_task("unsettled", collected=False)
        finding = self.escape(task, missing_check="a test")
        self.store.review_collection("p1", task.task_key)
        accepted = self.person.accept_findings([finding])
        self.assertNotIn("a test", self.store.get_task(accepted.task.id).acceptance_criteria)
        self.assertTrue(any("not counted" in note for note in accepted.notes))


class ClosingTests(EscapeCase):
    def setUp(self) -> None:
        super().setUp()
        self.introduced = self.merged_task("intro")
        self.store.mark_review_collected("p1", self.introduced.task_key, at=_at(-1), reported=0, sighted=0)

    def log(self) -> dict:
        return read_escapes(self.store, self.project)

    def test_open_with_only_its_fix_merged(self) -> None:
        finding = self.escape(self.introduced, missing_check="a test")
        fix = self.person.accept_findings([finding]).task
        self.finish(fix, merged=True)
        self.assertEqual(self.state(finding), FIXED)
        (row,) = self.log()["escapes"]
        self.assertFalse(row["closed"])
        self.assertEqual(row["waits_for"], ["check"])
        self.assertEqual(self.log()["open"], 1)

    def test_open_with_only_its_check_added(self) -> None:
        finding = self.escape(self.introduced)
        self.person.record_check_added(finding, note="a CI setting, outside the repository")
        (row,) = self.log()["escapes"]
        self.assertFalse(row["closed"])
        self.assertEqual(row["waits_for"], ["fix"])
        self.assertIn("a person's word", row["check"])

    def test_closed_with_both(self) -> None:
        finding = self.escape(self.introduced)
        fix = self.person.accept_findings([finding]).task
        self.finish(fix, merged=True)
        self.person.record_check_added(finding, note="CI setting")
        (row,) = self.log()["escapes"]
        self.assertTrue(row["closed"])
        self.assertEqual((self.log()["open"], self.log()["closed"]), (0, 1))

    def test_closed_by_hand_with_the_check_is_closed(self) -> None:
        finding = self.escape(self.introduced)
        fix = self.person.accept_findings([finding]).task
        self.finish(fix, merged=False)
        self.assertEqual(self.state(finding), CLOSED_BY_HAND)
        self.person.record_check_added(finding, note="added by hand")
        self.assertTrue(self.log()["escapes"][0]["closed"])

    def test_open_again_when_its_fix_task_is_cancelled(self) -> None:
        finding = self.escape(self.introduced)
        fix = self.person.accept_findings([finding]).task
        self.finish(fix, merged=True)
        self.person.record_check_added(finding, note="CI setting")
        self.assertTrue(self.log()["escapes"][0]["closed"])
        task = self.store.get_task(fix.id)
        task.status = "cancelled"
        self.store.save_task(task)
        self.assertEqual(self.state(finding), OPEN_AGAIN)
        (row,) = self.log()["escapes"]
        self.assertFalse(row["closed"])
        self.assertEqual(row["waits_for"], ["fix"])

    def test_open_first_and_not_escapes_listed_apart(self) -> None:
        closed = self.escape(self.introduced, "Closed one", path="c.py")
        fix = self.person.accept_findings([closed]).task
        self.finish(fix, merged=True)
        self.person.record_check_added(closed, note="CI")
        opened = self.escape(self.introduced, "Open one", path="o.py")
        early = self.task("early", status="done")
        stray = self.report("Stray", path="s.py").finding
        self.person.set_escape(stray, introduced_by=early.task_key)
        log = self.log()
        self.assertEqual([r["finding_key"] for r in log["escapes"]],
                         [opened.finding_key, closed.finding_key])
        self.assertEqual([r["finding_key"] for r in log["not_escapes"]], [stray.finding_key])
        self.assertIn("no recorded merge", log["not_escapes"][0]["reason"])

    def test_declined_findings_and_duplicates_are_left_out(self) -> None:
        finding = self.escape(self.introduced, "Kept", path="k.py")
        declined = self.escape(self.introduced, "Declined", path="d.py")
        duplicate = self.escape(self.introduced, "Dup", path="u.py")
        self.person.decline_finding(declined, "not a bug")
        self.person.mark_duplicate(duplicate, finding)
        log = self.log()
        self.assertEqual([r["finding_key"] for r in log["escapes"]], [finding.finding_key])
        self.assertEqual(log["not_escapes"], [])

    def test_clearing_a_check_makes_the_escape_wait_again(self) -> None:
        finding = self.escape(self.introduced)
        self.person.record_check_added(finding, note="x")
        self.person.clear_check_added(finding)
        self.assertEqual(self.log()["escapes"][0]["waits_for"], ["fix", "check"])
        with self.assertRaisesRegex(MutationError, "no recorded check"):
            self.person.clear_check_added(finding)

    def test_a_persons_word_needs_a_note_and_is_a_persons_only(self) -> None:
        finding = self.escape(self.introduced)
        with self.assertRaisesRegex(MutationError, "needs a note"):
            self.person.record_check_added(finding)
        with self.assertRaisesRegex(MutationError, "Only a person"):
            Mutations(self.store, via="engine").record_check_added(finding, note="n")
        other = self.report("No task", path="n.py").finding
        with self.assertRaisesRegex(MutationError, "names no task"):
            self.person.record_check_added(other, note="n")


class GitCase(EscapeCase):
    """A real repository: the default branch ``main``, and tasks merged into it."""

    def setUp(self) -> None:
        super().setUp()
        self.repo = Path(self._temp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("checkout", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "T")
        self.write("README.md", "hello\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.project = Project(id="p1", name="Foreman", repo_path=str(self.repo),
                               workflow_id="development", default_branch="main")
        self.store.save_project(self.project)
        self.introduced = self.merged_task("intro")
        self.store.mark_review_collected("p1", self.introduced.task_key, at=_at(-1), reported=0, sighted=0)
        self.finding = self.escape(self.introduced, missing_check="a test for empty lists")

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)}: {result.stderr}")
        return result.stdout.strip()

    def write(self, name: str, text: str) -> None:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def merge(self, task_id: str, files: dict[str, str], *, listed: list[str] | None = None,
              at: str | None = None, record_before: bool = True) -> Task:
        """Merge a branch that changes ``files`` into main, as the engine records it."""

        task = self.store.get_task(task_id) or self.task(task_id, status="done")
        before = self.git("rev-parse", "main")
        self.git("checkout", "-q", "-b", f"br-{task_id}-{len(self.git('branch'))}", "main")
        for name, text in files.items():
            self.write(name, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"work of {task_id}")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", f"Merge {task_id}", self.git("rev-parse", "@{-1}"))
        sha = self.git("rev-parse", "main")
        run = Run(id=f"run-{task_id}-{sha[:6]}", task_id=task.id, project_id="p1",
                  role_id="_builtin:merge", workflow_step="merge", agent_backend="builtin", status="completed")
        self.store.save_run(run)
        self.store.save_event(Event(
            id=f"evt-merge-{task_id}-{sha[:8]}", run_id=run.id, task_id=task.id, project_id="p1",
            event_type="engine.merge", timestamp=at or _at(0),
            payload={"sha": sha, "target_before": before if record_before else None,
                     **({"files": listed} if listed is not None else {})}))
        return self.store.get_task(task_id)

    def check(self, path: str, task: Task, finding: Finding | None = None) -> Finding:
        return self.person.record_check_added(
            finding or self.finding, path=path, task_key=task.task_key)

    def refused(self, path: str, task: Task, pattern: str) -> None:
        with self.assertRaisesRegex(MutationError, pattern):
            self.check(path, task)
        self.assertIsNone(self.fresh(self.finding).check_kind)


class VerifiedCheckTests(GitCase):
    def test_added_by_the_named_tasks_merge(self) -> None:
        task = self.merge("checker", {"tests/test_empty.py": "def test(): pass\n"})
        done = self.check("tests/test_empty.py", task)
        self.assertEqual(done.check_kind, "verified")
        self.assertEqual(done.check_task_key, task.task_key)
        self.assertEqual(done.check_commit, self.git("rev-parse", "main"))
        words = self.status(self.finding)["check"]["words"]
        self.assertTrue(words.startswith("verified:"))
        self.assertIn("tests/test_empty.py", words)

    def test_modified_by_it(self) -> None:
        self.merge("first", {"tests/test_a.py": "one\n"})
        task = self.merge("second", {"tests/test_a.py": "one\ntwo\n"})
        self.assertEqual(self.check("tests/test_a.py", task).check_kind, "verified")

    def test_never_touched_by_it(self) -> None:
        self.merge("first", {"tests/test_a.py": "one\n"})
        task = self.merge("second", {"other.py": "x\n"})
        self.refused("tests/test_a.py", task, "did not add or modify tests/test_a.py")

    def test_touched_but_since_deleted_from_the_default_branch(self) -> None:
        task = self.merge("checker", {"tests/test_gone.py": "x\n"})
        self.git("rm", "-q", "tests/test_gone.py")
        self.git("commit", "-q", "-m", "remove it")
        self.refused("tests/test_gone.py", task, "does not exist on main")

    def test_beyond_a_cut_off_file_list(self) -> None:
        files = {f"tests/test_{number:02d}.py": "x\n" for number in range(30)}
        task = self.merge("big", files, listed=sorted(files)[:5])
        self.assertEqual(self.check("tests/test_29.py", task).check_kind, "verified")

    def test_git_failing_is_refused_not_guessed(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        self.store.save_project(Project(
            id="p1", name="Foreman", repo_path=str(self.repo / "missing"),
            workflow_id="development", default_branch="main"))
        self.refused("tests/test_x.py", task, "git cannot answer")

    def test_an_unknown_default_branch_is_refused(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        self.store.save_project(Project(
            id="p1", name="Foreman", repo_path=str(self.repo),
            workflow_id="development", default_branch="trunk"))
        self.refused("tests/test_x.py", task, "git cannot answer")

    def test_a_merge_whose_commits_git_no_longer_has_is_refused(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        self.store.save_run(Run(id="run-ghost", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed"))
        self.store.save_event(Event(
            id="evt-merge-ghost", run_id="run-ghost", task_id=task.id, project_id="p1",
            event_type="engine.merge", timestamp=_at(0),
            payload={"sha": "1" * 40, "target_before": "2" * 40}))
        # The real merge still verifies: any merge of the task may.
        self.assertEqual(self.check("tests/test_x.py", task).check_kind, "verified")

    def test_a_null_target_before_cannot_verify_and_offers_a_persons_word(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"}, record_before=False)
        with self.assertRaisesRegex(MutationError, "no default-branch commit before it.*person's word"):
            self.check("tests/test_x.py", task)

    def test_any_merge_of_the_named_task_may_verify(self) -> None:
        task = self.merge("again", {"tests/one.py": "1\n"})
        self.merge("again", {"tests/two.py": "2\n"})
        self.assertEqual(self.check("tests/one.py", task).check_kind, "verified")
        self.assertEqual(self.check("tests/two.py", task).check_kind, "verified")

    def test_a_task_with_no_merge_and_a_missing_path(self) -> None:
        bare = self.task("bare", status="done")
        self.refused("tests/test_x.py", bare, "no recorded merge")
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        self.refused("tests/never.py", task, "does not exist on main")

    def test_it_works_after_the_checking_task_was_deleted(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        key = task.task_key
        self.store.delete_task(task.id)
        done = self.person.record_check_added(self.finding, path="tests/test_x.py", task_key=key)
        self.assertEqual(done.check_task_key, key)

    def test_a_key_reused_by_title_is_another_task(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        self.store.delete_task(task.id)
        again = self.task("checker", status="done")
        self.refused("tests/test_x.py", again, "no recorded merge")

    def test_paths_outside_the_repository_and_half_given_are_refused(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        for path in ("../x.py", "/etc/passwd", "~/x", "", "."):
            with self.subTest(path), self.assertRaises(MutationError):
                self.check(path, task)
        with self.assertRaisesRegex(MutationError, "both a path and the task"):
            self.person.record_check_added(self.finding, path="tests/test_x.py")

    def test_the_cli_verifies_and_says_which_failed(self) -> None:
        task = self.merge("checker", {"tests/test_x.py": "x\n"})
        code, out, err = run_cli(self.db_path, "finding", "check", self.finding.finding_key,
                                 "--path", "tests/nope.py", "--task", task.task_key)
        self.assertEqual(code, 1)
        self.assertIn("does not exist on main", err)
        code, out, err = run_cli(self.db_path, "finding", "check", self.finding.finding_key,
                                 "--path", "tests/test_x.py", "--task", task.task_key)
        self.assertEqual(code, 0, err)
        self.assertIn("verified", out)


def run_cli(db_path: str, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([*argv, "--db", db_path])
    return code, out.getvalue(), err.getvalue()


class CliAndApiTests(EscapeCase):
    def test_escapes_command_lists_open_first_with_what_each_waits_for(self) -> None:
        task = self.merged_task("cli2")
        self.store.mark_review_collected("p1", task.task_key, at=_at(-1), reported=0, sighted=0)
        finding = self.escape(task, missed_by="tests", missing_check="a test")
        code, out, err = run_cli(self.db_path, "finding", "escapes", "p1")
        self.assertEqual(code, 0, err)
        self.assertIn(finding.finding_key, out)
        self.assertIn("waiting for the fix and the check", out)
        self.assertIn("missed by tests", out)
        code, out, _ = run_cli(self.db_path, "finding", "escapes", "p1", "--json")
        self.assertEqual(json.loads(out)["open"], 1)

    def test_a_project_with_no_escapes_says_so_in_one_line(self) -> None:
        code, out, _ = run_cli(self.db_path, "finding", "escapes", "p1")
        self.assertIn("No escapes recorded.", out)
        code, out, _ = run_cli(self.db_path, "outcomes", "p1")
        self.assertEqual(code, 0)
        self.assertEqual([line for line in out.splitlines() if line.startswith("Escapes")],
                         ["Escapes: none recorded"])

    def test_finding_add_takes_the_escape_options(self) -> None:
        task = self.merged_task("cliadd")
        self.store.mark_review_collected("p1", task.task_key, at=_at(-1), reported=0, sighted=0)
        code, out, err = run_cli(
            self.db_path, "finding", "add", "p1", "--title", "Boom", "--severity", "S2",
            "--introduced-by", task.task_key, "--missed-by", "tests", "--missing-check", "a test")
        self.assertEqual(code, 0, err)
        self.assertIn(f"Let in by: {task.task_key}", out)
        self.assertIn("Escape: open, waiting for the fix and the check", out)

    def test_a_checks_words_say_it_is_a_persons_word_everywhere(self) -> None:
        task = self.merged_task("words")
        self.store.mark_review_collected("p1", task.task_key, at=_at(-1), reported=0, sighted=0)
        finding = self.escape(task)
        code, out, err = run_cli(self.db_path, "finding", "check", finding.finding_key,
                                 "--note", "the CI job now runs it")
        self.assertEqual(code, 0, err)
        self.assertIn("a person's word", out)
        code, out, _ = run_cli(self.db_path, "finding", "show", finding.finding_key)
        self.assertIn("a person's word", out)
        code, out, _ = run_cli(self.db_path, "finding", "escapes", "p1")
        self.assertIn("a person's word", out)
        self.assertIn("not verified", out)


class EscapeApiTests(ApiCase, EscapeCase):
    def test_the_routes(self) -> None:
        task = self.merged_task("api")
        made = self.call("POST", "/projects/p1/findings", json={
            "title": "Boom", "severity": "S2", "requested_by": "mario",
            "introduced_by": task.task_key, "missed_by": "tests", "missing_check": "a test"})
        self.assertEqual(made.status_code, 201, made.text)
        key = made.json()["finding"]["finding_key"]
        self.assertTrue(made.json()["finding"]["escape"]["is_escape"])
        log = self.call("GET", "/projects/p1/findings/escapes").json()
        self.assertEqual([row["finding_key"] for row in log["escapes"]], [key])
        self.assertEqual(log["escapes"][0]["waits_for"], ["fix", "check"])
        refused = self.call("POST", f"/projects/p1/findings/{key}/check", json={
            "path": "x.py", "task": task.task_key, "requested_by": "mario"})
        self.assertEqual(refused.status_code, 400, refused.text)
        word = self.call("POST", f"/projects/p1/findings/{key}/check", json={
            "note": "CI setting", "requested_by": "mario"})
        self.assertEqual(word.status_code, 200, word.text)
        self.assertEqual(word.json()["escape"]["check"]["kind"], "person")
        set_ = self.call("POST", f"/projects/p1/findings/{key}/escape", json={
            "missed_by": "review", "requested_by": "mario"}).json()
        self.assertEqual(set_["escape"]["missed_by"], "review")
        self.assertIn("reviews_of_introducing_task", set_)
        cleared = self.call("POST", f"/projects/p1/findings/{key}/check/clear", json={"requested_by": "mario"})
        self.assertIsNone(cleared.json()["escape"]["check"])
        reviews = self.call("GET", f"/projects/p1/findings/reviews/{task.task_key}").json()
        self.assertTrue(reviews["task_exists"])
        outcomes = self.call("GET", "/projects/p1/outcomes").json()
        self.assertEqual(outcomes["escapes"]["total"], 1)
        bad = self.call("POST", f"/projects/p1/findings/{key}/escape", json={"missed_by": "luck", "requested_by": "mario"})
        self.assertEqual(bad.status_code, 400)


class OutcomeNumberTests(EscapeCase):
    def _task(self, task_id: str, builder: str, reviewer: str) -> Task:
        task = self.merged_task(task_id, at=_at(-2))
        self.store.mark_review_collected("p1", task.task_key, at=_at(-1), reported=0, sighted=0)
        self.store.save_event(Event(
            id=f"evt-start-{task_id}", run_id=f"run-{task_id}", task_id=task.id, project_id="p1",
            event_type="workflow.step_started", timestamp=_at(-3), payload={"step": "develop"}))
        for run_id, role, kind in ((f"d-{task_id}", builder, "developer_report"),
                                   (f"r-{task_id}", reviewer, "review_verdict")):
            self.store.save_run(Run(
                id=run_id, task_id=task.id, project_id="p1", role_id=role, workflow_step="x",
                agent_backend="claude_code", status="completed", outcome="done",
                record={"kind": kind, "fields": {"findings": []}}))
        return task

    def test_numbers_by_missed_by_by_role_and_as_a_share_of_merged_tasks(self) -> None:
        a = self._task("na", "developer", "reviewer")
        b = self._task("nb", "developer-2", "reviewer")
        self._task("nc", "developer", "reviewer")  # merged, no escape
        one = self.escape(a, "One", path="1.py", missed_by="tests")
        self.escape(a, "Two", path="2.py", missed_by="review")
        self.escape(b, "Three", path="3.py", missed_by="tests")
        self.escape(b, "Four", path="4.py")  # missed_by not named
        declined = self.escape(a, "Declined", path="5.py", missed_by="criteria")
        duplicate = self.escape(a, "Duplicate", path="6.py", missed_by="person")
        self.person.decline_finding(declined, "not a bug")
        self.person.mark_duplicate(duplicate, one)
        closed_fix = self.person.accept_findings([one]).task
        self.finish(closed_fix, merged=True)
        self.person.record_check_added(one, note="CI")

        numbers = Services(self.store).outcomes.numbers("p1")
        escapes = numbers["escapes"]
        self.assertEqual(numbers["tasks"]["merged"], 3)
        self.assertEqual(escapes["total"], 4)
        self.assertEqual((escapes["open"], escapes["closed"]), (3, 1))
        self.assertEqual(escapes["by_missed_by"], {
            "criteria": 0, "tests": 2, "review": 1, "person": 0, "no_check": 0})
        self.assertEqual(escapes["missed_by_not_named"], 1)
        self.assertEqual(escapes["by_built_role"], {"developer": 2, "developer-2": 2})
        self.assertEqual(escapes["by_reviewed_role"], {"reviewer": 4})
        self.assertEqual(escapes["tasks_with_an_escape"], 2)
        self.assertEqual(escapes["share_of_merged_tasks"], round(2 / 3, 4))
        self.assertEqual(escapes["escapes_per_merged_task"], round(4 / 3, 4))
        self.assertEqual(escapes["undetermined"], 0)

    def test_a_project_without_escapes_has_zeros_and_no_share_without_merges(self) -> None:
        numbers = Services(self.store).outcomes.numbers("p1")["escapes"]
        self.assertEqual((numbers["total"], numbers["open"], numbers["closed"]), (0, 0, 0))
        self.assertIsNone(numbers["share_of_merged_tasks"])

    def test_the_outcomes_command_prints_them(self) -> None:
        a = self._task("oa", "developer", "reviewer")
        self.escape(a, "One", path="1.py", missed_by="tests")
        code, out, err = run_cli(self.db_path, "outcomes", "p1")
        self.assertEqual(code, 0, err)
        self.assertIn("Escapes: 1 (1 open, 0 closed), in 1 of 1 merged tasks (100%)", out)
        self.assertIn("Missed by: tests 1", out)
        self.assertIn("Built by: developer 1", out)
        self.assertIn("Reviewed by: reviewer 1", out)


if __name__ == "__main__":
    unittest.main()
