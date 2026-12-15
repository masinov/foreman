"""A store, a project and a git repository for tests of the engine's resume and retry seams."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from foreman.domain.models import Project, Sprint
from foreman.repo.git import head_sha, run_git
from foreman.store import ForemanStore


def now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    run_git(path, "init")
    run_git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    run_git(path, "config", "user.email", "test@example.com")
    run_git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("hello\n")
    (path / "tests").mkdir()
    (path / "tests" / "test_shared.py").write_text("def test_shared():\n    assert True\n")
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", "initial")
    sha = head_sha(path, "HEAD")
    assert sha is not None
    return sha


def make_store_project(
    tmp_path: Path,
    database: str,
    *,
    workflow_id: str = "development",
    settings: dict | None = None,
):
    repo = tmp_path / "repo"
    init_git_repo(repo)
    store = ForemanStore(database)
    store.initialize()
    project = Project(
        id="proj",
        name="Proj",
        repo_path=str(repo),
        workflow_id=workflow_id,
        default_branch="main",
        settings=settings or {},
        created_at=now_text(),
        updated_at=now_text(),
    )
    store.save_project(project)
    sprint = Sprint(
        id="sprint-1",
        project_id=project.id,
        title="Sprint 1",
        status="active",
        order_index=0,
        created_at=now_text(),
    )
    store.save_sprint(sprint)
    return store, project, sprint, repo
