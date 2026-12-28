"""A task merged by hand: ``foreman task done KEY --merged <commit> --reason ...``.

The merge is checked against the repository (on the default branch, holding
the task branch's head) and recorded as the task's merge the way the merge
step records one, so ``task_merges`` and the review collecting have its row
on either engine; the person is named on the merge and on the approval at the
merge gate (docs/adr/new-a-hand-merge-is-the-tasks-merge.md).
"""

from __future__ import annotations

import asyncio
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import httpx

from foreman.cli import main
from foreman.domain.hand_merge import not_before
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.domain.outcome_numbers import outcome_numbers
from foreman.mutations import MutationError, Mutations
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app

BRANCH = "feat/report"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(f"git {args} failed: {done.stderr}")
    return done.stdout.strip()


class HandMergeCase(unittest.TestCase):
    """A repository whose task branch has one commit, and a task at the merge gate."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "checkout", "-q", "-b", "main")
        (self.repo / "README.md").write_text("start\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "start")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "-b", BRANCH)
        (self.repo / "report.md").write_text("the report\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "the report")
        self.head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        self.store = ForemanStore(self.new_database())
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.store.save_project(
            Project(id="p1", name="P", repo_path=str(self.repo), workflow_id="development", task_key_prefix="P")
        )
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint", status="active"))
        self.task = self.store.save_task(
            Task(
                id="t1",
                sprint_id="s1",
                project_id="p1",
                title="Write the report",
                status="blocked",
                blocked_reason="The review failed.",
                workflow_current_step="review",
                branch_name=BRANCH,
                created_at="2026-12-01T09:00:00Z",
            )
        )
        # Foreman's review failed: its run keeps that result.
        self.store.save_run(
            Run(id="rv1", task_id="t1", project_id="p1", role_id="code_reviewer", workflow_step="review",
                agent_backend="claude_code", status="completed", outcome="error",
                outcome_detail="The reviewer approved a change it had not read.",
                created_at="2026-12-01T10:00:00Z", started_at="2026-12-01T10:00:00Z")
        )
        self.store.save_event(
            Event(id="st1", run_id="rv1", task_id="t1", project_id="p1", event_type="workflow.step_started",
                  timestamp="2026-12-01T10:00:00Z", payload={"step": "review"})
        )
        self.person = Mutations(self.store, via="cli", actor="ada", role="human")

    def merge_by_hand(self, *args: str) -> str:
        git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge P-1", *args, BRANCH)
        return git(self.repo, "rev-parse", "HEAD")

    def events(self, event_type: str) -> list[Event]:
        return [e for e in self.store.list_events(task_id="t1") if e.event_type == event_type]

    def rows(self, sql: str) -> list[tuple]:
        return [tuple(row) for row in self.store._connection.execute(sql).fetchall()]


class RecordingAHandMerge(HandMergeCase):
    def test_the_merge_is_the_tasks_merge_named_for_the_person(self) -> None:
        sha = self.merge_by_hand()

        done = self.person.complete_task(self.task, "Merged by hand after an independent review.", merged=sha[:7])

        self.assertEqual(done.status, "done")
        # The triggers that record an engine merge record this one too.
        self.assertEqual(
            self.rows("SELECT task_key, sha, target_before FROM task_merges"), [("P-1", sha, self.base)]
        )
        self.assertEqual(self.rows("SELECT task_key FROM review_collections"), [("P-1",)])
        (merge,) = self.events("engine.merge")
        self.assertEqual(merge.payload["by"], "ada")
        self.assertIs(merge.payload["by_hand"], True)
        self.assertEqual((merge.payload["sha"], merge.payload["branch_head"]), (sha, self.head))
        self.assertEqual(merge.payload["target"], "main")
        self.assertEqual([c["sha"] for c in merge.payload["commits"]], [self.head])
        runs = {run.workflow_step: run for run in self.store.list_runs(task_id="t1")}
        self.assertEqual(
            (runs["merge"].role_id, runs["merge"].agent_backend, runs["merge"].outcome),
            ("_builtin:merge", "human", "success"),
        )
        self.assertEqual(runs["merge"].record["fields"]["merged_by"], "ada")
        self.assertEqual(merge.run_id, runs["merge"].id)
        gate = runs["merge_approval"]
        self.assertEqual((gate.role_id, gate.agent_backend, gate.outcome), ("_builtin:human_gate", "human", "approve"))
        (decision,) = self.store.human_gate_decisions_by_run([gate.id]).values()
        self.assertEqual((decision.decided_by, decision.branch_sha), ("ada", self.head))
        # The review keeps its own result.
        self.assertEqual(runs["review"].outcome, "error")
        (closed,) = self.events("human.task_completed")
        self.assertEqual(closed.payload["merged"], sha)
        self.assertEqual(closed.payload["by"], "ada")
        # It reads in the order it happened: the merge before the close.
        self.assertTrue(not_before(closed.timestamp, merge.timestamp), (merge.timestamp, closed.timestamp))

    def test_a_task_marked_done_by_hand_before_gets_its_merge_and_keeps_its_close(self) -> None:
        sha = self.merge_by_hand()
        self.person.complete_task(self.task, "Merged by hand as the commit on main.")

        self.person.complete_task(self.store.get_task("t1"), "Recording the merge.", merged=sha)

        self.assertEqual(self.rows("SELECT sha FROM task_merges"), [(sha,)])
        self.assertEqual(len(self.events("human.task_completed")), 1)
        self.assertEqual(self.events("human.task_completed")[0].payload["reason"], "Merged by hand as the commit on main.")
        with self.assertRaisesRegex(MutationError, "already recorded"):
            self.person.complete_task(self.store.get_task("t1"), "Again.", merged=sha)
        self.assertEqual(len(self.events("engine.merge")), 1)

    def test_a_merge_counts_as_merged_but_not_as_passing_by_itself(self) -> None:
        sha = self.merge_by_hand()
        self.person.complete_task(self.task, "Merged by hand.", merged=sha)
        task = self.store.get_task("t1")

        numbers = outcome_numbers([task], self.store.list_runs(task_id="t1"), self.store.list_events(task_id="t1"))

        self.assertEqual((numbers.tasks.merged, numbers.tasks.closed_by_hand), (1, 0))
        self.assertEqual(numbers.tasks.passed_first_time, 0)


class TheChecksRefuse(HandMergeCase):
    def assert_nothing_recorded(self) -> None:
        self.assertEqual(self.store.get_task("t1").status, "blocked")
        self.assertEqual(self.rows("SELECT * FROM task_merges"), [])
        self.assertEqual(self.events("engine.merge"), [])
        self.assertEqual(self.events("human.task_completed"), [])

    def test_a_commit_not_on_the_default_branch(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        sha = self.merge_by_hand()
        git(self.repo, "checkout", "-q", "main")

        with self.assertRaisesRegex(MutationError, "is not on main"):
            self.person.complete_task(self.task, "Merged.", merged=sha)
        self.assert_nothing_recorded()

    def test_a_commit_that_does_not_contain_the_branch_head(self) -> None:
        sha = self.merge_by_hand()
        git(self.repo, "checkout", "-q", BRANCH)
        (self.repo / "report.md").write_text("the report, again\n")
        git(self.repo, "commit", "-q", "-am", "more")
        git(self.repo, "checkout", "-q", "main")

        with self.assertRaisesRegex(MutationError, f"does not contain the head of branch {BRANCH}"):
            self.person.complete_task(self.task, "Merged.", merged=sha)
        self.assert_nothing_recorded()

    def test_a_later_commit_on_the_default_branch_than_the_merge(self) -> None:
        self.merge_by_hand()
        (self.repo / "later.md").write_text("later work\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "later work on main")
        later = git(self.repo, "rev-parse", "HEAD")

        with self.assertRaisesRegex(MutationError, f"is not the merge of branch {BRANCH}"):
            self.person.complete_task(self.task, "Merged.", merged=later)
        self.assert_nothing_recorded()

    def test_a_fast_forward_is_the_branch_head_itself(self) -> None:
        git(self.repo, "merge", "-q", "--ff-only", BRANCH)

        self.person.complete_task(self.task, "Merged by hand.", merged=self.head)

        self.assertEqual(self.rows("SELECT sha FROM task_merges"), [(self.head,)])

    def test_a_commit_the_repository_does_not_have(self) -> None:
        with self.assertRaisesRegex(MutationError, "is not in the repository"):
            self.person.complete_task(self.task, "Merged.", merged="0123456789abcdef")
        self.assert_nothing_recorded()

    def test_the_command_says_why_and_changes_nothing(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        sha = self.merge_by_hand()
        git(self.repo, "checkout", "-q", "main")
        out, err = io.StringIO(), io.StringIO()

        with redirect_stdout(out), redirect_stderr(err), mock.patch(
            "foreman.cli.acting.default_command_requester", return_value="ada"
        ):
            code = main(["task", "done", "P-1", "--merged", sha, "--reason", "Merged.", "--db", self.store.location])

        self.assertEqual(code, 1)
        self.assertIn("is not on main", err.getvalue())
        self.assertEqual(self.store.get_task("t1").status, "blocked")

    def test_the_command_records_it(self) -> None:
        sha = self.merge_by_hand()
        out = io.StringIO()

        with redirect_stdout(out), mock.patch("foreman.cli.acting.default_command_requester", return_value="ada"):
            code = main(["task", "done", "P-1", "--merged", sha, "--reason", "Merged.", "--db", self.store.location])

        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(f"Merged by hand: {sha} into main by ada", out.getvalue())
        self.assertEqual(self.rows("SELECT sha FROM task_merges"), [(sha,)])


class ClosingBacklogWorkBuiltByHand(HandMergeCase):
    """An accepted backlog item a person built and merged by hand, never planned or run."""

    def setUp(self) -> None:
        super().setUp()
        self.backlog = self.store.ensure_backlog("p1", created_at="2026-12-01T08:00:00Z")
        self.item = self.store.save_task(
            Task(id="b1", sprint_id=self.backlog.id, project_id="p1", title="Built by hand",
                 status="todo", created_at="2026-12-01T09:00:00Z")
        )
        (self.repo / "by-hand.md").write_text("built by hand\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "built by hand")
        self.carried = git(self.repo, "rev-parse", "HEAD")

    def item_events(self, event_type: str) -> list[Event]:
        return [e for e in self.store.list_events(task_id="b1") if e.event_type == event_type]

    def test_a_commit_on_the_default_branch_closes_it_naming_the_person_and_commit(self) -> None:
        done = self.person.complete_task(self.item, "Built and merged by hand.", merged=self.carried[:8])

        self.assertEqual(done.status, "done")
        stored = self.store.get_task("b1")
        self.assertEqual((stored.status, stored.sprint_id), ("done", self.backlog.id))
        self.assertIsNotNone(stored.completed_at)
        (closed,) = self.item_events("human.task_completed")
        self.assertEqual((closed.payload["by"], closed.payload["merged"]), ("ada", self.carried))
        self.assertIs(closed.payload["from_backlog"], True)
        (merge,) = self.item_events("engine.merge")
        self.assertEqual((merge.payload["by"], merge.payload["sha"]), ("ada", self.carried))
        self.assertIsNone(merge.payload["branch_head"])
        self.assertEqual(merge.payload["target_before"], self.base)
        self.assertIn(("P-2", self.carried), self.rows("SELECT task_key, sha FROM task_merges"))

    def test_a_commit_not_on_the_default_branch_is_refused(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        (self.repo / "elsewhere.md").write_text("not merged\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "not merged")
        elsewhere = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "main")

        with self.assertRaisesRegex(MutationError, "is not on main"):
            self.person.complete_task(self.item, "Merged.", merged=elsewhere)
        self.assertEqual(self.store.get_task("b1").status, "todo")
        self.assertEqual(self.item_events("human.task_completed"), [])
        self.assertEqual(self.item_events("engine.merge"), [])

    def test_a_name_that_moves_is_refused_for_work_with_no_branch(self) -> None:
        for name in ("main", "HEAD"):
            with self.assertRaisesRegex(MutationError, "Name the commit by its id"):
                self.person.complete_task(self.item, "Merged.", merged=name)
        self.assertEqual(self.store.get_task("b1").status, "todo")
        self.assertEqual(self.item_events("engine.merge"), [])

    def test_a_commit_that_is_another_tasks_merge_is_refused(self) -> None:
        other = self.store.save_task(
            Task(id="b2", sprint_id=self.backlog.id, project_id="p1", title="Also built by hand",
                 status="todo", created_at="2026-12-01T09:30:00Z")
        )
        self.person.complete_task(self.item, "Built and merged by hand.", merged=self.carried)

        with self.assertRaisesRegex(MutationError, "is already the recorded merge of"):
            self.person.complete_task(other, "Merged.", merged=self.carried)
        self.assertEqual(self.store.get_task("b2").status, "todo")

    def test_without_a_commit_it_is_refused(self) -> None:
        with self.assertRaisesRegex(MutationError, "is in the backlog. Name the commit"):
            self.person.complete_task(self.item, "Done elsewhere.")
        self.assertEqual(self.store.get_task("b1").status, "todo")

    def test_filed_work_not_accepted_is_refused(self) -> None:
        self.item.status = "triage"
        filed = self.store.save_task(self.item)

        with self.assertRaisesRegex(MutationError, "filed and not accepted"):
            self.person.complete_task(filed, "Merged.", merged=self.carried)
        self.assertEqual(self.store.get_task("b1").status, "triage")
        self.assertEqual(self.item_events("engine.merge"), [])

    def test_a_backlog_item_with_a_branch_must_hold_its_head(self) -> None:
        self.item.branch_name = BRANCH
        branched = self.store.save_task(self.item)

        with self.assertRaisesRegex(MutationError, f"does not contain the head of branch {BRANCH}"):
            self.person.complete_task(branched, "Merged.", merged=self.carried)
        sha = self.merge_by_hand()
        self.person.complete_task(self.store.get_task("b1"), "Merged.", merged=sha)
        self.assertEqual(self.store.get_task("b1").status, "done")

    def test_the_command_closes_it_and_refuses_a_commit_off_the_default_branch(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        (self.repo / "elsewhere.md").write_text("not merged\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "not merged")
        elsewhere = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        out, err = io.StringIO(), io.StringIO()

        with redirect_stdout(out), redirect_stderr(err), mock.patch(
            "foreman.cli.acting.default_command_requester", return_value="ada"
        ):
            refused = main(["task", "done", "P-2", "--merged", elsewhere, "--reason", "Merged.",
                            "--db", self.store.location])
            closed = main(["task", "done", "P-2", "--merged", self.carried, "--reason", "Merged by hand.",
                           "--db", self.store.location])

        self.assertEqual(refused, 1)
        self.assertIn("is not on main", err.getvalue())
        self.assertEqual(closed, 0, err.getvalue())
        self.assertIn(f"Merged by hand: {self.carried} into main by ada", out.getvalue())
        self.assertEqual(self.store.get_task("b1").status, "done")

        # Never planned, it is in no sprint: the backlog's list is where it is found.
        listed = io.StringIO()
        with redirect_stdout(listed):
            self.assertEqual(main(["backlog", "list", "p1", "--db", self.store.location]), 0)
        self.assertIn("Closed by hand, never planned: 1 (P-2; `foreman task show <key>`).", listed.getvalue())


class ThePagesSayIt(HandMergeCase):
    def get(self, url: str) -> httpx.Response:
        async def send() -> httpx.Response:
            app = signed_in_dashboard_app(self.store.location)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.get(url)

        return asyncio.run(send())

    def test_the_task_the_runs_and_the_sprint_name_the_person(self) -> None:
        sha = self.merge_by_hand()
        self.person.complete_task(self.task, "Merged by hand.", merged=sha)

        task = self.get("/api/v1/tasks/t1").json()
        runs = self.get("/api/v1/tasks/t1/runs").json()["runs"]
        board = self.get("/api/v1/sprints/s1/tasks").json()["tasks"]
        activity = self.get("/api/v1/sprints/s1/activity").json()["items"]

        finished = task["finished"]
        self.assertEqual((finished["how"], finished["by"], finished["sha"]), ("merged_by_hand", "ada", sha))
        self.assertEqual(finished["reason"], "Merged by hand.")
        actors = {run["workflow_step"]: run["actor"] for run in task["runs"]}
        self.assertEqual((actors["merge"], actors["merge_approval"], actors["review"]), ("ada", "ada", None))
        listed = {run["step"]: run for run in runs}
        self.assertEqual(listed["merge"]["actor"], "ada")
        self.assertEqual(listed["merge"]["step_commit"], sha)
        self.assertEqual(board[0]["finished"]["how"], "merged_by_hand")
        merged = [item for item in activity if item["step"] == "merge"]
        self.assertEqual([(item["actor"], item["who"], item["merged_sha"]) for item in merged], [("ada", "user", sha)])


if __name__ == "__main__":
    unittest.main()
