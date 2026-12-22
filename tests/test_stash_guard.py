"""An agent's step cannot take another task's work through git's stash (FOR-321, FOR-F65).

Git keeps one stash for a repository and every task works in a worktree of the
same one. These tests start each runner on a real worktree, take the
environment it gives its agent, and run git commands in it as the agent would.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from foreman.runner import AgentRunConfig, PreflightError
from foreman.runner import env as runner_env
from foreman.runner.agy import AgyRunner
from foreman.runner.claude_code import ClaudeCodeRunner
from foreman.runner.codex import CodexRunner

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the agent's shell here is a POSIX one")

RUNNERS = {"claude_code": ClaudeCodeRunner, "codex": CodexRunner, "agy": AgyRunner}


class _Started(BaseException):
    """Raised in place of starting the agent: its environment is all these tests need."""


def environment_of_a_step(tree: Path, backend: str = "claude_code", **env: str) -> dict[str, str]:
    """What the runner of ``backend`` starts its agent with, in ``tree``."""

    given: dict[str, str] = {}

    def start(command, **kwargs):
        given.update(kwargs["env"])
        raise _Started

    runner = RUNNERS[backend](popen_factory=start, which=lambda name: f"/usr/bin/{name}")
    config = AgentRunConfig(
        backend=backend, model=None, prompt="p", working_dir=tree, session_id=None,
        permission_mode="bypassPermissions", env=env,
    )
    with pytest.raises(_Started):
        list(runner.run(config))
    return given


def sh(tree: Path, command: str, env: dict[str, str], *shell: str) -> subprocess.CompletedProcess[str]:
    identity = {k: v for k, v in os.environ.items() if k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}
    return subprocess.run(
        [*(shell or ("bash", "-c")), command], cwd=tree, env={**identity, **env},
        capture_output=True, text=True, check=False, timeout=60,
    )


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=path, capture_output=True, text=True, check=True
    ).stdout.strip()


def new_repository(path: Path) -> Path:
    path.mkdir()
    git(path, "init", "--quiet")
    (path / "f.txt").write_text("base\n")
    git(path, "add", "f.txt")
    git(path, "commit", "--quiet", "-m", "base")
    return path


@pytest.fixture
def trees(tmp_path: Path) -> tuple[Path, Path, Path]:
    """The operator's checkout and the worktrees of two tasks."""

    repo = new_repository(tmp_path / "repo")
    for name in ("task-a", "task-b"):
        git(repo, "worktree", "add", "--quiet", "-b", name, str(tmp_path / name))
    return repo, tmp_path / "task-a", tmp_path / "task-b"


@pytest.mark.parametrize("backend", sorted(RUNNERS))
def test_two_tasks_that_stash_at_once_keep_their_own_work(trees, backend: str) -> None:
    _, a, b = trees
    in_a, in_b = environment_of_a_step(a, backend), environment_of_a_step(b, backend)
    (a / "f.txt").write_text("the work of a\n")
    (b / "f.txt").write_text("the work of b\n")

    sh(a, "git stash", in_a)
    sh(b, "git stash", in_b)
    sh(a, "git stash pop", in_a)
    sh(b, "git stash pop", in_b)

    assert (a / "f.txt").read_text() == "the work of a\n"
    assert (b / "f.txt").read_text() == "the work of b\n"


@pytest.mark.parametrize(
    "command",
    [
        "git stash", "git stash -u", "git stash push -m x", "git stash save x", "git stash pop",
        "git stash apply", "git stash drop", "git stash clear", "git stash branch new",
        "git -c core.pager=cat stash pop", "git --no-pager stash pop", 'git -C "$PWD" stash pop',
        "cd sub && git -C .. stash pop", "cd ../repo && git stash pop",
    ],
)
def test_a_stash_that_writes_is_refused_and_nothing_changes(trees, command: str) -> None:
    repo, a, _ = trees
    (a / "sub").mkdir()
    # The operator's own entry, which no agent may take.
    (repo / "f.txt").write_text("the operator's\n")
    git(repo, "stash")
    before = git(repo, "stash", "list")
    (a / "f.txt").write_text("the work of a\n")

    done = sh(a, command, environment_of_a_step(a))

    assert done.returncode == 1
    assert "git stash` is refused" in done.stderr and "git commit -m wip" in done.stderr
    assert (a / "f.txt").read_text() == "the work of a\n"
    assert (repo / "f.txt").read_text() == "base\n"
    assert git(repo, "stash", "list") == before


def test_the_way_the_refusal_names_sets_work_aside_and_brings_it_back(trees) -> None:
    _, a, _ = trees
    env = environment_of_a_step(a)
    (a / "f.txt").write_text("the work of a\n")
    (a / "new.txt").write_text("new\n")

    aside = sh(a, "git add -A && git commit -qm wip && git checkout -q --detach HEAD~1 && cat f.txt; ls", env)
    back = sh(a, "git checkout -q task-a && git reset -q HEAD~1 && git status --porcelain", env)

    assert aside.stdout.split() == ["base", "f.txt"]
    assert back.stdout == " M f.txt\n?? new.txt\n"


def test_reading_the_stash_and_every_other_command_reach_git(trees) -> None:
    repo, a, _ = trees
    (repo / "f.txt").write_text("the operator's\n")
    git(repo, "stash")
    env = environment_of_a_step(a)

    assert "WIP on" in sh(a, "git stash list", env).stdout
    assert "the operator's" in sh(a, "git stash show -p", env).stdout
    quoted = sh(a, "git commit -q --allow-empty -m 'stash  \"two\" * words' && git log -1 --format=%s", env)
    assert quoted.stdout == 'stash  "two" * words\n'
    assert sh(a, "printf 'in' | git hash-object --stdin", env).stdout == sh(
        a, "printf 'in' | /usr/bin/env -u FOREMAN_STASH_GUARD git hash-object --stdin", env
    ).stdout != ""
    assert sh(a, "git no-such-command", env).returncode == 1


def test_another_repositorys_stash_works(trees, tmp_path: Path) -> None:
    """A project's tests may make repositories of their own and stash in them."""

    _, a, _ = trees
    other = new_repository(tmp_path / "other")
    git(other, "worktree", "add", "--quiet", "-b", "side", str(tmp_path / "side"))
    (tmp_path / "side" / "f.txt").write_text("changed\n")

    done = sh(a, f"git -C '{tmp_path}/side' stash && cd '{tmp_path}/side' && git stash pop", environment_of_a_step(a))

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "side" / "f.txt").read_text() == "changed\n"


def test_a_shell_whose_profile_sets_the_path_anew_still_finds_the_guard(trees, tmp_path: Path) -> None:
    _, a, _ = trees
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bash_profile").write_text("PATH=/usr/local/bin:/usr/bin:/bin\n")
    env = {**environment_of_a_step(a), "HOME": str(home)}

    assert sh(a, "git stash pop", env, "bash", "-lc").returncode == 1
    assert "is refused" in sh(a, "git stash pop", env, "bash", "-lc").stderr


def test_one_copy_of_the_guard_under_another_does_not_call_it_for_ever(trees, tmp_path: Path) -> None:
    """An agent working on Foreman has the engine's copy and its own tree's on the path."""

    _, a, _ = trees
    env = environment_of_a_step(a)
    copy = tmp_path / "elsewhere" / "data" / "agent-bin"
    copy.mkdir(parents=True)
    (copy / "git").write_text((runner_env.AGENT_BIN / "git").read_text())
    (copy / "git").chmod(0o755)
    env["PATH"] = os.pathsep.join([str(runner_env.AGENT_BIN), str(copy), env["PATH"]])

    assert sh(a, "git rev-parse --abbrev-ref HEAD", env).stdout == "task-a\n"


def test_a_clone_of_its_own_is_left_alone(trees, tmp_path: Path) -> None:
    """A sandboxed step's copy shares its stash with nobody."""

    repo, _, _ = trees
    git(tmp_path, "clone", "--quiet", "--shared", str(repo), "copy")

    env = environment_of_a_step(tmp_path / "copy")

    assert not {"FOREMAN_STASH_GUARD", "BASH_ENV"} & set(env)
    assert str(runner_env.AGENT_BIN) not in env["PATH"]


def test_a_roles_own_bash_env_wins(trees) -> None:
    _, a, _ = trees

    env = environment_of_a_step(a, BASH_ENV="/its/own")

    assert env["BASH_ENV"] == "/its/own"
    assert env["PATH"].split(os.pathsep)[0] == str(runner_env.AGENT_BIN)


def test_a_guard_that_cannot_run_stops_the_step(trees, tmp_path: Path, monkeypatch) -> None:
    """A shell passes over a program it cannot execute and would find the real git."""

    _, a, _ = trees
    monkeypatch.setattr(runner_env, "AGENT_BIN", tmp_path / "nowhere")

    with pytest.raises(PreflightError, match="cannot be run"):
        runner_env.agent_environment({}, working_dir=a)


@pytest.mark.parametrize("role", ["developer", "planner"])
def test_the_roles_that_write_are_told_not_to_stash(role: str) -> None:
    text = (runner_env.AGENT_BIN.parent / "roles" / f"{role}.toml").read_text()

    assert "Never use `git stash`" in text
