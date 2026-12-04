"""A failed collection of a review's findings can be retried after its task is deleted.

``review_collections`` rows outlive their task. The CLI and the API accept
the task's key when a collection row exists for it, and still refuse a key
no row names.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from foreman.cli import main
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.services import Services
from foreman.services.errors import NotFoundError
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app


class DeletedTaskCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = str(Path(tmp.name) / "f.db")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.store.save_project(
            Project(id="p1", name="P", repo_path=tmp.name, workflow_id="development"))
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        task = self.store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="Merged then deleted",
                                         status="done", created_at="2026-11-01T00:00:00Z"))
        self.key = task.task_key
        self.store.save_run(Run(
            id="rv", task_id=task.id, project_id="p1", role_id="code_reviewer", workflow_step="review",
            agent_backend="claude_code", status="completed", outcome="approve",
            record={"kind": "review_verdict", "fields": {"criteria": [], "findings": [
                {"severity": "S3", "finding": "Kept"}]}},
            created_at="2026-11-01T00:00:00Z", completed_at="2026-11-01T00:00:00Z"))
        self.store.save_run(Run(id="mr", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at="2026-11-01T01:00:00Z"))
        self.store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp="2026-11-01T01:00:00Z", payload={}))
        self.store.mark_review_collection_failed("p1", self.key, at="2026-11-01T02:00:00Z", error="transient")
        self.store.delete_task(task.id)
        self.assertIsNone(self.store.task_by_key("p1", self.key))
        self.assertIsNotNone(self.store.review_collection("p1", self.key))

    def assertSettled(self) -> None:
        row = self.store.review_collection("p1", self.key)
        self.assertTrue(row is not None and row.collected)


class ThroughTheService(DeletedTaskCase):
    def test_a_person_retries_with_the_key_of_the_deleted_task(self) -> None:
        result = Services(self.store).findings.collect_review_findings("p1", task=self.key, requested_by="alice")
        self.assertEqual(result["task_key"], self.key)
        self.assertEqual(result["retried_by"], "alice")
        self.assertSettled()

    def test_a_key_no_collection_names_is_still_not_found(self) -> None:
        with self.assertRaises(NotFoundError):
            Services(self.store).findings.collect_review_findings("p1", task="P-999", requested_by="alice")


class ThroughTheCli(DeletedTaskCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*argv, "--db", self.db_path])
        return code, out.getvalue(), err.getvalue()

    def test_a_person_retries_with_the_key_of_the_deleted_task(self) -> None:
        code, out, err = self.run_cli("finding", "collect", self.key, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["task_key"], self.key)
        self.assertSettled()

    def test_the_project_may_be_named(self) -> None:
        code, _, err = self.run_cli("finding", "collect", self.key, "--project", "p1")
        self.assertEqual(code, 0, err)

    def test_a_key_no_collection_names_is_unknown(self) -> None:
        code, _, err = self.run_cli("finding", "collect", "P-999")
        self.assertEqual(code, 1)
        self.assertIn("Unknown task", err)

    def test_a_key_of_another_project_is_not_taken(self) -> None:
        code, _, err = self.run_cli("finding", "collect", self.key, "--project", "p2")
        self.assertEqual(code, 1)
        self.assertIn("Unknown task", err)


class ThroughTheApi(DeletedTaskCase):
    def post(self, body: dict) -> httpx.Response:
        app = signed_in_dashboard_app(self.db_path)

        async def go():
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.post("/api/v1/projects/p1/findings/collect", json=body)

        return asyncio.run(go())

    def test_a_person_retries_with_the_key_of_the_deleted_task(self) -> None:
        response = self.post({"task": self.key, "requested_by": "ada"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["task_key"], self.key)
        self.assertSettled()

    def test_a_key_no_collection_names_is_not_found(self) -> None:
        self.assertEqual(self.post({"task": "P-999"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
