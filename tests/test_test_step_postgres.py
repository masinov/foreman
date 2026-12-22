"""The test step of a project that gives its steps a Postgres has one too (FOR-F215)."""

from __future__ import annotations

from pathlib import Path

import pytest

from foreman.domain.models import Project, Task
from foreman.domain.settings import TEST_POSTGRES_URL_ENV
from foreman.engine.builtins import BuiltinExecutor
from foreman.store.postgres_container import PostgresContainerError
from resume_support import init_git_repo
from test_sandbox import FakeContainer

_PRINT = 'echo "url=$FOREMAN_TEST_POSTGRES_URL require=$FOREMAN_REQUIRE_POSTGRES"'


def _step(tmp_path: Path, container: FakeContainer, role: str = "_builtin:run_tests", *, command: str = _PRINT, **settings):
    repo = tmp_path / "repo"
    init_git_repo(repo)
    executor = BuiltinExecutor()
    executor.postgres_container_factory = lambda: container  # type: ignore[method-assign, assignment, return-value]
    executor.sweep_stale_postgres = lambda: 0  # type: ignore[method-assign]
    return executor.execute(
        role,
        project=Project(
            id="p", name="P", repo_path=str(repo), workflow_id="development",
            settings={"agent_test_postgres": True, "test_command": command, **settings},
        ),
        task=Task(id="t", sprint_id="s", project_id="p", title="t"),
        step_id="test",
        carried_output=None,
        working_dir=repo,
        command=command,
    )


def _printed(result) -> str:
    [ran] = [e for e in result.events if e.event_type in ("engine.test_run", "engine.command_run")]
    return ran.payload["stdout"]


@pytest.fixture(autouse=True)
def _engine_has_no_server(monkeypatch) -> None:
    monkeypatch.delenv(TEST_POSTGRES_URL_ENV, raising=False)
    monkeypatch.delenv("FOREMAN_REQUIRE_POSTGRES", raising=False)


def test_the_tests_run_against_a_container_of_their_own_that_goes_with_them(tmp_path: Path) -> None:
    container = FakeContainer(tmp_path)
    result = _step(tmp_path, container)
    assert result.outcome == "success"
    assert _printed(result) == f"url={container.logins[0].address} require=1"
    assert container.released == 1


def test_it_goes_when_the_tests_fail_too(tmp_path: Path) -> None:
    container = FakeContainer(tmp_path)
    assert _step(tmp_path, container, command="false").outcome == "failure"
    assert container.released == 1


def test_a_container_that_cannot_be_made_waits_for_a_person_and_runs_no_test(tmp_path: Path) -> None:
    container = FakeContainer(tmp_path, fails=PostgresContainerError("no docker"))
    result = _step(tmp_path, container)
    assert result.outcome == "blocked"
    assert "were not run" in result.detail and "no docker" in result.detail
    assert not result.events


def test_a_server_the_engine_was_started_with_is_used(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(TEST_POSTGRES_URL_ENV, "postgresql://operators@/own")
    container = FakeContainer(tmp_path)
    assert _printed(_step(tmp_path, container)) == "url=postgresql://operators@/own require="
    assert container.logins == []


def test_a_project_that_does_not_ask_and_a_command_step_have_none(tmp_path: Path) -> None:
    container = FakeContainer(tmp_path)
    assert _printed(_step(tmp_path / "a", container, agent_test_postgres=False)) == "url= require="
    assert _printed(_step(tmp_path / "b", container, "_builtin:command")) == "url= require="
    assert container.logins == []
