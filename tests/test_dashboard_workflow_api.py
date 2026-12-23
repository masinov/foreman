"""The workflow reads and the settings errors the project settings page uses."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx

from foreman.definitions.layers import save_workflow
from foreman.definitions.task_workflow import pin_task_workflow
from foreman.definitions.workflows import default_workflows_dir
from foreman.domain.models import Project, Sprint, Task
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app


class WorkflowApiCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = self.new_database()
        self.store = ForemanStore(self.db_path)
        self.store.initialize()
        self.addCleanup(self.store.close)
        self.app = signed_in_dashboard_app(self.db_path)

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def run():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(run())

    def project(self, pid: str, workflow: str = "development", **settings) -> None:
        self.store.save_project(
            Project(id=pid, name=pid, repo_path=self._temp.name, workflow_id=workflow, settings=settings)
        )


class TaskWorkflowTests(WorkflowApiCase):
    """The workflow a task runs through is the version it started with, not the project's of now."""

    def test_a_started_task_shows_what_it_pinned_and_the_project_counts_it(self) -> None:
        self.project("p1")
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        task = Task(id="t1", sprint_id="s1", project_id="p1", title="T", status="in_progress")
        self.store.save_task(task)

        fresh = self.call("GET", "/api/v1/tasks/t1/workflow").json()
        self.assertIsNone(fresh["instance"])
        self.assertEqual(fresh["workflow"]["id"], "development")

        pin_task_workflow(self.store, task)
        self.assertEqual(self.call("GET", "/api/v1/projects/p1/workflow").json()["tasks_on_other_versions"], 0)
        text = default_workflows_dir().joinpath("development.toml").read_text(encoding="utf-8")
        save_workflow(self.store, "p1", text.replace('role = "developer"', 'role = "developer"\nmax_visits = 2'), changed_by="olga")

        project = self.call("GET", "/api/v1/projects/p1/workflow").json()
        self.assertEqual(project["tasks_on_other_versions"], 1)
        self.assertEqual(project["steps"][0]["max_visits"], 2)
        shown = self.call("GET", "/api/v1/tasks/t1/workflow").json()
        self.assertEqual(shown["instance"]["digest"], shown["workflow"]["digest"])
        self.assertNotEqual(shown["workflow"]["digest"], project["digest"])
        self.assertIsNone(shown["workflow"]["steps"][0]["max_visits"])

    def test_unknown_ones_are_404(self) -> None:
        self.assertEqual(self.call("GET", "/api/v1/tasks/nope/workflow").status_code, 404)
        self.assertEqual(self.call("GET", "/api/v1/sprints/nope/workflow").status_code, 404)

    def test_a_sprint_not_activated_shows_the_workflow_it_would_get(self) -> None:
        self.project("p1")
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="planned"))
        shown = self.call("GET", "/api/v1/sprints/s1/workflow").json()
        self.assertEqual((shown["workflow"]["id"], shown["instance"], shown["entries"]), ("sprint_default", None, []))
        self.assertEqual(shown["workflow"]["steps"][0]["needs"], [])
        self.assertIsNone(shown["workflow"]["steps"][0]["command"])


class ProjectWorkflowTests(WorkflowApiCase):
    def test_steps_transitions_roles_and_source(self) -> None:
        self.project("p1")
        body = self.call("GET", "/api/v1/projects/p1/workflow").json()
        self.assertEqual(body["id"], "development")
        self.assertEqual(
            [step["id"] for step in body["steps"]],
            ["develop", "test", "review", "merge_approval", "merge", "done"],
        )
        self.assertTrue(body["source_path"].endswith("development.toml"))
        self.assertTrue(Path(body["source_path"]).is_file())
        by_edge = {(t["from"], t["outcome"]): t for t in body["transitions"]}
        self.assertEqual(by_edge[("test", "failure")]["to"], "develop")
        self.assertTrue(by_edge[("test", "failure")]["carry_output"])
        self.assertEqual(by_edge[("test", "success")]["to"], "review")
        self.assertEqual(by_edge[("merge_approval", "approve")]["to"], "merge")
        gate = next(step for step in body["steps"] if step["id"] == "merge_approval")
        self.assertEqual(gate["policy"], "merge_approval")

    def test_roles_are_the_ones_the_steps_use_with_backend_and_model(self) -> None:
        self.project("p1")
        roles = {r["id"]: r for r in self.call("GET", "/api/v1/projects/p1/workflow").json()["roles"]}
        self.assertEqual(set(roles), {"developer", "code_reviewer"})
        self.assertEqual(roles["developer"]["backend"], "claude_code")
        self.assertEqual(roles["developer"]["model"], "")
        # The code reviewer runs on the project's default model, as development does.
        self.assertEqual(roles["code_reviewer"]["model"], "")
        self.assertTrue(roles["code_reviewer"]["description"])

    def test_requirements_are_facts_and_claims_read_from_the_steps(self) -> None:
        self.project("p1")
        requirements = self.call("GET", "/api/v1/projects/p1/workflow").json()["requirements"]
        kinds = {r["id"]: r["kind"] for r in requirements}
        self.assertEqual(
            kinds, {"tests": "fact", "code-review": "claim", "acceptance-criteria": "claim"}
        )

    def test_another_workflow_has_other_steps_and_requirements(self) -> None:
        self.project("p1")
        self.project("p2", workflow="development_secure")
        first = self.call("GET", "/api/v1/projects/p1/workflow").json()
        second = self.call("GET", "/api/v1/projects/p2/workflow").json()
        self.assertEqual(second["id"], "development_secure")
        self.assertNotEqual([s["id"] for s in first["steps"]], [s["id"] for s in second["steps"]])
        self.assertIn("security-review", {r["id"] for r in second["requirements"]})
        self.assertNotIn("security-review", {r["id"] for r in first["requirements"]})

    def test_says_whether_requirements_are_enforced(self) -> None:
        self.project("p1")
        self.project("p2", completion_guard_enabled=False)
        self.assertTrue(self.call("GET", "/api/v1/projects/p1/workflow").json()["requirements_enforced"])
        self.assertFalse(self.call("GET", "/api/v1/projects/p2/workflow").json()["requirements_enforced"])

    def test_unknown_project_is_not_found(self) -> None:
        self.assertEqual(self.call("GET", "/api/v1/projects/nope/workflow").status_code, 404)


class WorkflowListTests(WorkflowApiCase):
    def test_lists_every_workflow_described_like_a_project_workflow(self) -> None:
        self.project("p1")
        listed = self.call("GET", "/api/v1/workflows").json()["workflows"]
        ids = {w["id"] for w in listed}
        self.assertIn("development", ids)
        self.assertIn("development_secure", ids)
        mine = self.call("GET", "/api/v1/projects/p1/workflow").json()
        development = next(w for w in listed if w["id"] == "development")
        for key in ("name", "steps", "transitions", "roles", "requirements", "source_path"):
            self.assertEqual(development[key], mine[key])


class ChangeWorkflowTests(WorkflowApiCase):
    def test_changes_the_projects_workflow(self) -> None:
        self.project("p1")
        response = self.call("PATCH", "/api/v1/projects/p1/settings", json={"workflow_id": "development_secure"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.get_project("p1").workflow_id, "development_secure")
        self.assertEqual(self.call("GET", "/api/v1/projects/p1/workflow").json()["id"], "development_secure")

    def test_refuses_a_workflow_that_does_not_exist(self) -> None:
        self.project("p1")
        response = self.call("PATCH", "/api/v1/projects/p1/settings", json={"workflow_id": "nope"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["field"], "workflow_id")
        self.assertEqual(self.store.get_project("p1").workflow_id, "development")


class SettingsFieldErrorTests(WorkflowApiCase):
    def test_a_refusal_names_the_setting_it_is_about(self) -> None:
        self.project("p1")
        response = self.call(
            "PATCH",
            "/api/v1/projects/p1/settings",
            json={"settings": {"max_step_visits": 3, "cost_limit_per_task_usd": -1}},
        )
        body = response.json()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(body["code"], "invalid_request")
        self.assertEqual(body["field"], "cost_limit_per_task_usd")
        self.assertIn("non-negative", body["error"])
        # Nothing was saved.
        self.assertNotIn("max_step_visits", self.store.get_project("p1").settings)

    def test_an_error_without_a_field_has_no_field_key(self) -> None:
        self.project("p1")
        body = self.call("PATCH", "/api/v1/projects/p1/settings", json={"unknown_field": 1}).json()
        self.assertNotIn("field", body)


class EffectiveSettingsTests(WorkflowApiCase):
    def test_settings_carry_every_value_as_it_applies(self) -> None:
        self.project("p1", max_step_visits=7, merge_approval="human")
        body = self.call("GET", "/api/v1/projects/p1/settings").json()
        effective = body["effective"]
        self.assertEqual(effective["max_step_visits"], 7)
        self.assertEqual(effective["merge_approval"], "human")
        # Unset values read as the engine reads them.
        self.assertEqual(effective["max_autonomous_tasks"], 5)
        self.assertEqual(effective["triage"], "human")
        self.assertEqual(effective["worktree_link_paths"], [])
        self.assertIsNone(effective["event_retention_days"])
        # What was stored is still reported as stored.
        self.assertEqual(body["settings"], {"max_step_visits": 7, "merge_approval": "human"})
        self.assertIn("worktree_setup_command", body["host_level_settings"])
        self.assertNotIn("test_command", body["host_level_settings"])


if __name__ == "__main__":
    unittest.main()
