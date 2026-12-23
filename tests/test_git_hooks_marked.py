"""A repository's hooks, started by Foreman's own git, carry the mark of an agent's step (FOR-F348).

With ``core.hooksPath`` naming a tracked folder (husky, for example) the hook
that runs is the branch's, which an agent may have written.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from foreman.domain.childenv import AGENT_STEP_ENV, DATABASE_ENV_NAMES
from foreman.domain.models import Project, Task
from foreman.repo.git import merge_branch, push_branch, run_git, work_not_in_ref
from foreman.repo.worktrees import WorktreeManager

ADDRESS = "postgresql://foreman:not-for-a-hook@127.0.0.1:1/foreman"
HOOKS = (
    "post-checkout", "pre-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-merge-commit", "post-merge", "pre-push", "post-index-change",
)  # fmt: skip


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def log(tmp_path: Path) -> Path:
    return tmp_path / "hooks.log"


@pytest.fixture
def repo(tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with tracked hooks, and the engine's environment: an address and no mark."""

    repo = tmp_path / "repo"
    (repo / ".hooks").mkdir(parents=True)
    names = " ".join(f"${{{name}-}}" for name in DATABASE_ENV_NAMES)
    for name in HOOKS:
        hook = repo / ".hooks" / name
        hook.write_text(
            f'#!/bin/sh\necho "{name} mark=${{{AGENT_STEP_ENV}-none}} db=$(echo {names})" >> "{log}"\n',
            encoding="utf-8",
        )
        hook.chmod(0o755)
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "checkout", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "config", "core.hooksPath", ".hooks")
    for name in DATABASE_ENV_NAMES:
        monkeypatch.setenv(name, ADDRESS)
    assert AGENT_STEP_ENV not in os.environ
    log.unlink(missing_ok=True)
    return repo


def _ran(log: Path) -> set[str]:
    """The hooks that ran, each of them marked and with no database address."""

    lines = log.read_text(encoding="utf-8").splitlines()
    ran = {line.split(" ", 1)[0] for line in lines}
    assert set(lines) == {f"{name} mark=1 db=" for name in ran}
    log.unlink()
    return ran


def _manager(repo: Path) -> WorktreeManager:
    return WorktreeManager(
        Project(
            id="p1", name="Hooks", repo_path=str(repo), workflow_id="development", default_branch="main"
        )
    )


def _task_tree(repo: Path) -> Path:
    task = Task(id="t1", sprint_id="s1", project_id="p1", title="A task", branch_name="feat/t1")
    return _manager(repo).ensure(task)


def test_a_branchs_post_checkout_hook_is_marked_when_a_tasks_worktree_is_created(
    repo: Path, log: Path
) -> None:
    _task_tree(repo)
    assert "post-checkout" in _ran(log)


@pytest.mark.parametrize("finishing", [False, True])
def test_the_hooks_of_a_merge_are_marked(repo: Path, log: Path, finishing: bool) -> None:
    """Git's own merge commit, and the one Foreman makes after it has added its files."""

    tree = _task_tree(repo)
    (tree / "work.txt").write_text("work\n", encoding="utf-8")
    run_git(tree, "add", "work.txt")
    run_git(tree, "commit", "-m", "feat: work")
    assert {"pre-commit", "commit-msg", "post-commit"} <= _ran(log)

    integration = _manager(repo).ensure_integration()
    log.unlink(missing_ok=True)
    result = merge_branch(
        integration, "feat/t1", "main", finish=(lambda path: None) if finishing else None
    )
    assert result.success, result.detail
    assert _git(repo, "show", "main:work.txt") == "work"
    expected = {"post-commit"} if finishing else {"pre-merge-commit", "commit-msg", "post-merge"}
    assert expected <= _ran(log)


def test_the_hook_of_a_push_is_marked_and_has_no_database(repo: Path, log: Path, tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "--bare", "origin.git")
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    result = push_branch(repo, remote="origin", branch="main")
    assert result.returncode == 0, result.stderr
    assert "pre-push" in _ran(log)


def test_the_hook_of_a_command_that_only_reads_is_marked(repo: Path, log: Path) -> None:
    """A refreshed index starts ``post-index-change``: no git command is known to start no hook."""

    os.utime(repo / ".gitignore", (1, 1))
    run_git(repo, "status")
    assert _ran(log) == {"post-index-change"}
    work_not_in_ref(repo, repo, "main")
    assert _ran(log) == {"post-index-change"}


def test_a_persons_own_git_is_not_marked(repo: Path, log: Path) -> None:
    _task_tree(repo)
    log.unlink()
    assert AGENT_STEP_ENV not in os.environ
    _git(repo, "commit", "-q", "--allow-empty", "-m", "by hand")
    assert f"pre-commit mark=none db={ADDRESS}" in log.read_text(encoding="utf-8")
