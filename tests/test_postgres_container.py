"""The Postgres container an agent's steps test against (the owner's decision, 2026-12-03).

These start real containers, so they run where a container runtime and the image
are present (a developer's machine) and are skipped otherwise. In CI (``CI`` set)
they are never skipped: the workflow pulls the image, and a runner without a runtime
fails them rather than hiding them (FOR-F90). The sandbox case also needs ``bwrap``. Each uses
a state directory of its own, never the operator's.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from foreman.store.postgres_container import (
    IMAGE,
    PostgresContainer,
    PostgresContainerError,
    container_name_for,
    container_runtime,
    default_state_dir,
    sweep_stale,
)


def _runtime_with_the_image() -> str | None:
    try:
        runtime = container_runtime()
    except PostgresContainerError:
        return None
    found = subprocess.run(
        [runtime, "image", "inspect", IMAGE], capture_output=True, stdin=subprocess.DEVNULL
    )
    return runtime if found.returncode == 0 else None


RUNTIME = _runtime_with_the_image()
IN_CI = bool(os.environ.get("CI"))
needs_a_container = pytest.mark.skipif(
    RUNTIME is None and not IN_CI, reason=f"no container runtime with the image {IMAGE}"
)


@pytest.fixture
def base():
    """A short directory: a socket's path is limited to 107 bytes, which pytest's own exceed."""

    short = Path(tempfile.mkdtemp(prefix="fs-"))
    yield short
    shutil.rmtree(short, ignore_errors=True)


@pytest.fixture
def private(base):
    made = PostgresContainer.private(base=base, runtime=RUNTIME)
    made.ensure_running()
    yield made
    made.release()


def test_the_state_directory_is_the_operators_own_and_the_runtime_is_found(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert default_state_dir() == tmp_path / "foreman" / "postgres"
    assert container_runtime(lambda name: "/usr/bin/podman" if name == "podman" else None) == "podman"
    assert container_runtime(lambda name: f"/usr/bin/{name}") == "docker"
    with pytest.raises(PostgresContainerError, match="neither docker nor podman"):
        container_runtime(lambda name: None)


def test_a_container_is_named_from_its_state_directory_so_two_homes_do_not_meet(tmp_path) -> None:
    """A fixed name would find another user's container running and wait for a socket that is not there."""

    one, other = tmp_path / "one", tmp_path / "other"
    assert container_name_for(one) == container_name_for(one / ".." / "one")
    assert container_name_for(one) != container_name_for(other)
    assert PostgresContainer(state_dir=one).name == container_name_for(one)


def test_the_address_is_a_unix_socket_and_a_path_too_long_for_one_is_said(tmp_path) -> None:
    pg = PostgresContainer(state_dir=tmp_path / "state", runtime="docker")
    login = pg.address_of("someone", "mine", "p@ss/word")
    assert login == f"postgresql://someone:p%40ss%2Fword@/mine?host={tmp_path}/state/socket"
    long = PostgresContainer(state_dir=tmp_path / ("d" * 120), runtime="docker")
    with pytest.raises(PostgresContainerError, match="107 at most.*XDG_STATE_HOME"):
        long.ensure_running()


@needs_a_container
def test_a_private_container_has_no_network_and_a_collation_by_bytes(private: PostgresContainer) -> None:
    with private.admin_connection() as connection:
        row = connection.execute(
            "SELECT datcollate, datctype FROM pg_database WHERE datname = 'postgres'"
        ).fetchone()
    assert tuple(row) == ("C", "C"), "byte-order collation, as the store requires"
    assert not (private.state_dir.stat().st_mode & 0o077), "only the operator reaches the socket"
    assert subprocess.run(
        [RUNTIME, "port", private.name], capture_output=True, text=True, stdin=subprocess.DEVNULL
    ).stdout.strip() == ""
    reach = private._docker("exec", private.name, "wget", "-T", "2", "-qO-", "http://1.1.1.1", check=False)
    assert reach.returncode != 0 and "unreachable" in (reach.stderr + reach.stdout).lower()


@needs_a_container
def test_nobody_but_foreman_is_the_superuser_and_there_is_no_trust(private: PostgresContainer) -> None:
    import psycopg

    for password in (None, "", "guess", "foreman", "postgres"):
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(private.address_of("postgres", "postgres", password), connect_timeout=3)
    step = private.create_login("a step", create_databases=True)
    # Not by naming a role without its password either.
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(private.address_of(step.role, step.database), connect_timeout=3)
    with psycopg.connect(step.address, autocommit=True) as connection:
        assert connection.execute(
            "SELECT usesuper FROM pg_user WHERE usename = current_user"
        ).fetchone()[0] is False
        for statement in (
            "COPY (SELECT 1) TO PROGRAM 'id'",
            "SELECT pg_read_file('/etc/passwd')",
            "CREATE ROLE other SUPERUSER",
            "ALTER ROLE postgres PASSWORD 'mine'",
            "CREATE EXTENSION plpythonu",
            # CREATEROLE before Postgres 16 could hand itself these: not on the image's.
            "GRANT pg_execute_server_program TO current_user",
            "GRANT pg_read_server_files TO current_user",
            "GRANT pg_write_server_files TO current_user",
            "GRANT pg_signal_backend TO public",
        ):
            with pytest.raises(psycopg.Error):
                connection.execute(statement)


@needs_a_container
def test_a_steps_login_makes_roles_and_ends_their_connections_and_nothing_of_foremans(
    private: PostgresContainer,
) -> None:
    """What the suite does in a review step: a manager turn's session login, a forced drop."""

    import psycopg
    from psycopg import sql

    step = private.create_login("a step", create_databases=True)
    with psycopg.connect(step.address, autocommit=True) as connection:
        connection.execute("CREATE ROLE made_by_step LOGIN PASSWORD 'pw'")
        connection.execute(
            "CREATE DATABASE dropped_by_step TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"
        )
        connection.execute("GRANT CONNECT ON DATABASE dropped_by_step TO made_by_step")
        held = psycopg.connect(private.address_of("made_by_step", "dropped_by_step", "pw"), connect_timeout=3)
        try:
            connection.execute("DROP DATABASE dropped_by_step WITH (FORCE)")
        finally:
            held.close()
        with private.admin_connection() as admin:
            foremans = admin.execute("SELECT pg_backend_pid()").fetchone()[0]
            with pytest.raises(psycopg.Error):
                connection.execute(sql.SQL("SELECT pg_terminate_backend({})").format(sql.Literal(foremans)))
            assert admin.execute("SELECT 1").fetchone() == (1,)
        connection.execute("DROP ROLE made_by_step")


@needs_a_container
def test_a_login_owns_a_database_of_its_own_makes_databases_and_reaches_no_other(private: PostgresContainer) -> None:
    import psycopg

    step = private.create_login("a step", create_databases=True)
    copy = private.create_database("a copy")
    with psycopg.connect(step.address, autocommit=True) as connection:
        # What the Postgres cases do: a database each, from template0.
        connection.execute(
            "CREATE DATABASE made_by_step TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'"
        )
        connection.execute("CREATE TABLE mine (a int)")
    for other in ("postgres", "template1", copy.database):
        with pytest.raises(psycopg.OperationalError, match="CONNECT"):
            psycopg.connect(step.address.replace(f"/{step.database}?", f"/{other}?"), connect_timeout=3)
    with psycopg.connect(copy.address) as connection:
        assert connection.execute("SELECT current_user").fetchone()[0] == copy.role
        with pytest.raises(psycopg.Error):
            connection.execute("CREATE DATABASE nope")


@needs_a_container
def test_dropping_a_login_takes_its_databases_and_a_role_that_cannot_be_dropped_is_said(private: PostgresContainer) -> None:
    import psycopg

    step = private.create_login("a step", create_databases=True)
    with psycopg.connect(step.address, autocommit=True) as connection:
        connection.execute("CREATE DATABASE made TEMPLATE template0")
        connection.execute("CREATE TABLE mine (a int)")
    private.drop(step)
    with private.admin_connection() as connection:
        left = connection.execute(
            "SELECT (SELECT count(*) FROM pg_database WHERE datname IN ('made', %s)), "
            "(SELECT count(*) FROM pg_roles WHERE rolname = %s)", (step.database, step.role),
        ).fetchone()
    assert tuple(left) == (0, 0)
    private.drop(step)  # twice is safe
    # An object in a database it does not own makes DROP ROLE fail: that is raised, not swallowed.
    held = private.create_login("held", create_databases=True)
    with private.admin_connection() as connection:
        connection.execute(f'GRANT CONNECT ON DATABASE postgres TO "{held.role}"')
        connection.execute(f'ALTER DATABASE postgres OWNER TO "{held.role}"')
    with pytest.raises(PostgresContainerError, match="could not be dropped"):
        private.drop(held)


@needs_a_container
def test_what_a_dead_engine_left_is_swept(private: PostgresContainer) -> None:
    left = private.create_login("left behind")
    assert private.sweep() == 1
    with private.admin_connection() as connection:
        assert connection.execute("SELECT count(*) FROM pg_roles WHERE rolname = %s", (left.role,)).fetchone()[0] == 0
    # A stopped container's leftovers go when it is started again.
    again = private.create_login("again")
    private._docker("stop", private.name)
    private.ensure_running()
    with private.admin_connection() as connection:
        assert connection.execute("SELECT count(*) FROM pg_roles WHERE rolname = %s", (again.role,)).fetchone()[0] == 0


@needs_a_container
def test_the_container_of_a_process_that_died_is_removed_by_the_next(base) -> None:
    live = PostgresContainer.private(base=base, runtime=RUNTIME)
    dead = PostgresContainer.private(base=base, runtime=RUNTIME)
    live.ensure_running()
    dead.ensure_running()
    try:
        dead._alive.close()  # what the end of its process does
        dead._alive = None
        assert sweep_stale(base, runtime=RUNTIME) == 1
        assert dead._state() == "missing" and not dead.state_dir.exists()
        assert live._state() == "running", "one in use is left alone"
    finally:
        live.release()
        dead.release()


class _Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"the dashboard")

    def log_message(self, *args):  # noqa: D401
        return


def _lan_address() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        return probe.getsockname()[0]
    finally:
        probe.close()


_PROBE = r'''
import json, os, socket
import psycopg
out = {}
def attempt(name, action):
    try:
        out[name] = ["ok", action()]
    except Exception as exc:
        out[name] = ["refused", type(exc).__name__ + ": " + str(exc).splitlines()[0][:80]]
url = os.environ["FOREMAN_TEST_POSTGRES_URL"]
def own():
    with psycopg.connect(url, autocommit=True, connect_timeout=3) as c:
        c.execute("CREATE DATABASE from_the_sandbox TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'")
        return c.execute("SELECT 42").fetchone()[0]
attempt("own", own)
base, query = url.split("@/")[0], url.split("?", 1)[1]
for who in ("postgres", "postgres:guess"):
    attempt("superuser " + who, lambda who=who: psycopg.connect(f"postgresql://{who}@/postgres?{query}", connect_timeout=3).close())
for database in ("postgres", "template1"):
    attempt("database " + database, lambda database=database: psycopg.connect(url.replace(url.split("@/")[1].split("?")[0], database), connect_timeout=3).close())
attempt("the other step's socket", lambda: psycopg.connect(os.environ["OTHER_STEP_URL"], connect_timeout=3).close())
attempt("the password file", lambda: open(os.environ["PASSWORD_FILE"]).read())
def web():
    s = socket.create_connection((os.environ["DASHBOARD_HOST"], int(os.environ["DASHBOARD_PORT"])), timeout=2)
    s.close()
attempt("the dashboard", web)
print(json.dumps(out))
'''


@needs_a_container
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="no bwrap (never in CI)")
def test_a_step_in_the_real_sandbox_reaches_its_own_postgres_and_nothing_else(tmp_path) -> None:
    """The sandbox's own binds (``claude_settings``), no network, and the address a step is given.

    The step connects and makes databases; it is not the superuser, reaches no other database
    of the server, does not see the superuser's password file, cannot reach another step's
    socket, and nothing outside is reachable, from it or from the container (the dashboard
    stands in as a service on the machine's own address).
    """

    from foreman.data import ROLES_DIR
    from foreman.definitions.roles import load_roles
    from foreman.domain.models import Project, Task
    from foreman.engine.agent_step import AgentStepRunner
    from foreman.runner.base import AgentEvent
    from foreman.runner.sandbox import claude_settings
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

    server = HTTPServer(("0.0.0.0", 0), _Dashboard)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    lan = _lan_address()
    # Short: a socket's path is limited to 107 bytes, which pytest's own directories exceed.
    shorter = Path(tempfile.mkdtemp(prefix="fs-"))
    other = PostgresContainer.private(base=shorter / "o", runtime=RUNTIME)
    other.ensure_running()
    other_login = other.create_login("another step", create_databases=True)
    mine = PostgresContainer.private(base=shorter / "m", runtime=RUNTIME)
    seen: dict[str, object] = {}

    class Runner:
        def run(self, config):
            yield AgentEvent("agent.session", {"session_id": "s"})
            settings = claude_settings(config.sandbox)["sandbox"]
            assert settings["network"].get("allowAllUnixSockets") is True
            assert settings["network"]["allowedDomains"] == [], "no host is opened for the database"
            # What the sandbox does to a command: what is denied is empty, the allowed paths come
            # back, nothing of the network, and the program's own files are readable.
            args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                    "--unshare-user", "--unshare-net"]
            for root in settings["filesystem"]["denyRead"]:
                if Path(root).is_dir():
                    args += ["--tmpfs", root]
            toolchain = {str(Path(sys.prefix)), str(Path(sys.executable).resolve().parent.parent)}
            for path in [*settings["filesystem"]["allowRead"], *sorted(toolchain)]:
                if Path(path).exists():
                    args += ["--ro-bind", path, path]
            env = {**os.environ, **config.env, "OTHER_STEP_URL": other_login.address,
                   "PASSWORD_FILE": str(mine.state_dir / "admin-password"),
                   "DASHBOARD_HOST": lan, "DASHBOARD_PORT": str(server.server_address[1])}
            probe = subprocess.run(
                [*args, sys.executable, "-c", _PROBE], capture_output=True, text=True,
                env=env, stdin=subprocess.DEVNULL,
            )
            seen["probe"] = probe
            # And from inside the container: the machine's own address is not reachable either.
            seen["from_container"] = mine._docker(
                "exec", mine.name, "wget", "-T", "2", "-qO-", f"http://{lan}:{server.server_address[1]}",
                check=False,
            )
            yield AgentEvent("agent.completed", {"cost_usd": 0.0, "message": "APPROVE"})

    step = AgentStepRunner(
        agent_executor=None, agent_runners={"claude_code": Runner()}, leases=None, records=None,
        runner_sleep=None, utc_now=lambda: None, heartbeat_seconds=0, poll_commands=lambda _id: None,
    )

    step.postgres_container_factory = lambda: mine
    step.sweep_stale_postgres = lambda: 0
    project = Project(
        id="p", name="P", repo_path=str(repo), workflow_id="development", default_branch="main",
        settings={"agent_test_postgres": True},
    )
    task = Task(id="t1", sprint_id="s", project_id="p", title="T", task_key="T-1", branch_name="feat/x")
    try:
        step.execute(
            role=load_roles(ROLES_DIR)["code_reviewer"], project=project, task=task,
            workflow_step="review", prompt="p", session_id=None, carried_output=None, model="m",
        )
        probe = seen["probe"]
        assert probe.returncode == 0, probe.stderr[-400:]
        result = json.loads(probe.stdout.strip().splitlines()[-1])
        assert result["own"] == ["ok", 42], result
        for refused in (
            "superuser postgres", "superuser postgres:guess", "database postgres", "database template1",
            "the other step's socket", "the password file", "the dashboard",
        ):
            assert result[refused][0] == "refused", (refused, result[refused])
        assert seen["from_container"].returncode != 0, "the container reaches nothing of the machine's"
        assert mine._state() == "missing", "the step's container went with the step"
        assert not mine.state_dir.exists()
    finally:
        server.shutdown()
        other.release()
        mine.release()
        shutil.rmtree(shorter, ignore_errors=True)


# --- Leftovers (FOR-F66): these need no container runtime ---


def test_releasing_where_there_is_no_runtime_is_not_an_error(monkeypatch, base) -> None:
    """Nothing was ever started: ``release`` must not raise the 'neither docker nor podman' error again."""

    monkeypatch.setattr(
        "foreman.store.postgres_container.container_runtime",
        lambda: container_runtime(lambda _name: None),
    )
    made = PostgresContainer.private(base=base)
    with pytest.raises(PostgresContainerError, match="neither docker nor podman"):
        made.ensure_running()
    made.release()
    assert not made.state_dir.exists() and not made.socket_dir.exists()


def test_a_login_that_could_not_be_made_is_a_container_error_and_leaves_no_role(monkeypatch, base) -> None:
    import psycopg

    made = PostgresContainer.private(base=base, runtime="docker")
    statements: list[str] = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, query, params=None):
            text = query.as_string(None) if hasattr(query, "as_string") else str(query)
            statements.append(text)
            if "CREATE DATABASE" in text:
                raise psycopg.errors.InsufficientPrivilege("no")
            return self

        def fetchall(self):
            return []

        def fetchone(self):
            return None

    monkeypatch.setattr(made, "admin_connection", lambda: Connection())
    with pytest.raises(PostgresContainerError, match="could not be made"):
        made.create_login("a step")
    assert any("CREATE ROLE" in text for text in statements)
    assert any("pg_roles" in text or "DROP" in text for text in statements), "the role made before is taken back"


def test_a_directory_swept_between_opening_and_locking_is_held_again(base) -> None:
    """``sweep_stale`` locks, then removes: a ``hold`` that opened the file before must not keep a removed one."""

    import fcntl

    made = PostgresContainer.private(base=base)
    made.state_dir.mkdir(parents=True)
    sweeper = open(made.state_dir / "alive", "a+")
    fcntl.flock(sweeper, fcntl.LOCK_EX)
    holder = threading.Thread(target=made.hold)
    holder.start()
    import time

    time.sleep(0.3)
    # As ``release`` removes it: the holder keeps making ``alive`` again while
    # it waits, so a removal that stops on "directory not empty" is the race
    # under test, not a failure of it.
    shutil.rmtree(made.state_dir, ignore_errors=True)
    sweeper.close()
    holder.join(timeout=10)
    assert not holder.is_alive()
    assert made._alive is not None
    assert os.fstat(made._alive.fileno()).st_ino == os.stat(made.state_dir / "alive").st_ino
    made.release()


def test_another_steps_state_made_later_is_closed_to_a_review_sandbox(base) -> None:
    """The Read rules are listed at the step's start: what is made beside the allowed path later must be closed anyway."""

    from foreman.runner.sandbox import closed_paths

    mine = PostgresContainer.private(base=base)
    mine._prepare_directories()
    closed = closed_paths([base], [mine.socket_dir])
    later = PostgresContainer.private(base=base)
    later._prepare_directories()
    password = later.state_dir / "admin-password"
    assert password.exists()
    resolved = password.resolve()
    assert any(resolved == path or path in resolved.parents for path in closed), closed
    assert not any(mine.socket_dir.resolve() == path or path in mine.socket_dir.resolve().parents for path in closed)


def test_a_test_that_would_use_the_real_state_directory_fails_by_name(monkeypatch) -> None:
    """The guard of tests/conftest.py: with ``XDG_STATE_HOME`` unset, choosing the directory fails the test."""

    from foreman.store import postgres_container

    assert postgres_container.default_state_dir().parent.parent == Path(os.environ["XDG_STATE_HOME"])
    monkeypatch.delenv("XDG_STATE_HOME")
    with pytest.raises(pytest.fail.Exception, match="under the real"):
        postgres_container.default_state_dir()
    with pytest.raises(pytest.fail.Exception, match="under the real"):
        PostgresContainer()
