"""POST /api/v1/projects/{id}/engine/commands: shutdown a running worker; steer a task."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

import httpx

from foreman.domain.actors import person_actor
from foreman.domain.models import Project, Sprint, Task
from foreman.store import ForemanStore
from sign_in_support import TEST_LOGIN, signed_in_dashboard_app


class EngineCommandApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = str(Path(self._temp.name) / "foreman.db")
        self.store = ForemanStore(self.db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.store.save_project(Project(id="p1", name="P1", repo_path=self._temp.name, workflow_id="development"))
        self.app = signed_in_dashboard_app(self.db_path)

    def post(self, path: str, body: dict) -> httpx.Response:
        async def call():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.post(path, json=body)

        return asyncio.run(call())

    def get(self, path: str) -> httpx.Response:
        async def call():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.get(path)

        return asyncio.run(call())

    def hold_engine(self) -> None:
        with self.store._connection:
            self.store._connection.execute(
                "INSERT INTO leases (id, project_id, resource_type, resource_id, holder_id, lease_token,"
                " status, acquired_at, heartbeat_at, expires_at) VALUES ('l','p1','engine','p1','e','t',"
                "'active','2026-01-01T00:00:00Z','2999-01-01T00:00:00Z','2999-01-01T00:00:00Z')"
            )

    def queued(self) -> list[str]:
        return [c.command for c in self.store.list_engine_commands("p1", limit=10)]

    def test_queues_a_shutdown_for_a_running_engine(self) -> None:
        self.hold_engine()
        response = self.post("/api/v1/projects/p1/engine/commands", {"command": "shutdown", "requested_by": "ana"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["command"]["command"], "shutdown")
        self.assertEqual(body["command"]["status"], "pending")
        # The signed-in person asked, whatever the body says; the row names them by id.
        self.assertEqual(body["requested_by"], TEST_LOGIN)
        self.assertEqual(self.queued(), ["shutdown"])
        person = self.store.get_person_by_login(TEST_LOGIN)
        self.assertEqual(
            [c.requested_by for c in self.store.list_engine_commands("p1", limit=10)],
            [person_actor(person.id)],
        )

    def test_pause_and_resume_are_holds_on_the_work_now(self) -> None:
        """ADR-0043: pausing is not an engine command; the refusal says where it went."""
        self.hold_engine()
        for command in ("pause", "resume"):
            with self.subTest(command=command):
                response = self.post("/api/v1/projects/p1/engine/commands", {"command": command})
                self.assertEqual(response.status_code, 400)
                self.assertIn("pause and resume the work itself", response.json()["error"])
        self.assertEqual(self.queued(), [])

    def test_refuses_when_no_engine_is_running_and_queues_nothing(self) -> None:
        response = self.post("/api/v1/projects/p1/engine/commands", {"command": "shutdown"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {"error": "The engine for p1 is not running, so there is nothing to stop.", "code": "invalid_request"},
        )
        self.assertEqual(self.queued(), [])

    def test_refuses_commands_that_are_not_steering(self) -> None:
        self.hold_engine()
        for command in ("run_task", "stop_task", "", "explode"):
            with self.subTest(command=command):
                response = self.post("/api/v1/projects/p1/engine/commands", {"command": command})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["code"], "invalid_request")
        self.assertEqual(self.queued(), [])

    def test_try_again_queues_a_retry_for_the_backend_it_names(self) -> None:
        """ADR-0051: the page's Try again lifts the worker's wait for one usage window."""
        self.hold_engine()
        named = self.post("/api/v1/projects/p1/engine/commands", {"command": "retry", "backend": "codex"})
        every = self.post("/api/v1/projects/p1/engine/commands", {"command": "retry"})
        self.assertEqual(named.status_code, 200, named.text)
        self.assertEqual(named.json()["command"]["backend"], "codex")
        self.assertEqual(every.status_code, 200, every.text)
        self.assertIsNone(every.json()["command"]["backend"])
        commands = self.store.list_engine_commands("p1", limit=10)
        self.assertEqual(
            sorted((c.command, c.backend or "") for c in commands),
            [("retry", ""), ("retry", "codex")],
        )

    def test_only_a_retry_names_a_backend(self) -> None:
        self.hold_engine()
        response = self.post("/api/v1/projects/p1/engine/commands", {"command": "shutdown", "backend": "codex"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("only a retry names a backend", response.json()["error"])
        self.assertEqual(self.queued(), [])

    def test_a_retry_is_refused_when_no_engine_is_running(self) -> None:
        response = self.post("/api/v1/projects/p1/engine/commands", {"command": "retry"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("not running, so there is nothing to retry", response.json()["error"])
        self.assertEqual(self.queued(), [])

    def test_the_workspace_names_the_spent_usage_windows_and_their_steps(self) -> None:
        """The project page reads its worker's waits, and the steps they hold, from the workspace."""
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="Build it", status="todo"))
        self.hold_engine()
        self.store.set_backend_wait(
            project_id="p1", backend="claude_code", holder_id="e",
            until_at="2999-01-01T00:00:00Z", retry_after=None, detail="limit",
        )

        waits = self.get("/api/v1/workspace").json()["projects"][0]["usage_waits"]
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0]["backend"], "claude_code")
        self.assertEqual(waits[0]["until"], "2999-01-01T00:00:00Z")
        self.assertEqual([(s["task_id"], s["step"]) for s in waits[0]["steps"]], [("t1", "develop")])

        # Lifted by the worker: the page shows none.
        self.store.clear_backend_waits("p1")
        self.assertEqual(self.get("/api/v1/workspace").json()["projects"][0]["usage_waits"], [])

    def test_an_unknown_project_is_404(self) -> None:
        response = self.post("/api/v1/projects/nope/engine/commands", {"command": "pause"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "not_found")


if __name__ == "__main__":
    unittest.main()


class SteerTaskApiTests(EngineCommandApiTests):
    """POST /tasks/{id}/steer: guidance an agent reads now, by interrupting its step."""

    def running_task(self, *, agent: bool = True) -> None:
        from foreman.domain.models import Run, Sprint, Task

        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.store.save_task(
            Task(id="t1", sprint_id="s1", project_id="p1", title="T", status="in_progress", workflow_current_step="develop")
        )
        self.store.save_run(
            Run(
                id="r1",
                task_id="t1",
                project_id="p1",
                role_id="developer" if agent else "_builtin:run_tests",
                workflow_step="develop" if agent else "test",
                agent_backend="claude_code" if agent else "builtin",
                status="running",
            )
        )

    def guidance(self) -> list[str]:
        return [e.payload["text"] for e in self.store.list_events(task_id="t1") if e.event_type == "human.message"]

    def test_records_the_note_and_asks_the_engine_to_interrupt_the_step(self) -> None:
        self.running_task()
        self.hold_engine()

        response = self.post("/api/v1/tasks/t1/steer", {"text": "Stop: the schema is in models.py."})

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["status"], body["step"]), ("interrupting", "develop"))
        self.assertIn("develop step is being interrupted", body["message"])
        self.assertEqual(self.guidance(), ["Stop: the schema is in models.py."])
        self.assertEqual(self.queued(), ["steer_task"])

    def test_refused_when_no_agent_is_running_on_the_task_and_nothing_is_recorded(self) -> None:
        self.running_task(agent=False)
        self.hold_engine()

        response = self.post("/api/v1/tasks/t1/steer", {"text": "Too late."})

        self.assertEqual(response.status_code, 400)
        self.assertIn("nothing to interrupt", response.json()["error"])
        self.assertEqual(self.guidance(), [])
        self.assertEqual(self.queued(), [])

    def test_refused_when_the_engine_is_not_running(self) -> None:
        self.running_task()

        response = self.post("/api/v1/tasks/t1/steer", {"text": "Anyone there?"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("engine is not running", response.json()["error"])
        self.assertEqual(self.queued(), [])

    def test_needs_text(self) -> None:
        self.running_task()
        self.hold_engine()

        self.assertEqual(self.post("/api/v1/tasks/t1/steer", {"text": "  "}).status_code, 400)

