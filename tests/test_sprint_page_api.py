"""The reads and the order of a sprint's page (FOR-403): waits, findings, what needs a person, the To do order."""

from __future__ import annotations

import asyncio

import httpx

from foreman.domain.models import CompletionEvidence, Run
from foreman.domain.resources import HOLD_KIND_COMMAND
from foreman.domain.start_waits import START_WAIT_REASONS, StartWait
from foreman.domain.workers import WorkerStep
from foreman.mutations import MutationError, Mutations, resources

from test_dashboard_workspace_api import WorkspaceApiCase
from test_workers import _enrolled


class SprintPageCase(WorkspaceApiCase):
    def setUp(self) -> None:
        super().setUp()
        self.project("p1")
        self.sprint("s1", "p1", "Sprint 1", "active", started_at="2026-01-01T00:00:00Z")

    def run_of(self, rid: str, tid: str, at: str, **kw) -> None:
        values = dict(
            id=rid, task_id=tid, project_id="p1", role_id="developer", workflow_step="develop",
            agent_backend="claude_code", status="completed", outcome="success", completed_at=at, created_at=at,
        )  # fmt: skip
        self.store.save_run(Run(**{**values, **kw}))

    def feed(self, path: str) -> dict:
        response = self.get(f"/api/v1{path}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def rows(self) -> dict[str, dict]:
        return {row["id"]: row for row in self.feed("/sprints/s1/tasks")["tasks"]}

    def under_way(self, tid: str, key: str, step: str, run: str | None = None, **kw) -> None:
        self.task(tid, "s1", "p1", "in_progress", task_key=key, workflow_current_step=step)
        if run:
            self.run_of(run, tid, "2026-01-03T00:00:00Z", status="running", outcome=None, completed_at=None, **kw)


class WaitTests(SprintPageCase):
    """What the API says of each kind of wait the engine records, on the sprint's row and on the task."""

    def rows(self) -> dict[str, dict]:
        rows = super().rows()
        for tid, row in rows.items():
            task = self.feed(f"/tasks/{tid}")
            for key in ("running", "waits_for", "waits_for_resources", "command_waits_for_resources", "waits_for_backend"):
                self.assertEqual(task[key], row[key], (tid, key))
        return rows

    def staging(self):
        return resources.add_resource(self.store, "staging", project_id="p1", holders=1, host_level=True)

    def take(self, tid: str, resource, *, step: str, kind: str = "step", run_id: str | None = None):
        return self.store.take_resources(
            project_id="p1", task_id=tid, step=step, holder_id=f"h-{tid}", lease_token=f"l-{tid}",
            needs=[resource.name], plans=[[resource.id]], limit_seconds=300 if kind == HOLD_KIND_COMMAND else None, run_id=run_id, kind=kind,
        )  # fmt: skip

    def test_a_step_that_waits_for_a_resource_another_tasks_test_run_holds(self) -> None:
        staging = self.staging()
        self.under_way("t1", "P-1", "test", run="r1", role_id="_builtin:run_tests", workflow_step="test")
        self.under_way("t2", "P-2", "test")
        self.take("t1", staging, step="test", run_id="r1")
        self.take("t2", staging, step="test")
        [wait] = self.rows()["t2"]["waits_for_resources"]["waits_for"]
        self.assertEqual((wait["name"], wait["held_by"], wait["test_run"]), ("staging", ["P-1"], True))
        self.assertIsNone(self.rows()["t2"]["command_waits_for_resources"])

    def test_a_command_of_a_running_step_that_waits_for_a_resource(self) -> None:
        staging = self.staging()
        self.under_way("t1", "P-1", "develop", run="r1")
        self.under_way("t2", "P-2", "develop", run="r2")
        self.take("t1", staging, step="develop", run_id="r1")
        self.take("t2", staging, step="develop", kind=HOLD_KIND_COMMAND)
        row = self.rows()["t2"]
        self.assertIsNone(row["waits_for_resources"])
        [wait] = row["command_waits_for_resources"]["waits_for"]
        self.assertEqual((wait["held_by"], wait["test_run"]), (["P-1"], False))

    def test_a_step_whose_backend_has_no_usage_left_says_until_when(self) -> None:
        self.under_way("t1", "P-1", "develop")
        self.store.acquire_lease(
            project_id="p1", resource_type="engine", resource_id="p1", holder_id="e1", lease_token="t", duration_seconds=300
        )
        self.store.set_backend_wait(
            project_id="p1", backend="claude_code", holder_id="e1", until_at="2026-01-03T15:00:00Z",
            retry_after=None, detail="spent",
        )  # fmt: skip
        self.assertEqual(
            self.rows()["t1"]["waits_for_backend"], {"backend": "claude_code", "until": "2026-01-03T15:00:00Z"}
        )

    def test_a_step_sent_to_a_worker_that_none_has_taken(self) -> None:
        studio, _ = _enrolled(self.store, "studio")
        self.under_way("t1", "P-1", "develop", run="r1")
        self.under_way("t2", "P-2", "develop", run="r2")
        for tid, pinned in (("t1", studio.id), ("t2", None)):
            self.store.queue_worker_step(
                WorkerStep(id=f"ws-{tid}", project_id="p1", task_id=tid, backend="claude_code",
                           pinned_worker_id=pinned, created_at="2026-01-03T00:00:00Z")
            )  # fmt: skip
        rows = self.rows()
        since = "2026-01-03T00:00:00Z"
        self.assertEqual(rows["t1"]["running"]["queued"], {"worker": "studio", "since": since})
        self.assertEqual(rows["t2"]["running"]["queued"], {"worker": None, "since": since})
        self.assertIsNone(rows["t1"]["running"]["worker"])

    def test_a_task_not_started_carries_each_reason_the_engine_records(self) -> None:
        self.under_way("t0", "P-0", "develop")
        self.task("t1", "s1", "p1", "todo", task_key="P-1")
        for reason in START_WAIT_REASONS:
            self.store.record_start_waits(
                "p1", {"t1": StartWait(task_id="t1", project_id="p1", reason=reason, waits_for=("t0",))}
            )
            wait = self.rows()["t1"]["start_wait"]
            self.assertEqual((wait["reason"], wait["waits_for"]), (reason, ["P-0"]))

    def test_a_done_task_says_what_it_took_and_the_lines_it_changed(self) -> None:
        self.task("t1", "s1", "p1", "done", task_key="P-1")
        self.task("t2", "s1", "p1", "done", task_key="P-2")
        self.run_of("r1", "t1", "2026-01-02T01:00:00Z", duration_ms=60_000)
        self.run_of("r2", "t1", "2026-01-02T02:00:00Z", duration_ms=30_000)
        task = self.store.get_task("t1")
        task.completion_evidence = CompletionEvidence(
            task_id="t1", task_title="T", acceptance_criteria="", branch_diff_stat="3 file(s), +212, -64"
        )
        self.store.save_task(task)
        rows = self.rows()
        self.assertEqual((rows["t1"]["took_ms"], rows["t1"]["lines"]), (90_000, {"added": 212, "removed": 64}))
        self.assertEqual((rows["t2"]["took_ms"], rows["t2"]["lines"]), (None, None))


class SprintOnlyTests(SprintPageCase):
    def test_the_findings_reported_during_the_sprint_with_their_state(self) -> None:
        self.sprint("s2", "p1", "Sprint 2", "planned")
        one = self.task("t1", "s1", "p1", "in_progress", task_key="P-1")
        other = self.task("t2", "s2", "p1", "todo", task_key="P-2")
        person = Mutations(self.store, via="dashboard")
        project = self.store.get_project("p1")
        first = person.report_finding(project, title="An empty line", severity="S3", found_task=one).finding
        second = person.report_finding(project, title="Two spellings", severity="S2", found_task=one).finding
        person.report_finding(project, title="Of another sprint", severity="S2", found_task=other)
        person.report_finding(project, title="Of no task", severity="S2")
        person.decline_finding(first, "It is meant")
        found = self.feed("/sprints/s1/findings")["findings"]
        self.assertEqual(
            [(f["finding_key"], f["state"], f["task_key"]) for f in found],
            [(second.finding_key, "open", "P-1"), (first.finding_key, "declined", "P-1")],
        )
        self.assertEqual(self.get("/api/v1/sprints/nope/findings").status_code, 404)

    def test_what_needs_a_person_in_the_sprint_and_nothing_of_another(self) -> None:
        self.sprint("s2", "p1", "Sprint 2", "planned")
        self.task("t1", "s1", "p1", "blocked", task_key="P-1", blocked_reason="No disk")
        self.task("t2", "s2", "p1", "blocked", task_key="P-2", blocked_reason="No disk")
        person = Mutations(self.store, via="dashboard")
        person.report_finding(self.store.get_project("p1"), title="Urgent", severity="S1")
        self.assertEqual(self.feed("/projects/p1/needs-you")["total"], 3)
        body = self.feed("/sprints/s1/needs-you")
        self.assertEqual(([i["task_id"] for i in body["items"]], body["total"]), (["t1"], 1))
        self.assertEqual(self.get("/api/v1/sprints/nope/needs-you").status_code, 404)


class OrderTests(SprintPageCase):
    def setUp(self) -> None:
        super().setUp()
        self.task("busy", "s1", "p1", "in_progress", task_key="P-0", order_index=0)
        for number, tid in enumerate("abc", start=1):
            self.task(tid, "s1", "p1", "todo", task_key=f"P-{number}", order_index=number)

    def move(self, tid: str, direction: str):
        async def call():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.post(f"/api/v1/tasks/{tid}/order", json={"direction": direction})

        return asyncio.run(call())

    def todo(self) -> list[str]:
        return [task.id for task in self.store.list_tasks(sprint_id="s1", statuses=("todo",))]

    def test_up_and_down_pass_the_neighbour_and_the_ends_stay(self) -> None:
        answer = self.move("c", "up")
        self.assertEqual((answer.status_code, answer.json()["todo_order"]), (200, ["a", "c", "b"]), answer.text)
        self.assertEqual(self.todo(), ["a", "c", "b"])
        self.move("a", "down")
        self.assertEqual(self.todo(), ["c", "a", "b"])
        self.move("c", "up")
        self.move("b", "down")
        self.assertEqual(self.todo(), ["c", "a", "b"])

    def test_a_task_that_passes_one_of_another_priority_takes_it(self) -> None:
        self.task("top", "s1", "p1", "todo", task_key="P-9", order_index=9, priority=5)
        self.assertEqual(self.todo(), ["top", "a", "b", "c"])
        self.move("a", "up")
        self.assertEqual(self.todo(), ["a", "top", "b", "c"])
        self.assertEqual([self.store.get_task(tid).priority for tid in ("a", "top", "b", "c")], [5, 5, 0, 0])
        self.move("top", "down")
        self.assertEqual(self.todo(), ["a", "b", "top", "c"])
        self.assertEqual(self.store.get_task("top").priority, 0)

    def test_tasks_with_one_place_between_them_are_parted(self) -> None:
        for tid in "abc":
            self.task(tid, "s1", "p1", "todo", task_key=f"P-{tid}", order_index=0)
        before = self.todo()
        self.move(before[2], "up")
        self.assertEqual(self.todo(), [before[0], before[2], before[1]])

    def test_only_a_task_not_started_in_a_sprint_has_a_place(self) -> None:
        self.assertEqual(self.move("busy", "up").status_code, 400)
        self.assertEqual(self.move("a", "sideways").status_code, 400)
        self.assertEqual(self.move("nope", "up").status_code, 404)
        person = Mutations(self.store, via="dashboard")
        filed = person.file_task(self.store.get_project("p1"), title="Later").task
        with self.assertRaisesRegex(MutationError, "in no sprint"):
            person.reorder_task(filed, "up")


del WorkspaceApiCase  # its tests are its own module's
