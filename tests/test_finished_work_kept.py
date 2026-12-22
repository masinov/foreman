"""Finished work is not rewritten (ADR-0053 decision 5).

A merged task is not reopened, and a task a step has started for is
cancelled, not deleted, by itself or with its sprint. Each case is checked through the mutation and
through the API.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from unittest import mock

import httpx

from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.domain.workflow_instances import WorkflowInstance
from foreman.mutations import MutationError, Mutations
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app


class FinishedWorkCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = self.new_database()
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = Project(
            id="p1", name="P", repo_path=self._temp.name, workflow_id="development"
        )
        self.store.save_project(self.project)
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.mutations = Mutations(self.store, via="cli", actor="alice")

    def task(self, task_id: str, **fields: object) -> Task:
        fields.setdefault("task_key", f"P-{task_id}")
        task = Task(id=task_id, sprint_id="s1", project_id="p1", title="T", **fields)  # type: ignore[arg-type]
        self.store.save_task(task)
        return self.store.get_task(task_id)

    def step_run(self, task_id: str, *, role: str, step: str, backend: str) -> Run:
        run = Run(
            id=f"run-{task_id}-{step}",
            task_id=task_id,
            project_id="p1",
            role_id=role,
            workflow_step=step,
            agent_backend=backend,
            status="completed",
            started_at="2026-12-01T10:00:00+00:00",
            completed_at="2026-12-01T10:05:00+00:00",
            created_at="2026-12-01T10:00:00+00:00",
        )
        self.store.save_run(run)
        return run

    def event(self, run: Run, event_type: str, payload: dict, *, at: str) -> None:
        self.store.save_event(
            Event(
                id=f"evt-{run.id}-{event_type}",
                run_id=run.id,
                task_id=run.task_id,
                project_id="p1",
                event_type=event_type,
                role_id=run.role_id,
                timestamp=at,
                payload=payload,
            )
        )

    def started(self, task_id: str) -> None:
        """A step of the task started: its workflow pinned, and the engine's ``workflow.step_started``."""

        self.store.start_workflow_instance(
            WorkflowInstance(
                id=f"wfi-{task_id}",
                owner_kind="task",
                owner_id=task_id,
                project_id="p1",
                workflow_id="development",
                definition_text="",
                definition_digest="0" * 64,
                chosen_by="project",
                started_at="2026-12-01T10:00:00+00:00",
            )
        )
        run = self.step_run(task_id, role="developer", step="develop", backend="claude_code")
        self.event(
            run, "workflow.step_started", {"step": "develop", "visit_count": 1},
            at="2026-12-01T10:00:00+00:00",
        )

    def merged(self, task_id: str) -> None:
        """The task's merge is recorded: a merge step and its ``engine.merge``."""

        self.started(task_id)
        run = self.step_run(task_id, role="_builtin:merge", step="merge", backend="builtin")
        self.event(
            run, "engine.merge", {"sha": "abcdef1234567890", "branch": "feat/x"},
            at="2026-12-01T10:06:00+00:00",
        )

    def merged_done(self, task_id: str) -> Task:
        self.task(task_id, status="done", completed_at="2026-12-01T10:07:00+00:00")
        self.merged(task_id)
        return self.store.get_task(task_id)

    def prune(self) -> None:
        """Retention, with a cutoff after every record: events and runs it may remove go."""

        later = "2026-12-31T00:00:00+00:00"
        self.store.prune_old_events(project_id="p1", older_than=later)
        self.store.prune_old_runs(project_id="p1", older_than=later)

    # The API, from a fresh connection, as the dashboard's process is.

    def _request(self, method: str, url: str) -> httpx.Response:
        async def send() -> httpx.Response:
            app = signed_in_dashboard_app(str(self.db_path))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                if method == "DELETE":
                    return await client.delete(url)
                return await client.post(url, json={})

        return asyncio.run(send())


class ReopeningTests(FinishedWorkCase):
    def test_a_merged_task_is_not_reopened_and_the_refusal_names_the_two_ways_on(self) -> None:
        task = self.merged_done("t1")

        with self.assertRaises(MutationError) as caught:
            self.mutations.reopen_task(task)

        message = str(caught.exception)
        self.assertIn("not reopened", message)
        self.assertIn("foreman task add p1", message)
        self.assertIn("--depends-on P-t1", message)
        self.assertIn("foreman finding add p1", message)
        self.assertIn("--task P-t1", message)
        self.assertIn("abcdef1234", message)
        stored = self.store.get_task("t1")
        self.assertEqual(stored.status, "done")
        self.assertEqual(stored.completed_at, task.completed_at)
        self.assertFalse(
            [e for e in self.store.list_events(task_id="t1") if e.event_type == "human.task_reopened"]
        )

    def test_a_merged_task_later_cancelled_is_still_not_reopened(self) -> None:
        # A merge recorded before this rule (a reopen let it run again) still counts.
        task = self.task("t1", status="cancelled")
        self.merged("t1")

        with self.assertRaises(MutationError):
            self.mutations.reopen_task(self.store.get_task(task.id))
        self.assertEqual(self.store.get_task("t1").status, "cancelled")

    def test_a_merged_task_is_not_reopened_after_retention_pruned_its_events(self) -> None:
        # The merge is kept in task_merges; the engine.merge event is not.
        self.merged_done("t1")
        self.prune()
        self.assertFalse(self.store.list_events(task_id="t1"))

        with self.assertRaises(MutationError) as caught:
            self.mutations.reopen_task(self.store.get_task("t1"))

        self.assertIn("abcdef1234", str(caught.exception))
        self.assertEqual(self.store.get_task("t1").status, "done")

    def test_a_task_closed_by_hand_without_a_merge_is_reopened(self) -> None:
        task = self.task("t1", status="in_progress")
        self.started("t1")
        self.mutations.complete_task(task, "Done elsewhere.")

        self.mutations.reopen_task(self.store.get_task("t1"))

        self.assertEqual(self.store.get_task("t1").status, "todo")

    def test_a_cancelled_task_is_reopened(self) -> None:
        task = self.task("t1", status="todo")
        self.started("t1")
        self.mutations.cancel_task(task)

        self.mutations.reopen_task(self.store.get_task("t1"))

        self.assertEqual(self.store.get_task("t1").status, "todo")

    def test_the_api_refuses_a_merged_task_as_it_refuses_other_changes(self) -> None:
        self.merged_done("t1")

        response = self._request("POST", "/api/v1/tasks/t1/reopen")

        self.assertEqual(response.status_code, 400, response.text)
        error = response.json()["error"]
        self.assertIn("--depends-on P-t1", error)
        self.assertIn("foreman finding add", error)
        self.assertEqual(self.store.get_task("t1").status, "done")

    def test_the_api_reopens_a_task_closed_by_hand_and_a_cancelled_task(self) -> None:
        closed = self.task("t1", status="in_progress")
        self.mutations.complete_task(closed, "Done elsewhere.")
        self.task("t2", status="cancelled")

        for task_id in ("t1", "t2"):
            with self.subTest(task=task_id):
                response = self._request("POST", f"/api/v1/tasks/{task_id}/reopen")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "todo")


class DeletingTests(FinishedWorkCase):
    def filed_and_planned(self) -> Task:
        """A task a person filed, accepted and planned: records, but no step."""

        filed = self.mutations.file_task(
            self.project, title="Filed by mistake", acceptance_criteria="None.", accept=True
        ).task
        self.mutations.plan_tasks([filed], sprint=self.store.get_sprint("s1"))
        task = self.store.get_task(filed.id)
        self.assertTrue(self.store.list_runs(task_id=task.id))
        self.assertTrue(self.store.list_events(task_id=task.id))
        return task

    def test_a_task_a_step_has_started_for_is_not_deleted(self) -> None:
        task = self.task("t1", status="in_progress")
        self.started("t1")

        with self.assertRaises(MutationError) as caught:
            self.mutations.delete_task(task)

        self.assertIn("foreman task cancel P-t1", str(caught.exception))
        self.assertIsNotNone(self.store.get_task("t1"))
        self.assertTrue(self.store.list_events(task_id="t1"))

    def test_a_cancelled_task_that_ran_is_not_deleted(self) -> None:
        task = self.task("t1", status="todo")
        self.started("t1")
        self.mutations.cancel_task(task)

        with self.assertRaises(MutationError):
            self.mutations.delete_task(self.store.get_task("t1"))
        self.assertIsNotNone(self.store.get_task("t1"))

    def test_a_task_that_ran_is_not_deleted_after_retention_pruned_its_events(self) -> None:
        # Its workflow instance is kept; its step_started event and runs are not.
        task = self.task("t1", status="todo")
        self.started("t1")
        self.mutations.cancel_task(task)
        self.prune()
        self.assertFalse(
            [e for e in self.store.list_events(task_id="t1") if e.event_type == "workflow.step_started"]
        )

        with self.assertRaises(MutationError) as caught:
            self.mutations.delete_task(self.store.get_task("t1"))

        self.assertIn("a step has started for it", str(caught.exception))
        self.assertIsNotNone(self.store.get_task("t1"))

    def test_a_merged_task_is_not_deleted_after_retention_pruned_its_events(self) -> None:
        # Closed by hand with its merge: no instance, only the merge on record.
        task = self.task("t1", status="done")
        run = self.step_run("t1", role="_builtin:merge", step="merge", backend="human")
        self.event(run, "engine.merge", {"sha": "abc"}, at="2026-12-01T10:06:00+00:00")
        self.prune()
        self.assertFalse(self.store.list_events(task_id="t1"))

        with self.assertRaises(MutationError) as caught:
            self.mutations.delete_task(task)
        self.assertIn("merge is recorded", str(caught.exception))

    def test_a_task_whose_merge_is_recorded_is_not_deleted(self) -> None:
        # Closed by hand with its merge, no step of its own started.
        task = self.task("t1", status="done")
        run = self.step_run("t1", role="_builtin:merge", step="merge", backend="human")
        self.event(run, "engine.merge", {"sha": "abc"}, at="2026-12-01T10:06:00+00:00")

        with self.assertRaises(MutationError) as caught:
            self.mutations.delete_task(task)
        self.assertIn("merge is recorded", str(caught.exception))

    def test_a_filed_and_planned_task_no_step_started_for_is_deleted(self) -> None:
        task = self.filed_and_planned()

        self.mutations.delete_task(task)

        self.assertIsNone(self.store.get_task(task.id))

    def test_the_api_refuses_to_delete_what_ran_and_deletes_what_did_not(self) -> None:
        self.task("t1", status="in_progress")
        self.started("t1")
        planned = self.filed_and_planned()

        refused = self._request("DELETE", "/api/v1/tasks/t1")
        deleted = self._request("DELETE", f"/api/v1/tasks/{planned.id}")

        self.assertEqual(refused.status_code, 400, refused.text)
        self.assertIn("Cancel it instead", refused.json()["error"])
        self.assertIsNotNone(self.store.get_task("t1"))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json()["ok"], "deleted")
        self.assertIsNone(self.store.get_task(planned.id))


class DeletingASprintTests(FinishedWorkCase):
    """A sprint is not deleted with a task that ran or merged (FOR-F91)."""

    def refused(self) -> str:
        """Deleting the sprint is refused and nothing of it is gone; the refusal's words."""

        tasks = {task.id for task in self.store.list_tasks(sprint_id="s1")}
        runs = {run.id for run in self.store.list_runs(project_id="p1")}
        events = {event.id for event in self.store.list_events(project_id="p1")}
        with self.assertRaises(MutationError) as caught:
            self.mutations.delete_sprint(self.store.get_sprint("s1"))
        self.assertIsNotNone(self.store.get_sprint("s1"))
        self.assertEqual({task.id for task in self.store.list_tasks(sprint_id="s1")}, tasks)
        self.assertEqual({run.id for run in self.store.list_runs(project_id="p1")}, runs)
        self.assertEqual({event.id for event in self.store.list_events(project_id="p1")}, events)
        return str(caught.exception)

    def test_a_sprint_with_a_task_that_ran_is_not_deleted_nor_are_its_other_tasks(self) -> None:
        self.task("t1", status="todo")
        self.task("t2", status="in_progress")
        self.started("t2")

        message = self.refused()

        self.assertIn("P-t2", message)
        self.assertNotIn("P-t1", message)
        self.assertIn("Cancel the sprint instead", message)

    def test_a_sprint_with_a_merged_task_is_not_deleted_also_after_retention(self) -> None:
        self.merged_done("t1")
        self.refused()
        self.prune()
        self.refused()

    def test_a_sprint_with_a_merge_recorded_by_hand_is_not_deleted(self) -> None:
        self.task("t1", status="done")
        run = self.step_run("t1", role="_builtin:merge", step="merge", backend="human")
        self.event(run, "engine.merge", {"sha": "abc"}, at="2026-12-01T10:06:00+00:00")

        self.assertIn("P-t1", self.refused())

    def test_a_finished_sprint_with_what_ran_stays_and_is_not_told_to_be_cancelled(self) -> None:
        self.merged_done("t1")
        sprint = self.store.get_sprint("s1")
        sprint.status = "completed"
        self.store.save_sprint(sprint)

        self.assertNotIn("Cancel", self.refused())

    def test_a_refused_delete_leaves_the_worktrees(self) -> None:
        self.task("t1", status="todo", worktree_path="/somewhere/t1")
        self.task("t2", status="in_progress")
        self.started("t2")

        with mock.patch("foreman.mutations.base.WorktreeManager.remove_path") as remove:
            self.refused()

        remove.assert_not_called()

    def test_a_step_that_starts_while_the_sprint_is_deleted_is_not_erased(self) -> None:
        # What is done outside the database (a worktree removed) takes time: a step that
        # starts then finds its task gone, and never has its record deleted.
        self.task("t1", status="todo", worktree_path="/somewhere/t1")
        seen: list[Task | None] = []

        def meanwhile(*_: object) -> None:
            with ForemanStore(self.db_path) as other:
                seen.append(other.get_task("t1"))

        with mock.patch(
            "foreman.mutations.base.WorktreeManager.remove_path", side_effect=meanwhile
        ):
            self.mutations.delete_sprint(self.store.get_sprint("s1"))

        self.assertEqual(seen, [None])

    def test_a_sprint_no_step_started_in_is_deleted_with_its_filed_and_planned_tasks(self) -> None:
        filed = self.mutations.file_task(
            self.project, title="Filed by mistake", acceptance_criteria="None.", accept=True
        ).task
        self.mutations.plan_tasks([filed], sprint=self.store.get_sprint("s1"))

        self.mutations.delete_sprint(self.store.get_sprint("s1"))

        self.assertIsNone(self.store.get_sprint("s1"))
        self.assertIsNone(self.store.get_task(filed.id))

    def test_the_api_refuses_to_delete_a_sprint_with_what_ran(self) -> None:
        self.merged_done("t1")

        refused = self._request("DELETE", "/api/v1/sprints/s1")

        self.assertEqual(refused.status_code, 400, refused.text)
        self.assertIn("P-t1", refused.json()["error"])
        self.assertIsNotNone(self.store.get_task("t1"))


if __name__ == "__main__":
    unittest.main()
