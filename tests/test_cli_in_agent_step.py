"""The command line inside an agent's step refuses a person's commands, from any directory (FOR-F155)."""

from __future__ import annotations

import os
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
from foreman.manager.agent import manager_process_env
from foreman.runner.env import agent_environment
from foreman.store import ForemanStore
from foreman.store.addresses import is_same_database, on_same_server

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


def test_the_steps_own_database_is_open_to_it(live: str, make_database, monkeypatch, capsys) -> None:
    own = make_database()
    monkeypatch.setenv(AGENT_STEP_ENV, "1")
    monkeypatch.setenv("FOREMAN_TEST_POSTGRES_URL", own)
    assert main(["projects", "--db", own]) == 0
    # Not the configured one, when none is named.
    capsys.readouterr()
    assert main(["projects"]) == 1
    assert REFUSED in capsys.readouterr().err


def test_a_review_that_cannot_read_the_configuration_still_opens_its_copy(
    live: str, make_database, tmp_path: Path, monkeypatch, capsys
) -> None:
    own = make_database()
    (tmp_path / "config" / "foreman" / "database.toml").write_text("")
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
    ("address", "same_server", "same_database"),
    [
        ("postgresql://b:y@h/one", True, True),
        ("postgresql://b:y@h:5432/one", True, True),
        ("postgresql://b:y@h/two", True, False),
        ("postgresql://b:y@h:6000/one", False, False),
        ("postgresql://b:y@h,live/one", False, False),
        ("postgresql://b:y@h/one?hostaddr=10.0.0.1", False, False),
        ("postgresql://b:y@h/one?host=/run/live", False, False),
        ("postgresql://b:y@h/one?service=live", False, False),
        ("postgresql:///one", False, False),
        ("host=h dbname=one", False, False),
        ("", False, False),
    ],
)
def test_which_server_an_address_names(address: str, same_server: bool, same_database: bool) -> None:
    own = "postgresql://a:x@h/one"
    assert on_same_server(address, own) is same_server
    assert is_same_database(address, own) is same_database


def test_the_suite_itself_runs_unmarked() -> None:
    assert AGENT_STEP_ENV not in os.environ
