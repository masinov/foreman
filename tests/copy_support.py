"""Copies of a database on the tests' own server, and the real project beside one.

``make_review_copy`` makes the copy, as for a review or a preview; only the
container it is made in is played by the tests' server, so these run where no
container can be started. ``RealProject`` is what a copy's projects name: a
checkout with its remote, its worktrees, its branches and its ``.foreman/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from foreman.domain.models import Project, Sprint, Task
from foreman.repo.worktrees import WorktreeManager
from foreman.store import ForemanStore
from foreman.store.review_copy import copy_failure, make_review_copy


class TestServerContainer:
    """The container a copy is made in, played by the tests' own server."""

    __test__ = False
    socket_dir = None

    def __init__(self, server, *, migrated: bool = False) -> None:
        self.server = server
        #: Start from the template at the current schema: the same tables, without running every migration.
        self.migrated = migrated

    def ensure_running(self) -> None:
        pass

    def create_database(self, _prefix: str) -> SimpleNamespace:
        name, address = self.server.new_database(migrated=self.migrated)
        return SimpleNamespace(role=name, address=address)

    def drop(self, login: SimpleNamespace) -> None:
        self.server.drop(login.role)

    def release(self) -> None:
        pass


@contextmanager
def copies(server, directory: Path, *, migrated: bool = False):
    """``make(store)`` gives the address of a copy of its database; every one is dropped at the end."""

    made = []

    def make(store: ForemanStore) -> str:
        where = directory / f"review-{len(made)}"
        copy = make_review_copy(
            store, None, where, container_factory=lambda: TestServerContainer(server, migrated=migrated)
        )
        assert copy is not None, copy_failure(where)
        made.append(copy)
        return copy.location

    try:
        yield make
    finally:
        for copy in made:
            copy.drop()


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def files(root: Path) -> dict[str, tuple[int, str]]:
    """Every file under ``root``, git's own too, with when it was written and what it holds."""

    return {
        str(path.relative_to(root)): (
            path.lstat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "",
        )
        for path in sorted(root.rglob("*"))
    }


def rows(address: str, *, but: tuple[str, ...] = ()) -> dict[str, list[str]]:
    """Every row of every table of a database, a table's in the order of their text."""

    with ForemanStore(address) as store:
        return {
            table: sorted(
                json.dumps(list(row), default=str)
                for row in store._connection.execute(f'SELECT * FROM "{table}"').fetchall()
            )
            for table in sorted(store._table_names())
            if table not in but
        }


# --- What this process starts -------------------------------------------------------

#: Where the programs started are noted, while somebody looks (``programs_started``).
_NOTED: list[list[str]] = []
_LOOKING = False


def _note(event: str, args: tuple) -> None:
    if _LOOKING and event == "subprocess.Popen":
        command = args[1]
        _NOTED.append([command] if isinstance(command, (str, bytes)) else [os.fspath(part) for part in command])


# An audit hook cannot be taken off again: it does nothing unless somebody looks.
sys.addaudithook(_note)


@contextmanager
def programs_started() -> Iterator[list[list[str]]]:
    """The command lines of the programs this process starts meanwhile, whatever starts them."""

    global _LOOKING
    _NOTED.clear()
    _LOOKING = True
    noted: list[list[str]] = []
    try:
        yield noted
    finally:
        _LOOKING = False
        noted.extend(_NOTED)


# --- The real project ---------------------------------------------------------------


class RealProject:
    """A project as the live database has it, with everything of it that is outside the database.

    The checkout is on ``main`` with a remote, an integration tree, the
    projected context, a task underway in its worktree and one done whose
    worktree was left; its settings have Foreman commit, tag and push.
    """

    SETTINGS = {
        "test_command": "true",
        "generate_copies": True,
        "generate_changelog": True,
        "write_checkpoint_notes": True,
        "merge_push_remote": "origin",
        "labels": {"ui": "What a person sees"},
    }

    def __init__(self, store: ForemanStore, root: Path) -> None:
        self.store = store
        self.root = root
        self.remote = root / "remote.git"
        self.repo = root / "repo"
        root.mkdir()
        git(root, "init", "--bare", str(self.remote))
        git(root, "init", str(self.repo))
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        for name, text in {
            ".gitignore": ".foreman/\n",
            "README.md": "# The real project\n",
            "docs/guide.md": "# Guide\n\n## Rules\n\nThe first rule.\n",
            "changes/FOR-1.md": "# A change\n\n- One line.\n",
        }.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "chore: initial commit")
        git(self.repo, "remote", "add", "origin", str(self.remote))
        git(self.repo, "push", "-u", "origin", "main")
        for name in ("context.md", "status.md"):
            (self.repo / ".foreman").mkdir(exist_ok=True)
            (self.repo / ".foreman" / name).write_text(f"the live engine's {name}\n", encoding="utf-8")

        self.project = store.save_project(
            Project(
                id="project-1", name="Real", repo_path=str(self.repo), workflow_id="development",
                default_branch="main", settings=dict(self.SETTINGS),
            )
        )
        store.save_sprint(Sprint(id="sprint-1", project_id="project-1", title="Underway", status="active"))
        self.worktrees = WorktreeManager(self.project)
        self.integration = self.worktrees.ensure_integration()
        self.underway = self._task("task-underway", "Underway", status="in_progress")
        self.done = self._task("task-done", "Done", status="done")
        git(self.repo, "merge", "--no-ff", "-m", "Merge the done task", self.done.branch_name)
        git(self.repo, "push", "origin", "main")

    def _task(self, task_id: str, title: str, *, status: str) -> Task:
        """A task with a branch, a commit on it, its worktree and a file it has not committed."""

        task = Task(
            id=task_id, sprint_id="sprint-1", project_id="project-1", title=title, status=status,
            branch_name=f"fix/{task_id}", workflow_current_step="develop" if status == "in_progress" else None,
        )
        self.store.save_task(task)
        task = self.store.get_task(task_id)
        tree = self.worktrees.ensure(task)
        (tree / f"{task_id}.txt").write_text("work\n", encoding="utf-8")
        if status == "done":
            (tree / "docs" / "guide.md").write_text("# Guide\n\n## Rules\n\nThe rule since.\n", encoding="utf-8")
        git(tree, "add", ".")
        git(tree, "commit", "-m", f"fix: {title}")
        if status == "in_progress":
            (tree / "README.md").write_text("# Changed, not committed\n", encoding="utf-8")
        task.worktree_path = str(tree)
        self.store.save_task(task)
        return task

    def _trees(self) -> list[Path]:
        return [self.repo, *(entry.path for entry in self.worktrees.list())]

    def make_indexes_stale(self) -> None:
        """Give a tracked file of each tree another time: git then writes the index anew where it only has to look."""

        for tree in self._trees():
            guide = tree / "docs" / "guide.md"
            # Whole seconds: git compares no less.
            os.utime(guide, (guide.stat().st_atime, guide.stat().st_mtime - 60))

    def make_indexes_fresh(self) -> None:
        """What the trees hold is what their indexes say: git moves no tree up over a file it has to look at."""

        for tree in self._trees():
            subprocess.run(["git", "update-index", "-q", "--refresh"], cwd=tree, capture_output=True)

    def as_it_is(self) -> dict[str, tuple[int, str]]:
        """The checkout, its worktrees and its remote, file by file: nothing may be written, not even the same."""

        return files(self.root)

    def in_substance(self) -> dict[str, str]:
        """The same without the times, and without the indexes git refreshes when it looks."""

        return {name: held for name, (_, held) in self.as_it_is().items() if Path(name).name != "index"}
