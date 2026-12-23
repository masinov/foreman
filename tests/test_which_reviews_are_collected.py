"""Which reviews' findings are collected at a task's merge (ADR-0045 section 2).

For each review step: the last approving verdict that Foreman accepted, from
before the merge, with the commit that review read. Nothing asks whether the
work changed afterwards.
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from foreman.cli.findings import _detail_lines
from foreman.domain.findings import collectable_verdicts
from foreman.domain.models import Task
from foreman.services.findings import read_finding

from review_collecting_support import (
    EngineCase,
    StoreCase,
    completed,
    message,
    verdict_run,
    work_run,
)
from engine_support import DEV_REPORT
from foreman.engine.review_findings import ReviewFindings


def at(day: int, hour: int = 0) -> str:
    return f"2026-11-{day:02d}T{hour:02d}:00:00Z"


class WhichRunsAreChosen(unittest.TestCase):
    """The rule, over a task's runs."""

    task = Task(id="t", sprint_id="s", project_id="p", title="T", created_at=at(1))
    MERGED = at(20)

    def chosen(self, runs) -> list[str]:
        return [r.id for r in collectable_verdicts(runs, merged_at=self.MERGED, task_created_at=self.task.created_at)]

    def review(self, run_id, day, step="review", outcome="approve", role="code_reviewer", **fields):
        return verdict_run(self.task, run_id, role, step, at(day), run_id, outcome=outcome, **fields)

    def test_the_last_approval_of_each_step_stands_whatever_came_after_it(self) -> None:
        runs = [
            self.review("rev1", 2),
            work_run(self.task, "dev2", "developer", "develop", at(3)),
            self.review("rev2", 4),
            work_run(self.task, "doc", "writer", "document", at(5)),
            self.review("docs", 6, step="docs_review", role="docs_reviewer"),
            self.review("denied", 7, outcome="deny"),
            self.review("steered", 8, outcome="steer"),
            self.review("escalated", 9, outcome="escalate"),
        ]
        self.assertEqual(self.chosen(runs), ["rev2", "docs"])

    def test_a_verdict_foreman_refused_never_counts_and_replaces_nothing(self) -> None:
        runs = [self.review("accepted", 2), self.review("refused", 3, verdict_refused=True)]
        self.assertEqual(self.chosen(runs), ["accepted"])
        self.assertEqual(self.chosen([self.review("refused", 3, verdict_refused=True)]), [])

    def test_a_verdict_that_is_not_one_is_left_out(self) -> None:
        failed = self.review("failed", 3)
        failed.status, failed.outcome = "failed", "error"
        no_record = self.review("silent", 4)
        no_record.record = None
        self.assertEqual(self.chosen([self.review("ok", 2), failed, no_record]), ["ok"])

    def test_only_runs_from_the_tasks_life_before_its_merge_count(self) -> None:
        runs = [self.review("before-the-task", 1, step="other"),
                self.review("kept", 2), self.review("after", 25)]
        runs[0].created_at = "2026-10-01T00:00:00Z"
        self.assertEqual(self.chosen(runs), ["kept"])


class VerdictsSavedBeforeCountAsAccepted(StoreCase):
    def test_a_run_saved_without_the_column_is_accepted(self) -> None:
        task = self.merged()
        self.store._connection.execute("UPDATE runs SET verdict_refused = FALSE WHERE id = 'rv1'")
        run = self.store.get_run("rv1")
        self.assertFalse(run.verdict_refused)
        self.assertEqual([r.id for r in collectable_verdicts(
            self.store.list_runs(task_id=task.id), merged_at=at(20))], ["rv1"])

    def test_the_flag_is_saved_with_the_run(self) -> None:
        self.merged()
        run = self.store.get_run("rv1")
        run.verdict_refused = True
        self.store.save_run(run)
        self.assertTrue(self.store.get_run("rv1").verdict_refused)
        self.collector.collect_waiting(self.project)
        self.assertEqual(self.store.list_findings("p1"), [])


TIERED_WITH_MORE_STAGES = """
[workflow]
id = "later_stage"
name = "Code, then documents"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"
[[steps]]
id = "test"
role = "_builtin:run_tests"
[[steps]]
id = "code_review"
role = "code_reviewer"
[[steps]]
id = "document"
role = "developer"
[[steps]]
id = "docs_review"
role = "security_reviewer"
[[steps]]
id = "merge"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]
[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
[[transitions]]
from = "test"
trigger = "completion:success"
to = "code_review"
[[transitions]]
from = "test"
trigger = "completion:failure"
to = "develop"
carry_output = true
[[transitions]]
from = "code_review"
trigger = "completion:approve"
to = "document"
[[transitions]]
from = "code_review"
trigger = "completion:deny"
to = "develop"
carry_output = true
[[transitions]]
from = "document"
trigger = "completion:done"
to = "docs_review"
[[transitions]]
from = "docs_review"
trigger = "completion:approve"
to = "merge"
[[transitions]]
from = "docs_review"
trigger = "completion:deny"
to = "document"
carry_output = true
[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"
[[transitions]]
from = "merge"
trigger = "completion:updated"
to = "test"
[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "develop"
carry_output = true
[[transitions]]
from = "merge"
trigger = "completion:failure"
to = "develop"
carry_output = true

[fallback]
action = "block"
message = "Unhandled workflow outcome. Requires human review."
"""


def overruled_review(role: str) -> str:
    """A workflow whose review, whatever it decides, goes on to a person's gate."""

    return f"""
[workflow]
id = "overruled"
name = "A review that does not stop the merge"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"
[[steps]]
id = "test"
role = "_builtin:run_tests"
[[steps]]
id = "review"
role = "{role}"
[[steps]]
id = "merge_approval"
role = "_builtin:human_gate"
policy = "merge_approval"
[[steps]]
id = "merge"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]
[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
[[transitions]]
from = "test"
trigger = "completion:success"
to = "review"
[[transitions]]
from = "test"
trigger = "completion:failure"
to = "develop"
carry_output = true
[[transitions]]
from = "review"
trigger = "completion:approve"
to = "merge_approval"
[[transitions]]
from = "review"
trigger = "completion:deny"
to = "merge_approval"
[[transitions]]
from = "review"
trigger = "completion:steer"
to = "merge_approval"
[[transitions]]
from = "review"
trigger = "completion:escalate"
to = "merge_approval"
[[transitions]]
from = "merge_approval"
trigger = "completion:approve"
to = "merge"
[[transitions]]
from = "merge_approval"
trigger = "completion:deny"
to = "develop"
carry_output = true
[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"
[[transitions]]
from = "merge"
trigger = "completion:updated"
to = "test"
[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "develop"
carry_output = true
[[transitions]]
from = "merge"
trigger = "completion:failure"
to = "develop"
carry_output = true

[fallback]
action = "block"
message = "Unhandled workflow outcome. Requires human review."
"""


class WhichReviewsAreCollectedThroughTheEngine(EngineCase):
    def test_a_project_reviewer_that_returns_no_record_drops_no_other_review(self) -> None:
        """A project's own copy of a reviewer from before records approves with no record."""

        self.seed("development_secure")
        roles = dict(self.roles)
        shipped = roles["security_reviewer"]
        roles["security_reviewer"] = replace(shipped, completion=replace(shipped.completion, record=None))
        self.orchestrator({
            1: self.developer(),
            2: self.reviewer([("S3", "Code: a slow query")]),
            3: lambda config: (message("Looks safe.\nAPPROVE"), completed("sec")),
        }, roles).run_project(self.project.id)
        self.assertEqual(self.store.get_task("task-1").status, "done")
        self.assertEqual(self.collected(), {"Code: a slow query": self.commit_of("code_review")})

    def test_work_redone_after_the_frontier_reviewers_approval_is_collected_with_what_each_read(self) -> None:
        """development_tiered: triage escalates, the frontier reviewer approves, the merge conflicts,
        the work is redone and triage approves the new commit by itself."""

        self.seed("development_tiered", merge_approval="human")

        def resolve(config):
            tree = Path(config.working_dir)
            import subprocess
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
        found = self.collected()
        self.assertEqual(sorted(found), ["Round one: about code that was redone", "Round two: about what landed"])
        self.assertEqual(found["Round one: about code that was redone"], self.commit_of("review", "approve"))
        self.assertEqual(found["Round two: about what landed"], self.commit_of("triage", "approve"))
        self.assertNotEqual(*found.values(), "two commits were read")

    def test_commits_by_a_person_after_an_approval_do_not_drop_it(self) -> None:
        self.seed("development_tiered", merge_approval="human")
        orchestrator = self.orchestrator({
            1: self.developer(),
            2: self.reviewer([], "ESCALATE: unsure"),
            3: self.reviewer([("S3", "About the code a person then rewrote")]),
            4: self.reviewer([("S4", "About what landed")]),
        })
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="approve", defer=True)
        tree = Path(self.store.get_task("task-1").worktree_path)
        self.write_text(tree / "docs" / "notes.md", "rewritten by hand\n")
        self.commit_all(tree, "docs: rewritten by hand")
        orchestrator.run_project(self.project.id)
        moved = self.events("engine.merge_retest")
        self.assertEqual([e.payload["reason"] for e in moved], ["moved_after_approval"])
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        found = self.collected()
        self.assertEqual(found, {
            "About the code a person then rewrote": self.commit_of("review", "approve"),
            "About what landed": self.commit_of("triage", "approve"),
        })
        self.assertNotEqual(found["About what landed"], found["About the code a person then rewrote"])

    def test_a_workflow_with_a_later_stage_collects_every_stages_review(self) -> None:
        self.seed(workflow_toml=TIERED_WITH_MORE_STAGES)

        def document(config):
            tree = Path(config.working_dir)
            self.write_text(tree / "docs" / "guide.md", "documented\n")
            self.commit_all(tree, "docs: guide")
            return (message("Documented.\n" + DEV_REPORT + "\nTASK_COMPLETE"), completed("doc"))

        self.orchestrator({
            1: self.developer(),
            2: self.reviewer([("S3", "The code: a slow query")]),
            3: document,
            4: self.reviewer([("S4", "The docs: a typo")]),
        }).run_project(self.project.id)
        self.assertEqual(self.store.get_task("task-1").status, "done")
        found = self.collected()
        self.assertEqual(found, {
            "The code: a slow query": self.commit_of("code_review"),
            "The docs: a typo": self.commit_of("docs_review"),
        })
        self.assertNotEqual(*found.values())

    def test_several_rounds_of_one_step_collect_the_last_approval(self) -> None:
        self.seed("development", merge_approval="human")
        orchestrator = self.orchestrator({
            1: self.developer("one\n"),
            2: self.reviewer([("S3", "Round one")]),
            3: self.developer("two\n"),
            4: self.reviewer([("S2", "Round two blocks")], "DENY: it does not work"),
            5: self.developer("three\n"),
            6: self.reviewer([("S4", "Round three")]),
        })
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="deny", note="Redo it.")
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        self.assertEqual(self.collected(), {"Round three": self.commit_of("review", "approve", nth=1)})

    def overruled(self, role: str, decision: str) -> None:
        self.seed(workflow_toml=overruled_review(role), merge_approval="human")
        orchestrator = self.orchestrator({
            1: self.developer("one\n"),
            2: self.reviewer([("S3", "From the approval")]),
            3: self.developer("two\n"),
            4: self.reviewer([("S2", "Blocking, in the verdict that overruled"), ("S3", "Small, beside it")], decision),
        })
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="deny", note="Again.")
        orchestrator.run_project(self.project.id)
        orchestrator.resume_human_gate("task-1", outcome="approve")
        self.assertEqual(self.store.get_task("task-1").status, "done")
        decisions = [r.outcome for r in self.store.list_runs(task_id="task-1") if r.workflow_step == "review"]
        self.assertEqual(decisions[0], "approve")
        self.assertNotEqual(decisions[-1], "approve", decisions)
        self.assertEqual(self.collected(), {"From the approval": self.commit_of("review", "approve")})

    def test_an_approval_followed_by_a_deny_is_collected_and_the_denys_findings_are_not(self) -> None:
        self.overruled("code_reviewer", "DENY: a criterion is not met")

    def test_an_approval_followed_by_a_steer_is_collected_and_the_steers_findings_are_not(self) -> None:
        self.overruled("frontier_reviewer", "STEER: take another way")

    def test_an_approval_followed_by_an_escalation_is_collected(self) -> None:
        self.overruled("triage_reviewer", "ESCALATE: unsure")


class AVerdictForemanRefusedThroughTheEngine(EngineCase):
    """development_tiered: triage approves a cut diff it did not read, Foreman asks again."""

    def refused_then_escalated(self):
        self.seed("development_tiered", review_diff_max_chars=200)
        with mock.patch.object(ReviewFindings, "collect", lambda self_, project, task_key: None):
            self.orchestrator({
                1: self.developer("a long line of the change\n" * 200),
                2: self.reviewer([("S3", "From the approval Foreman refused")]),
                3: self.reviewer([], "ESCALATE: the diff is cut"),
                4: self.reviewer([("S4", "From the review that stands")], reads=True),
            }).run_project(self.project.id)
        self.assertEqual(self.store.get_task("task-1").status, "done")
        triage = [(r.outcome, r.verdict_refused) for r in self.store.list_runs(task_id="task-1")
                  if r.workflow_step == "triage"]
        self.assertEqual(triage, [("approve", True), ("escalate", False)])
        self.assertEqual(self.collected(), {}, "nothing was collected yet")

    def test_before_its_events_are_pruned(self) -> None:
        self.refused_then_escalated()
        self.orchestrator({}).run_project(self.project.id)
        self.assertEqual(self.collected(), {"From the review that stands": self.commit_of("review", "approve")})

    def test_after_its_events_are_pruned(self) -> None:
        self.refused_then_escalated()
        self.store.prune_old_events(project_id=self.project.id, older_than="2999-01-01T00:00:00Z")
        self.assertEqual([e for e in self.store.list_events(task_id="task-1")
                          if e.event_type == "engine.output_contract_retry"], [])
        self.orchestrator({}).run_project(self.project.id)
        self.assertEqual(self.collected(), {"From the review that stands": self.commit_of("review", "approve")})

    def test_a_refused_approval_does_not_replace_an_accepted_one_of_its_step(self) -> None:
        """Accepted, then (after the work is sent back) an approval of a cut diff, unread: only the first counts."""

        self.seed("development_tiered", review_diff_max_chars=900, merge_approval="human")
        with mock.patch.object(ReviewFindings, "collect", lambda self_, project, task_key: None):
            orchestrator = self.orchestrator({
                1: self.developer("short\n"),
                2: self.reviewer([("S3", "From the accepted approval")]),
                3: self.developer("a long line of the change\n" * 200),
                4: self.reviewer([("S3", "From the refused approval")]),
                5: self.reviewer([], "ESCALATE: the diff is cut"),
                6: self.reviewer([("S4", "From the frontier")], reads=True),
            })
            orchestrator.run_project(self.project.id)
            orchestrator.resume_human_gate("task-1", outcome="deny", note="Longer.")
            orchestrator.run_project(self.project.id)
            orchestrator.resume_human_gate("task-1", outcome="approve")
        triage = [(r.outcome, r.verdict_refused) for r in self.store.list_runs(task_id="task-1")
                  if r.workflow_step == "triage"]
        self.assertEqual(triage, [("approve", False), ("approve", True), ("escalate", False)])
        self.orchestrator({}).run_project(self.project.id)
        self.assertEqual(sorted(self.collected()), ["From the accepted approval", "From the frontier"])


class AReviewedCommitIsNamedAsSuch(EngineCase):
    def test_finding_show_and_the_api_name_the_commit_that_was_reviewed(self) -> None:
        self.seed()
        self.orchestrator({1: self.developer(), 2: self.reviewer([("S3", "Kept")])}).run_project(self.project.id)
        finding = self.store.list_findings(self.project.id)[0]
        commit = self.commit_of("review")
        shown = read_finding(self.store, finding)
        self.assertEqual(shown["found_at"]["reviewed_commit"], commit)
        text = "\n".join(_detail_lines(shown))
        self.assertIn(f"Reviewed commit: {commit}", text)
        self.assertNotIn("Found at commit", text)


if __name__ == "__main__":
    unittest.main()
