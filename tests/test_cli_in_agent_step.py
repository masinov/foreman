"""The command line inside an agent's step, the test step and a worktree's setup command refuses a person's commands, from any directory
(FOR-F155, FOR-F253, FOR-F254, FOR-F317)."""

from __future__ import annotations

import os
import shlex
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from foreman.cli import main
from foreman.cli.agent_step import AGENT_STEP_COMMANDS
from foreman.domain.childenv import AGENT_STEP_ENV
from foreman.domain.credentials import Credentials, write_credentials
from foreman.domain.database_config import DatabaseConfig, write_config
from foreman.domain.models import Project, Sprint, Task
from foreman.engine.builtins import BuiltinExecutor
from foreman.manager.agent import manager_process_env
from foreman.repo.worktrees import WorktreeError, WorktreeManager
from foreman.runner.env import agent_environment
from foreman.store import ForemanStore
from foreman.store.addresses import address_for_database, may_be_on_same_server, on_same_server

REFUSED = "inside an agent's step"
ROOT = Path(__file__).resolve().parent.parent
OTHER_SERVER = "postgresql://step:pw@127.0.0.1:1/postgres"


@pytest.fixture
def live(database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The database `foreman db setup` configured, with one task a person would close."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("FOREMAN_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)
    with ForemanStore(database) as store:
        store.save_project(
            Project(id="alpha", name="Alpha", repo_path=str(tmp_path), workflow_id="development")
        )
        store.save_sprint(Sprint(id="s1", project_id="alpha", title="A sprint"))
        store.save_task(Task(id="t1", sprint_id="s1", project_id="alpha", title="A task"))
    write_config(DatabaseConfig(kind="existing", address=database))
    return database


def _status(address: str) -> str:
    with ForemanStore(address) as store:
        return store.get_task("t1").status


def _block(address: str | None = None) -> list[str]:
    command = ["task", "block", "t1", "--reason", "an agent said so"]
    return [*command, "--db", address] if address else command


def test_a_command_an_agent_starts_outside_its_worktree_is_refused(live: str, tmp_path: Path) -> None:
    """The finding: `cd /tmp && foreman ...`, with the environment an agent's process really has."""

    environment = {**agent_environment(), "PYTHONPATH": str(ROOT)}
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    done = subprocess.run(
        [sys.executable, "-m", "foreman", *_block()],
        cwd=outside, env=environment, capture_output=True, text=True, check=False,
    )
    assert _status(live) == "todo"
    assert done.returncode == 1
    assert REFUSED in done.stderr


def test_a_person_in_the_same_directory_is_not_refused(live: str, capsys) -> None:
    assert main(_block()) == 0
    assert _status(live) == "blocked"


@pytest.mark.parametrize("by", ["--db", "FOREMAN_DATABASE_URL", "FOREMAN_DB"])
def test_naming_the_database_does_not_get_past_it(live: str, by: str, monkeypatch, capsys) -> None:
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", OTHER_SERVER)
    if by != "--db":
        monkeypatch.setenv(by, live)
    assert main(_block(live if by == "--db" else None)) == 1
    assert REFUSED in capsys.readouterr().err
    assert _status(live) == "todo"


def test_the_configured_database_is_refused_even_on_the_steps_test_server(live: str, monkeypatch, capsys) -> None:
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", live)
    assert main(_block(live)) == 1
    assert _status(live) == "todo"


def test_another_database_of_the_configured_server_is_refused_too(live: str, monkeypatch, capsys) -> None:
    """FOR-F254: the step names Foreman's own server as its test server, and another database there."""

    write_config(DatabaseConfig(kind="existing", address=address_for_database(live, "foreman")))
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", live)
    assert main(_block(live)) == 1
    assert REFUSED in capsys.readouterr().err
    assert _status(live) == "todo"


@pytest.mark.parametrize("text", ["", "address = "])
def test_a_configuration_that_cannot_be_read_refuses_every_database(
    live: str, text: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    """FOR-F254: with no telling which server is Foreman's own, none is taken for the step's."""

    (tmp_path / "config" / "foreman" / "database.toml").write_text(text)
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", live)
    assert main(_block(live)) == 1
    assert REFUSED in capsys.readouterr().err
    assert _status(live) == "todo"


def test_the_steps_own_database_is_open_to_it(live: str, make_database, monkeypatch, capsys) -> None:
    own = make_database()
    write_config(DatabaseConfig(kind="existing", address=OTHER_SERVER))
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", own)
    assert main(["projects", "--db", own]) == 0
    # Not the configured one, when none is named.
    capsys.readouterr()
    assert main(["projects"]) == 1
    assert REFUSED in capsys.readouterr().err


def test_a_review_whose_sandbox_hides_the_configuration_still_opens_its_copy(
    live: str, make_database, tmp_path: Path, monkeypatch, capsys
) -> None:
    """The sandbox closes the operator's whole home directory: the file is not there."""

    own = make_database()
    (tmp_path / "config" / "foreman" / "database.toml").unlink()
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", own)
    assert main(["projects", "--db", own]) == 0


@pytest.mark.parametrize(
    "command",
    [
        "approve t1", "deny t1", "task done t1 --reason x", "waive-merge t1 --project alpha --type docs_only_impl_task --reason x", "task unblock t1",
        "backlog list alpha", "whoami", "logout", "login", "db setup --existing", "db start",
        "gateway remove-key anthropic", "worker stop", "service install alpha --print",
    ],
)
def test_no_other_command_runs_with_a_persons_sign_in_or_on_the_machine(
    command: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("FOREMAN_TOKEN", "fmp_token")
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.chdir(tmp_path)
    write_credentials(Credentials(server="http://127.0.0.1:1", token="t", login="ada"))
    assert main(command.split()) == 1
    assert REFUSED in capsys.readouterr().err


def test_installing_a_service_is_refused_with_the_steps_own_database_too(monkeypatch, capsys) -> None:
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", OTHER_SERVER)
    assert main(["service", "install", "alpha", "--print", "--db", OTHER_SERVER]) == 1
    assert REFUSED in capsys.readouterr().err


def test_what_a_step_needs_still_runs(monkeypatch, capsys) -> None:
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.delenv("FOREMAN_HOLD_URL", raising=False)
    assert main(["roles"]) == 0
    assert main(["workflows"]) == 0
    main(["resource", "hold", "gpu", "--", "true"])
    assert REFUSED not in capsys.readouterr().err
    assert AGENT_STEP_COMMANDS == {"resource hold", "roles", "workflows"}


def test_every_agent_is_marked_and_a_role_cannot_unmark_it() -> None:
    assert agent_environment(host={"PATH": "/bin"})[AGENT_STEP_ENV] == "1"
    assert agent_environment({AGENT_STEP_ENV: ""}, host={})[AGENT_STEP_ENV] == "1"


def test_a_manager_session_keeps_its_own_mark() -> None:
    environment = manager_process_env({"FOREMAN_MANAGER_SESSION": "p"})
    assert AGENT_STEP_ENV not in environment
    assert environment["FOREMAN_MANAGER_SESSION"] == "p"


@pytest.mark.parametrize(
    ("address", "same_server"),
    [
        ("postgresql://b:y@h/one", True),
        ("postgresql://b:y@h:5432/one", True),
        ("postgresql://b:y@h/two", True),
        ("postgresql://b:y@h:6000/one", False),
        ("postgresql://b:y@h,live/one", False),
        ("postgresql://b:y@h/one?hostaddr=10.0.0.1", False),
        ("postgresql://b:y@h/one?host=/run/live", False),
        ("postgresql://b:y@h/one?service=live", False),
        ("postgresql:///one", False),
        ("host=h dbname=one", False),
        ("", False),
    ],
)
def test_which_server_an_address_names(address: str, same_server: bool) -> None:
    assert on_same_server(address, "postgresql://a:x@h/one") is same_server


@pytest.mark.parametrize(
    ("address", "other", "may_be"),
    [
        ("postgresql://b:y@h/two", "postgresql://a:x@H.:5432/one", True),
        ("postgresql://b:y@h:6000/one", "postgresql://a:x@h/one", False),
        ("postgresql://b:y@other/one", "postgresql://a:x@h/one", False),
        # One server in several spellings.
        ("postgresql://127.0.0.1/two", "postgresql://localhost/one", True),
        ("postgresql://[::1]/two", "postgresql://localhost/one", True),
        ("postgresql://h/two?hostaddr=127.0.0.1", "postgresql://localhost/one", True),
        ("postgresql:///two?host=/var/run/postgresql", "postgresql://localhost/one", True),
        ("postgresql://localhost/two", "postgresql:///one", True),
        ("postgresql://localhost:6000/two", "postgresql:///one", False),
        ("postgresql:///two?host=/state/s/../live", "postgresql:///one?host=/state/live/", True),
        ("postgresql:///two?host=/state/step", "postgresql:///one?host=/state/live", False),
        # A step's own container beside a server on the machine's loopback.
        ("postgresql:///two?host=/state/step", "postgresql://localhost/one", False),
        # Any of several.
        ("postgresql://spare,live/two", "postgresql://live/one", True),
        ("postgresql://spare:1,live:2/two", "postgresql://live:1/one", False),
        # A host and its hostaddr are both places (FOR-F319).
        ("postgresql://live/two?hostaddr=10.0.0.1", "postgresql://live/one", True),
        ("postgresql://spare/two?hostaddr=10.0.0.1", "postgresql://10.0.0.1/one", True),
        ("postgresql://spare/two?hostaddr=10.0.0.1", "postgresql://live/one?hostaddr=10.0.0.1", True),
        ("postgresql://live/two?hostaddr=10.0.0.1", "postgresql://live/one?hostaddr=10.0.0.2", True),
        ("postgresql://spare/two?hostaddr=10.0.0.1", "postgresql://live/one?hostaddr=10.0.0.2", False),
        ("postgresql://live:6000/two?hostaddr=10.0.0.1", "postgresql://live/one", False),
        # A hostaddr alone does not make the address this machine's.
        ("postgresql:///two?hostaddr=10.0.0.1", "postgresql://localhost/one", False),
        # Several hosts, each with its own hostaddr and port.
        ("postgresql://spare,live/two?hostaddr=10.0.0.1,10.0.0.2", "postgresql://live/one", True),
        ("postgresql://spare,live/two?hostaddr=10.0.0.1,10.0.0.2", "postgresql://10.0.0.2/one", True),
        ("postgresql://spare:1,live:2/two?hostaddr=10.0.0.1,10.0.0.2", "postgresql://live:2/one", True),
        ("postgresql://spare:1,live:2/two?hostaddr=10.0.0.1,10.0.0.2", "postgresql://live:1/one", False),
        ("postgresql://spare,live/two?hostaddr=10.0.0.1,", "postgresql://live/one", True),
        ("postgresql://spare,live/two?hostaddr=10.0.0.1,", "postgresql://localhost/one", False),
        ("postgresql:///two?hostaddr=10.0.0.1,10.0.0.2", "postgresql://10.0.0.2/one", True),
        ("postgresql://spare,live/two?port=6000", "postgresql://live:6000/one", True),
        # Lists that do not pair up: no telling.
        ("postgresql://spare,other/two?hostaddr=10.0.0.1", "postgresql://live/one", True),
        ("postgresql://spare,other/two?port=1,2,3", "postgresql://live/one", True),
        # One port in two spellings.
        ("postgresql://live:05432/two", "postgresql://live/one", True),
        # No telling.
        ("postgresql:///two?service=live", "postgresql://h/one", True),
        ("postgresql://h/one", "postgresql:///one?service=live", True),
        ("host=h dbname=one", "postgresql://h/one", True),
    ],
)
def test_two_addresses_that_may_name_one_server(address: str, other: str, may_be: bool) -> None:
    assert may_be_on_same_server(address, other) is may_be
    assert may_be_on_same_server(other, address) is may_be


# --- The test step runs code an agent wrote (FOR-F253) ---


def _run_builtin(role: str, live: str, tmp_path: Path, command: str):
    """The built-in step with a real command, in a tree beside (not under) ``.foreman/``."""

    tree = tmp_path / "tree"
    tree.mkdir()
    with ForemanStore(live) as store:
        project = store.get_project("alpha")
        project.settings["test_command"] = command
        return BuiltinExecutor().execute(
            role,
            project=project,
            task=store.get_task("t1"),
            step_id="check",
            carried_output=None,
            store=store,
            working_dir=tree,
            command=command if role == "_builtin:command" else None,
        )


def _foreman_line(outside: Path) -> str:
    line = shlex.join([sys.executable, "-m", "foreman", *_block()])
    return f"cd {shlex.quote(str(outside))} && PYTHONPATH={shlex.quote(str(ROOT))} {line}"


def test_a_test_that_gives_a_persons_command_is_refused(live: str, tmp_path: Path) -> None:
    result = _run_builtin("_builtin:run_tests", live, tmp_path, _foreman_line(tmp_path))
    assert _status(live) == "todo"
    assert result.outcome == "failure"
    assert REFUSED in result.detail


def test_a_workflows_command_step_may_run_foreman(live: str, tmp_path: Path) -> None:
    result = _run_builtin("_builtin:command", live, tmp_path, _foreman_line(tmp_path))
    assert result.outcome == "success", result.detail
    assert _status(live) == "blocked"


# --- A worktree's setup command runs the branch's code too (FOR-F317, FOR-F318) ---


def _prepare_a_tree(tmp_path: Path, command: str = "", hook: str = "") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q"], ["checkout", "-q", "-b", "main"],
        ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    if hook:
        hooks = repo / ".hooks"
        hooks.mkdir()
        (hooks / "post-checkout").write_text(f"#!/bin/sh\n{hook}\n", encoding="utf-8")
        (hooks / "post-checkout").chmod(0o755)
        for args in (
            ["add", "."], ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "hook"],
            ["config", "core.hooksPath", ".hooks"],
        ):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    project = Project(
        id="alpha", name="Alpha", repo_path=str(repo), workflow_id="development",
        default_branch="main", settings={"worktree_setup_command": command},
    )
    task = Task(id="t1", sprint_id="s1", project_id="alpha", title="A task", branch_name="feat/t1")
    return WorktreeManager(project).ensure(task)


def test_a_setup_command_that_gives_a_persons_command_does_not_open_the_configured_database(
    live: str, tmp_path: Path
) -> None:
    with pytest.raises(WorktreeError, match=REFUSED):
        _prepare_a_tree(tmp_path, _foreman_line(tmp_path))
    assert _status(live) == "todo"


def test_a_setup_command_does_not_act_with_a_sign_in_file(tmp_path: Path, monkeypatch) -> None:
    """A signed-in command calls the server: this one is refused before a connection is made."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("FOREMAN_TOKEN", raising=False)
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.2)
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        write_credentials(Credentials(server=address, token="t", login="ada"))
        with pytest.raises(WorktreeError, match=REFUSED):
            _prepare_a_tree(tmp_path, _foreman_line(tmp_path))
        with pytest.raises(TimeoutError):
            server.accept()


def test_a_branchs_git_hook_that_gives_a_persons_command_is_refused(live: str, tmp_path: Path) -> None:
    """FOR-F348: git starts the hook, from a tracked folder, as the task's tree is created."""

    said = tmp_path / "said.txt"
    _prepare_a_tree(tmp_path, hook=f"({_foreman_line(tmp_path)}) > {shlex.quote(str(said))} 2>&1 || true")
    assert _status(live) == "todo"
    assert REFUSED in said.read_text(encoding="utf-8")


def test_the_suite_itself_runs_unmarked() -> None:
    assert AGENT_STEP_ENV not in os.environ
