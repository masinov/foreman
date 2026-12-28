"""Correcting a merged task's recorded merge: ``foreman task correct-merge KEY --merged <commit> --reason ...``.

The commit is checked as a hand merge's is, the correction is an event of its
own naming the person, the earlier record is kept and counts nowhere, and the
task is not reopened
(docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md).
"""

from __future__ import annotations

import asyncio
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import httpx

from foreman.cli import main
from foreman.domain.facts import PERSON_SAID
from foreman.domain.hand_merge import not_before
from foreman.domain.models import Event, Run, Task
from foreman.history.merges import merges_since_reopen
from foreman.mutations import MutationError, Mutations
from foreman.services.task_finish import task_finish
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS
from sign_in_support import signed_in_dashboard_app
from test_hand_merge import BRANCH, HandMergeCase, git

REASON = "The commit recorded was a later one."


class CorrectingCase(HandMergeCase):
    """A task Foreman merged, whose record names a later commit than its merge."""

    def setUp(self) -> None:
        super().setUp()
        self.merged = self.merge_by_hand()
        self.wrong = self.commit("later.md")
        self.store._connection.execute(
            "UPDATE tasks SET status = 'done', blocked_reason = NULL, workflow_current_step = NULL WHERE id = 't1'"
        )
        self.task = self.store.get_task("t1")
        self.store.save_run(
            Run(id="m1", task_id="t1", project_id="p1", role_id="_builtin:merge", workflow_step="merge",
                agent_backend="builtin", status="completed", outcome="success", commit_sha=self.head,
                created_at="2026-12-01T11:00:00Z", started_at="2026-12-01T11:00:00Z")
        )
        self.store.save_event(
            Event(id="ev-merge", run_id="m1", task_id="t1", project_id="p1", event_type="engine.merge",
                  timestamp="2026-12-01T11:00:00Z",
                  payload={"sha": self.wrong, "target": "main", "target_before": self.merged, "branch": BRANCH})
        )

    def commit(self, name: str) -> str:
        (self.repo / name).write_text(f"{name}\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", name)
        return git(self.repo, "rev-parse", "HEAD")

    def records(self) -> list[tuple]:
        return [(m.event_id, m.sha, m.superseded_by) for m in self.store.merge_records("p1", "P-1")]

    def assert_unchanged(self) -> None:
        self.assertEqual(self.records(), [("ev-merge", self.wrong, None)])
        self.assertEqual(self.events("human.merge_corrected"), [])
        self.assertEqual([f for f in self.store.facts("t1") if f.name == "merge.corrected"], [])


class TheCorrection(CorrectingCase):
    def test_it_is_its_own_event_and_the_earlier_record_is_kept(self) -> None:
        before = (self.store.get_task("t1"), self.store.transitions("t1"), self.store.list_runs(task_id="t1"))
        (merge,) = self.events("engine.merge")

        self.person.correct_merge(self.task, self.merged[:9], REASON)

        (event,) = self.events("human.merge_corrected")
        self.assertEqual((event.payload["by"], event.payload["via"], event.payload["reason"]), ("ada", "cli", REASON))
        self.assertEqual((event.payload["sha"], event.payload["target_before"]), (self.merged, self.base))
        self.assertEqual(event.payload["earlier"]["sha"], self.wrong)
        self.assertEqual(event.payload["earlier"]["event_id"], "ev-merge")
        # Kept, and marked as replaced; what stands is the corrected one.
        self.assertCountEqual(
            self.records(), [("ev-merge", self.wrong, event.id), (event.id, self.merged, None)]
        )
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [self.merged])
        self.assertEqual(self.events("engine.merge"), [merge])
        [fact] = [f for f in self.store.facts("t1") if f.name == "merge.corrected"]
        self.assertEqual((fact.level, fact.actor, fact.subject.commit), (PERSON_SAID, "ada", self.merged))
        self.assertEqual((fact.value["reason"], fact.value["earlier"]["sha"]), (REASON, self.wrong))
        # Not reopened: the task, its moves and its runs are as they were.
        self.assertEqual(
            (self.store.get_task("t1"), self.store.transitions("t1"), self.store.list_runs(task_id="t1")), before
        )
        with self.assertRaisesRegex(MutationError, f"is merged \\(as {self.merged[:10]}\\)"):
            self.person.reopen_task(self.store.get_task("t1"))

    def test_every_reader_of_merges_reads_the_corrected_one(self) -> None:
        self.person.correct_merge(self.task, self.merged, REASON)

        self.assertEqual(self.store.task_keys_merged_as("p1", self.wrong), [])
        self.assertEqual(self.store.task_keys_merged_as("p1", self.merged), ["P-1"])
        self.assertEqual([m.sha for m in self.store.merges_since("p1")], [self.merged])
        facts = self.store.finding_task_facts([("p1", "P-1")])
        self.assertEqual(len(facts[("p1", "P-1")].merges), 1)
        self.assertEqual(self.store.count_merged_tasks("p1"), 1)
        # The findings of its review are collected once, at its merge.
        self.assertEqual(self.rows("SELECT merge_event_id FROM review_collections"), [("ev-merge",)])

        finished = task_finish(self.store, self.store.get_task("t1"))
        self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged", None, self.merged))
        self.assertEqual(
            (finished["corrected"]["by"], finished["corrected"]["reason"], finished["corrected"]["earlier_sha"]),
            ("ada", REASON, self.wrong),
        )

    def test_the_commit_it_frees_can_be_the_merge_of_the_task_it_carried(self) -> None:
        backlog = self.store.ensure_backlog("p1", created_at="2026-12-01T08:00:00Z")
        other = self.store.save_task(
            Task(id="b1", sprint_id=backlog.id, project_id="p1", title="Built by hand", status="todo",
                 created_at="2026-12-01T09:00:00Z")
        )
        with self.assertRaisesRegex(MutationError, "is already the recorded merge of P-1"):
            self.person.complete_task(other, "Built by hand.", merged=self.wrong)

        self.person.correct_merge(self.task, self.merged, REASON)
        self.person.complete_task(self.store.get_task("b1"), "Built by hand.", merged=self.wrong)

        self.assertEqual(self.store.task_keys_merged_as("p1", self.wrong), ["P-2"])

    def test_a_correction_is_corrected_and_each_record_kept(self) -> None:
        """The branch moved on and was merged again: the record follows, one correction at a time."""

        self.person.correct_merge(self.task, self.merged, REASON)
        git(self.repo, "checkout", "-q", BRANCH)
        self.commit("more.md")
        git(self.repo, "checkout", "-q", "main")
        again = self.merge_by_hand()

        self.person.correct_merge(self.store.get_task("t1"), again, "The rest of it landed there.")

        self.assertCountEqual([sha for _, sha, _ in self.records()], [self.wrong, self.merged, again])
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [again])
        self.assertEqual(task_finish(self.store, self.store.get_task("t1"))["sha"], again)

    def test_the_record_outlives_the_events_retention_prunes(self) -> None:
        self.person.correct_merge(self.task, self.merged, REASON)

        self.store.prune_old_events(project_id="p1", older_than="2026-12-02T00:00:00Z")
        self.assertEqual(self.events("engine.merge"), [])
        self.assertEqual(task_finish(self.store, self.store.get_task("t1"))["sha"], self.merged)

        self.store.prune_old_events(project_id="p1", older_than="2999-01-01T00:00:00Z")
        self.assertEqual(self.events("human.merge_corrected"), [])
        self.assertCountEqual([sha for _, sha, _ in self.records()], [self.wrong, self.merged])
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [self.merged])
        self.assertIn("merge.corrected", [f.name for f in self.store.facts("t1")])

    def test_a_merge_made_by_hand_stays_the_persons_who_made_it(self) -> None:
        backlog = self.store.ensure_backlog("p1", created_at="2026-12-01T08:00:00Z")
        item = self.store.save_task(
            Task(id="b1", sprint_id=backlog.id, project_id="p1", title="Built by hand", status="todo",
                 created_at="2026-12-01T09:00:00Z")
        )
        right, typo = self.commit("one.md"), self.commit("two.md")
        self.person.complete_task(item, "Built by hand.", merged=typo)
        with self.assertRaisesRegex(MutationError, "foreman task correct-merge P-2"):
            self.person.complete_task(self.store.get_task("b1"), "Again.", merged=right)

        with self.assertRaisesRegex(MutationError, "Name the commit by its id"):
            self.person.correct_merge(self.store.get_task("b1"), "main", REASON)
        with self.assertRaisesRegex(MutationError, "is already the recorded merge of P-1"):
            self.person.correct_merge(self.store.get_task("b1"), self.wrong, REASON)
        bob = Mutations(self.store, via="cli", actor="bob", role="human")
        bob.correct_merge(self.store.get_task("b1"), right, REASON)

        self.store._connection.execute("DELETE FROM events WHERE task_id = 'b1' AND event_type = 'human.task_completed'")
        finished = task_finish(self.store, self.store.get_task("b1"))
        self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged_by_hand", "ada", right))
        self.assertEqual(finished["corrected"]["by"], "bob")
        # Its merge's event pruned, the correction still says who merged.
        self.store._connection.execute("DELETE FROM events WHERE task_id = 'b1' AND event_type = 'engine.merge'")
        finished = task_finish(self.store, self.store.get_task("b1"))
        self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged_by_hand", "ada", right))


class RecordedAfterAReopening(HandMergeCase):
    """A merge made before the task was reopened, and recorded after: its commit is older than the reopening."""

    def reopened(self, close: str) -> None:
        if close == "cancel":
            self.person.cancel_task(self.task)
        else:
            self.person.complete_task(self.task, "Finished elsewhere.")
        self.person.reopen_task(self.store.get_task("t1"))

    def older_merges(self) -> tuple[str, str]:
        """The branch merged, moved on and merged again, both long before now: the first and the second."""

        with mock.patch.dict("os.environ", {"GIT_COMMITTER_DATE": "2026-12-01T12:00:00Z"}):
            first = self.merge_by_hand()
        git(self.repo, "checkout", "-q", BRANCH)
        (self.repo / "more.md").write_text("more\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "more")
        git(self.repo, "checkout", "-q", "main")
        with mock.patch.dict("os.environ", {"GIT_COMMITTER_DATE": "2026-12-01T13:00:00Z"}):
            second = self.merge_by_hand()
        # The wrong record is made while the branch still ends where the first merge took it.
        git(self.repo, "branch", "-f", BRANCH, self.head)
        return first, second

    def test_it_is_the_tasks_merge_recorded_once_and_corrected(self) -> None:
        for close in ("cancel", "complete"):
            with self.subTest(close=close):
                if close == "complete":
                    self.setUp()
                wrong, right = self.older_merges()
                new_head = git(self.repo, "rev-parse", f"{right}^2")
                self.reopened(close)
                self.person.complete_task(self.store.get_task("t1"), "Merged by hand.", merged=wrong)

                (merge,), (reopening,) = self.events("engine.merge"), self.events("human.task_reopened")
                self.assertFalse(not_before(merge.timestamp, reopening.timestamp))
                finished = task_finish(self.store, self.store.get_task("t1"))
                self.assertEqual((finished["how"], finished["sha"]), ("merged_by_hand", wrong))
                git(self.repo, "branch", "-f", BRANCH, new_head)
                with self.assertRaisesRegex(MutationError, "already recorded"):
                    self.person.complete_task(self.store.get_task("t1"), "Again.", merged=right)

                self.person.correct_merge(self.store.get_task("t1"), right, REASON)

                self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [right])
                self.assertEqual([m.sha for m in self.store.merge_records("p1", "P-1")], [wrong, right])
                finished = task_finish(self.store, self.store.get_task("t1"))
                self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged_by_hand", "ada", right))
                self.assertEqual(finished["corrected"]["earlier_sha"], wrong)

    def test_the_merge_recorded_last_is_read_not_the_one_with_the_latest_commit(self) -> None:
        """As tasks reopened and merged again before FOR-266 are: a merge, a reopening, an older commit recorded."""

        wrong, right = self.older_merges()
        self.reopened("complete")
        (reopening,) = self.events("human.task_reopened")
        # Foreman's merge, after the hand merge's commit and before the reopening.
        self.store.save_event(
            Event(id="ev-first", run_id="rv1", task_id="t1", project_id="p1", event_type="engine.merge",
                  timestamp="2026-12-02T00:00:00Z", payload={"sha": self.base, "target": "main"})
        )
        self.assertTrue(not_before(reopening.timestamp, "2026-12-02T00:00:00Z"))
        with self.assertRaisesRegex(MutationError, "is todo"):
            self.person.correct_merge(self.store.get_task("t1"), right, REASON)
        self.person.complete_task(self.store.get_task("t1"), "Merged by hand.", merged=wrong)
        self.assertEqual(self.store.last_recorded_merge("t1").payload["sha"], wrong)
        self.assertEqual(task_finish(self.store, self.store.get_task("t1"))["sha"], wrong)
        git(self.repo, "branch", "-f", BRANCH, git(self.repo, "rev-parse", f"{right}^2"))

        self.person.correct_merge(self.store.get_task("t1"), right, REASON)

        # The merge from before the reopening was the task's too, and stands as it did.
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [self.base, right])

    def test_a_merge_from_before_the_reopening_is_not_the_one_to_correct(self) -> None:
        wrong, right = self.older_merges()
        self.reopened("complete")
        self.store.save_event(
            Event(id="ev-first", run_id="rv1", task_id="t1", project_id="p1", event_type="engine.merge",
                  timestamp="2026-12-02T00:00:00Z", payload={"sha": self.base, "target": "main"})
        )
        self.person.complete_task(self.store.get_task("t1"), "Finished elsewhere.")
        with self.assertRaisesRegex(MutationError, "is from before it was reopened"):
            self.person.correct_merge(self.store.get_task("t1"), wrong, REASON)
        # What the refusal advises works.
        self.person.complete_task(self.store.get_task("t1"), "Merged by hand.", merged=wrong)
        self.assertEqual(task_finish(self.store, self.store.get_task("t1"))["sha"], wrong)

    def recorded_and_pruned(self) -> tuple[str, str]:
        """The finding: the wrong merge recorded after a reopening, its event pruned and the reopening's kept."""

        wrong, right = self.older_merges()
        self.reopened("complete")
        self.person.complete_task(self.store.get_task("t1"), "Merged by hand.", merged=wrong)
        self.store.prune_old_events(project_id="p1", older_than="2026-12-02T00:00:00Z")
        self.assertEqual(self.events("engine.merge"), [])
        self.assertEqual(len(self.events("human.task_reopened")), 1)
        git(self.repo, "branch", "-f", BRANCH, git(self.repo, "rev-parse", f"{right}^2"))
        return wrong, right

    def test_it_is_still_the_tasks_merge_after_retention_pruned_its_event(self) -> None:
        wrong, right = self.recorded_and_pruned()
        finished = task_finish(self.store, self.store.get_task("t1"))
        self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged_by_hand", "ada", wrong))
        with self.assertRaisesRegex(MutationError, f"already recorded \\(by hand as {wrong[:10]}\\)"):
            self.person.complete_task(self.store.get_task("t1"), "Again.", merged=right)
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [wrong])

    def test_it_is_corrected_after_retention_pruned_its_event(self) -> None:
        wrong, right = self.recorded_and_pruned()

        self.person.correct_merge(self.store.get_task("t1"), right, REASON)

        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [right])
        self.assertCountEqual([m.sha for m in self.store.merge_records("p1", "P-1")], [wrong, right])
        (event,) = self.events("human.merge_corrected")
        self.assertEqual((event.payload["earlier"]["sha"], event.payload["earlier"]["by"]), (wrong, "ada"))
        # And with every event gone, the correction's and the reopening's too.
        self.store.prune_old_events(project_id="p1", older_than="2999-01-01T00:00:00Z")
        finished = task_finish(self.store, self.store.get_task("t1"))
        self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged_by_hand", "ada", right))
        self.assertEqual((finished["corrected"]["by"], finished["corrected"]["earlier_sha"]), ("ada", wrong))

    def test_two_records_the_old_gap_left_standing_are_both_replaced(self) -> None:
        """Before FOR-370 the refused correction's advice recorded a second merge beside the wrong one."""

        wrong, right = self.recorded_and_pruned()
        self.store.save_event(
            Event(id="ev-second", run_id="rv1", task_id="t1", project_id="p1", event_type="engine.merge",
                  timestamp="2026-12-01T13:00:00Z",
                  payload={"sha": right, "target": "main", "by_hand": True, "by": "ada",
                           "recorded_at": "2999-01-01T00:00:00Z"})
        )
        self.assertCountEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [wrong, right])

        self.person.correct_merge(self.store.get_task("t1"), right, REASON)

        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [right])
        (event,) = self.events("human.merge_corrected")
        self.assertEqual(event.payload["earlier"]["sha"], wrong)
        self.assertEqual([m["event_id"] for m in event.payload["earlier"]["also_replaced"]], ["ev-second"])

    def test_a_merge_before_the_reopening_stays_so_once_the_reopenings_event_is_pruned(self) -> None:
        wrong, right = self.older_merges()
        self.reopened("complete")
        self.store.save_event(
            Event(id="ev-first", run_id="rv1", task_id="t1", project_id="p1", event_type="engine.merge",
                  timestamp="2026-12-02T00:00:00Z", payload={"sha": self.base, "target": "main"})
        )
        self.person.complete_task(self.store.get_task("t1"), "Finished elsewhere.")
        self.store.prune_old_events(project_id="p1", older_than="2999-01-01T00:00:00Z")

        with self.assertRaisesRegex(MutationError, "is from before it was reopened"):
            self.person.correct_merge(self.store.get_task("t1"), wrong, REASON)
        self.assertEqual(task_finish(self.store, self.store.get_task("t1")), None)
        # What the refusal advises works, and the earlier life's merge stands.
        self.person.complete_task(self.store.get_task("t1"), "Merged by hand.", merged=wrong)
        self.assertCountEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [self.base, wrong])

    def test_a_merge_recorded_meanwhile_is_not_recorded_twice(self) -> None:
        """Another person records the done task's merge between this one's check and its write."""

        sha = self.merge_by_hand()
        self.person.complete_task(self.task, "Finished elsewhere.")
        check = Mutations._check_hand_merge
        other = Mutations(self.store, via="dashboard", actor="bob", role="human")

        def slow(mutations, task, project, commit):  # type: ignore[no-untyped-def]
            found = check(mutations, task, project, commit)
            if mutations is self.person:
                other.complete_task(self.store.get_task("t1"), "First.", merged=sha)
            return found

        with mock.patch.object(Mutations, "_check_hand_merge", slow):
            with self.assertRaisesRegex(MutationError, "already recorded"):
                self.person.complete_task(self.store.get_task("t1"), "Second.", merged=sha)
        self.assertEqual(len(self.store.task_merges("p1", "P-1")), 1)

    def test_the_migration_says_when_each_merge_on_record_was_recorded(self) -> None:
        """Rows from before migration 84, their events kept, pruned, and pruned with their runs."""

        [script] = [sql for version, _, sql in POSTGRES_MIGRATIONS if version == 84]
        for pruned in ("nothing", "event", "event and run", "every event"):
            with self.subTest(pruned=pruned):
                self.setUp()
                wrong, right = self.older_merges()
                self.reopened("complete")
                self.person.complete_task(self.store.get_task("t1"), "Merged by hand.", merged=wrong)
                git(self.repo, "branch", "-f", BRANCH, git(self.repo, "rev-parse", f"{right}^2"))
                if pruned == "event and run":
                    self.store._connection.execute("DELETE FROM review_collections")
                    self.store.prune_old_runs(project_id="p1", older_than="2026-12-02T00:00:00Z")
                    self.assertEqual([r.id for r in self.store.list_runs(task_id="t1") if r.role_id == "_builtin:merge"], [])
                if pruned == "every event":
                    self.person.correct_merge(self.store.get_task("t1"), right, REASON)
                if pruned != "nothing":
                    cut = "2999-01-01T00:00:00Z" if pruned == "every event" else "2026-12-02T00:00:00Z"
                    self.store.prune_old_events(project_id="p1", older_than=cut)
                before = [m.recorded_at for m in self.store.merge_records("p1", "P-1")]
                self.store._connection.execute("ALTER TABLE task_merges DROP COLUMN recorded_at")
                self.store._connection.executescript(script)

                after = [m.recorded_at for m in self.store.merge_records("p1", "P-1")]
                if pruned != "event and run":
                    self.assertEqual(after, before)
                self.assertEqual(len(merges_since_reopen(self.store, self.store.get_task("t1"))), 1)
                target = wrong if pruned == "every event" else right
                if pruned == "every event":
                    git(self.repo, "branch", "-f", BRANCH, self.head)
                self.person.correct_merge(self.store.get_task("t1"), target, REASON)
                self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [target])


class TheRefusals(CorrectingCase):
    def refused(self, why: str, commit: str, *, by: Mutations | None = None, reason: str = REASON) -> None:
        with self.assertRaisesRegex(MutationError, why):
            (by or self.person).correct_merge(self.store.get_task("t1"), commit, reason)
        self.assert_unchanged()

    def test_the_checks_of_a_hand_merge(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        off = self.commit("off.md")
        git(self.repo, "checkout", "-q", "main")
        later = self.commit("even-later.md")

        self.refused("is not in the repository", "0123456789abcdef")
        self.refused("is not on main", off)
        self.refused("does not contain the head of branch", self.base)
        self.refused("is not the merge of branch", later)

    def test_a_branch_that_is_gone_is_judged_by_its_last_recorded_commit(self) -> None:
        git(self.repo, "branch", "-D", BRANCH)

        self.refused("does not contain the head of branch", self.base)
        self.person.correct_merge(self.store.get_task("t1"), self.merged, REASON)
        self.assertEqual([m.sha for m in self.store.task_merges("p1", "P-1")], [self.merged])

    def test_no_reason_and_nobody_a_person(self) -> None:
        self.refused("a reason is required", self.merged, reason="  ")
        for other in (
            Mutations(self.store, via="engine", actor="engine", role="_builtin:merge"),
            Mutations(self.store, via="cli", actor="agent:developer", role="developer"),
            Mutations(self.store, via="dashboard", actor="ada", role="human", proposal_id="prop-1"),
            Mutations(self.store, via="api", actor="ada", role="human", decides_gates=False),
        ):
            self.refused("Only a person may correct", self.merged, by=other)

    def test_the_commit_already_recorded(self) -> None:
        self.person.correct_merge(self.task, self.merged, REASON)
        with self.assertRaisesRegex(MutationError, "there is nothing to correct"):
            self.person.correct_merge(self.store.get_task("t1"), self.merged, REASON)
        self.assertEqual(len(self.events("human.merge_corrected")), 1)

    def test_a_task_that_is_not_finished_or_never_merged(self) -> None:
        self.store._connection.execute("UPDATE tasks SET status = 'blocked' WHERE id = 't1'")
        self.refused("is blocked; the recorded merge is corrected once", self.merged)
        plain = self.store.save_task(
            Task(id="t2", sprint_id="s1", project_id="p1", title="Closed", status="done",
                 created_at="2026-12-01T09:00:00Z")
        )
        with self.assertRaisesRegex(MutationError, "has no recorded merge to correct.*foreman task done P-2 --merged"):
            self.person.correct_merge(plain, self.merged, REASON)

    def test_a_correction_made_meanwhile_is_not_written_over(self) -> None:
        """The other commits between this one's read of the record and its write."""

        check = Mutations._check_hand_merge
        other = Mutations(self.store, via="dashboard", actor="bob", role="human")

        def slow(mutations, task, project, commit):  # type: ignore[no-untyped-def]
            found = check(mutations, task, project, commit)
            if mutations is self.person:
                other.correct_merge(self.store.get_task("t1"), self.merged, "First.")
            return found

        with mock.patch.object(Mutations, "_check_hand_merge", slow):
            with self.assertRaisesRegex(MutationError, "was corrected since it was read"):
                self.person.correct_merge(self.task, self.merged, REASON)

        (event,) = self.events("human.merge_corrected")
        self.assertEqual(event.payload["by"], "bob")
        self.assertEqual(len(self.records()), 2)


class TheSurfaces(CorrectingCase):
    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch(
            "foreman.cli.acting.default_command_requester", return_value="ada"
        ):
            code = main([*args, "--db", self.store.location])
        return code, out.getvalue(), err.getvalue()

    def request(self, method: str, url: str, body: dict | None = None) -> httpx.Response:
        async def send() -> httpx.Response:
            app = signed_in_dashboard_app(self.store.location)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.request(method, url, json=body)

        return asyncio.run(send())

    def test_the_command_corrects_it_and_task_show_says_so(self) -> None:
        code, _, err = self.run_cli("task", "correct-merge", "P-1", "--merged", self.base, "--reason", REASON)
        self.assertEqual(code, 1)
        self.assertIn("does not contain the head", err)
        self.assert_unchanged()

        code, out, err = self.run_cli("task", "correct-merge", "P-1", "--merged", self.merged, "--reason", REASON)

        self.assertEqual(code, 0, err)
        self.assertIn(f"Merge: {self.merged} into main", out)
        self.assertIn(f"Earlier record, kept: {self.wrong}", out)
        self.assertIn("By: ada", out)
        self.assertIn("Status: done", out)
        _, shown, _ = self.run_cli("task", "show", "P-1")
        self.assertIn(f"Finished: merged as {self.merged[:10]}", shown)
        self.assertIn(f"recorded as {self.wrong[:10]} until ada corrected it", shown)
        code, timeline, err = self.run_cli("task", "timeline", "P-1")
        self.assertEqual(code, 0, err)
        self.assertIn("merge.corrected", timeline)

    def test_the_route_corrects_it_naming_the_person_signed_in(self) -> None:
        url = "/api/v1/tasks/t1/correct-merge"
        refused = self.request("POST", url, {"merged": self.base, "reason": REASON})
        self.assertEqual(refused.status_code, 400, refused.text)
        self.assertIn("does not contain the head", refused.json()["error"])
        self.assertEqual(self.request("POST", url, {"merged": self.merged, "reason": " "}).status_code, 400)
        self.assert_unchanged()

        done = self.request("POST", url, {"merged": self.merged, "reason": REASON})

        self.assertEqual(done.status_code, 200, done.text)
        payload = done.json()
        self.assertEqual((payload["status"], payload["correction"]["sha"]), ("done", self.merged))
        self.assertEqual(payload["finished"]["corrected"]["earlier_sha"], self.wrong)
        (event,) = self.events("human.merge_corrected")
        # The record keeps who it was by their id; the page names them.
        self.assertTrue(event.payload["by"].startswith("person:"), json.dumps(event.payload))
        activity = self.request("GET", "/api/v1/sprints/s1/activity").json()["items"]
        corrected = [item for item in activity if item["outcome"] == "merge corrected"]
        self.assertEqual(
            [(item["actor"], item["who"], item["outcome_detail"]) for item in corrected],
            [("tester", "user", REASON)],
        )


if __name__ == "__main__":
    unittest.main()
