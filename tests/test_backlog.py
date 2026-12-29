"""The backlog API under /api/v1 and `foreman backlog` (ADR-0021)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import tempfile
import unittest

import httpx

from foreman.cli import main
from foreman.domain.actors import person_actor
from foreman.domain.models import Project, Sprint, Task
from foreman.mutations import Mutations
from foreman.store import ForemanStore, StoreBase
from sign_in_support import TEST_LOGIN, signed_in_dashboard_app


class BacklogCase(unittest.TestCase):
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
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="Sprint 1", status="active"))
        self.store.save_sprint(Sprint(id="s2", project_id="p1", title="Sprint 2", status="planned"))

    def file(self, title: str, *, accept: bool = False) -> Task:
        # Filed by an agent: what a person files is never a request (ADR-0028).
        task = Mutations(self.store, via="engine", actor="agent:developer", role="developer").file_task(self.project, title=title).task
        if accept:
            task = Mutations(self.store, via="cli").accept_task(task)
        return task


class BacklogApiTests(BacklogCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = signed_in_dashboard_app(self.db_path)

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def call():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(call())

    def test_list_shows_filed_first_then_accepted_and_hides_declined(self) -> None:
        accepted = self.file("Accepted work", accept=True)
        filed = self.file("Filed work")
        declined = Mutations(self.store, via="cli").decline_task(self.file("Nope"))

        body = self.request("GET", "/api/v1/projects/p1/backlog").json()

        self.assertEqual([t["id"] for t in body["tasks"]], [filed.id, accepted.id])
        self.assertEqual([t["state"] for t in body["tasks"]], ["filed", "accepted"])
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["counts"], {"filed": 1, "accepted": 1, "declined": 1})
        self.assertEqual(body["triage"], "human")
        self.assertEqual(body["backlog_id"], "p1-backlog")
        self.assertTrue(body["tasks"][0]["task_key"])

        declined_only = self.request("GET", "/api/v1/projects/p1/backlog?status=declined").json()
        self.assertEqual([t["id"] for t in declined_only["tasks"]], [declined.id])

    def test_list_filters_searches_and_pages(self) -> None:
        for index in range(5):
            self.file(f"Alpha {index}")
        self.file("Beta", accept=True)

        page = self.request("GET", "/api/v1/projects/p1/backlog?q=alpha&limit=2&offset=2").json()
        self.assertEqual(page["total"], 5)
        self.assertEqual([t["title"] for t in page["tasks"]], ["Alpha 2", "Alpha 3"])

        accepted = self.request("GET", "/api/v1/projects/p1/backlog?status=accepted").json()
        self.assertEqual([t["title"] for t in accepted["tasks"]], ["Beta"])
        both = self.request("GET", "/api/v1/projects/p1/backlog?status=filed,accepted").json()
        self.assertEqual(both["total"], 6)

    def test_list_refuses_an_unknown_state_and_an_unknown_project(self) -> None:
        bad = self.request("GET", "/api/v1/projects/p1/backlog?status=planned")
        self.assertEqual((bad.status_code, bad.json()["code"]), (400, "invalid_request"))
        missing = self.request("GET", "/api/v1/projects/nope/backlog")
        self.assertEqual((missing.status_code, missing.json()["code"]), (404, "not_found"))

    def test_an_empty_backlog_lists_nothing(self) -> None:
        body = self.request("GET", "/api/v1/projects/p1/backlog").json()
        self.assertEqual((body["tasks"], body["total"], body["backlog_id"]), ([], 0, None))

    def test_filing_through_the_api(self) -> None:
        response = self.request(
            "POST",
            "/api/v1/projects/p1/backlog",
            json={"title": "From the page", "task_type": "fix", "requested_by": "ana"},
        )

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        # A person filed it: it is backlog work, not a request.
        self.assertEqual((body["status"], body["in_backlog"]), ("todo", True))
        filed = [
            e for e in self.store.list_events(task_id=body["id"])
            if e.event_type == "backlog.task_filed"
        ]
        # The event names the signed-in person by id, whatever the body says.
        person = self.store.get_person_by_login(TEST_LOGIN)
        self.assertEqual(
            (filed[0].payload["via"], filed[0].payload["by"]),
            ("dashboard", person_actor(person.id)),
        )

        bad = self.request("POST", "/api/v1/projects/p1/backlog", json={"title": " "})
        self.assertEqual(bad.status_code, 400)

    def test_accept_still_works_and_decline_through_the_api(self) -> None:
        first, second = self.file("One"), self.file("Two")

        accepted = self.request("POST", f"/api/v1/tasks/{first.id}/accept")
        self.assertEqual((accepted.status_code, accepted.json()["status"]), (200, "todo"))
        self.assertTrue(accepted.json()["in_backlog"])

        declined = self.request(
            "POST", f"/api/v1/tasks/{second.id}/decline", json={"reason": "duplicate"}
        )
        self.assertEqual((declined.status_code, declined.json()["status"]), (200, "declined"))
        again = self.request("POST", f"/api/v1/tasks/{second.id}/decline")
        self.assertEqual(again.status_code, 400)

    def test_plan_into_an_existing_sprint_and_into_a_new_one(self) -> None:
        first, second = self.file("One", accept=True), self.file("Two", accept=True)

        existing = self.request(
            "POST",
            "/api/v1/projects/p1/backlog/plan",
            json={"task_ids": [first.id], "sprint_id": "s2"},
        )
        self.assertEqual(existing.status_code, 200, existing.text)
        self.assertEqual(
            (existing.json()["sprint"]["id"], existing.json()["created_sprint"]), ("s2", False)
        )
        self.assertEqual(self.store.get_task(first.id).sprint_id, "s2")

        created = self.request(
            "POST",
            "/api/v1/projects/p1/backlog/plan",
            json={"task_ids": [second.id], "new_sprint": {"title": "Sprint 3", "goal": "Later"}},
        ).json()
        self.assertTrue(created["created_sprint"])
        self.assertEqual(
            (created["sprint"]["title"], created["sprint"]["status"]), ("Sprint 3", "planned")
        )
        self.assertEqual(self.store.get_task(second.id).sprint_id, created["sprint"]["id"])

    def test_plan_refusals(self) -> None:
        declined = Mutations(self.store, via="cli").decline_task(self.file("Declined"))
        accepted = self.file("Accepted", accept=True)
        self.store.save_sprint(Sprint(id="old", project_id="p1", title="Old", status="completed"))
        cases = (
            ({"task_ids": [declined.id], "sprint_id": "s2"}, 400),
            ({"task_ids": [accepted.id], "sprint_id": "old"}, 400),
            ({"task_ids": [accepted.id], "sprint_id": "p1-backlog"}, 404),
            ({"task_ids": [accepted.id]}, 400),
            ({"task_ids": [], "sprint_id": "s2"}, 400),
            ({"task_ids": ["missing"], "sprint_id": "s2"}, 404),
        )
        for body, status in cases:
            with self.subTest(body=body):
                response = self.request("POST", "/api/v1/projects/p1/backlog/plan", json=body)
                self.assertEqual(response.status_code, status, response.text)
        self.assertTrue(self.store.get_sprint(self.store.get_task(accepted.id).sprint_id).is_backlog)

    def test_unplan_moves_a_task_back(self) -> None:
        task = Task(id="queued", sprint_id="s2", project_id="p1", title="Queued")
        self.store.save_task(task)

        response = self.request("POST", "/api/v1/tasks/queued/unplan")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["in_backlog"])

    def test_moved_back_work_names_its_sprint_and_never_planned_work_does_not(self) -> None:
        moved = Task(id="moved", sprint_id="s2", project_id="p1", title="Moved")
        self.store.save_task(moved)
        Mutations(self.store, via="cli").unplan_task(moved)
        fresh = self.file("Fresh")

        tasks = {
            t["id"]: t
            for t in self.request("GET", "/api/v1/projects/p1/backlog").json()["tasks"]
        }

        self.assertEqual(tasks["moved"]["carried_from"], {"id": "s2", "title": "Sprint 2"})
        self.assertIsNone(tasks[fresh.id]["carried_from"])

    def test_the_latest_move_back_wins(self) -> None:
        task = Task(id="again", sprint_id="s1", project_id="p1", title="Again")
        self.store.save_task(task)
        mutations = Mutations(self.store, via="cli")
        mutations.plan_tasks([mutations.unplan_task(task)], sprint=self.store.get_sprint("s2"))
        mutations.unplan_task(self.store.get_task(task.id))

        (entry,) = self.request("GET", "/api/v1/projects/p1/backlog").json()["tasks"]

        self.assertEqual(entry["carried_from"]["id"], "s2")

    def test_a_task_an_agent_filed_names_the_task_it_was_filed_from(self) -> None:
        source = Task(id="t-src", sprint_id="s1", project_id="p1", title="The source", task_key="P-90")
        self.store.save_task(source)
        engine = Mutations(self.store, via="engine", actor="agent:developer", role="developer")
        filed = engine.file_task(
            self.project, title="Found meanwhile", event_payload={"filed_from_task_id": "t-src"}
        ).task
        gone = engine.file_task(
            self.project, title="Its source is gone", event_payload={"filed_from_task_id": "t-gone"}
        ).task
        by_hand = Mutations(self.store, via="cli").file_task(self.project, title="A person's").task

        rows = self.request("GET", "/api/v1/projects/p1/backlog").json()["tasks"]

        self.assertEqual(
            {row["id"]: row["filed_from"] for row in rows},
            {
                filed.id: {"task_id": "t-src", "task_key": "P-90", "title": "The source"},
                gone.id: {"task_id": "t-gone", "task_key": None, "title": None},
                by_hand.id: None,
            },
        )

    def test_the_query_count_does_not_grow_with_tasks(self) -> None:
        def count() -> int:
            statements: list[str] = []
            original = StoreBase.__init__

            def traced(store_self, *args, **kwargs):
                original(store_self, *args, **kwargs)
                store_self._connection.set_trace_callback(statements.append)

            StoreBase.__init__ = traced
            try:
                self.assertEqual(
                    self.request("GET", "/api/v1/projects/p1/backlog").status_code, 200
                )
            finally:
                StoreBase.__init__ = original
            return len([s for s in statements if s.lstrip().upper().startswith(("SELECT", "WITH"))])

        def add(n: int, prefix: str) -> None:
            for i in range(n):
                task = Task(id=f"{prefix}{i}", sprint_id="s2", project_id="p1", title="T")
                self.store.save_task(task)
                Mutations(self.store, via="cli").unplan_task(task)

        add(1, "a")
        few = count()
        add(8, "b")
        self.assertEqual(count(), few)

    def test_sprint_endpoints_do_not_list_or_serve_the_backlog(self) -> None:
        self.file("Waiting")

        sprints = self.request("GET", "/api/v1/projects/p1/sprints").json()
        self.assertEqual([s["id"] for s in sprints["sprints"]], ["s1", "s2"])
        self.assertEqual(sprints["total"], 2)
        planned = self.request("GET", "/api/v1/projects/p1/sprints?status=planned").json()
        self.assertEqual([s["id"] for s in planned["sprints"]], ["s2"])
        self.assertEqual(self.request("GET", "/api/v1/sprints/p1-backlog").status_code, 404)
        self.assertEqual(
            self.request(
                "POST", "/api/v1/sprints/p1-backlog/tasks", json={"title": "Sneak in"}
            ).status_code,
            404,
        )
        for target in ("active", "completed"):
            self.assertEqual(
                self.request(
                    "PATCH", "/api/v1/sprints/p1-backlog", json={"status": target}
                ).status_code,
                400,
            )
        self.assertEqual(self.request("DELETE", "/api/v1/sprints/p1-backlog").status_code, 400)
        self.assertEqual(self.store.get_backlog("p1").status, "planned")

    def test_the_workspace_counts_the_backlog(self) -> None:
        self.file("One")
        self.file("Two", accept=True)
        Mutations(self.store, via="cli").decline_task(self.file("Three"))

        (entry,) = self.request("GET", "/api/v1/workspace").json()["projects"]
        self.assertEqual(entry["backlog"], 2)


class BacklogCliTests(BacklogCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def test_add_list_accept_decline_plan_and_unplan(self) -> None:
        # A request comes from an agent or another system; what a person adds is backlog work.
        first_task, third_task = self.file("First"), None
        code, out, _ = self.run_cli("backlog", "add", "p1", "--title", "Second")
        self.assertEqual(code, 0)
        self.assertIn("accepted, not planned", out)
        third_task = self.file("Third")
        self.assertEqual((first_task.status, third_task.status), ("triage", "triage"))

        code, out, _ = self.run_cli("backlog", "list", "p1", "--json")
        self.assertEqual(code, 0)
        page = json.loads(out)
        self.assertEqual([t["title"] for t in page["tasks"]], ["First", "Third", "Second"])
        first, third, second = (t["id"] for t in page["tasks"])
        filed = self.store.list_events(task_id=second)
        self.assertEqual({e.payload.get("via") for e in filed if e.event_type == "backlog.task_filed"}, {"cli"})

        code, out, _ = self.run_cli("backlog", "list", "p1")
        self.assertIn("Filed, not accepted (2)", out)
        self.assertIn("Accepted, not planned (1)", out)

        self.assertEqual(self.run_cli("backlog", "accept", first)[0], 0)
        self.assertEqual(self.store.get_task(first).status, "todo")
        self.assertEqual(self.run_cli("backlog", "decline", third, "--reason", "dup")[0], 0)
        self.assertEqual(self.store.get_task(third).status, "declined")
        code, out, _ = self.run_cli("backlog", "list", "p1", "--status", "declined", "--json")
        self.assertEqual([t["id"] for t in json.loads(out)["tasks"]], [third])

        code, out, _ = self.run_cli("backlog", "plan", "p1", first, "--sprint", "s2")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store.get_task(first).sprint_id, "s2")
        code, out, _ = self.run_cli(
            "backlog", "plan", "p1", second, "--new-sprint", "Sprint 3", "--goal", "Later"
        )
        self.assertEqual(code, 0)
        self.assertIn("(new)", out)
        new_sprint = self.store.get_sprint(self.store.get_task(second).sprint_id)
        self.assertEqual((new_sprint.title, new_sprint.status), ("Sprint 3", "planned"))

        self.assertEqual(self.run_cli("backlog", "unplan", first)[0], 0)
        self.assertTrue(self.store.get_sprint(self.store.get_task(first).sprint_id).is_backlog)

    def test_refusals_are_reported_and_change_nothing(self) -> None:
        filed = self.file("Not accepted")
        declined = Mutations(self.store, via="cli").decline_task(self.file("Declined"))

        code, _, err = self.run_cli("backlog", "plan", "p1", declined.id, "--sprint", "s2")
        self.assertEqual(code, 1)
        self.assertIn("only backlog work can be planned", err)
        code, _, err = self.run_cli("backlog", "list", "p1", "--status", "bogus")
        self.assertEqual(code, 1)
        code, _, err = self.run_cli(
            "task", "add", "p1", "--title", "T", "--criteria", "c", "--sprint", "p1-backlog"
        )
        self.assertEqual(code, 1)
        self.assertIn("is the backlog", err)
        code, _, err = self.run_cli("sprint", "activate", "p1-backlog")
        self.assertEqual(code, 1)
        self.assertEqual(self.store.get_task(filed.id).status, "triage")

    def test_list_json_carries_where_moved_back_work_came_from(self) -> None:
        moved = Task(id="moved", sprint_id="s2", project_id="p1", title="Moved")
        self.store.save_task(moved)
        self.assertEqual(self.run_cli("backlog", "unplan", "moved")[0], 0)
        fresh = self.file("Fresh")

        code, out, _ = self.run_cli("backlog", "list", "p1", "--json")

        self.assertEqual(code, 0)
        tasks = {t["id"]: t for t in json.loads(out)["tasks"]}
        self.assertEqual(tasks["moved"]["carried_from"], {"id": "s2", "title": "Sprint 2"})
        self.assertIsNone(tasks[fresh.id]["carried_from"])

    def test_sprint_list_does_not_show_the_backlog(self) -> None:
        self.file("Waiting")

        code, out, _ = self.run_cli("sprint", "list", "p1", "--json")

        self.assertEqual(code, 0)
        self.assertNotIn("p1-backlog", out)
        self.assertIn("s2", out)


if __name__ == "__main__":
    unittest.main()


class ForemanAndTheBacklogApiTests(BacklogApiTests):
    """What the API says about requests and about Foreman starting backlog work (ADR-0028)."""

    def autonomous(self, limit: int = 5) -> None:
        self.project.settings = {"task_selection_mode": "autonomous", "max_autonomous_tasks": limit}
        self.store.save_project(self.project)

    def needs_you(self) -> list[dict]:
        return self.request("GET", "/api/v1/projects/p1/needs-you").json()["items"]

    def test_a_directed_project_is_not_asked_to_accept_anything(self) -> None:
        self.file("From an agent")
        self.file("Another")

        self.assertEqual(self.needs_you(), [])
        body = self.request("GET", "/api/v1/projects/p1/backlog").json()
        self.assertEqual(body["foreman"], {"starts": False, "limit": 5, "started": 0, "ready": 0})
        task = self.request("GET", f"/api/v1/tasks/{body['tasks'][0]['id']}").json()
        self.assertFalse(task["foreman_starts_backlog_work"])

    def test_where_foreman_starts_backlog_work_requests_are_one_line(self) -> None:
        self.autonomous(limit=3)
        first = self.file("From an agent")
        self.file("Another")
        self.file("Cleared", accept=True)

        (line,) = self.needs_you()

        self.assertEqual((line["kind"], line["count"], line["task_id"]), ("answer_requests", 2, None))
        self.assertEqual(line["sprint_id"], "p1-backlog")
        body = self.request("GET", "/api/v1/projects/p1/backlog").json()
        self.assertEqual(body["foreman"], {"starts": True, "limit": 3, "started": 0, "ready": 1})
        self.assertTrue(self.request("GET", f"/api/v1/tasks/{first.id}").json()["foreman_starts_backlog_work"])
        # The workspace counts that one line, not each request.
        workspace = self.request("GET", "/api/v1/workspace").json()
        # The bar's Backlog count says how many requests, not one line.
        self.assertEqual(workspace["projects"][0]["backlog_needs_you"], 2)
        # And so does the tab they are answered on, not the one of the findings.
        self.assertEqual(workspace["projects"][0]["requests_to_answer"], 2)
        self.assertEqual(workspace["projects"][0]["findings_to_decide"], 0)
        self.assertEqual(workspace["projects"][0]["needs_you"], 1)

    def test_a_request_another_system_filed_into_a_sprint_is_its_own_line_anywhere(self) -> None:
        intake = Mutations(self.store, via="api", actor="api:pagerduty", role="api")
        task = intake.file_task(self.project, title="Prod is down", into=self.store.get_sprint("s1")).task

        (line,) = self.needs_you()

        self.assertEqual((line["kind"], line["task_id"]), ("accept_filed_work", task.id))

    def test_a_sprint_says_how_many_of_its_tasks_foreman_started(self) -> None:
        self.autonomous(limit=2)
        accepted = self.file("Cleared", accept=True)
        foreman = Mutations(self.store, via="policy", actor="foreman")
        foreman.plan_tasks([accepted], sprint=self.store.get_sprint("s1"), pulled=True)

        sprint = self.request("GET", "/api/v1/sprints/s1").json()

        self.assertEqual((sprint["started_by_foreman"], sprint["foreman_limit"]), (1, 2))
        body = self.request("GET", "/api/v1/projects/p1/backlog").json()
        self.assertEqual(body["foreman"], {"starts": True, "limit": 2, "started": 1, "ready": 0})

    def test_planning_a_request_through_the_api_accepts_it(self) -> None:
        request = self.file("From an agent")

        response = self.request(
            "POST", "/api/v1/projects/p1/backlog/plan", json={"task_ids": [request.id], "sprint_id": "s2"}
        )

        self.assertEqual(response.status_code, 200, response.text)
        stored = self.store.get_task(request.id)
        self.assertEqual((stored.status, stored.sprint_id), ("todo", "s2"))

