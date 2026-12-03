"""The Postgres container an agent's steps test against (the owner's decision, 2026-12-03).

These start a real container, so they run where a container runtime and the
image are present (a developer's machine) and are skipped otherwise: never in CI,
whose Postgres is a service of its own. The review sandbox case also needs
``bwrap``. Each uses a container and a state directory of its own, never the
operator's.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid

import pytest

from foreman.store.postgres_container import (
    IMAGE,
    PostgresContainer,
    PostgresContainerError,
    container_runtime,
    default_state_dir,
)


def _runtime_with_the_image() -> str | None:
    if os.environ.get("CI"):
        return None
    try:
        runtime = container_runtime()
    except PostgresContainerError:
        return None
    found = subprocess.run(
        [runtime, "image", "inspect", IMAGE], capture_output=True, stdin=subprocess.DEVNULL
    )
    return runtime if found.returncode == 0 else None


RUNTIME = _runtime_with_the_image()
needs_a_container = pytest.mark.skipif(
    RUNTIME is None, reason=f"no container runtime with the image {IMAGE} (never in CI)"
)


@pytest.fixture(scope="module")
def container(tmp_path_factory):
    state = tmp_path_factory.mktemp("pg-state")
    made = PostgresContainer(
        state_dir=state, name=f"foreman-test-postgres-{uuid.uuid4().hex[:8]}", runtime=RUNTIME
    )
    made.ensure_running()
    yield made
    made.stop(forget_socket=True)


def test_the_state_directory_is_the_operators_own_and_the_runtime_is_found(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert default_state_dir() == tmp_path / "foreman" / "postgres"
    assert container_runtime(lambda name: "/usr/bin/podman" if name == "podman" else None) == "podman"
    assert container_runtime(lambda name: f"/usr/bin/{name}") == "docker"
    with pytest.raises(PostgresContainerError, match="neither docker nor podman"):
        container_runtime(lambda name: None)


def test_the_address_is_a_unix_socket_and_the_superusers_has_no_password(tmp_path) -> None:
    pg = PostgresContainer(state_dir=tmp_path / "state", runtime="docker")
    assert pg.admin_address == f"postgresql://postgres@/postgres?host={tmp_path}/state/socket"
    login = pg.address_of("someone", "mine", "p@ss/word")
    assert login.startswith("postgresql://someone:p%40ss%2Fword@/mine?host=")


@needs_a_container
def test_it_is_started_once_and_found_running_after(container: PostgresContainer) -> None:
    import psycopg

    assert container._state() == "running"
    container.ensure_running()
    with psycopg.connect(container.admin_address) as connection:
        row = connection.execute(
            "SELECT datcollate, datctype FROM pg_database WHERE datname = 'postgres'"
        ).fetchone()
    assert tuple(row) == ("C", "C"), "byte-order collation, as the store requires"
    assert not (container.state_dir.stat().st_mode & 0o077), "only the operator reaches the socket"


@needs_a_container
def test_it_has_no_network_listener(container: PostgresContainer) -> None:
    ports = subprocess.run(
        [container.runtime, "port", container.name], capture_output=True, text=True,
        stdin=subprocess.DEVNULL,
    )
    assert ports.stdout.strip() == ""
    listening = subprocess.run(
        [container.runtime, "exec", container.name, "sh", "-c", "netstat -ltn 2>/dev/null | grep -c LISTEN"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    assert listening.stdout.strip() in ("0", "")


@needs_a_container
def test_a_login_makes_databases_and_a_database_refuses_every_other_role(container: PostgresContainer) -> None:
    import psycopg

    step = container.create_login("a step", create_databases=True)
    copy = container.create_database("a copy")
    try:
        # The step's role does what the Postgres cases do: a database of its own from template0.
        with psycopg.connect(step.address, autocommit=True) as connection:
            connection.execute(
                "CREATE DATABASE made_by_step TEMPLATE template0 ENCODING 'UTF8' "
                "LC_COLLATE 'C' LC_CTYPE 'C'"
            )
        # It reaches nothing else: the copy refuses it, and a role without its password.
        with pytest.raises(psycopg.OperationalError, match="CONNECT"):
            psycopg.connect(step.address.replace("/postgres?", f"/{copy.database}?"))
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(copy.address.split(":")[0] + f"://{copy.role}@/{copy.database}?host={container.socket_dir}")
        with psycopg.connect(copy.address) as connection:
            assert connection.execute("SELECT current_user").fetchone()[0] == copy.role
    finally:
        container.drop(step)
        container.drop(copy)
    with psycopg.connect(container.admin_address) as connection:
        left = connection.execute(
            "SELECT count(*) FROM pg_database WHERE datname IN ('made_by_step', %s)", (copy.database,)
        ).fetchone()[0]
        roles = connection.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname IN (%s, %s)", (step.role, copy.role)
        ).fetchone()[0]
    assert (left, roles) == (0, 0), "dropping a login takes its databases and the role"


@needs_a_container
def test_a_stopped_container_is_started_again(container: PostgresContainer) -> None:
    subprocess.run([container.runtime, "stop", container.name], capture_output=True, stdin=subprocess.DEVNULL)
    assert container._state() == "stopped"
    container.ensure_running()
    assert container._state() == "running"


@needs_a_container
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="no bwrap (never in CI)")
def test_a_process_with_no_network_of_its_own_reaches_the_postgres_through_the_address_a_step_is_given(
    container: PostgresContainer, tmp_path
) -> None:
    """A review's commands run under ``bwrap --unshare-net``: 127.0.0.1 is their own loopback.

    The step's address is a unix socket in a directory they can read, so they connect.
    """

    from foreman.data import ROLES_DIR
    from foreman.definitions.roles import load_roles
    from foreman.domain.models import Project, Task
    from foreman.engine.agent_step import AgentStepRunner
    from foreman.runner.base import AgentEvent
    from test_sandbox import git

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "checkout", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "T")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init")
    git(repo, "branch", "feat/x")
    outcome: dict[str, object] = {}
    probe = (
        "import os, psycopg\n"
        "with psycopg.connect(os.environ['FOREMAN_TEST_POSTGRES_URL'], autocommit=True) as c:\n"
        "    c.execute(\"CREATE DATABASE from_the_sandbox TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'\")\n"
        "    print(c.execute('SELECT 42').fetchone()[0])\n"
    )

    class Runner:
        def run(self, config):
            yield AgentEvent("agent.session", {"session_id": "s"})
            # What the sandbox does to a command: no network, the filesystem read-only.
            tcp = subprocess.run(
                ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                 "--unshare-user", "--unshare-net", sys.executable, "-c",
                 "import psycopg; psycopg.connect('postgresql://postgres@127.0.0.1:5432/postgres', connect_timeout=2)"],
                capture_output=True, text=True, env={**os.environ, **config.env}, stdin=subprocess.DEVNULL,
            )
            outcome["tcp_returncode"] = tcp.returncode
            socket = subprocess.run(
                ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                 "--unshare-user", "--unshare-net", sys.executable, "-c", probe],
                capture_output=True, text=True, env={**os.environ, **config.env}, stdin=subprocess.DEVNULL,
            )
            outcome["socket"] = (socket.returncode, socket.stdout.strip(), socket.stderr.strip()[-200:])
            yield AgentEvent("agent.completed", {"cost_usd": 0.0, "message": "APPROVE"})

    step = AgentStepRunner(
        agent_executor=None, agent_runners={"claude_code": Runner()}, leases=None, records=None,
        runner_sleep=None, utc_now=lambda: None, heartbeat_seconds=0, poll_commands=lambda _id: None,
    )
    step.postgres_container_factory = lambda: container
    project = Project(
        id="p", name="P", repo_path=str(repo), workflow_id="development", default_branch="main",
        settings={"agent_test_postgres": True},
    )
    task = Task(id="t1", sprint_id="s", project_id="p", title="T", task_key="T-1", branch_name="feat/x")
    step.execute(
        role=load_roles(ROLES_DIR)["code_reviewer"], project=project, task=task,
        workflow_step="review", prompt="p", session_id=None, carried_output=None, model="m",
    )
    assert outcome["tcp_returncode"] != 0, "127.0.0.1 is the sandbox's own loopback: nothing listens"
    assert outcome["socket"] == (0, "42", ""), outcome["socket"]
    import psycopg

    with psycopg.connect(container.admin_address) as connection:
        left = connection.execute(
            "SELECT count(*) FROM pg_database WHERE datname = 'from_the_sandbox'"
        ).fetchone()[0]
    assert left == 0, "the step's login, and the databases it made, went with the step"
