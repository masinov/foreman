"""A role's run scope, and the sandbox a ``sandbox`` step runs in (ADR-0041 section 5)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from foreman.data import ROLES_DIR
from foreman.definitions.roles import RoleLoadError, load_role, load_role_text, load_roles
from foreman.domain.models import Project, Task
from foreman.engine.agent_step import AgentStepRunner
from foreman.runner.base import AgentEvent
from foreman.runner.process import EngineShutdown
from foreman.repo.worktrees import SANDBOX_WORKTREE_PREFIX, WorktreeError, WorktreeManager


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stdout}{result.stderr}")
    return result.stdout.strip()


ROLE = """
[role]
id = "r"
name = "R"
description = "d"

[agent]
backend = "claude_code"
model = "m"
session_persistence = false
permission_mode = "bypassPermissions"
{agent}

[agent.tools]
{tools}

[prompt]
template = "go"

[completion]
marker = "DONE"
timeout_minutes = 1
max_cost_usd = 1.0
"""


def role_text(agent: str = "", tools: str = "") -> str:
    return ROLE.format(agent=agent, tools=tools)


class RunScopeLoaderTests(unittest.TestCase):
    def test_each_scope_is_accepted(self) -> None:
        for scope in ("none", "sandbox", "branch"):
            role = load_role_text(role_text(agent=f'run_scope = "{scope}"'), "r.toml")
            self.assertEqual(role.run_scope, scope)

    def test_a_role_without_it_runs_where_it_always_ran(self) -> None:
        self.assertEqual(load_role_text(role_text(), "r.toml").run_scope, "branch")

    def test_another_value_is_refused(self) -> None:
        with self.assertRaisesRegex(RoleLoadError, "agent.run_scope must be one of none, sandbox, branch"):
            load_role_text(role_text(agent='run_scope = "container"'), "r.toml")

    def test_a_role_that_runs_nothing_cannot_list_a_command_tool(self) -> None:
        for tool in ("Bash", "Monitor", "PowerShell"):
            with self.subTest(tool=tool), self.assertRaisesRegex(RoleLoadError, "run_scope is none"):
                load_role_text(
                    role_text(agent='run_scope = "none"', tools=f'allowed = ["Read", "{tool}"]'),
                    "r.toml",
                )

    def test_only_the_code_reviewer_is_sandboxed_among_the_shipped_roles(self) -> None:
        roles = load_roles(ROLES_DIR)
        self.assertEqual(roles["code_reviewer"].run_scope, "sandbox")
        self.assertIn("Bash", roles["code_reviewer"].agent.tools.allowed)
        self.assertNotIn("Bash", roles["code_reviewer"].agent.tools.disallowed)
        self.assertEqual(roles["developer"].run_scope, "branch")

    def test_the_reviewer_prompt_asks_for_checks_and_screenshots(self) -> None:
        template = load_role(ROLES_DIR / "code_reviewer.toml").prompt_template
        for needle in ("test command", "1440", "390", "Looking at a page in a review", "not seen in a browser", "never bind a fixed port", "cite what you ran"):
            self.assertIn(needle, template)


class SandboxCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init")
        git(self.repo, "checkout", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        (self.repo / ".gitignore").write_text(".foreman/\nvenv/\n", encoding="utf-8")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "init")
        git(self.repo, "branch", "feat/x")
        (self.repo / "venv").mkdir()
        (self.repo / "venv" / "marker").write_text("tooling", encoding="utf-8")
        self.task = Task(
            id="t1", sprint_id="s", project_id="p", title="T", task_key="T-1", branch_name="feat/x"
        )

    def project(self, **settings: object) -> Project:
        return Project(
            id="p", name="P", repo_path=str(self.repo), workflow_id="development",
            default_branch="main", settings=dict(settings),
        )

    def head(self) -> str:
        return git(self.repo, "rev-parse", "refs/heads/feat/x")

    def sandboxes(self, project: Project) -> list[str]:
        return [
            entry.slug for entry in WorktreeManager(project).list()
            if entry.slug.startswith(SANDBOX_WORKTREE_PREFIX)
        ]


class SandboxWorktreeTests(SandboxCase):
    def test_it_is_detached_at_the_commit_and_prepared_like_a_task_worktree(self) -> None:
        project = self.project(
            worktree_link_paths=["venv"], worktree_setup_command="echo setup > setup.txt"
        )
        with WorktreeManager(project).sandbox(self.task) as box:
            self.assertEqual(git(box.path, "rev-parse", "HEAD"), self.head())
            self.assertEqual(git(box.path, "branch", "--show-current"), "")
            self.assertTrue((box.path / "venv" / "marker").exists())
            self.assertEqual((box.path / "setup.txt").read_text().strip(), "setup")
            self.assertIsNone(box.check())
        self.assertFalse(box.path.exists())
        self.assertEqual(self.sandboxes(project), [])

    def test_its_setup_command_carries_the_mark_of_an_agents_step(self) -> None:
        """FOR-357: a review's sandbox and a sprint's check tree run the branch's setup code too."""

        manager = WorktreeManager(
            self.project(worktree_setup_command='echo "${FOREMAN_AGENT_STEP-none}" > mark.txt')
        )
        with manager.sandbox(self.task) as box:
            self.assertEqual((box.path / "mark.txt").read_text().strip(), "1")
        with manager.check_tree("s") as (tree, _commit):
            self.assertEqual((tree / "mark.txt").read_text().strip(), "1")

    def test_it_is_removed_when_the_step_raises(self) -> None:
        project = self.project()
        manager = WorktreeManager(project)
        with self.assertRaises(RuntimeError):
            with manager.sandbox(self.task) as box:
                raise RuntimeError("boom")
        self.assertFalse(box.path.exists())
        self.assertEqual(self.sandboxes(project), [])

    def test_it_is_removed_when_setup_fails(self) -> None:
        project = self.project(worktree_setup_command="exit 3")
        with self.assertRaisesRegex(WorktreeError, "exit code 3"):
            with WorktreeManager(project).sandbox(self.task):
                self.fail("the step must not start")
        self.assertEqual(self.sandboxes(project), [])

    def test_a_leftover_from_a_killed_engine_is_replaced(self) -> None:
        project = self.project()
        manager = WorktreeManager(project)
        with self.assertRaises(RuntimeError):
            with manager.sandbox(self.task) as box:
                # A copy cut off mid-step is a registered tree that stays.
                git(self.repo, "worktree", "add", "--detach", str(box.path.with_name("x")), "main")
                raise RuntimeError
        left = manager.root / f"{SANDBOX_WORKTREE_PREFIX}T-1"
        git(self.repo, "worktree", "add", "--detach", str(left), "main")
        with manager.sandbox(self.task) as box:
            self.assertEqual(git(box.path, "rev-parse", "HEAD"), self.head())

    def test_a_clone_left_by_a_killed_engine_is_replaced(self) -> None:
        manager = WorktreeManager(self.project())
        left = manager.root / f"{SANDBOX_WORKTREE_PREFIX}T-1"
        manager._clone_without_remote(left, self.head())
        (left / "stale.txt").write_text("old")
        with manager.sandbox(self.task) as box:
            self.assertEqual(box.path, left)
            self.assertFalse((box.path / "stale.txt").exists())

    def test_a_task_without_a_branch_has_nothing_to_open(self) -> None:
        task = Task(id="t2", sprint_id="s", project_id="p", title="T", branch_name=None)
        with self.assertRaisesRegex(WorktreeError, "no branch"):
            with WorktreeManager(self.project()).sandbox(task):
                pass

    def test_a_commit_in_the_sandbox_leaves_the_branch_alone(self) -> None:
        before = self.head()
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            (box.path / "b.txt").write_text("b\n")
            git(box.path, "add", ".")
            git(box.path, "commit", "-m", "in the sandbox")
            self.assertIsNone(box.check())
        self.assertEqual(self.head(), before)

    def test_it_is_a_clone_with_no_remote_and_its_own_refs_and_config(self) -> None:
        remote = self.repo.parent / "remote.git"
        git(self.repo.parent, "init", "--bare", str(remote))
        git(self.repo, "remote", "add", "origin", str(remote))
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            self.assertEqual(git(box.path, "remote"), "")
            self.assertTrue((box.path / ".git").is_dir(), "a clone owns its .git; a worktree has a file")
            self.assertEqual(git(box.path, "rev-parse", "--git-common-dir"), ".git")
            self.assertNotIn(str(box.path), git(self.repo, "worktree", "list"))

    def test_a_ref_moved_or_config_changed_in_it_does_not_reach_the_repository(self) -> None:
        head, main = self.head(), git(self.repo, "rev-parse", "refs/heads/main")
        config = (self.repo / ".git" / "config").read_text()
        refs = git(self.repo, "for-each-ref")
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            (box.path / "b.txt").write_text("b\n")
            git(box.path, "add", ".")
            git(box.path, "commit", "-m", "x")
            git(box.path, "branch", "-f", "feat/x", "HEAD")
            git(box.path, "branch", "-f", "main", "HEAD")
            git(box.path, "update-ref", "refs/heads/new", "HEAD")
            git(box.path, "update-ref", "-d", "refs/heads/feat/x")
            git(box.path, "config", "remote.origin.url", "https://example.invalid/x.git")
            git(box.path, "config", "core.hooksPath", "/tmp/hooks")
            git(box.path, "tag", "t-in-sandbox")
            # The step moved nothing the repository has.
            self.assertIsNone(box.check())
            self.assertEqual(self.head(), head)
        self.assertEqual(git(self.repo, "rev-parse", "refs/heads/main"), main)
        self.assertEqual((self.repo / ".git" / "config").read_text(), config)
        self.assertEqual(git(self.repo, "for-each-ref"), refs)
        self.assertEqual(git(self.repo, "tag", "--list"), "")

    def test_a_push_from_it_cannot_name_the_repository_as_a_remote(self) -> None:
        # With no remote configured there is no ``origin`` to push to.
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            result = subprocess.run(
                ["git", "push", "origin", "HEAD:refs/heads/leak"],
                cwd=box.path, capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(git(self.repo, "branch", "--list", "leak"), "")

    def test_it_reads_the_repositorys_objects_without_copying_them(self) -> None:
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            alternates = (box.path / ".git" / "objects" / "info" / "alternates").read_text()
            self.assertEqual(Path(alternates.strip()), (self.repo / ".git" / "objects").resolve())
            self.assertEqual(git(box.path, "cat-file", "-t", "HEAD"), "commit")

    def test_its_policy_closes_home_and_the_projects_beside_and_opens_what_it_needs(self) -> None:
        project = self.project(
            worktree_link_paths=["venv"],
            sandbox_allowed_hosts=["pypi.org"],
            sandbox_read_paths=["~/.pyenv", "/opt/tool"],
        )
        with WorktreeManager(project).sandbox(self.task) as box:
            policy = box.policy
            self.assertEqual(policy.allowed_hosts, ("pypi.org",))
            self.assertIn(Path.home().resolve(), policy.deny_roots)
            self.assertIn(self.repo.resolve().parent, policy.deny_roots)
            readable = set(policy.read_paths)
            self.assertIn(box.path.resolve(), readable)
            self.assertIn((self.repo / ".git" / "objects").resolve(), readable)
            self.assertIn((self.repo / "venv").resolve(), readable)
            self.assertIn((Path.home() / ".pyenv").resolve(), readable)
            self.assertIn(Path("/opt/tool"), readable)

    def test_a_moved_branch_is_put_back_and_named(self) -> None:
        # An escape from the sandbox (the clone cannot do this itself).
        before = self.head()
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            git(self.repo, "commit", "--allow-empty", "-m", "moved")
            git(self.repo, "update-ref", "refs/heads/feat/x", "HEAD")
            self.assertNotEqual(self.head(), before)
            violation = box.check()
        self.assertIn("feat/x was at", violation)
        self.assertIn("may not commit to, move or push", violation)
        self.assertEqual(self.head(), before)

    def test_a_deleted_branch_is_put_back(self) -> None:
        before = self.head()
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            git(self.repo, "update-ref", "-d", "refs/heads/feat/x")
            self.assertIn("was deleted", box.check())
        self.assertEqual(self.head(), before)

    def test_a_branch_moved_by_a_killed_step_is_put_back(self) -> None:
        before = self.head()
        with self.assertRaises(EngineShutdown):
            with WorktreeManager(self.project()).sandbox(self.task):
                git(self.repo, "commit", "--allow-empty", "-m", "c")
                git(self.repo, "update-ref", "refs/heads/feat/x", "HEAD")
                raise EngineShutdown("stop")
        self.assertEqual(self.head(), before)

    def test_git_works_in_a_sandbox_of_a_repository_with_a_remote(self) -> None:
        remote = self.repo.parent / "remote.git"
        git(self.repo.parent, "init", "--bare", str(remote))
        git(self.repo, "remote", "add", "origin", str(remote))
        with WorktreeManager(self.project()).sandbox(self.task) as box:
            for command in (["status", "--short"], ["log", "--oneline", "-1"], ["diff", "--stat", "HEAD"]):
                git(box.path, *command)


class StaleSandboxTests(SandboxCase):
    def test_sandboxes_a_killed_engine_left_are_removed_when_an_engine_starts(self) -> None:
        project = self.project()
        manager = WorktreeManager(project)
        left = manager.root / f"{SANDBOX_WORKTREE_PREFIX}T-1"
        git(self.repo, "worktree", "add", "--detach", str(left), "main")
        # A clone a killed engine left (the kind a sandbox is now).
        clone = manager.root / f"{SANDBOX_WORKTREE_PREFIX}T-2"
        manager._clone_without_remote(clone, self.head())
        # A directory a person put there is not ours and stays.
        stranger = manager.root / f"{SANDBOX_WORKTREE_PREFIX}other"
        stranger.mkdir()
        (stranger / "keep").write_text("mine")

        removed = manager.remove_stale_sandboxes()

        self.assertEqual(sorted(removed), sorted([left, clone]))
        self.assertFalse(left.exists())
        self.assertFalse(clone.exists())
        self.assertNotIn("T-1", git(self.repo, "worktree", "list"))
        self.assertTrue((stranger / "keep").exists())

    def test_a_clone_whose_marker_the_step_deleted_is_still_removed_and_replaced(self) -> None:
        """The marker is in the clone, so the step can delete it; that must not wedge the task."""

        manager = WorktreeManager(self.project())
        clone = manager.root / f"{SANDBOX_WORKTREE_PREFIX}{self.task.task_key}"
        manager._clone_without_remote(clone, self.head())
        for marker in (clone / ".git").glob("foreman-sandbox-clone"):
            marker.unlink()

        self.assertEqual(manager.remove_stale_sandboxes(), (clone,))
        manager._clone_without_remote(clone, self.head())
        for marker in (clone / ".git").glob("foreman-sandbox-clone"):
            marker.unlink()
        with manager.sandbox(self.task) as box:
            self.assertEqual(box.path, clone)

    def test_a_step_has_a_short_temporary_directory_of_its_own_removed_with_it(self) -> None:
        manager = WorktreeManager(self.project())
        with manager.sandbox(self.task) as box:
            temp = box.policy.temp_dir
            self.assertIsNotNone(temp)
            self.assertTrue(temp.is_dir())
            # Claude Code's proxy sockets go there: a socket path has 108 bytes.
            self.assertLess(len(str(temp / "claude-http-0123456789abcdef.sock")), 100)
        self.assertFalse(temp.exists())

    def test_a_clone_has_the_repositorys_identity_for_commits(self) -> None:
        manager = WorktreeManager(self.project())
        with manager.sandbox(self.task) as box:
            self.assertEqual(git(box.path, "config", "--local", "user.email"), "t@example.com")
            self.assertEqual(git(box.path, "config", "--local", "user.name"), "T")

    def test_the_orchestrator_removes_them_at_the_start_of_a_pass(self) -> None:
        from foreman.engine.orchestrator import ForemanOrchestrator
        from foreman.store import ForemanStore

        project = self.project()
        store = ForemanStore(self.new_database())
        self.addCleanup(store.close)
        store.initialize()
        store.save_project(project)
        left = WorktreeManager(project).root / f"{SANDBOX_WORKTREE_PREFIX}T-1"
        git(self.repo, "worktree", "add", "--detach", str(left), "main")
        orchestrator = ForemanOrchestrator(store)

        # An idle wake does no housekeeping; the pass an engine starts with does.
        orchestrator.run_project(project.id, maintenance=False)
        self.assertTrue(left.exists())
        orchestrator.run_project(project.id)
        self.assertFalse(left.exists())


class FakeContainer:
    """What a step is given in place of the Postgres container."""

    def __init__(
        self, socket_dir: Path, fails: Exception | None = None, *,
        release_fails: Exception | None = None, login_fails: Exception | None = None,
    ) -> None:
        self.socket_dir = socket_dir
        self.fails = fails
        self.release_fails = release_fails
        self.login_fails = login_fails
        self.logins: list = []
        self.released = 0

    def ensure_running(self) -> None:
        if self.fails is not None:
            raise self.fails

    def create_login(self, label: str, *, create_databases: bool = False):
        from foreman.store.postgres_container import ContainerLogin

        if self.login_fails is not None:
            raise self.login_fails
        login = ContainerLogin(f"role{len(self.logins)}", f"postgresql://role{len(self.logins)}:pw@/postgres?host={self.socket_dir}", "postgres")
        self.logins.append(login)
        return login

    def release(self) -> None:
        self.released += 1
        if self.release_fails is not None:
            raise self.release_fails


class FakeRunner:
    def __init__(self, act) -> None:
        self.act = act
        self.configs: list = []

    def run(self, config):
        self.configs.append(config)
        yield AgentEvent("agent.session", {"session_id": "s"})
        self.act(config)
        yield AgentEvent(
            "agent.completed",
            {"cost_usd": 0.0, "message": "APPROVE"},
        )


class SandboxedStepTests(SandboxCase):
    def step_runner(self, runner, container=None) -> AgentStepRunner:
        step_runner = self._step_runner(runner)
        if container is not None:
            step_runner.postgres_container_factory = lambda: container
        step_runner.sweep_stale_postgres = lambda: 0
        return step_runner

    def _step_runner(self, runner) -> AgentStepRunner:
        return AgentStepRunner(
            agent_executor=None,
            agent_runners={"claude_code": runner},
            leases=None,
            records=None,
            runner_sleep=None,
            utc_now=lambda: None,
            heartbeat_seconds=0,
            poll_commands=lambda _id: None,
        )

    def run_step(self, runner, project=None):
        role = load_roles(ROLES_DIR)["code_reviewer"]
        project = project or self.project()
        return self.step_runner(runner).execute(
            role=role, project=project, task=self.task, workflow_step="review",
            prompt="p", session_id=None, carried_output=None, model="m",
        )

    def test_it_runs_in_the_sandbox_and_removes_it_after_success(self) -> None:
        seen: list[Path] = []
        runner = FakeRunner(lambda config: seen.append(config.working_dir))
        result = self.run_step(runner)

        self.assertEqual(result.status, "completed")
        self.assertTrue(seen[0].name.startswith(SANDBOX_WORKTREE_PREFIX))
        self.assertFalse(seen[0].exists())

    def test_it_removes_the_sandbox_after_a_failure(self) -> None:
        seen: list[Path] = []

        def act(config) -> None:
            seen.append(config.working_dir)
            raise RuntimeError("the agent broke")

        result = self.run_step(FakeRunner(act))

        self.assertEqual(result.outcome, "error")
        self.assertFalse(seen[0].exists())
        self.assertEqual(self.sandboxes(self.project()), [])

    def test_it_removes_the_sandbox_when_the_step_is_killed(self) -> None:
        seen: list[Path] = []

        def act(config) -> None:
            seen.append(config.working_dir)
            raise EngineShutdown("engine stopped")

        with self.assertRaises(EngineShutdown):
            self.run_step(FakeRunner(act))
        self.assertTrue(seen)
        self.assertFalse(seen[0].exists())
        self.assertEqual(self.sandboxes(self.project()), [])

    def test_a_step_that_moves_the_branch_fails_with_the_reason(self) -> None:
        before = self.head()

        def act(config) -> None:
            # What a step that got out of its sandbox would do: the clone cannot.
            git(self.repo, "commit", "--allow-empty", "-m", "sneaky")
            git(self.repo, "update-ref", "refs/heads/feat/x", "HEAD")

        result = self.run_step(FakeRunner(act))

        self.assertEqual((result.outcome, result.status), ("error", "failed"))
        self.assertIn("changed the task's branch", result.detail)
        self.assertIn("feat/x", result.detail)
        self.assertEqual(self.head(), before)
        self.assertIsNone(result.record)

    def test_the_runner_is_given_the_policy_and_a_clone(self) -> None:
        runner = FakeRunner(lambda config: None)
        self.run_step(runner, self.project(sandbox_allowed_hosts=["pypi.org"]))
        config = runner.configs[0]
        self.assertIsNotNone(config.sandbox)
        self.assertEqual(config.sandbox.allowed_hosts, ("pypi.org",))
        self.assertIn(config.working_dir.resolve(), config.sandbox.read_paths)
        # No git settings in the step's environment: the sandbox is the guard.
        self.assertNotIn("GIT_CONFIG_PARAMETERS", config.env)

    def test_a_projects_steps_get_a_login_in_the_postgres_container_and_hand_it_back(self) -> None:
        """FOR-F13, F16: the Postgres cases run in a step, and fail there rather than skip."""

        container = FakeContainer(self.repo.parent / "pg-socket")
        project = self.project(agent_test_postgres=True)
        reviewer, developer = FakeRunner(lambda config: None), FakeRunner(lambda config: None)
        self.step_runner(reviewer, container).execute(
            role=load_roles(ROLES_DIR)["code_reviewer"], project=project, task=self.task,
            workflow_step="review", prompt="p", session_id=None, carried_output=None, model="m",
        )
        self.step_runner(developer, container).execute(
            role=load_role_text(role_text(), "r.toml"), project=project, task=self.task,
            workflow_step="develop", prompt="p", session_id=None, carried_output=None, model="m",
        )
        for config, login in zip((reviewer.configs[0], developer.configs[0]), container.logins):
            self.assertEqual(config.env["FOREMAN_TEST_POSTGRES_URL"], login.address)
            self.assertEqual(config.env["FOREMAN_REQUIRE_POSTGRES"], "1")
        self.assertEqual(container.released, 2, "each step's container goes with it")
        # A review sandbox has no network of its own: the server is a unix socket, readable
        # and creatable, and no host is opened for it (a host matches every port on it).
        policy = reviewer.configs[0].sandbox
        self.assertEqual(policy.allowed_hosts, ())
        self.assertTrue(policy.allow_unix_sockets)
        self.assertIn(container.socket_dir, policy.read_paths)
        self.assertIsNone(developer.configs[0].sandbox)

    def test_the_login_is_handed_back_when_the_step_fails(self) -> None:
        container = FakeContainer(self.repo.parent / "pg-socket")

        def act(config) -> None:
            raise RuntimeError("the agent broke")

        self.step_runner(FakeRunner(act), container).execute(
            role=load_roles(ROLES_DIR)["code_reviewer"], project=self.project(agent_test_postgres=True),
            task=self.task, workflow_step="review", prompt="p", session_id=None,
            carried_output=None, model="m",
        )
        self.assertEqual(container.released, 1)

    def test_a_codex_step_is_not_given_a_postgres_it_cannot_reach_and_is_told_so(self) -> None:
        """Codex's sandbox refuses the unix socket: no container, no REQUIRE, and the prompt says so."""

        from dataclasses import replace

        container = FakeContainer(self.repo.parent / "pg-socket")
        runner = FakeRunner(lambda config: None)
        role = load_roles(ROLES_DIR)["code_reviewer"]
        role = replace(role, agent=replace(role.agent, backend="codex"))
        step_runner = self.step_runner(runner, container)
        step_runner.agent_runners = {"codex": runner}
        step_runner.execute(
            role=role, project=self.project(agent_test_postgres=True), task=self.task,
            workflow_step="review", prompt="Review it.", session_id=None, carried_output=None, model="m",
        )
        config = runner.configs[0]
        self.assertNotIn("FOREMAN_TEST_POSTGRES_URL", config.env)
        self.assertNotIn("FOREMAN_REQUIRE_POSTGRES", config.env)
        self.assertIn("Do not report them as passed", config.prompt)
        self.assertTrue(config.prompt.startswith("Review it."))
        self.assertEqual((container.logins, container.released), ([], 0))

    def test_a_project_that_does_not_ask_gives_its_steps_none(self) -> None:
        container = FakeContainer(self.repo.parent / "pg-socket")
        runner = FakeRunner(lambda config: None)
        with unittest.mock.patch.dict(os.environ, {"FOREMAN_TEST_POSTGRES_URL": "postgresql://h/x"}):
            self.step_runner(runner, container).execute(
                role=load_roles(ROLES_DIR)["code_reviewer"], project=self.project(), task=self.task,
                workflow_step="review", prompt="p", session_id=None, carried_output=None, model="m",
            )
        self.assertNotIn("FOREMAN_TEST_POSTGRES_URL", runner.configs[0].env)
        self.assertNotIn("FOREMAN_REQUIRE_POSTGRES", runner.configs[0].env)
        self.assertEqual(container.logins, [])
        self.assertFalse(runner.configs[0].sandbox.allow_unix_sockets)

    def test_a_step_that_was_to_have_a_postgres_and_cannot_is_refused_not_run_without(self) -> None:
        from foreman.store.postgres_container import PostgresContainerError

        container = FakeContainer(self.repo.parent / "pg-socket", fails=PostgresContainerError("no docker"))
        runner = FakeRunner(lambda config: None)
        result = self.step_runner(runner, container).execute(
            role=load_roles(ROLES_DIR)["code_reviewer"], project=self.project(agent_test_postgres=True),
            task=self.task, workflow_step="review", prompt="p", session_id=None,
            carried_output=None, model="m",
        )
        self.assertEqual((result.outcome, result.failure_type), ("error", "preflight"))
        self.assertIn("no docker", result.detail)
        self.assertEqual(runner.configs, [], "the agent was never started")

    def test_no_docker_is_a_preflight_failure_even_when_releasing_says_so_again(self) -> None:
        """FOR-F66: ``release`` -> ``stop`` raised the same 'neither docker nor podman', which escaped as infrastructure."""

        from foreman.store.postgres_container import PostgresContainerError

        error = PostgresContainerError("neither docker nor podman")
        container = FakeContainer(self.repo.parent / "pg-socket", fails=error, release_fails=error)
        result = self.step_runner(FakeRunner(lambda config: None), container).execute(
            role=load_roles(ROLES_DIR)["code_reviewer"], project=self.project(agent_test_postgres=True),
            task=self.task, workflow_step="review", prompt="p", session_id=None,
            carried_output=None, model="m",
        )
        self.assertEqual((result.outcome, result.failure_type), ("error", "preflight"))
        self.assertIn("neither docker nor podman", result.detail)

    def test_a_login_that_could_not_be_made_still_removes_the_container(self) -> None:
        """FOR-F66: any error from ``create_login`` (a driver's too) leaves no container behind."""

        container = FakeContainer(
            self.repo.parent / "pg-socket", login_fails=RuntimeError("connection reset"),
            release_fails=RuntimeError("could not remove"),
        )
        runner = FakeRunner(lambda config: None)
        result = self.step_runner(runner, container).execute(
            role=load_roles(ROLES_DIR)["code_reviewer"], project=self.project(agent_test_postgres=True),
            task=self.task, workflow_step="review", prompt="p", session_id=None,
            carried_output=None, model="m",
        )
        self.assertEqual(container.released, 1)
        self.assertEqual(result.failure_type, "infrastructure")
        self.assertIn("connection reset", result.detail, "the release's own error does not replace it")
        self.assertEqual(runner.configs, [])

    def test_a_step_that_is_not_sandboxed_is_given_no_policy(self) -> None:
        runner = FakeRunner(lambda config: None)
        self.step_runner(runner).execute(
            role=load_role_text(role_text(), "r.toml"), project=self.project(), task=self.task,
            workflow_step="develop", prompt="p", session_id=None, carried_output=None, model="m",
        )
        self.assertIsNone(runner.configs[0].sandbox)

    def test_a_machine_that_cannot_sandbox_fails_the_step_with_the_reason(self) -> None:
        from foreman.runner import ClaudeCodeRunner

        runner = ClaudeCodeRunner(
            which=lambda name: None if name in ("bwrap", "socat") else f"/usr/bin/{name}",
            popen_factory=lambda *a, **k: self.fail("the step must never start without its sandbox"),
        )
        result = self.run_step(runner)

        self.assertEqual((result.outcome, result.status), ("error", "failed"))
        self.assertEqual(result.failure_type, "preflight")
        self.assertIn("bwrap and socat are not installed", result.detail)
        self.assertIn("never run without it", result.detail)

    def test_a_step_that_only_commits_in_the_sandbox_is_not_a_violation(self) -> None:
        def act(config) -> None:
            Path(config.working_dir, "b.txt").write_text("b")
            git(config.working_dir, "add", ".")
            git(config.working_dir, "commit", "-m", "scratch")

        before = self.head()
        result = self.run_step(FakeRunner(act))
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.head(), before)

    def test_a_sandbox_that_cannot_be_made_fails_the_step_with_the_reason(self) -> None:
        runner = FakeRunner(lambda config: None)
        result = self.run_step(runner, self.project(worktree_setup_command="exit 2"))

        self.assertEqual((result.outcome, result.status), ("error", "failed"))
        self.assertIn("sandbox for this step could not be made", result.detail)
        self.assertEqual(runner.configs, [])

    def test_a_role_that_runs_nothing_is_refused_bash_whatever_it_lists(self) -> None:
        role = load_role_text(
            role_text(agent='run_scope = "none"', tools='allowed = ["Read"]'), "r.toml"
        )
        bare = load_role_text(role_text(agent='run_scope = "none"'), "r.toml")
        for each in (role, bare):
            runner = FakeRunner(lambda config: None)
            self.step_runner(runner).execute(
                role=each, project=self.project(), task=self.task, workflow_step="x",
                prompt="p", session_id=None, carried_output=None, model="m",
            )
            for tool in ("Bash", "Monitor", "PowerShell"):
                self.assertIn(tool, runner.configs[0].disallowed_tools)
        branch = FakeRunner(lambda config: None)
        self.step_runner(branch).execute(
            role=load_role_text(role_text(), "r.toml"), project=self.project(), task=self.task,
            workflow_step="x", prompt="p", session_id=None, carried_output=None, model="m",
        )
        self.assertNotIn("Bash", branch.configs[0].disallowed_tools)

    def test_a_role_without_a_scope_runs_in_the_task_worktree(self) -> None:
        role = load_role_text(role_text(), "r.toml")
        seen: list[Path] = []
        runner = FakeRunner(lambda config: seen.append(config.working_dir))
        self.step_runner(runner).execute(
            role=role, project=self.project(), task=self.task, workflow_step="develop",
            prompt="p", session_id=None, carried_output=None, model="m",
        )
        self.assertEqual(seen, [self.repo])
        self.assertNotIn("GIT_CONFIG_PARAMETERS", runner.configs[0].env)


if __name__ == "__main__":
    unittest.main()
