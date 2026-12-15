"""Setting up a server's database: Foreman's own container or an existing Postgres, configured outside the repository."""

from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

from foreman.cli.common import CliResolutionError, resolve_db_path
from foreman.cli.parser import main
from foreman.domain.database_config import (
    DatabaseConfig,
    DatabaseConfigError,
    config_path,
    read_config,
    write_config,
)
from foreman.store import ForemanStore
from foreman.store.postgres_container import IMAGE, PostgresContainerError, container_runtime
from foreman.store.server_database import ServerContainer, check_existing
from postgres_support import login_address

ADDRESS = "postgresql://foreman:secret@/foreman?host=/somewhere/socket"


def _runtime_with_the_image() -> str | None:
    try:
        runtime = container_runtime()
    except PostgresContainerError:
        return None
    found = subprocess.run([runtime, "image", "inspect", IMAGE], capture_output=True, stdin=subprocess.DEVNULL)
    return runtime if found.returncode == 0 else None


RUNTIME = _runtime_with_the_image()
needs_a_container = pytest.mark.skipif(
    RUNTIME is None and not os.environ.get("CI"), reason=f"no container runtime with the image {IMAGE}"
)


@pytest.fixture
def own_config(tmp_path, monkeypatch):
    """A configuration directory of this test's own."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "config" / "foreman" / "database.toml"


@pytest.fixture
def outside(tmp_path, monkeypatch):
    """A working directory in no repository, so nothing is discovered there."""

    here = tmp_path / "nowhere"
    here.mkdir()
    monkeypatch.chdir(here)
    monkeypatch.delenv("FOREMAN_DB", raising=False)
    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    return here


# --- the configuration ---


def test_the_configuration_is_the_operators_alone_and_reads_back(own_config) -> None:
    written = write_config(DatabaseConfig(kind="existing", address=ADDRESS))
    assert written == config_path() == own_config
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert stat.S_IMODE(written.parent.stat().st_mode) == 0o700
    assert read_config() == DatabaseConfig(kind="existing", address=ADDRESS)
    # Rewritten, it stays the operator's alone and holds the new one.
    write_config(DatabaseConfig(kind="container", address=ADDRESS, state_dir=Path("/state")))
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert read_config() == DatabaseConfig(kind="container", address=ADDRESS, state_dir=Path("/state"))
    assert [p.name for p in written.parent.iterdir()] == ["database.toml"]


def test_no_configuration_is_none_and_a_broken_one_is_said(own_config) -> None:
    assert read_config() is None
    own_config.parent.mkdir(parents=True)
    own_config.write_text('kind = "somewhere"\naddress = "x"\n')
    with pytest.raises(DatabaseConfigError, match="foreman db setup"):
        read_config()
    own_config.write_text("not = [toml")
    with pytest.raises(DatabaseConfigError, match="not valid TOML"):
        read_config()


def test_the_configuration_is_never_written_inside_a_repository(tmp_path) -> None:
    repo = tmp_path / "repo"
    (repo / "conf").mkdir(parents=True)
    with pytest.raises(DatabaseConfigError, match="outside every repository"):
        write_config(
            DatabaseConfig(kind="existing", address=ADDRESS),
            path=repo / "conf" / "database.toml",
            refuse_inside=(repo,),
        )
    assert not (repo / "conf" / "database.toml").exists()


# --- which database a command opens ---


def test_a_command_opens_the_configured_database_and_refuses_paths(own_config, outside) -> None:
    from foreman.store import NotADatabaseAddressError

    (outside / ".git").mkdir()
    (outside / ".foreman.db").write_bytes(b"")
    with pytest.raises(CliResolutionError, match="foreman db setup"):
        resolve_db_path(None)
    write_config(DatabaseConfig(kind="existing", address=ADDRESS))
    assert resolve_db_path(None) == ADDRESS
    # What a command is told still wins: --db, then the variables — addresses only.
    explicit = "postgresql://u:p@localhost:5432/explicit"
    handed = "postgresql://u:p@localhost:5432/handed"
    assert resolve_db_path(explicit) == explicit
    with pytest.raises(NotADatabaseAddressError):
        resolve_db_path(str(outside / "other.db"))
    os.environ["FOREMAN_DB"] = handed
    try:
        assert resolve_db_path(None) == handed
    finally:
        del os.environ["FOREMAN_DB"]
    os.environ["FOREMAN_DB"] = str(outside / "handed.db")
    try:
        with pytest.raises(NotADatabaseAddressError):
            resolve_db_path(None)
    finally:
        del os.environ["FOREMAN_DB"]


def test_a_task_worktree_never_opens_the_configured_database(own_config, tmp_path, monkeypatch) -> None:
    write_config(DatabaseConfig(kind="existing", address=ADDRESS))
    worktree = tmp_path / "repo" / ".foreman" / "worktrees" / "FOR-1"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: elsewhere\n")
    monkeypatch.chdir(worktree)
    monkeypatch.delenv("FOREMAN_DB", raising=False)
    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    with pytest.raises(CliResolutionError, match="out of its reach on purpose"):
        resolve_db_path(None)
    assert main(["db", "setup", "--existing"]) == 1


def test_setup_refuses_where_an_install_still_runs_on_sqlite(own_config, outside, capsys) -> None:
    (outside / ".git").mkdir()
    (outside / ".foreman.db").write_bytes(b"")
    assert main(["db", "setup", "--container"]) == 1
    assert "migrate-to-postgres" in capsys.readouterr().err
    assert read_config() is None


# --- an existing Postgres ---


def _setup_existing(address: str, monkeypatch) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(address + "\n"))
    return main(["db", "setup", "--existing"])


@pytest.fixture
def foremans_own(createrole_server):
    """A role made for Foreman and an empty database it owns, sorted by bytes: (address, role, name)."""

    server = createrole_server
    role, password = f"fm_setup_{uuid.uuid4().hex[:8]}", f"Pw{uuid.uuid4().hex}"
    name = f"foreman_setup_{uuid.uuid4().hex[:8]}"
    server._run(f"CREATE ROLE \"{role}\" LOGIN CREATEROLE PASSWORD '{password}'")
    server._run(f'GRANT "{role}" TO CURRENT_USER')
    server._run(f'CREATE DATABASE "{name}" OWNER "{role}" TEMPLATE template0 ENCODING \'UTF8\' LC_COLLATE \'C\' LC_CTYPE \'C\'')
    yield login_address(server.admin, role, password, name), role, name
    server._run(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    server._run(f'DROP ROLE IF EXISTS "{role}"')


def test_an_existing_postgres_is_checked_migrated_and_configured(foremans_own, own_config, outside, monkeypatch, capsys) -> None:
    address, role, name = foremans_own
    assert _setup_existing(address, monkeypatch) == 0
    said = capsys.readouterr()
    assert address.split("@")[0].split(":")[-1] not in said.out + said.err  # never the password
    assert read_config() == DatabaseConfig(kind="existing", address=address)
    with ForemanStore(address) as store:
        assert store.schema_version() == store.latest_schema_version()
    assert resolve_db_path(None) == address
    # Again: it checks and finds it up to date, without asking for the address.
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["db", "setup", "--existing"]) == 0
    assert "up to date" in capsys.readouterr().out


def test_a_superuser_and_a_database_of_another_role_are_refused(
    foremans_own, superuser_server, own_config, outside, monkeypatch, capsys
) -> None:
    address, role, name = foremans_own
    assert any("is a superuser" in refusal for refusal in check_existing(superuser_server.admin).refusals)
    superuser_server._run(f'ALTER DATABASE "{name}" OWNER TO CURRENT_USER')
    assert any("belongs to" in refusal for refusal in check_existing(address).refusals)
    assert _setup_existing(address, monkeypatch) == 1
    assert "belongs to" in capsys.readouterr().err
    assert read_config() is None


def test_a_database_that_does_not_sort_by_bytes_is_refused(foremans_own, createrole_server) -> None:
    address, role, name = foremans_own
    other = f"foreman_setup_{uuid.uuid4().hex[:8]}"
    try:
        createrole_server._run(
            f'CREATE DATABASE "{other}" OWNER "{role}" TEMPLATE template0 ENCODING \'UTF8\' '
            "LC_COLLATE 'en_US.utf8' LC_CTYPE 'en_US.utf8'"
        )
    except Exception:  # noqa: BLE001 - an image without that locale (Alpine's)
        pytest.skip("the server has no en_US.utf8 locale")
    try:
        found = check_existing(address.replace(f"/{name}", f"/{other}"))
        assert any("sorts text by 'en_US.utf8'" in refusal for refusal in found.refusals)
    finally:
        createrole_server._run(f'DROP DATABASE IF EXISTS "{other}" WITH (FORCE)')


# --- Foreman's own container ---


@pytest.fixture
def server_state(monkeypatch):
    """A short state directory (a socket's path is limited) for a server container of this test's own."""

    short = Path(tempfile.mkdtemp(prefix="fsv-"))
    monkeypatch.setenv("XDG_STATE_HOME", str(short))
    yield short
    ServerContainer(state_dir=short / "foreman" / "server", runtime=RUNTIME).remove()
    shutil.rmtree(short, ignore_errors=True)


@needs_a_container
def test_foremans_own_container_is_set_up_and_its_data_outlives_a_restart_and_a_new_container(
    server_state, own_config, outside, capsys
) -> None:
    assert main(["db", "setup", "--container"]) == 0
    out = capsys.readouterr().out
    config = read_config()
    assert config is not None and config.kind == "container"
    assert "secret" not in out and config.address.split(":")[2].split("@")[0] not in out
    container = ServerContainer(state_dir=config.state_dir, runtime=RUNTIME)
    assert config.address.startswith("postgresql://foreman:") and "host=" in config.address

    with ForemanStore(resolve_db_path(None)) as store:
        assert store.schema_version() == store.latest_schema_version()
        store._connection.execute("CREATE TABLE kept (note text)")
        store._connection.execute("INSERT INTO kept VALUES ('still here')")
        store._connection.commit()
        rights = store._connection.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert tuple(rights) == (False, True, False)
        collation = store._connection.execute(
            "SELECT datcollate FROM pg_database WHERE datname = current_database()"
        ).fetchone()[0]
        assert collation == "C"

    def kept() -> list[str]:
        with ForemanStore(resolve_db_path(None)) as store:
            return [row[0] for row in store._connection.execute("SELECT note FROM kept").fetchall()]

    # Restarted by the runtime.
    subprocess.run([container.runtime, "restart", container.name], check=True, capture_output=True)
    container.ensure_running()
    assert kept() == ["still here"]
    # The container removed (as a new image replaces it): the next command makes it again, on the volume.
    container.stop()
    assert kept() == ["still here"]
    # Set up again: nothing is lost, and the password still works.
    assert main(["db", "setup", "--container"]) == 0
    assert kept() == ["still here"]
    assert main(["db", "start", "--upgrade"]) == 0
    assert kept() == ["still here"]
    policy = subprocess.run(
        [container.runtime, "inspect", "-f", "{{.HostConfig.RestartPolicy.Name}} {{.HostConfig.NetworkMode}}", container.name],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    assert policy == ["unless-stopped", "none"]


@needs_a_container
def test_the_step_containers_sweep_never_removes_the_servers(server_state, own_config, outside) -> None:
    from foreman.store.postgres_container import sweep_stale

    assert main(["db", "setup", "--container"]) == 0
    container = ServerContainer(state_dir=read_config().state_dir, runtime=RUNTIME)
    sweep_stale(server_state / "foreman" / "postgres", runtime=RUNTIME)
    sweep_stale(server_state / "foreman", runtime=RUNTIME)
    assert container._state() == "running"
