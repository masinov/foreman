"""Smoke tests for the Foreman CLI foundation slices."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from foreman.domain.transitions import move_task
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.store import ForemanStore
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS

from plan_workflow import install_plan_workflow

REPO_ROOT = Path(__file__).resolve().parents[1]
VENV_BIN = REPO_ROOT / "venv" / "bin"
PIP = VENV_BIN / "pip"
FOREMAN = VENV_BIN / "foreman"
#: The interpreter running this suite. Deliberately not a hard-coded
#: ``venv/bin/python``: a task worktree has no virtualenv of its own, and the
#: suite must still be runnable there.
PYTHON = Path(sys.executable)


def cli_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return the environment for a CLI subprocess.

    ``PYTHONPATH`` pins the import to the checkout this file lives in, so the
    subprocess exercises *this* code whatever the virtualenv's editable
    install happens to point at.
    """

    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{existing}" if existing else str(REPO_ROOT)
    )
    if extra:
        env.update(extra)
    return env


def cli_argv(*args: str) -> list[str]:
    """Return the argv that runs this checkout's CLI in a subprocess."""

    return [str(PYTHON), "-m", "foreman", *args]


def installed_foreman_root() -> Path | None:
    """Return the ``foreman`` package this interpreter imports on its own.

    Answers "which checkout is the virtualenv wired to?" without letting this
    checkout answer for itself: ``PYTHONPATH`` is stripped and the probe runs
    outside the repository.
    """

    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    probe = subprocess.run(
        [
            str(PYTHON),
            "-c",
            "import foreman, pathlib; print(pathlib.Path(foreman.__file__).resolve().parent)",
        ],
        cwd=tempfile.gettempdir(),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or not probe.stdout.strip():
        return None
    return Path(probe.stdout.strip())


def suite_runs_in_this_checkouts_venv(
    prefix: str | None = None, repo_root: Path = REPO_ROOT
) -> bool:
    """Whether the running interpreter is this checkout's own ``venv/``.

    Only then is ``venv/bin/pip`` the interpreter's own pip. ``venv/`` is
    compared unresolved: one that links to another checkout's virtualenv is
    not this checkout's.
    """

    venv = repo_root / "venv"
    if venv.is_symlink() or not venv.is_dir():
        return False
    return Path(prefix or sys.prefix).resolve() == venv.resolve()


@contextlib.contextmanager
def _install_lock():
    """Hold an exclusive lock on the virtualenv while the package is installed."""

    lock_path = PYTHON.parent.parent / ".foreman-test-install.lock"
    with open(lock_path, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class SuiteInstallGuardTests(unittest.TestCase):
    """The smoke tests' setup installs only into the interpreter running them."""

    def test_only_this_checkouts_own_venv_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            checkout, operator = root / "checkout", root / "operator"
            (operator / "venv").mkdir(parents=True)
            checkout.mkdir()
            # No venv: the suite runs under another checkout's interpreter.
            self.assertFalse(suite_runs_in_this_checkouts_venv(str(operator / "venv"), checkout))
            # A venv linked to the operator's: its pip is the operator's.
            (checkout / "venv").symlink_to(operator / "venv")
            self.assertFalse(suite_runs_in_this_checkouts_venv(str(operator / "venv"), checkout))
            (checkout / "venv").unlink()
            (checkout / "venv").mkdir()
            # Its own venv, but the suite runs under a second Python's.
            self.assertFalse(suite_runs_in_this_checkouts_venv(str(root / "venv310"), checkout))
            self.assertTrue(suite_runs_in_this_checkouts_venv(str(checkout / "venv"), checkout))


class ForemanCLISmokeTests(unittest.TestCase):
    """Verify that the initial CLI shell is wired and runnable."""

    #: Set when the console-entrypoint reinstall was deliberately skipped.
    reinstall_skipped_for: str | None = None

    @classmethod
    def setUpClass(cls) -> None:
        if not suite_runs_in_this_checkouts_venv():
            # The suite runs under another interpreter (a second Python
            # version's virtualenv, or the operator's when a worktree has
            # none). `PIP` is this checkout's `venv/`, which may be a link to
            # the operator's: the probe below asks the running interpreter,
            # finds no install, and the install repointed the operator's
            # virtualenv at this checkout (2026-11-29). Install nothing.
            cls.reinstall_skipped_for = sys.prefix
            return
        installed = installed_foreman_root()
        if installed is not None and installed != REPO_ROOT / "foreman":
            # The virtualenv's editable install points at a different
            # checkout, which is what a suite run looks like in a worktree
            # that borrows the operator's `venv/` through
            # `worktree_link_paths`. Reinstalling would repoint that
            # virtualenv at the worktree and quietly break the operator's own
            # `foreman` command, so this setup does not do it. (A worktree
            # provisioned by `worktree_setup_command` has its own virtualenv
            # already pointing here, and takes the install path below.)
            # Every CLI subprocess runs `python -m foreman` with
            # PYTHONPATH pinned to this checkout, so the code under test is
            # still this one — only the console script on PATH is stale.
            cls.reinstall_skipped_for = str(installed)
            return
        if installed == REPO_ROOT / "foreman" and FOREMAN.is_file():
            # Already installed, editable, from this checkout: there is
            # nothing to update, and reinstalling from several test workers at
            # once (pytest -n auto) rewrites the console script under the
            # others (2026-11-24).
            return
        # Not installed yet: one worker installs while the others wait.
        with _install_lock():
            if installed_foreman_root() == REPO_ROOT / "foreman" and FOREMAN.is_file():
                return
            cls._install_editable()

    @classmethod
    def _install_editable(cls) -> None:
        install_result = subprocess.run(
            [
                str(PIP),
                "install",
                "-e",
                ".",
                "--no-build-isolation",
                "--no-deps",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if install_result.returncode != 0:
            raise AssertionError(
                "Editable install failed:\n"
                f"stdout:\n{install_result.stdout}\n"
                f"stderr:\n{install_result.stderr}"
            )
        if not FOREMAN.is_file():
            raise AssertionError(f"Console entrypoint was not created at {FOREMAN}")

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cli_argv(*args),
            cwd=REPO_ROOT,
            env=cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def run_cli_in(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cli_argv(*args),
            cwd=cwd,
            env=cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def spawn_cli(self, *args: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            cli_argv(*args),
            cwd=REPO_ROOT,
            env=cli_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def run_python(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(PYTHON), *args],
            cwd=REPO_ROOT,
            env=cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def create_store(self) -> tuple[ForemanStore, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        db_path = self.new_database()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        return store, db_path

    def create_repo_path(self) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "repo"
        repo_path.mkdir(parents=True)
        return repo_path

    def git(self, repo_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", *args],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"git {' '.join(args)} failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def seed_monitoring_state(self, store: ForemanStore) -> dict[str, str]:
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
            created_at="2026-03-30T09:00:00Z",
            updated_at="2026-03-30T09:00:00Z",
        )
        active_sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Monitoring Sprint",
            goal="Ship monitoring surfaces",
            status="active",
            order_index=2,
            created_at="2026-03-30T09:05:00Z",
            started_at="2026-03-30T09:10:00Z",
        )
        previous_sprint = Sprint(
            id="sprint-0",
            project_id=project.id,
            title="Runner Sprint",
            goal="Land native runners",
            status="completed",
            order_index=1,
            created_at="2026-03-20T09:05:00Z",
            started_at="2026-03-20T09:10:00Z",
            completed_at="2026-03-21T10:00:00Z",
        )
        todo_task = Task(
            id="task-todo",
            sprint_id=active_sprint.id,
            project_id=project.id,
            title="Queue board column",
            status="todo",
            task_type="feature",
            created_at="2026-03-30T09:15:00Z",
        )
        wip_task = Task(
            id="task-wip",
            sprint_id=active_sprint.id,
            project_id=project.id,
            title="Render activity feed",
            status="in_progress",
            task_type="feature",
            branch_name="feat/render-activity-feed",
            assigned_role="developer",
            workflow_current_step="develop",
            step_visit_counts={"develop": 2, "review": 1},
            created_at="2026-03-30T09:16:00Z",
            started_at="2026-03-30T09:17:00Z",
        )
        blocked_task = Task(
            id="task-blocked",
            sprint_id=active_sprint.id,
            project_id=project.id,
            title="Approve polling UX",
            status="blocked",
            task_type="docs",
            branch_name="feat/approve-polling-ux",
            assigned_role="architect",
            blocked_reason="Awaiting human approval",
            workflow_current_step="human_approval",
            created_at="2026-03-30T09:18:00Z",
            started_at="2026-03-30T09:19:00Z",
        )
        done_task = Task(
            id="task-done",
            sprint_id=active_sprint.id,
            project_id=project.id,
            title="Land store summaries",
            status="done",
            task_type="refactor",
            branch_name="feat/store-summaries",
            created_at="2026-03-30T09:20:00Z",
            completed_at="2026-03-30T10:00:00Z",
        )
        old_task = Task(
            id="task-old",
            sprint_id=previous_sprint.id,
            project_id=project.id,
            title="Ship Codex backend",
            status="done",
            task_type="feature",
            branch_name="feat/codex-runner",
            created_at="2026-03-20T09:20:00Z",
            completed_at="2026-03-21T09:55:00Z",
        )
        runs = [
            Run(
                id="run-wip-1",
                task_id=wip_task.id,
                project_id=project.id,
                role_id="developer",
                workflow_step="develop",
                agent_backend="codex",
                status="completed",
                outcome="done",
                outcome_detail="Initial implementation landed.",
                model="gpt-5.4",
                session_id="thread-1",
                branch_name=wip_task.branch_name,
                prompt_text="Implement the activity feed and keep the CLI output readable.",
                cost_usd=0.0,
                token_count=610,
                duration_ms=3000,
                created_at="2026-03-30T09:30:00Z",
                started_at="2026-03-30T09:30:00Z",
                completed_at="2026-03-30T09:33:00Z",
            ),
            Run(
                id="run-wip-2",
                task_id=wip_task.id,
                project_id=project.id,
                role_id="code_reviewer",
                workflow_step="review",
                agent_backend="claude_code",
                status="completed",
                outcome="revise",
                outcome_detail="Add more activity detail.",
                model="claude-sonnet-4-6",
                session_id="session-2",
                branch_name=wip_task.branch_name,
                cost_usd=1.25,
                token_count=300,
                duration_ms=1200,
                created_at="2026-03-30T09:40:00Z",
                started_at="2026-03-30T09:40:00Z",
                completed_at="2026-03-30T09:41:12Z",
            ),
            Run(
                id="run-done-1",
                task_id=done_task.id,
                project_id=project.id,
                role_id="developer",
                workflow_step="develop",
                agent_backend="claude_code",
                status="completed",
                outcome="done",
                outcome_detail="Store summaries are complete.",
                model="claude-sonnet-4-6",
                session_id="session-3",
                branch_name=done_task.branch_name,
                cost_usd=0.75,
                token_count=240,
                duration_ms=900,
                created_at="2026-03-30T09:50:00Z",
                started_at="2026-03-30T09:50:00Z",
                completed_at="2026-03-30T09:51:30Z",
            ),
            Run(
                id="run-old-1",
                task_id=old_task.id,
                project_id=project.id,
                role_id="developer",
                workflow_step="develop",
                agent_backend="claude_code",
                status="completed",
                outcome="done",
                model="claude-sonnet-4-6",
                session_id="session-old",
                branch_name=old_task.branch_name,
                cost_usd=5.00,
                token_count=999,
                duration_ms=5000,
                created_at="2026-03-21T09:30:00Z",
                started_at="2026-03-21T09:30:00Z",
                completed_at="2026-03-21T09:35:00Z",
            ),
        ]
        events = [
            Event(
                id="event-wip-1",
                run_id="run-wip-1",
                task_id=wip_task.id,
                project_id=project.id,
                event_type="agent.message",
                role_id="developer",
                timestamp="2026-03-30T09:31:00Z",
                payload={"text": "Implementing board renderer"},
            ),
            Event(
                id="event-wip-2",
                run_id="run-wip-1",
                task_id=wip_task.id,
                project_id=project.id,
                event_type="agent.command",
                role_id="developer",
                timestamp="2026-03-30T09:31:30Z",
                payload={"command": "./venv/bin/python -m unittest tests.test_cli"},
            ),
            Event(
                id="event-wip-3",
                run_id="run-wip-1",
                task_id=wip_task.id,
                project_id=project.id,
                event_type="agent.file_change",
                role_id="developer",
                timestamp="2026-03-30T09:32:00Z",
                payload={"path": "foreman/cli.py"},
            ),
            Event(
                id="event-wip-4",
                run_id="run-wip-2",
                task_id=wip_task.id,
                project_id=project.id,
                event_type="signal.completion",
                role_id="code_reviewer",
                timestamp="2026-03-30T09:41:12Z",
                payload={"summary": "Add more activity detail."},
            ),
            Event(
                id="event-done-1",
                run_id="run-done-1",
                task_id=done_task.id,
                project_id=project.id,
                event_type="signal.completion",
                role_id="developer",
                timestamp="2026-03-30T09:51:30Z",
                payload={"summary": "Store summaries are complete."},
            ),
            Event(
                id="event-old-1",
                run_id="run-old-1",
                task_id=old_task.id,
                project_id=project.id,
                event_type="signal.completion",
                role_id="developer",
                timestamp="2026-03-21T09:35:00Z",
                payload={"summary": "Codex runner shipped."},
            ),
        ]

        store.save_project(project)
        store.save_sprint(previous_sprint)
        store.save_sprint(active_sprint)
        for task in (todo_task, wip_task, blocked_task, done_task, old_task):
            store.save_task(task)
        for run in runs:
            store.save_run(run)
        for event in events:
            store.save_event(event)
        return {
            "project_id": project.id,
            "active_sprint_id": active_sprint.id,
            "wip_task_id": wip_task.id,
            "wip_run_id": "run-wip-1",
        }

    def test_help_lists_bootstrap_commands(self) -> None:
        result = self.run_cli("--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: foreman", result.stdout)
        self.assertIn("projects", result.stdout)
        self.assertIn("status", result.stdout)
        self.assertIn("init", result.stdout)

    def test_project_command_shows_project_details(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            spec_path="docs/spec.md",
            workflow_id="development",
            settings={"default_model": "claude-sonnet-4-6", "max_step_visits": 5},
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Ship the project command",
            status="todo",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli("project", project.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Project: project-1 | Foreman Demo", result.stdout)
        self.assertIn("Active sprint: sprint-1 | CLI hardening", result.stdout)
        self.assertIn("default_model=claude-sonnet-4-6", result.stdout)

    def test_sprint_commands_can_add_activate_list_and_complete_sprints(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        store.save_project(project)

        add_result = self.run_cli(
            "sprint",
            "add",
            project.id,
            "--title",
            "Sprint 1",
            "--goal",
            "Ship CLI hardening",
            "--db",
            str(db_path),
        )

        self.assertEqual(add_result.returncode, 0, add_result.stderr)
        sprint = store.list_sprints(project.id)[0]
        self.assertEqual(sprint.status, "planned")

        list_result = self.run_cli("sprint", "list", project.id, "--db", str(db_path))
        self.assertEqual(list_result.returncode, 0, list_result.stderr)
        self.assertIn(sprint.id, list_result.stdout)
        self.assertIn("status=planned", list_result.stdout)

        activate_result = self.run_cli("sprint", "activate", sprint.id, "--db", str(db_path))
        self.assertEqual(activate_result.returncode, 0, activate_result.stderr)
        sprint = store.get_sprint(sprint.id)
        assert sprint is not None
        self.assertEqual(sprint.status, "active")
        self.assertIsNotNone(sprint.started_at)

        complete_result = self.run_cli("sprint", "complete", sprint.id, "--db", str(db_path))
        self.assertEqual(complete_result.returncode, 0, complete_result.stderr)
        sprint = store.get_sprint(sprint.id)
        assert sprint is not None
        self.assertEqual(sprint.status, "completed")
        self.assertIsNotNone(sprint.completed_at)

    def test_task_commands_can_add_list_block_unblock_and_cancel_tasks(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)

        add_result = self.run_cli(
            "task",
            "add",
            project.id,
            "--title",
            "Implement the task command",
            "--type",
            "feature",
            "--criteria",
            "Task surfaces are real.",
            "--db",
            str(db_path),
        )
        self.assertEqual(add_result.returncode, 0, add_result.stderr)
        task = store.list_tasks(sprint_id=sprint.id)[0]

        list_result = self.run_cli("task", "list", project.id, "--db", str(db_path))
        self.assertEqual(list_result.returncode, 0, list_result.stderr)
        self.assertIn(task.id, list_result.stdout)
        self.assertIn("Implement the task command", list_result.stdout)

        block_result = self.run_cli(
            "task",
            "block",
            task.id,
            "--reason",
            "needs design review",
            "--db",
            str(db_path),
        )
        self.assertEqual(block_result.returncode, 0, block_result.stderr)
        task = store.get_task(task.id)
        assert task is not None
        self.assertEqual(task.status, "blocked")
        self.assertEqual(task.blocked_reason, "needs design review")

        task.step_visit_counts = {"review": 3}
        store.save_task(task)

        unblock_result = self.run_cli("task", "unblock", task.id, "--db", str(db_path))
        self.assertEqual(unblock_result.returncode, 0, unblock_result.stderr)
        task = store.get_task(task.id)
        assert task is not None
        self.assertEqual(task.status, "todo")
        self.assertEqual(task.step_visit_counts, {})

        cancel_result = self.run_cli("task", "cancel", task.id, "--db", str(db_path))
        self.assertEqual(cancel_result.returncode, 0, cancel_result.stderr)
        task = store.get_task(task.id)
        assert task is not None
        self.assertEqual(task.status, "cancelled")
        self.assertIsNotNone(task.completed_at)

    def test_task_add_targets_explicit_sprint_with_description_and_dependencies(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-deps",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        active_sprint = Sprint(
            id="sprint-active",
            project_id=project.id,
            title="Active",
            status="active",
        )
        planned_sprint = Sprint(
            id="sprint-planned",
            project_id=project.id,
            title="Planned",
            status="planned",
            order_index=1,
        )
        store.save_project(project)
        store.save_sprint(active_sprint)
        store.save_sprint(planned_sprint)

        # Seed a dependency task in the active sprint.
        base = self.run_cli(
            "task", "add", project.id,
            "--title", "Base task",
            "--criteria", "done",
            "--db", str(db_path),
        )
        self.assertEqual(base.returncode, 0, base.stderr)
        base_task = store.list_tasks(sprint_id=active_sprint.id)[0]

        # Add a task explicitly into the planned sprint that depends on the base.
        result = self.run_cli(
            "task", "add", project.id,
            "--title", "Dependent task",
            "--criteria", "linked",
            "--description", "needs the base done first",
            "--sprint", planned_sprint.id,
            "--depends-on", base_task.id,
            "--db", str(db_path),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(base_task.id, result.stdout)

        dependent = store.list_tasks(sprint_id=planned_sprint.id)[0]
        self.assertEqual(dependent.description, "needs the base done first")
        self.assertEqual(dependent.depends_on_task_ids, [base_task.id])

        # Unknown sprint and unknown dependency are both rejected.
        bad_sprint = self.run_cli(
            "task", "add", project.id,
            "--title", "x", "--criteria", "c",
            "--sprint", "no-such-sprint", "--db", str(db_path),
        )
        self.assertEqual(bad_sprint.returncode, 1)
        bad_dep = self.run_cli(
            "task", "add", project.id,
            "--title", "y", "--criteria", "c",
            "--depends-on", "ghost-task", "--db", str(db_path),
        )
        self.assertEqual(bad_dep.returncode, 1)

    def test_task_override_round_trips_and_is_visible_in_show(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-ov",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-ov", project_id=project.id, title="S", status="active"
        )
        store.save_project(project)
        store.save_sprint(sprint)

        add = self.run_cli(
            "task", "add", project.id,
            "--title", "Ladder task", "--criteria", "c",
            "--db", str(db_path),
        )
        self.assertEqual(add.returncode, 0, add.stderr)
        task_id = store.list_tasks(sprint_id=sprint.id)[0].id

        override = self.run_cli(
            "task", "override", task_id,
            "--step", "develop=MiniMax-M2",
            "--step", "review=claude-opus-4-8",
            "--ladder-start", "1",
            "--db", str(db_path),
        )
        self.assertEqual(override.returncode, 0, override.stderr)

        stored = store.get_task(task_id)
        assert stored is not None
        self.assertEqual(
            stored.executor_overrides,
            {"models": {"develop": "MiniMax-M2", "review": "claude-opus-4-8"}, "ladder_start": 1},
        )

        show = self.run_cli("task", "show", task_id, "--db", str(db_path))
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertIn("MiniMax-M2", show.stdout)

        # Unknown step is rejected; --clear resets.
        bad = self.run_cli(
            "task", "override", task_id, "--step", "ghost=X", "--db", str(db_path)
        )
        self.assertEqual(bad.returncode, 1)
        cleared = self.run_cli(
            "task", "override", task_id, "--clear", "--db", str(db_path)
        )
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(store.get_task(task_id).executor_overrides, {})

    def test_waive_merge_writes_an_override_that_passes_over_the_check(self) -> None:
        store, db_path = self.create_store()
        repo_path = self.create_repo_path()
        self.git(repo_path, "init")
        self.git(repo_path, "checkout", "-b", "main")
        self.git(repo_path, "config", "user.email", "foreman-tests@example.com")
        self.git(repo_path, "config", "user.name", "Foreman Tests")
        (repo_path / "README.md").write_text("# Waiver repo\n", encoding="utf-8")
        self.git(repo_path, "add", ".")
        self.git(repo_path, "commit", "-m", "chore: initial")
        self.git(repo_path, "checkout", "-b", "feature/waiver")
        (repo_path / "feature.txt").write_text("waiver material\n", encoding="utf-8")
        self.git(repo_path, "add", ".")
        self.git(repo_path, "commit", "-m", "feat: waiver branch")
        self.git(repo_path, "checkout", "main")

        project = Project(
            id="proj-cli-waiver",
            name="CLI Waiver Project",
            repo_path=str(repo_path),
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-cli-waiver",
            project_id=project.id,
            title="Waiver Sprint",
            status="active",
        )
        task = Task(
            id="task-cli-waiver",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Waived task",
            status="blocked",
            branch_name="feature/waiver",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli(
            "waive-merge",
            task.id,
            "--project",
            project.id,
            "--type",
            "no_code_delta",
            "--reason",
            "Human reviewed the exceptional case.",
            "--db",
            str(db_path),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        head = self.git(repo_path, "rev-parse", "refs/heads/feature/waiver").stdout.strip()
        # The waiver is a person's override, in the ledger of moves (ADR-0053).
        [passed] = store.pass_overs(task.id, "no_code_delta")
        self.assertEqual((passed.branch, passed.commit), ("feature/waiver", head))
        move = store.get_transition(passed.transition_id)
        assert move is not None
        self.assertEqual(move.made_by, "override")
        self.assertEqual(move.reason, "Human reviewed the exceptional case.")

    def _seed_blocked_pair(self, store):
        """One task blocked at a human gate, one blocked by the engine."""

        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development_with_architect",  # has a human_approval gate
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Dead letters",
            status="active",
        )
        gated = Task(
            id="task-gate",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Paused review",
            status="blocked",
            blocked_reason="Awaiting human approval",
            workflow_current_step="human_approval",
        )
        dead_letter = Task(
            id="task-engine",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Loop limit",
            status="blocked",
            blocked_reason="Step 'develop' exceeded its visit limit",
            workflow_current_step="develop",
        )
        store.save_project(project)
        install_plan_workflow(store, project.id)
        store.save_sprint(sprint)
        store.save_task(gated)
        store.save_task(dead_letter)
        return project, sprint, gated, dead_letter

    def test_task_show_names_the_blocked_kind(self) -> None:
        store, db_path = self.create_store()
        _, _, gated, dead_letter = self._seed_blocked_pair(store)

        gate_result = self.run_cli("task", "show", gated.id, "--db", str(db_path))
        engine_result = self.run_cli("task", "show", dead_letter.id, "--db", str(db_path))

        self.assertEqual(gate_result.returncode, 0, gate_result.stderr)
        self.assertIn("Blocked kind: gate", gate_result.stdout)
        self.assertIn("foreman approve", gate_result.stdout)
        self.assertEqual(engine_result.returncode, 0, engine_result.stderr)
        self.assertIn("Blocked kind: engine", engine_result.stdout)
        self.assertIn("foreman task unblock", engine_result.stdout)

    def test_board_reports_blocked_kinds(self) -> None:
        store, db_path = self.create_store()
        project, _, _, _ = self._seed_blocked_pair(store)

        result = self.run_cli("board", project.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("blocked=2 (gate=1 engine=1)", result.stdout)
        self.assertIn("task-gate | feature | Paused review | step=human_approval | blocked_kind=gate", result.stdout)
        self.assertIn("blocked_kind=engine", result.stdout)

    def test_status_reports_blocked_kind_totals(self) -> None:
        store, db_path = self.create_store()
        self._seed_blocked_pair(store)

        result = self.run_cli("status", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Blocked: gate=1 engine=1", result.stdout)

    def test_task_unblock_clears_an_engine_dead_letter(self) -> None:
        """A task the engine blocked at a persisted step is what unblock is for."""
        store, db_path = self.create_store()
        _, _, _, dead_letter = self._seed_blocked_pair(store)

        result = self.run_cli("task", "unblock", dead_letter.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(store.get_task(dead_letter.id).status, "todo")

    # ------------------------------------------------------------------
    # worktree
    # ------------------------------------------------------------------

    def _worktree_workspace(self) -> tuple[Path, Path, ForemanStore]:
        """A git repo, a store, and a project whose tasks can hold worktrees."""

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        repo = root / "repo"
        repo.mkdir()
        for args in (
            ("init",),
            ("checkout", "-b", "main"),
            ("config", "user.email", "cli-tests@example.com"),
            ("config", "user.name", "CLI Tests"),
        ):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        (repo / "README.md").write_text("# repo\n", encoding="utf-8")
        (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
        )

        db_path = self.new_database()
        store = ForemanStore(db_path)
        self.addCleanup(store.close)
        store.initialize()
        store.save_project(
            Project(
                id="project-1",
                name="Foreman Demo",
                repo_path=str(repo),
                workflow_id="development",
                default_branch="main",
            )
        )
        store.save_sprint(
            Sprint(id="sprint-1", project_id="project-1", title="S", status="active")
        )
        return repo, db_path, store

    def _seed_worktree_task(
        self,
        store: ForemanStore,
        *,
        task_id: str,
        status: str,
    ) -> tuple[Task, Path]:
        from foreman.repo.worktrees import WorktreeManager

        task = Task(
            id=task_id,
            sprint_id="sprint-1",
            project_id="project-1",
            title=f"Task {task_id}",
            status=status,
            branch_name=f"feat/{task_id}",
        )
        store.save_task(task)
        project = store.get_project("project-1")
        path = WorktreeManager(project).ensure(task)
        task.worktree_path = str(path)
        store.save_task(task)
        return task, path

    def test_worktree_list_shows_each_tree_with_its_task_and_branch(self) -> None:
        repo, db_path, store = self._worktree_workspace()
        live, live_path = self._seed_worktree_task(
            store, task_id="live", status="in_progress"
        )

        result = self.run_cli("worktree", "list", "project-1", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(repo / ".foreman" / "worktrees"), result.stdout)
        self.assertIn("branch=feat/live", result.stdout)
        self.assertIn(f"task={live.task_key or live.id}", result.stdout)
        self.assertIn("status=in_progress", result.stdout)
        self.assertIn(str(live_path), result.stdout)

    def test_worktree_list_reports_an_empty_root(self) -> None:
        _, db_path, _ = self._worktree_workspace()

        result = self.run_cli("worktree", "list", "project-1", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("- none", result.stdout)

    def test_worktree_prune_removes_finished_tasks_and_forgets_their_paths(self) -> None:
        _, db_path, store = self._worktree_workspace()
        live, live_path = self._seed_worktree_task(
            store, task_id="live", status="in_progress"
        )
        done, done_path = self._seed_worktree_task(store, task_id="finished", status="done")

        result = self.run_cli("worktree", "prune", "project-1", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Removed: 1", result.stdout)
        self.assertFalse(done_path.exists())
        self.assertTrue(live_path.is_dir())
        self.assertIsNone(store.get_task(done.id).worktree_path)
        self.assertEqual(store.get_task(live.id).worktree_path, str(live_path))

    def test_worktree_commands_reject_an_unknown_project(self) -> None:
        _, db_path, _ = self._worktree_workspace()

        result = self.run_cli("worktree", "list", "nope", "--db", str(db_path))

        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown project", result.stderr)

    def test_task_cancel_removes_the_worktree_and_task_show_stops_advertising_it(self) -> None:
        _, db_path, store = self._worktree_workspace()
        task, path = self._seed_worktree_task(
            store, task_id="doomed", status="in_progress"
        )

        shown = self.run_cli("task", "show", task.id, "--db", str(db_path))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn(f"Worktree: {path}", shown.stdout)

        cancelled = self.run_cli("task", "cancel", task.id, "--db", str(db_path))

        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertIn(f"Removed worktree: {path}", cancelled.stdout)
        self.assertFalse(path.exists())
        self.assertIsNone(store.get_task(task.id).worktree_path)
        after = self.run_cli("task", "show", task.id, "--db", str(db_path))
        self.assertNotIn("Worktree:", after.stdout)

    def test_task_cancel_refuses_a_task_a_resident_engine_is_running(self) -> None:
        from foreman.domain.models import Run

        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(id="sprint-1", project_id=project.id, title="S", status="active")
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Being worked on",
            status="in_progress",
            workflow_current_step="develop",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)
        store.save_run(
            Run(
                id="run-live",
                task_id=task.id,
                project_id=project.id,
                role_id="developer",
                workflow_step="develop",
                agent_backend="claude_code",
                status="running",
            )
        )
        store.acquire_lease(
            project_id=project.id,
            resource_type="engine",
            resource_id=project.id,
            holder_id="engine-1",
            lease_token="tok",
        )

        refused = self.run_cli("task", "cancel", task.id, "--db", str(db_path))

        self.assertEqual(refused.returncode, 1)
        self.assertIn("foreman pause project-1 --task task-1 --now", refused.stderr)
        with ForemanStore(db_path) as reopened:
            reopened.initialize()
            still = reopened.get_task(task.id)
            reopened.release_lease(
                project_id=project.id,
                resource_type="engine",
                resource_id=project.id,
                holder_id="engine-1",
                lease_token="tok",
            )
        assert still is not None
        self.assertEqual(still.status, "in_progress")

        # With no engine resident the stale running run does not protect the task.
        allowed = self.run_cli("task", "cancel", task.id, "--db", str(db_path))
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_task_unblock_rejects_human_gate_tasks(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Paused review",
            status="blocked",
            blocked_reason="Awaiting human approval",
            workflow_current_step="human_approval",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli("task", "unblock", task.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 1)
        self.assertIn("use `foreman approve` or `foreman deny`", result.stderr)

    def test_run_command_reports_idle_when_no_runnable_tasks_remain(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)

        result = self.run_cli("run", project.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Executed tasks: none", result.stdout)
        self.assertIn("Stop reason: idle", result.stdout)

    def test_run_command_can_target_one_done_task(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        task = Task(
            id="task-done",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Already done",
            status="done",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli("run", project.id, "--task", task.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Executed tasks: task-done", result.stdout)
        self.assertIn("Stop reason: task_complete", result.stdout)

    def test_run_command_leaves_a_planned_sprint_for_a_person(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Queued sprint",
            status="planned",
        )
        task = Task(
            id="task-done",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Already done",
            status="done",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli("run", project.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Executed tasks: none", result.stdout)
        self.assertIn("Stop reason: idle", result.stdout)
        refreshed = store.get_sprint(sprint.id)
        assert refreshed is not None
        self.assertEqual(refreshed.status, "planned")
        self.assertIsNone(refreshed.started_at)

    def test_run_command_is_refused_while_a_resident_engine_holds_the_lock(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.acquire_lease(
            project_id=project.id,
            resource_type="engine",
            resource_id=project.id,
            holder_id="holder-resident",
            lease_token="token-resident",
        )

        result = self.run_cli("run", project.id, "--db", str(db_path))

        self.assertEqual(result.returncode, 1)
        self.assertIn("holder-resident", result.stderr)
        self.assertIn("already running project", result.stderr)

    def test_run_command_releases_the_engine_lock_on_exit(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)

        first = self.run_cli("run", project.id, "--db", str(db_path))
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIsNone(
            store.get_active_lease(
                project_id=project.id,
                resource_type="engine",
                resource_id=project.id,
            )
        )

        # The lock is free again, so a second run succeeds.
        second = self.run_cli("run", project.id, "--db", str(db_path))
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_serve_once_runs_one_pass_and_logs_json_lines(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)

        result = self.run_cli("serve", project.id, "--once", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "", "the serve loop must not print")

        entries = [
            json.loads(line) for line in result.stderr.splitlines() if line.strip()
        ]
        events = [entry["event"] for entry in entries]
        self.assertIn("serve.started", events)
        self.assertIn("serve.lock_acquired", events)
        self.assertIn("serve.pass_completed", events)
        self.assertIn("serve.stopped", events)
        for entry in entries:
            self.assertEqual(entry["project_id"], project.id)
            self.assertIn("ts", entry)
            self.assertIn("level", entry)

        self.assertIsNone(
            store.get_active_lease(
                project_id=project.id,
                resource_type="engine",
                resource_id=project.id,
            ),
            "--once must release the engine lock",
        )

    def test_serve_is_refused_while_another_engine_holds_the_lock(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        store.save_project(project)
        store.acquire_lease(
            project_id=project.id,
            resource_type="engine",
            resource_id=project.id,
            holder_id="holder-resident",
            lease_token="token-resident",
        )

        result = self.run_cli("serve", project.id, "--once", "--db", str(db_path))

        self.assertEqual(result.returncode, 1)
        self.assertIn("holder-resident", result.stderr)

    def test_serve_rejects_a_non_positive_poll_interval(self) -> None:
        store, db_path = self.create_store()
        store.save_project(
            Project(
                id="project-1",
                name="Foreman Demo",
                repo_path="/tmp/foreman-demo",
                workflow_id="development",
            )
        )

        result = self.run_cli(
            "serve", "project-1", "--once", "--poll-seconds", "0", "--db", str(db_path)
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("--poll-seconds", result.stderr)

    def test_serve_picks_up_a_task_queued_by_another_process(self) -> None:
        """A resident engine wakes on another process's commit and runs the task.

        The project's repo path does not exist, so the task's first step fails
        with a git error. That is the point: it proves the resident engine
        selected and attempted a task that arrived after it went idle, and that
        the failure is isolated (task blocked, service still alive) rather than
        fatal — without ever launching an agent.
        """

        store, db_path = self.create_store()
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        missing_repo = str(Path(temp_dir.name) / "missing-repo")
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path=missing_repo,
            workflow_id="development",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="CLI hardening",
            status="active",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(
            Task(
                id="task-seeded",
                sprint_id=sprint.id,
                project_id=project.id,
                title="Present before the engine started",
                status="todo",
                order_index=0,
            )
        )

        def wait_for_blocked(task_id: str, timeout: float, nudge=None) -> bool:
            deadline = time.monotonic() + timeout
            last_nudge = time.monotonic()
            while time.monotonic() < deadline:
                task = store.get_task(task_id)
                if task is not None and task.status == "blocked":
                    return True
                if nudge is not None and time.monotonic() - last_nudge >= 3.0:
                    nudge()
                    last_nudge = time.monotonic()
                time.sleep(0.25)
            return False

        process = subprocess.Popen(  # noqa: S603 - the repo's own CLI
            cli_argv(
                "serve", project.id,
                # Long enough that a timed poll cannot explain the pickup: only
                # the data_version wake can.
                "--poll-seconds", "120",
                "--db", str(db_path),
            ),
            cwd=REPO_ROOT,
            env=cli_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        lines: list[str] = []

        def collect_stderr() -> None:
            # readline (not iteration) so a line is visible to wait_for_event as
            # soon as the engine writes it, and so this thread is the only
            # reader of the pipe: communicate() would race with it.
            assert process.stderr is not None
            while True:
                line = process.stderr.readline()
                if not line:
                    return
                lines.append(line)

        reader = threading.Thread(target=collect_stderr, daemon=True)
        reader.start()

        def wait_for_event(event: str, timeout: float) -> bool:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if any(f'"event":"{event}"' in line for line in list(lines)):
                    return True
                time.sleep(0.1)
            return False

        try:
            self.assertTrue(
                wait_for_blocked("task-seeded", 90.0),
                "the resident engine never ran the task present at startup",
            )
            # Wait for the engine to be genuinely idle and parked on the 120s
            # poll, so the pickup below can only be a data_version wake.
            self.assertTrue(
                wait_for_event("serve.idle", 90.0),
                "the resident engine never went idle",
            )

            store.save_task(
                Task(
                    id="task-late",
                    sprint_id=sprint.id,
                    project_id=project.id,
                    title="Queued after the engine went resident",
                    status="todo",
                    order_index=1,
                )
            )
            # "serve.idle" is logged just before the engine parks on its wait, and
            # it takes the commit count it waits on when it parks: a commit in that
            # gap is already counted, and nothing would wake it for 120 s. Under load
            # the gap is long enough to hit. A commit after it parks is the wake the
            # test is about, so another is made, unrelated to the task, until it does.
            nudges = iter(range(1000))

            def another_commit() -> None:
                store.save_task(
                    Task(
                        id=f"nudge-{next(nudges)}",
                        sprint_id=sprint.id,
                        project_id=project.id,
                        title="Done already: only a commit",
                        status="done",
                    )
                )

            picked_up = wait_for_blocked("task-late", 90.0, nudge=another_commit)
            # The task is blocked in the database just before the engine logs
            # its failure: stopping it in between would lose that line.
            if picked_up:
                deadline = time.monotonic() + 30.0
                while time.monotonic() < deadline and not any(
                    '"event":"serve.task_failed"' in line and "task-late" in line
                    for line in list(lines)
                ):
                    time.sleep(0.1)

            process.terminate()
            process.wait(timeout=30)
            reader.join(timeout=10)
            assert process.stdout is not None
            stdout = process.stdout.read()
        finally:
            if process.poll() is None:  # pragma: no cover - defensive cleanup
                process.kill()
                process.wait(timeout=10)
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()

        stderr = "".join(lines)
        self.assertTrue(picked_up, f"the queued task was never picked up: {stderr}")
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(stdout, "", "the serve loop must not print")

        entries = [json.loads(line) for line in stderr.splitlines() if line.strip()]
        events = [entry["event"] for entry in entries]
        self.assertIn("serve.idle", events)
        self.assertIn("serve.stopping", events)
        self.assertIn("serve.stopped", events)

        failed = [entry for entry in entries if entry["event"] == "serve.task_failed"]
        self.assertEqual(
            {entry["task_id"] for entry in failed}, {"task-seeded", "task-late"}
        )
        # A clean idle pass sat between the two failures, so the backoff reset
        # to its initial value instead of doubling.
        self.assertEqual([entry["backoff_seconds"] for entry in failed], [5.0, 5.0])

        blocked = store.get_task("task-late")
        assert blocked is not None
        self.assertTrue(blocked.blocked_reason)
        attention = [
            event
            for event in store.list_events(task_id="task-late")
            if event.event_type == "engine.attention_needed"
        ]
        self.assertEqual(len(attention), 1)

        self.assertIsNone(
            store.get_active_lease(
                project_id=project.id,
                resource_type="engine",
                resource_id=project.id,
            ),
            "SIGTERM must release the engine lock",
        )

    def test_config_command_can_show_and_update_project_settings(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
            settings={
                "default_model": "claude-sonnet-4-6",
                "max_step_visits": 5,
                "write_pr_summaries": False,
            },
        )
        store.save_project(project)

        show_result = self.run_cli("config", project.id, "--db", str(db_path))
        self.assertEqual(show_result.returncode, 0, show_result.stderr)
        self.assertIn("max_step_visits=5", show_result.stdout)
        self.assertIn("write_pr_summaries=false", show_result.stdout.lower())

        update_int_result = self.run_cli(
            "config",
            project.id,
            "--set",
            "max_step_visits=8",
            "--db",
            str(db_path),
        )
        self.assertEqual(update_int_result.returncode, 0, update_int_result.stderr)
        project = store.get_project(project.id)
        assert project is not None
        self.assertEqual(project.settings["max_step_visits"], 8)

        update_bool_result = self.run_cli(
            "config",
            project.id,
            "--set",
            "write_pr_summaries=true",
            "--db",
            str(db_path),
        )
        self.assertEqual(update_bool_result.returncode, 0, update_bool_result.stderr)
        project = store.get_project(project.id)
        assert project is not None
        self.assertTrue(project.settings["write_pr_summaries"])

    def test_config_shows_each_steps_time_limit_and_where_it_came_from(self) -> None:
        # FOR-223: 0 left the role's 60 minutes in force, and nothing said so.
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
        )
        store.save_project(project)

        shown = self.run_cli("config", project.id, "--db", str(db_path))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("Step time limits: time_limit_per_run_minutes=0: each role's timeout_minutes", shown.stdout)
        self.assertIn("- develop (developer): 60 minutes (the role's timeout_minutes)", shown.stdout)

        off = self.run_cli(
            "config", project.id, "--set", "time_limit_per_run_minutes=off", "--db", str(db_path)
        )
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertEqual(store.get_project(project.id).settings["time_limit_per_run_minutes"], "off")
        self.assertIn("time_limit_per_run_minutes=off: no step has a time limit", off.stdout)
        self.assertIn(
            "- develop (developer): no limit (the project's time_limit_per_run_minutes=off)",
            off.stdout,
        )

        ninety = self.run_cli(
            "config", project.id, "--set", "time_limit_per_run_minutes=90", "--db", str(db_path)
        )
        self.assertEqual(ninety.returncode, 0, ninety.stderr)
        self.assertIn(
            "- develop (developer): 90 minutes (the project's time_limit_per_run_minutes)",
            ninety.stdout,
        )

        refused = self.run_cli(
            "config", project.id, "--set", "time_limit_per_run_minutes=never", "--db", str(db_path)
        )
        self.assertEqual(refused.returncode, 1)
        self.assertIn("'off' for no limit at all", refused.stderr)
        self.assertEqual(store.get_project(project.id).settings["time_limit_per_run_minutes"], 90)

    def test_config_setting_merge_approval_auto_names_the_tasks_let_go_and_those_still_waiting(self) -> None:
        # FOR-F6: the change printed itself and nothing about the task left at the gate.
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
            settings={"merge_approval": "human"},
        )
        store.save_project(project)
        store.save_sprint(Sprint(id="s1", project_id=project.id, title="S", status="active"))
        for task_id, key, overrides in (
            ("t-free", "DEMO-1", {}),
            ("t-held", "DEMO-2", {"gates": {"merge_approval": "human"}}),
        ):
            store.save_task(
                Task(
                    id=task_id,
                    sprint_id="s1",
                    project_id=project.id,
                    title=key,
                    task_key=key,
                    status="blocked",
                    blocked_reason="Awaiting human approval",
                    workflow_current_step="merge_approval",
                    executor_overrides=overrides,
                )
            )

        result = self.run_cli(
            "config", project.id, "--set", "merge_approval=auto", "--db", str(db_path)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Released from their gate, for the engine to decide by policy:\n"
            "- DEMO-1 at merge_approval\n",
            result.stdout,
        )
        self.assertIn(
            "Waiting for a person at a gate:\n"
            "- DEMO-2 at merge_approval: merge_approval=human (task override)",
            result.stdout,
        )
        self.assertEqual(store.get_task("t-free").status, "in_progress")
        self.assertEqual(store.get_task("t-held").status, "blocked")

    def test_dashboard_help_lists_frontend_dev_options(self) -> None:
        result = self.run_cli("dashboard", "--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--frontend-mode {dist,dev}", result.stdout)
        self.assertIn("--frontend-dev-url FRONTEND_DEV_URL", result.stdout)
        self.assertIn("--reload", result.stdout)

    def test_dashboard_dev_script_help_is_available(self) -> None:
        result = self.run_python("scripts/dashboard_dev.py", "--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Run the Foreman dashboard backend and Vite frontend together.", result.stdout)
        self.assertIn("--backend-reload", result.stdout)

    def test_projects_command_reports_no_database_outside_repo(self) -> None:
        cwd = self.create_repo_path().parent
        result = self.run_cli_in(cwd, "projects")

        self.assertEqual(result.returncode, 1)
        self.assertIn("No database is set up for Foreman. Run `foreman db setup --container`", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_status_command_reports_no_database_inside_a_repo(self) -> None:
        repo_path = self.create_repo_path()
        (repo_path / "AGENTS.md").write_text("# Repo Instructions\n", encoding="utf-8")
        result = self.run_cli_in(repo_path, "status")

        self.assertEqual(result.returncode, 1)
        # A repository has no database of its own: nothing is looked for in it.
        self.assertIn("No database is set up for Foreman. Run `foreman db setup --container`", result.stderr)
        self.assertIn("or pass `--db` a postgresql:// address", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_init_command_scaffolds_repo_and_persists_project_with_db_path(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        repo_path.mkdir()
        spec_path = repo_path / "docs" / "spec.md"
        spec_path.parent.mkdir(parents=True)
        spec_path.write_text("# Spec\n", encoding="utf-8")
        db_path = self.new_database()

        result = self.run_cli(
            "init",
            str(repo_path),
            "--name",
            "Sample Project",
            "--spec",
            "docs/spec.md",
            "--workflow",
            "development",
            "--db",
            str(db_path),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Initialized project", result.stdout)
        with ForemanStore(db_path) as opened:
            self.assertIn(f"Database: {opened.db_path}", result.stdout)
        self.assertIn("Project ID: sample-project", result.stdout)
        self.assertIn("AGENTS.md | created", result.stdout)
        self.assertIn("docs/adr/ | created", result.stdout)
        self.assertIn(".foreman/ | created", result.stdout)
        self.assertIn(".gitignore | created", result.stdout)
        self.assertTrue((repo_path / "AGENTS.md").is_file())
        self.assertTrue((repo_path / "docs" / "adr").is_dir())
        self.assertTrue((repo_path / ".foreman").is_dir())
        self.assertEqual(
            (repo_path / ".gitignore").read_text(encoding="utf-8"),
            ".foreman/\n",
        )
        self.assertIn("Project: Sample Project", (repo_path / "AGENTS.md").read_text(encoding="utf-8"))

        with ForemanStore(db_path) as store:
            store.initialize()
            project = store.find_project_by_repo_path(str(repo_path))

        self.assertIsNotNone(project)
        assert project is not None
        self.assertEqual(project.id, "sample-project")
        self.assertEqual(project.spec_path, "docs/spec.md")
        self.assertEqual(project.workflow_id, "development")
        self.assertEqual(project.default_branch, "main")
        self.assertEqual(project.settings["context_dir"], ".foreman")
        # A repository with no language marker gets no test command and no
        # Python rules (FOR-F1).
        self.assertEqual(project.settings["test_command"], "")
        self.assertNotIn("venv", (repo_path / "AGENTS.md").read_text(encoding="utf-8"))
        # And init says so, with the command that sets one (FOR-236).
        self.assertIn("Test command: none.", result.stdout)
        self.assertIn("foreman config sample-project --set test_command=...", result.stdout)
        self.assertNotIn("Detected, as a suggestion only", result.stdout)
        # A new project's merges wait for a person, and its workers run on a
        # model the dashboard offers.
        self.assertEqual(project.settings["merge_approval"], "human")
        self.assertEqual(project.settings["default_model"], "claude-sonnet-5-5")

    def test_a_project_made_by_init_names_alone_and_a_task_can_be_given_it(self) -> None:
        # FOR-256: the task choice reads the label `alone`, and a task may
        # carry only a label its project names.
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        (repo_path / "docs").mkdir(parents=True)
        (repo_path / "docs" / "spec.md").write_text("# Spec\n", encoding="utf-8")
        db_path = str(self.new_database())
        init = ("init", str(repo_path), "--name", "Sample", "--spec", "docs/spec.md", "--db", db_path)

        made = self.run_cli(*init)

        self.assertEqual(made.returncode, 0, made.stderr)
        with ForemanStore(db_path) as store:
            project = store.find_project_by_repo_path(str(repo_path))
            assert project is not None
            self.assertEqual(list(project.settings["labels"]), ["alone"])
            sprint = Sprint(id="s1", project_id=project.id, title="S", status="active")
            store.save_sprint(sprint)
            store.save_task(Task(id="t1", sprint_id="s1", project_id=project.id, title="Migrate"))

        edited = self.run_cli("task", "edit", "t1", "--label", "alone", "--db", db_path)

        self.assertEqual(edited.returncode, 0, edited.stderr)
        with ForemanStore(db_path) as store:
            task = store.get_task("t1")
            assert task is not None
            self.assertEqual(task.labels, ["alone"])
            # A project whose owner removed the label is not given it again.
            project.settings["labels"] = {}
            store.save_project(project)

        again = self.run_cli(*init)

        self.assertEqual(again.returncode, 0, again.stderr)
        with ForemanStore(db_path) as store:
            project = store.get_project(project.id)
            assert project is not None
            self.assertEqual(project.settings["labels"], {})

    def test_init_command_on_a_dotnet_repository_writes_no_python(self) -> None:
        # FOR-F1: a .NET repository was given ./venv rules and a Python
        # unittest command; it gets the .NET test command instead.
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "design-repo"
        (repo_path / "docs").mkdir(parents=True)
        (repo_path / "docs" / "spec.md").write_text("# Spec\n", encoding="utf-8")
        (repo_path / "Design.sln").write_text("", encoding="utf-8")
        db_path = self.new_database()

        result = self.run_cli(
            "init", str(repo_path), "--name", "Design", "--spec", "docs/spec.md", "--db", str(db_path)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        agents = (repo_path / "AGENTS.md").read_text(encoding="utf-8")
        self.assertNotIn("venv", agents)
        self.assertNotIn("python", agents.lower())
        self.assertIn("- Run `dotnet test` before marking work complete", agents)
        with ForemanStore(db_path) as store:
            store.initialize()
            project = store.find_project_by_repo_path(str(repo_path))
        assert project is not None
        self.assertEqual(project.settings["test_command"], "dotnet test")
        self.assertIn("Test command: dotnet test", result.stdout)

    def test_init_command_writes_no_test_command_from_a_marker_file_alone(self) -> None:
        # FOR-236: a package.json with npm's placeholder test script and a
        # project file below the root made `npm test -- --run && dotnet test`
        # the enforced test command, which cannot pass.
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "tools-repo"
        (repo_path / "docs").mkdir(parents=True)
        (repo_path / "docs" / "spec.md").write_text("# Spec\n", encoding="utf-8")
        (repo_path / "package.json").write_text(
            '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}', encoding="utf-8"
        )
        (repo_path / "Plugin").mkdir()
        (repo_path / "Plugin" / "Plugin.csproj").write_text("", encoding="utf-8")
        db_path = self.new_database()

        result = self.run_cli(
            "init", str(repo_path), "--name", "Tools", "--spec", "docs/spec.md", "--db", str(db_path)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Test command: none.", result.stdout)
        self.assertIn("foreman config tools --set test_command=...", result.stdout)
        self.assertIn("Detected, as a suggestion only: `npm test` (JavaScript / TypeScript:", result.stdout)
        self.assertIn("Detected, as a suggestion only: `dotnet test <path", result.stdout)
        with ForemanStore(db_path) as store:
            store.initialize()
            project = store.find_project_by_repo_path(str(repo_path))
        assert project is not None
        self.assertEqual(project.settings["test_command"], "")

    def test_init_command_accepts_secure_workflow_selection(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        repo_path.mkdir()
        spec_path = repo_path / "docs" / "spec.md"
        spec_path.parent.mkdir(parents=True)
        spec_path.write_text("# Spec\n", encoding="utf-8")
        db_path = self.new_database()

        result = self.run_cli(
            "init",
            str(repo_path),
            "--name",
            "Secure Project",
            "--spec",
            "docs/spec.md",
            "--db",
            db_path,
            "--workflow",
            "development_secure",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Workflow: development_secure", result.stdout)

        with ForemanStore(db_path) as store:
            store.initialize()
            project = store.find_project_by_repo_path(str(repo_path))

        self.assertIsNotNone(project)
        assert project is not None
        self.assertEqual(project.workflow_id, "development_secure")

    def test_init_command_preserves_existing_agents_and_updates_existing_project(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        repo_path.mkdir()
        spec_path = repo_path / "docs" / "spec.md"
        spec_path.parent.mkdir(parents=True)
        spec_path.write_text("# Spec\n", encoding="utf-8")
        (repo_path / "AGENTS.md").write_text("# Custom Instructions\n", encoding="utf-8")
        db_path = self.new_database()

        first = self.run_cli(
            "init",
            str(repo_path),
            "--name",
            "Sample Project",
            "--spec",
            "docs/spec.md",
            "--db",
            str(db_path),
        )
        second = self.run_cli(
            "init",
            str(repo_path),
            "--name",
            "Sample Project Renamed",
            "--spec",
            "docs/spec.md",
            "--workflow",
            "development_secure",
            "--default-branch",
            "trunk",
            "--test-command",
            "pytest -q",
            "--db",
            str(db_path),
        )

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("Updated project", second.stdout)
        self.assertIn("AGENTS.md | unchanged", second.stdout)
        self.assertIn(".gitignore | unchanged", second.stdout)
        self.assertEqual((repo_path / "AGENTS.md").read_text(encoding="utf-8"), "# Custom Instructions\n")

        with ForemanStore(db_path) as store:
            store.initialize()
            projects = store.list_projects()

        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0].id, "sample-project")
        self.assertEqual(projects[0].name, "Sample Project Renamed")
        self.assertEqual(projects[0].workflow_id, "development_secure")
        self.assertEqual(projects[0].default_branch, "trunk")
        self.assertEqual(projects[0].settings["test_command"], "pytest -q")
        self.assertEqual(
            (repo_path / ".gitignore").read_text(encoding="utf-8"),
            ".foreman/\n",
        )

    def _workflow_text(self, workflow_id: str) -> str:
        from foreman.data import WORKFLOWS_DIR

        text = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")
        return text.replace('id = "development"', f'id = "{workflow_id}"', 1)

    def test_init_accepts_a_workflow_the_workspace_defines_and_keeps_it_on_a_second_run(self) -> None:
        from foreman.definitions.layers import save_workflow

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        (repo_path / "docs").mkdir(parents=True)
        (repo_path / "docs" / "spec.md").write_text("# Spec\n", encoding="utf-8")
        db_path = self.new_database()
        with ForemanStore(db_path) as store:
            store.initialize()
            save_workflow(store, None, self._workflow_text("house_flow"), changed_by="test")

        args = ("init", str(repo_path), "--name", "Sample", "--spec", "docs/spec.md", "--db", str(db_path))
        first = self.run_cli(*args, "--workflow", "house_flow")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("Workflow: house_flow", first.stdout)
        second = self.run_cli(*args)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("Workflow: house_flow", second.stdout)

    def test_init_again_keeps_a_workflow_only_the_project_defines(self) -> None:
        from foreman.definitions.layers import save_workflow

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        (repo_path / "docs").mkdir(parents=True)
        (repo_path / "docs" / "spec.md").write_text("# Spec\n", encoding="utf-8")
        db_path = self.new_database()
        args = ("init", str(repo_path), "--name", "Sample", "--spec", "docs/spec.md", "--db", str(db_path))
        self.assertEqual(self.run_cli(*args).returncode, 0)
        with ForemanStore(db_path) as store:
            store.initialize()
            project = store.find_project_by_repo_path(str(repo_path.resolve()))
            assert project is not None
            save_workflow(store, project.id, self._workflow_text("own_flow"), changed_by="test")
            project.workflow_id = "own_flow"
            store.save_project(project)

        again = self.run_cli(*args)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("Workflow: own_flow", again.stdout)

    def test_init_refuses_an_unknown_workflow_clearly(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo_path = Path(temp_dir.name) / "target-repo"
        (repo_path / "docs").mkdir(parents=True)
        (repo_path / "docs" / "spec.md").write_text("# Spec\n", encoding="utf-8")
        result = self.run_cli(
            "init", str(repo_path), "--name", "Sample", "--spec", "docs/spec.md",
            "--db", self.new_database(), "--workflow", "nope",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown workflow: nope", result.stderr)

    def test_projects_command_can_read_store_with_db_path(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
            created_at="2026-03-30T09:00:00Z",
            updated_at="2026-03-30T09:00:00Z",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Sprint 1",
            goal="Bootstrap persistence",
            status="active",
            order_index=1,
            created_at="2026-03-30T09:05:00Z",
            started_at="2026-03-30T09:10:00Z",
        )
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Persist projects",
            status="in_progress",
            created_at="2026-03-30T09:15:00Z",
        )
        store.save_project(project)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli("projects", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Database: {store.db_path}", result.stdout)
        self.assertIn("project-1 | Foreman Demo | workflow=development | active_sprint=Sprint 1", result.stdout)
        self.assertIn("repo=/tmp/foreman-demo | triage=0 todo=0 in_progress=1 blocked=0 done=0 cancelled=0", result.stdout)

    def test_status_command_can_read_store_with_db_path(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development",
            created_at="2026-03-30T09:00:00Z",
            updated_at="2026-03-30T09:00:00Z",
        )
        active_sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Sprint 1",
            status="active",
            created_at="2026-03-30T09:05:00Z",
            started_at="2026-03-30T09:10:00Z",
        )
        done_sprint = Sprint(
            id="sprint-2",
            project_id=project.id,
            title="Sprint 0",
            status="completed",
            order_index=2,
            created_at="2026-03-20T09:05:00Z",
            completed_at="2026-03-21T09:10:00Z",
        )
        store.save_project(project)
        store.save_sprint(active_sprint)
        store.save_sprint(done_sprint)
        store.save_task(
            Task(
                id="task-1",
                sprint_id=active_sprint.id,
                project_id=project.id,
                title="Todo task",
                status="todo",
                created_at="2026-03-30T09:15:00Z",
            )
        )
        store.save_task(
            Task(
                id="task-2",
                sprint_id=active_sprint.id,
                project_id=project.id,
                title="Done task",
                status="done",
                created_at="2026-03-30T09:16:00Z",
            )
        )

        result = self.run_cli("status", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Database: {store.db_path}", result.stdout)
        self.assertIn("Projects: 1", result.stdout)
        self.assertIn("Active sprints: 1", result.stdout)
        self.assertIn("Tasks: triage=0 todo=1 in_progress=0 blocked=0 done=1 cancelled=0", result.stdout)
        self.assertIn("Blocked: gate=0 engine=0", result.stdout)

    def test_board_command_shows_active_sprint_tasks_grouped_by_status(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli("board", fixture["project_id"], "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Board", result.stdout)
        self.assertIn(f"Database: {store.db_path}", result.stdout)
        self.assertIn("Sprint: sprint-1 | Monitoring Sprint", result.stdout)
        self.assertIn(
            "Progress: done=1/4 | in_progress=1 | blocked=1 (gate=1 engine=0) | "
            "todo=1 | triage=0 | cancelled=0",
            result.stdout,
        )
        self.assertIn("Activity: runs=3 | tokens=1150 | cost_usd=$2.00", result.stdout)
        self.assertIn("Todo (1)", result.stdout)
        self.assertIn("- task-todo | feature | Queue board column", result.stdout)
        self.assertIn("In Progress (1)", result.stdout)
        self.assertIn(
            "- task-wip | feature | Render activity feed | tokens=910 | branch=feat/render-activity-feed | role=developer | step=develop | visits=develop=2, review=1",
            result.stdout,
        )
        self.assertIn("Blocked (1)", result.stdout)
        self.assertIn("blocked_kind=gate | reason=Awaiting human approval", result.stdout)
        self.assertIn("Done (1)", result.stdout)
        self.assertIn("task-done | refactor | Land store summaries", result.stdout)

    def test_history_command_shows_runs_and_events_for_one_task(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli("history", fixture["wip_task_id"], "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("History", result.stdout)
        self.assertIn(f"Task: {fixture['wip_task_id']} | Render activity feed", result.stdout)
        self.assertIn("Totals: runs=2 | tokens=910 | cost_usd=$1.25 | duration_ms=4200", result.stdout)
        self.assertIn("Step visits: develop=2, review=1", result.stdout)
        self.assertIn("Runs:", result.stdout)
        self.assertIn(
            "- run-wip-1 | role=developer | step=develop | backend=codex | status=completed | cost_usd=$0.00 | tokens=610 | duration_ms=3000 | retries=0 | outcome=done | detail=Initial implementation landed. | model=gpt-5.4 | session=thread-1",
            result.stdout,
        )
        self.assertIn("Events:", result.stdout)
        self.assertIn(
            "- 2026-03-30T09:31:30Z | agent.command | role=developer | ./venv/bin/python -m unittest tests.test_cli",
            result.stdout,
        )
        self.assertIn(
            "- 2026-03-30T09:41:12Z | signal.completion | role=code_reviewer | summary=Add more activity detail.",
            result.stdout,
        )

    def test_task_show_command_summarizes_current_state_latest_run_and_recent_events(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli(
            "task",
            "show",
            fixture["wip_task_id"],
            "--runs",
            "2",
            "--events",
            "3",
            "--db",
            str(db_path),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Task", result.stdout)
        self.assertIn(f"Task: {fixture['wip_task_id']} | Render activity feed", result.stdout)
        self.assertIn("Status: in_progress | type=feature | created_by=human", result.stdout)
        self.assertIn("Current step: develop", result.stdout)
        self.assertIn("Step visits: develop=2, review=1", result.stdout)
        self.assertIn(
            "Latest run: run-wip-2 | role=code_reviewer | step=review | status=completed | cost_usd=$1.25 | tokens=300 | duration_ms=1200 | outcome=revise | detail=Add more activity detail.",
            result.stdout,
        )
        self.assertIn(
            "Latest event: 2026-03-30T09:41:12Z | signal.completion | role=code_reviewer | summary=Add more activity detail.",
            result.stdout,
        )
        self.assertIn("Recent runs:", result.stdout)
        self.assertIn("- run-wip-1 | role=developer | step=develop | status=completed | outcome=done | detail=Initial implementation landed.", result.stdout)
        self.assertIn("- run-wip-2 | role=code_reviewer | step=review | status=completed | outcome=revise | detail=Add more activity detail.", result.stdout)
        self.assertIn("Recent events:", result.stdout)
        self.assertIn("- 2026-03-30T09:31:30Z | agent.command | role=developer | ./venv/bin/python -m unittest tests.test_cli", result.stdout)
        self.assertIn("- 2026-03-30T09:32:00Z | agent.file_change | role=developer | foreman/cli.py", result.stdout)
        self.assertIn("- 2026-03-30T09:41:12Z | signal.completion | role=code_reviewer | summary=Add more activity detail.", result.stdout)

    def test_transcript_command_shows_full_prompt_and_event_payloads_for_one_run(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli("transcript", fixture["wip_run_id"], "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Transcript", result.stdout)
        self.assertIn("Run: run-wip-1", result.stdout)
        self.assertIn("Prompt (from run record):", result.stdout)
        self.assertIn("Implement the activity feed and keep the CLI output readable.", result.stdout)
        self.assertIn("- 2026-03-30T09:31:30Z | agent.command | role=developer", result.stdout)
        self.assertIn("\"command\": \"./venv/bin/python -m unittest tests.test_cli\"", result.stdout)
        self.assertIn("- 2026-03-30T09:32:00Z | agent.file_change | role=developer", result.stdout)
        self.assertIn("\"path\": \"foreman/cli.py\"", result.stdout)

    def test_cost_command_can_scope_to_the_active_sprint(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli(
            "cost",
            fixture["project_id"],
            "--sprint",
            fixture["active_sprint_id"],
            "--db",
            str(db_path),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Cost", result.stdout)
        self.assertIn("Scope: sprint sprint-1 | Monitoring Sprint", result.stdout)
        self.assertIn("Totals: runs=3 | tokens=1150 | cost_usd=$2.00 | duration_ms=5100", result.stdout)
        self.assertIn(
            "- task-wip | feature | Render activity feed | status=in_progress | runs=2 | tokens=910 | cost_usd=$1.25",
            result.stdout,
        )
        self.assertIn(
            "- task-todo | feature | Queue board column | status=todo | runs=0 | tokens=0 | cost_usd=$0.00",
            result.stdout,
        )
        self.assertNotIn("task-old", result.stdout)
        self.assertIn(
            "Note: some runs reported token usage with $0.00 cost; persisted USD totals do not infer missing backend pricing.",
            result.stdout,
        )

    def test_watch_command_tails_project_activity_without_mutating_state(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli(
            "watch",
            fixture["project_id"],
            "--db",
            str(db_path),
            "--limit",
            "3",
            "--idle-timeout",
            "0",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Watch", result.stdout)
        self.assertIn("Scope: project project-1", result.stdout)
        self.assertIn("Stream: active sprint sprint-1 | Monitoring Sprint", result.stdout)
        self.assertIn("Tasks: triage=0 todo=1 in_progress=1 blocked=1 done=1 cancelled=0", result.stdout)
        self.assertIn("Activity: runs=3 | tokens=1150 | cost_usd=$2.00", result.stdout)
        self.assertIn(
            "Delivery: recent 3 persisted events followed by live updates",
            result.stdout,
        )
        self.assertIn(
            "- 2026-03-30T09:41:12Z | signal.completion | role=code_reviewer | summary=Add more activity detail.",
            result.stdout,
        )
        self.assertNotIn("Codex runner shipped.", result.stdout)

        refreshed = store.get_task(fixture["wip_task_id"])
        self.assertIsNotNone(refreshed)
        assert refreshed is not None
        self.assertEqual(refreshed.status, "in_progress")

    def test_watch_command_can_scope_to_one_run(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli(
            "watch",
            "--run",
            fixture["wip_run_id"],
            "--db",
            str(db_path),
            "--limit",
            "2",
            "--idle-timeout",
            "0",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Scope: run run-wip-1", result.stdout)
        self.assertIn("Task: task-wip | Render activity feed", result.stdout)
        self.assertIn("Run: status=completed | step=develop | role=developer", result.stdout)
        self.assertIn(
            "- 2026-03-30T09:31:30Z | agent.command | role=developer | ./venv/bin/python -m unittest tests.test_cli",
            result.stdout,
        )
        self.assertIn(
            "- 2026-03-30T09:32:00Z | agent.file_change | role=developer | foreman/cli.py",
            result.stdout,
        )

    def test_watch_command_can_scope_to_one_sprint(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        result = self.run_cli(
            "watch",
            "--sprint",
            fixture["active_sprint_id"],
            "--db",
            str(db_path),
            "--limit",
            "2",
            "--idle-timeout",
            "0",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Scope: sprint sprint-1", result.stdout)
        self.assertIn("Project: project-1 | Foreman Demo", result.stdout)
        self.assertIn("Sprint: sprint-1 | Monitoring Sprint", result.stdout)
        self.assertIn(
            "- 2026-03-30T09:51:30Z | signal.completion | role=developer | summary=Store summaries are complete.",
            result.stdout,
        )
        self.assertNotIn("Codex runner shipped.", result.stdout)

    def test_watch_command_streams_new_project_activity_until_idle_timeout(self) -> None:
        store, db_path = self.create_store()
        fixture = self.seed_monitoring_state(store)

        process = self.spawn_cli(
            "watch",
            fixture["project_id"],
            "--db",
            str(db_path),
            "--limit",
            "1",
            "--idle-timeout",
            "1.0",
        )
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)

        time.sleep(0.2)
        store.save_event(
            Event(
                id="event-wip-5",
                run_id="run-wip-2",
                task_id=fixture["wip_task_id"],
                project_id=fixture["project_id"],
                event_type="signal.progress",
                role_id="developer",
                timestamp="2026-03-30T09:52:00Z",
                payload={"message": "Waiting on review feedback."},
            )
        )

        stdout, stderr = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn(
            "- 2026-03-30T09:52:00Z | signal.progress | role=developer | message=Waiting on review feedback.",
            stdout,
        )
        self.assertIn("Watch ended after 1.0s without new activity.", stdout)

    def test_roles_command_lists_shipped_roles(self) -> None:
        result = self.run_cli("roles")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Roles", result.stdout)
        self.assertIn("developer | backend=claude_code | model=project-default | session=persistent", result.stdout)
        self.assertNotIn("developer_worker", result.stdout)
        self.assertIn("code_reviewer | backend=claude_code | model=project-default | session=ephemeral", result.stdout)

    def test_workflows_command_lists_shipped_workflows(self) -> None:
        result = self.run_cli("workflows")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Workflows", result.stdout)
        self.assertIn("development | methodology=development | entry=develop | steps=6 | transitions=14 | gates=2 | fallback=block", result.stdout)
        self.assertIn("development_secure | methodology=development | entry=develop | steps=7 | transitions=16 | gates=2 | fallback=block", result.stdout)
        self.assertIn("development_tiered | methodology=development | entry=develop | steps=7 | transitions=17 | gates=2 | fallback=block", result.stdout)

    def test_approve_command_records_a_deferred_resume_for_paused_human_gate_tasks(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development_with_architect",
            default_branch="main",
            settings={"task_selection_mode": "directed"},
            created_at="2026-03-30T09:00:00Z",
            updated_at="2026-03-30T09:00:00Z",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Sprint 1",
            goal="Resume paused work",
            status="active",
            order_index=1,
            created_at="2026-03-30T09:05:00Z",
            started_at="2026-03-30T09:10:00Z",
        )
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Approve the architect plan",
            status="blocked",
            task_type="feature",
            branch_name="feat/task-1-approve-the-architect-plan",
            blocked_reason="Awaiting human approval",
            workflow_current_step="human_approval",
            created_at="2026-03-30T09:15:00Z",
            started_at="2026-03-30T09:16:00Z",
        )
        store.save_project(project)
        install_plan_workflow(store, project.id)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli("approve", "task-1", "--db", str(db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Approved task", result.stdout)
        self.assertIn(f"Database: {store.db_path}", result.stdout)
        self.assertIn("Resume from: human_approval", result.stdout)
        self.assertIn("Next step: develop", result.stdout)
        self.assertIn("Status: in_progress", result.stdout)
        self.assertIn("Engine: none running; continue with `foreman run project-1`", result.stdout)
        self.assertIn("Persisted step: develop", result.stdout)

        refreshed = store.get_task(task.id)
        self.assertIsNotNone(refreshed)
        assert refreshed is not None
        self.assertEqual(refreshed.status, "in_progress")
        self.assertEqual(refreshed.workflow_current_step, "develop")
        self.assertIsNone(refreshed.workflow_carried_output)
        self.assertIsNone(refreshed.blocked_reason)

    def test_deny_command_carries_the_note_into_the_deferred_resume_state(self) -> None:
        store, db_path = self.create_store()
        project = Project(
            id="project-1",
            name="Foreman Demo",
            repo_path="/tmp/foreman-demo",
            workflow_id="development_with_architect",
            default_branch="main",
            settings={"task_selection_mode": "directed"},
            created_at="2026-03-30T09:00:00Z",
            updated_at="2026-03-30T09:00:00Z",
        )
        sprint = Sprint(
            id="sprint-1",
            project_id=project.id,
            title="Sprint 1",
            goal="Resume paused work",
            status="active",
            order_index=1,
            created_at="2026-03-30T09:05:00Z",
            started_at="2026-03-30T09:10:00Z",
        )
        task = Task(
            id="task-1",
            sprint_id=sprint.id,
            project_id=project.id,
            title="Rework the architect plan",
            status="blocked",
            task_type="feature",
            branch_name="feat/task-1-rework-the-architect-plan",
            blocked_reason="Awaiting human approval",
            workflow_current_step="human_approval",
            created_at="2026-03-30T09:15:00Z",
            started_at="2026-03-30T09:16:00Z",
        )
        store.save_project(project)
        install_plan_workflow(store, project.id)
        store.save_sprint(sprint)
        store.save_task(task)

        result = self.run_cli(
            "deny",
            "task-1",
            "--note",
            "rethink the approach",
            "--db",
            str(db_path),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Denied task", result.stdout)
        self.assertIn("Next step: plan", result.stdout)
        self.assertIn("Engine: none running; continue with `foreman run project-1`", result.stdout)
        self.assertIn("Note: rethink the approach", result.stdout)
        self.assertIn("Persisted step: plan", result.stdout)

        refreshed = store.get_task(task.id)
        self.assertIsNotNone(refreshed)
        assert refreshed is not None
        self.assertEqual(refreshed.status, "in_progress")
        self.assertEqual(refreshed.workflow_current_step, "plan")
        self.assertEqual(refreshed.workflow_carried_output, "rethink the approach")

class DbCommandTests(unittest.TestCase):
    """Tests for ``foreman db version`` and ``foreman db migrate``."""

    def setUp(self) -> None:
        self.db_path = self.new_database(migrated=False)

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cli_argv(*args),
            env=cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    # ------------------------------------------------------------------
    # db migrate
    # ------------------------------------------------------------------

    def test_db_migrate_applies_all_migrations_on_fresh_database(self) -> None:
        result = self.run_cli("db", "migrate", "--db", str(self.db_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Applied", result.stdout)
        versions = [version for version, _, _ in POSTGRES_MIGRATIONS]
        # The history starts at its baseline.
        self.assertIn(f"[{versions[0]}]", result.stdout)
        self.assertIn(f"[{versions[1]}]", result.stdout)

    def test_db_migrate_reports_up_to_date_when_already_applied(self) -> None:
        self.run_cli("db", "migrate", "--db", str(self.db_path))
        result = self.run_cli("db", "migrate", "--db", str(self.db_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already up to date", result.stdout)

    def test_db_migrate_is_idempotent(self) -> None:
        for _ in range(3):
            result = self.run_cli("db", "migrate", "--db", str(self.db_path))
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_db_migrate_persists_schema_version(self) -> None:
        self.run_cli("db", "migrate", "--db", str(self.db_path))
        with ForemanStore(str(self.db_path)) as store:
            version = store.schema_version()
        self.assertGreater(version, 0)

    # ------------------------------------------------------------------
    # db version
    # ------------------------------------------------------------------

    def test_db_version_shows_version_after_migration(self) -> None:
        self.run_cli("db", "migrate", "--db", str(self.db_path))
        result = self.run_cli("db", "version", "--db", str(self.db_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Schema version:", result.stdout)
        self.assertIn("up to date", result.stdout)

    def test_db_version_on_uninitialised_database_returns_zero(self) -> None:
        with ForemanStore(str(self.db_path)) as store:
            with store._connection:
                store._connection.execute("CREATE TABLE stub (id INTEGER)")

        result = self.run_cli("db", "version", "--db", str(self.db_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0", result.stdout)
        self.assertIn("foreman db migrate", result.stdout)

    # ------------------------------------------------------------------
    # help
    # ------------------------------------------------------------------

    def test_db_help_lists_subcommands(self) -> None:
        result = self.run_cli("db", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("version", result.stdout)
        self.assertIn("migrate", result.stdout)


if __name__ == "__main__":
    unittest.main()


class EngineCommandCliTests(unittest.TestCase):
    """`foreman engine`: read the resident engine, queue commands for it."""


    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = self.new_database()
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.store.save_project(
            Project(
                id="project-1",
                name="Foreman Demo",
                repo_path=self._tmp.name,
                workflow_id="development",
            )
        )
        self.store.save_sprint(
            Sprint(id="sprint-1", project_id="project-1", title="S", status="active")
        )
        self.store.save_task(
            Task(
                id="task-1",
                sprint_id="sprint-1",
                project_id="project-1",
                title="Implement the thing",
                status="todo",
            )
        )

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cli_argv(*args), env=cli_env(), capture_output=True, text=True, check=False
        )

    def _only_command(self):
        commands = self.store.list_engine_commands("project-1")
        self.assertEqual(len(commands), 1)
        return commands[0]

    def test_shutdown_queues_a_command_and_prints_its_id(self) -> None:
        for verb in ("shutdown",):
            with self.subTest(verb=verb):
                result = self.run_cli(
                    "engine", verb, "project-1", "--db", str(self.db_path), "--by", "alice"
                )
                self.assertEqual(result.returncode, 0, result.stderr)

                queued = [
                    command
                    for command in self.store.list_engine_commands("project-1")
                    if command.command == verb
                ]
                self.assertEqual(len(queued), 1)
                self.assertEqual(queued[0].requested_by, "alice")
                self.assertEqual(queued[0].status, "pending")
                self.assertIsNone(queued[0].task_id)
                self.assertIn(queued[0].id, result.stdout)
                self.assertIn("Command id:", result.stdout)

    def test_run_task_carries_the_task_id(self) -> None:
        for verb, name in (("run-task", "run_task"),):
            with self.subTest(verb=verb):
                result = self.run_cli(
                    "engine", verb, "project-1", "task-1", "--db", str(self.db_path)
                )
                self.assertEqual(result.returncode, 0, result.stderr)

                queued = [
                    command
                    for command in self.store.list_engine_commands("project-1")
                    if command.command == name
                ]
                self.assertEqual(len(queued), 1)
                self.assertEqual(queued[0].task_id, "task-1")
                self.assertIn(queued[0].id, result.stdout)

    def test_the_requester_defaults_to_the_os_user_name(self) -> None:
        from foreman.engine.control import default_command_requester

        result = self.run_cli("engine", "shutdown", "project-1", "--db", str(self.db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        command = self._only_command()
        self.assertEqual(command.requested_by, default_command_requester())
        self.assertTrue(command.requested_by, "a command must always name a requester")

    def test_an_unknown_project_is_refused_without_queueing(self) -> None:
        result = self.run_cli("engine", "shutdown", "nope", "--db", str(self.db_path))

        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown project", result.stderr)
        self.assertEqual(self.store.list_engine_commands("nope"), [])

    def test_an_unknown_task_is_refused_without_queueing(self) -> None:
        result = self.run_cli(
            "engine", "run-task", "project-1", "ghost", "--db", str(self.db_path)
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown task", result.stderr)
        self.assertEqual(self.store.list_engine_commands("project-1"), [])

    def test_a_task_from_another_project_is_refused(self) -> None:
        self.store.save_project(
            Project(
                id="project-2",
                name="Other",
                repo_path=self._tmp.name,
                workflow_id="development",
            )
        )
        self.store.save_sprint(
            Sprint(id="sprint-2", project_id="project-2", title="S", status="active")
        )
        self.store.save_task(
            Task(
                id="task-2",
                sprint_id="sprint-2",
                project_id="project-2",
                title="Theirs",
                status="todo",
            )
        )

        result = self.run_cli(
            "engine", "run-task", "project-1", "task-2", "--db", str(self.db_path)
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("project-2", result.stderr)
        self.assertEqual(self.store.list_engine_commands("project-1"), [])

    def test_queueing_without_a_resident_engine_says_what_will_happen(self) -> None:
        shutdown = self.run_cli("engine", "shutdown", "project-1", "--db", str(self.db_path))
        self.assertIn("No engine is resident", shutdown.stdout)
        self.assertIn("rejected", shutdown.stdout)

        run_task = self.run_cli(
            "engine", "run-task", "project-1", "task-1", "--db", str(self.db_path)
        )
        self.assertIn("next `foreman serve` will apply it", run_task.stdout)

    def test_status_without_a_resident_engine(self) -> None:
        result = self.run_cli("engine", "status", "project-1", "--db", str(self.db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Resident engine: none", result.stdout)
        self.assertIn("Current task: none", result.stdout)
        self.assertIn("Recent commands (0)", result.stdout)

    def test_status_reports_the_holder_heartbeat_and_current_task(self) -> None:
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-resident",
            lease_token="secret-token",
            duration_seconds=120,
        )
        task = self.store.get_task("task-1")
        assert task is not None
        task.status = "in_progress"
        move_task(task, "develop", made_by="step", outcome="test", again=True)
        self.store.save_task(task)

        result = self.run_cli("engine", "status", "project-1", "--db", str(self.db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Resident engine: holder-resident", result.stdout)
        self.assertIn("State: running", result.stdout)
        self.assertIn("Heartbeat:", result.stdout)
        self.assertIn("task-1", result.stdout)
        self.assertNotIn(
            "secret-token", result.stdout, "status must never print the lease token"
        )

    def test_status_names_the_backend_whose_usage_window_is_spent(self) -> None:
        """ADR-0051: the resident engine's wait is one backend's, and status says whose."""
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-resident",
            lease_token="token",
            duration_seconds=120,
        )
        self.store.set_backend_wait(
            project_id="project-1",
            backend="codex",
            holder_id="holder-resident",
            until_at="2026-09-04T13:20:05Z",
            retry_after="2026-09-04T13:20:00Z",
            detail="You've hit your usage limit",
        )
        # What an engine that stopped left is nobody's wait.
        self.store.set_backend_wait(
            project_id="project-1",
            backend="claude_code",
            holder_id="holder-gone",
            until_at="2026-09-04T13:20:05Z",
            retry_after=None,
            detail="",
        )

        result = self.run_cli("engine", "status", "project-1", "--db", str(self.db_path))
        as_json = self.run_cli(
            "engine", "status", "project-1", "--json", "--db", str(self.db_path)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "- codex until 2026-09-04T13:20:05Z (it said it resets at 2026-09-04T13:20:00Z)",
            result.stdout,
        )
        # The shipped roles are Claude Code's: no step of the sprint waits for Codex.
        self.assertIn("    waits: no step of the active sprint now", result.stdout)
        self.assertNotIn("claude_code", result.stdout)
        payload = json.loads(as_json.stdout)
        self.assertEqual([wait["backend"] for wait in payload["backend_waits"]], ["codex"])
        self.assertEqual(payload["backend_waits"][0]["steps"], [])

    def test_status_says_which_steps_wait_for_a_spent_usage_window(self) -> None:
        """Each wait names the tasks whose next step needs its backend, at that step."""
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-resident",
            lease_token="token",
            duration_seconds=120,
        )
        self.store.set_backend_wait(
            project_id="project-1",
            backend="claude_code",
            holder_id="holder-resident",
            until_at="2026-09-04T13:20:05Z",
            retry_after=None,
            detail="",
        )
        # At the review step (an agent's): it waits.
        self.store.save_task(
            Task(
                id="task-2",
                sprint_id="sprint-1",
                project_id="project-1",
                title="Reviewed next",
                status="in_progress",
                workflow_current_step="review",
            )
        )
        # At the tests (Foreman's own step): it runs.
        self.store.save_task(
            Task(
                id="task-3",
                sprint_id="sprint-1",
                project_id="project-1",
                title="Tested next",
                status="in_progress",
                workflow_current_step="test",
            )
        )
        # Paused: a user's hold keeps it, not the window.
        self.store.save_task(
            Task(
                id="task-4",
                sprint_id="sprint-1",
                project_id="project-1",
                title="Paused",
                status="todo",
                paused_at="2026-09-04T12:00:00Z",
                paused_by="ana",
            )
        )

        result = self.run_cli("engine", "status", "project-1", "--db", str(self.db_path))
        as_json = self.run_cli(
            "engine", "status", "project-1", "--json", "--db", str(self.db_path)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("- claude_code until 2026-09-04T13:20:05Z", result.stdout)
        self.assertIn("    waits: FD-1 develop | Implement the thing", result.stdout)
        self.assertIn("    waits: FD-2 review | Reviewed next", result.stdout)
        self.assertNotIn("Tested next", result.stdout.split("Spent usage windows:")[1])
        self.assertNotIn("| Paused", result.stdout)
        steps = json.loads(as_json.stdout)["backend_waits"][0]["steps"]
        self.assertEqual(
            sorted((step["task_id"], step["step"]) for step in steps),
            [("task-1", "develop"), ("task-2", "review")],
        )

    def test_retry_queues_the_backend_it_names(self) -> None:
        named = self.run_cli(
            "engine", "retry", "project-1", "--backend", "codex", "--db", str(self.db_path)
        )
        every = self.run_cli("engine", "retry", "project-1", "--db", str(self.db_path))
        unknown = self.run_cli(
            "engine", "retry", "project-1", "--backend", "gpt", "--db", str(self.db_path)
        )

        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertIn("Backend: codex", named.stdout)
        self.assertEqual(every.returncode, 0, every.stderr)
        self.assertNotEqual(unknown.returncode, 0)
        commands = self.store.list_engine_commands("project-1")
        self.assertEqual(
            sorted((command.command, command.backend or "") for command in commands),
            [("retry", ""), ("retry", "codex")],
        )

    def test_an_old_pause_command_does_not_pause_the_engine(self) -> None:
        """Pausing is a hold on the work now (ADR-0043); the log is history."""
        self.store.acquire_lease(
            project_id="project-1",
            resource_type="engine",
            resource_id="project-1",
            holder_id="holder-resident",
            lease_token="token",
        )
        command = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="alice"
        )
        self.store.mark_engine_command(command.id, "completed", detail="Engine paused.")

        result = self.run_cli("engine", "status", "project-1", "--db", str(self.db_path))

        self.assertIn("State: running", result.stdout)

    def test_status_lists_recent_commands_newest_first_with_their_outcome(self) -> None:
        first = self.store.enqueue_engine_command(
            project_id="project-1", command="pause", requested_by="alice"
        )
        self.store.mark_engine_command(
            first.id, "rejected", detail="no engine was resident"
        )
        second = self.store.enqueue_engine_command(
            project_id="project-1",
            command="run_task",
            requested_by="bob",
            task_id="task-1",
        )

        result = self.run_cli("engine", "status", "project-1", "--db", str(self.db_path))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Recent commands (2)", result.stdout)
        self.assertLess(
            result.stdout.index(second.id),
            result.stdout.index(first.id),
            "the newest command must be listed first",
        )
        self.assertIn("[rejected] pause", result.stdout)
        self.assertIn("no engine was resident", result.stdout)
        self.assertIn("[pending] run_task", result.stdout)
        self.assertIn("by=bob", result.stdout)

    def test_status_honours_the_limit(self) -> None:
        for _ in range(4):
            self.store.enqueue_engine_command(
                project_id="project-1", command="pause", requested_by="alice"
            )

        result = self.run_cli(
            "engine", "status", "project-1", "--limit", "2", "--db", str(self.db_path)
        )

        self.assertIn("Recent commands (2)", result.stdout)

    def test_engine_help_lists_every_verb(self) -> None:
        result = self.run_cli("engine", "--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        for verb in ("status", "shutdown", "run-task"):
            self.assertIn(verb, result.stdout)
        # Pausing, resuming and stopping are holds on the work (ADR-0043).
        for retired in ("    pause ", "    resume ", "stop-task"):
            self.assertNotIn(retired, result.stdout)

    def test_a_queued_command_is_applied_by_a_serve_pass(self) -> None:
        """End to end: the CLI queues, `foreman serve` picks it up."""

        queued = self.run_cli(
            "engine", "run-task", "project-1", "task-1", "--db", str(self.db_path)
        )
        self.assertEqual(queued.returncode, 0, queued.stderr)

        served = subprocess.run(
            cli_argv("serve", "project-1", "--once", "--db", str(self.db_path)),
            env=cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(served.returncode, 0, served.stderr)

        command = self._only_command()
        self.assertEqual(command.status, "completed")
        self.assertTrue(command.acknowledged_at)
        self.assertIn("task-1", command.result_detail or "")

    def test_run_task_resolves_a_task_key_to_its_id(self) -> None:
        task = self.store.get_task("task-1")
        assert task is not None
        self.assertTrue(task.task_key)

        result = self.run_cli(
            "engine", "run-task", "project-1", task.task_key, "--db", str(self.db_path)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        command = self._only_command()
        self.assertEqual(command.command, "run_task")
        self.assertEqual(command.task_id, "task-1")
        self.assertIn("task-1", result.stdout)

    def test_run_task_refuses_unknown_or_other_project_key_without_db_error(self) -> None:
        self.store.save_project(
            Project(
                id="project-2",
                name="Other",
                repo_path=self._tmp.name,
                workflow_id="development",
            )
        )
        self.store.save_sprint(
            Sprint(id="sprint-2", project_id="project-2", title="S", status="active")
        )
        self.store.save_task(
            Task(
                id="task-2",
                task_key="OTHER-2",
                sprint_id="sprint-2",
                project_id="project-2",
                title="Theirs",
                status="todo",
            )
        )

        for ref in ("PROJ-999", "OTHER-2"):
            with self.subTest(ref=ref):
                result = self.run_cli(
                    "engine", "run-task", "project-1", ref, "--db", str(self.db_path)
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("Unknown task", result.stderr)
                self.assertNotIn("FOREIGN KEY", result.stderr)
                self.assertEqual(self.store.list_engine_commands("project-1"), [])
