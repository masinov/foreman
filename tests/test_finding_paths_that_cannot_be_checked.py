"""A reported path that cannot be checked, or names only the repository's own folder.

Any error while checking a path means the path is outside the repository, and
the report is kept (its path in the detail). A removed worktree is the
project's only by the key of one of its tasks. A relative path reads no
settings. A path that is only the repository's own folder is no path.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from foreman.cli import main
from foreman.domain.findings import match_key, outside_path_key, repo_relative_path
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.mutations import Mutations
from foreman.repo import worktrees
from foreman.repo.worktrees import worktree_root
from foreman.store import ForemanStore
from sign_in_support import signed_in_dashboard_app


class PathCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.db_path = str(self.tmp / "f.db")
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.store.save_project(
            Project(id="p1", name="P", repo_path=str(self.repo), workflow_id="development"))
        self.store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        self.agent = Mutations(self.store, via="engine", actor="agent:developer", role="developer")

    def report(self, path: str | None, title: str = "A defect"):
        return self.agent.report_finding(self.project, title=title, severity="S3", detail="d", evidence="e",
                                         path=path, source="agent", reported_by="agent:developer")

    def use_root(self, root: Path) -> None:
        self.project.settings["worktree_root"] = str(root)
        self.project = self.store.save_project(self.project)

    def add_tasks(self, project_id: str, count: int) -> None:
        for number in range(count):
            self.store.save_task(Task(id=f"{project_id}-t{number}", sprint_id="s1" if project_id == "p1" else "s2",
                                      project_id=project_id, title=f"T{number}"))


class AnErrorWhileCheckingAPathMeansOutside(PathCase):
    def setUp(self) -> None:
        super().setUp()
        self.shared = self.tmp / "shared"
        self.shared.mkdir()
        self.use_root(self.shared)
        self.path = f"{self.shared}/{'a' * 300}/x.py"

    def assertKept(self, finding) -> None:
        self.assertIsNone(finding.path)
        self.assertIn(self.path, finding.detail)
        self.assertIn("outside the repository", finding.detail)

    def test_a_folder_name_too_long_for_the_disk_from_an_agent(self) -> None:
        self.assertKept(self.report(self.path).finding)

    def test_from_the_cli(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["finding", "add", "p1", "--title", "A defect", "--severity", "S3", "--path", self.path,
                         "--db", self.db_path, "--json"])
        self.assertEqual(code, 0, err.getvalue())
        (finding,) = self.store.list_findings("p1")
        self.assertKept(finding)

    def test_from_the_api(self) -> None:
        app = signed_in_dashboard_app(self.db_path)

        async def go():
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.post("/api/v1/projects/p1/findings",
                                         json={"title": "A defect", "severity": "S3", "path": self.path})

        response = asyncio.run(go())
        self.assertEqual(response.status_code, 201, response.text)
        (finding,) = self.store.list_findings("p1")
        self.assertKept(finding)

    def test_any_error_from_the_check_keeps_the_report(self) -> None:
        for error in (OSError("disk"), PermissionError("no"), ValueError("embedded null"), RuntimeError("x")):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(worktrees, "WorktreeManager", side_effect=error), \
                        mock.patch.object(Path, "exists", side_effect=error):
                    finding = self.report(f"{self.shared}/P-1/x.py", title=f"T {type(error).__name__}").finding
                self.assertIsNone(finding.path)
                self.assertIn("outside the repository", finding.detail)

    def test_a_path_with_a_null_character_is_kept(self) -> None:
        finding = self.report(f"{self.shared}/P\x00-1/x.py").finding
        self.assertIsNone(finding.path)


class AWorktreeAlreadyRemovedIsJudgedByTheKeyOfATask(PathCase):
    def test_another_projects_key_with_the_same_prefix_is_outside(self) -> None:
        shared = self.tmp / "shared"
        self.use_root(shared)
        self.store.save_project(Project(id="p2", name="P", repo_path=str(self.tmp / "other"),
                                        workflow_id="development"))
        self.store.save_sprint(Sprint(id="s2", project_id="p2", title="S", status="active"))
        self.add_tasks("p2", 9)
        key = self.store.get_task("p2-t8").task_key
        self.assertIsNone(self.store.task_by_key("p1", key))
        self.assertIsNone(self.report(f"{shared}/{key}/app.py").finding.path)

    def test_a_key_that_only_has_the_projects_prefix_is_outside(self) -> None:
        shared = self.tmp / "shared"
        self.use_root(shared)
        self.assertIsNone(self.report(f"{shared}/P-99/app.py").finding.path)

    def test_the_key_of_a_task_of_the_project_is_inside(self) -> None:
        shared = self.tmp / "shared"
        self.use_root(shared)
        self.add_tasks("p1", 2)
        key = self.store.get_task("p1-t1").task_key
        self.assertEqual(self.report(f"{shared}/{key}/pkg/app.py").finding.path, "pkg/app.py")
        self.assertEqual(self.report(f"{shared}/_sandbox-{key}/pkg/app.py", title="Other").finding.path, "pkg/app.py")

    def test_a_key_in_the_projects_merges_is_inside_though_its_task_is_deleted(self) -> None:
        shared = self.tmp / "shared"
        self.use_root(shared)
        task = self.store.save_task(Task(id="gone", sprint_id="s1", project_id="p1", title="Gone"))
        key = task.task_key
        self.store.save_run(Run(id="mr", task_id=task.id, project_id="p1", role_id="_builtin:merge",
                                workflow_step="merge", agent_backend="builtin", status="completed",
                                outcome="success", created_at="2026-11-01T01:00:00Z"))
        self.store.save_event(Event(id="me", run_id="mr", task_id=task.id, project_id="p1",
                                    event_type="engine.merge", timestamp="2026-11-01T01:00:00Z", payload={}))
        self.store.delete_task(task.id)
        self.assertIsNone(self.store.task_by_key("p1", key))
        self.assertEqual(self.report(f"{shared}/{key}/pkg/app.py").finding.path, "pkg/app.py")


class ARelativePath(PathCase):
    def test_reads_no_settings(self) -> None:
        self.project.settings["max_step_visits"] = "many"
        self.assertEqual(self.report("pkg/mod.py").finding.path, "pkg/mod.py")

    def test_a_path_not_through_the_worktree_folder_is_stored_when_the_settings_do_not_validate(self) -> None:
        self.project.settings["max_step_visits"] = "many"
        self.assertEqual(self.report("pkg/./mod.py", title="Second").finding.path, "pkg/mod.py")

    def test_through_a_task_worktree_is_relative_to_the_worktree(self) -> None:
        root = worktree_root(self.project).relative_to(self.repo)
        self.assertEqual(self.report(f"{root}/P-1/pkg/mod.py").finding.path, "pkg/mod.py")

    def test_that_climbs_out_of_its_folder_is_outside(self) -> None:
        finding = self.report("../elsewhere/mod.py").finding
        self.assertIsNone(finding.path)
        self.assertIn("outside the repository", finding.detail)


class APathThatIsOnlyTheRepositoryFolderIsNoPath(PathCase):
    FOLDER_ONLY = (".", "./", "a/..", ".:12", "./.", "./.:3")

    def test_it_is_not_stored_as_a_path(self) -> None:
        for number, path in enumerate(self.FOLDER_ONLY):
            with self.subTest(path):
                self.assertIsNone(self.report(path, title=f"Defect {number}").finding.path)

    def test_it_is_not_inside_the_repository(self) -> None:
        for path in self.FOLDER_ONLY:
            with self.subTest(path):
                self.assertEqual(repo_relative_path(path, repo="/repo"), (None, False))

    def test_a_line_number_alone_does_not_make_a_path(self) -> None:
        self.assertEqual(repo_relative_path(".:12", repo="/repo"), (None, False))
        self.assertEqual(repo_relative_path("/repo/.:12", repo="/repo"), (None, False))

    def test_it_does_not_land_on_a_report_with_no_path(self) -> None:
        for number, path in enumerate(self.FOLDER_ONLY):
            title = f"Something broke {number}"
            with self.subTest(path):
                self.assertFalse(self.report(None, title=title).sighting)
                self.assertFalse(self.report(path, title=title).sighting)

    def test_the_key_of_each_differs_from_the_key_of_no_path(self) -> None:
        none = match_key(None, "Something broke")
        for path in self.FOLDER_ONLY:
            with self.subTest(path):
                self.assertNotEqual(match_key(outside_path_key(path), "Something broke"), none)

    def test_a_real_file_with_a_line_is_unchanged(self) -> None:
        self.assertEqual(repo_relative_path("a.py:12", repo="/repo"), ("a.py:12", True))
        self.assertEqual(self.report("pkg/a.py").finding.path, "pkg/a.py")


if __name__ == "__main__":
    unittest.main()
