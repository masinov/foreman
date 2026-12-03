"""The Postgres password never leaks (FOR-F20, FOR-F32).

Addresses with the password in the userinfo, in ``?password=``, with an
unencoded ``#``, ``/`` or ``@`` and with malformed escapes go through every
place that prints or builds something from an address; the password must be in
none of them. A session that runs a model gets a role of its own.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

from foreman.cli.parser import main
from foreman.engine import control
from foreman.store import (
    ForemanStore,
    is_database_address,
    redact_text,
    redacted_address,
    scrub_secrets,
)
from foreman.store.session_login import make_session_login

SECRET = "S3cr3tPw"

#: (address, the password in it) of every shape a password was found to leak in.
ADDRESSES = [
    (f"postgresql://u:{SECRET}@h:5432/db", SECRET),
    (f"postgresql://u@h/db?password={SECRET}", SECRET),
    (f"postgresql://u@h/db?sslmode=require&password={SECRET}&x=1", SECRET),
    (f"postgresql://u:{SECRET}@h/db?PASSWORD={SECRET}", SECRET),
    (f"postgresql://u:pa#{SECRET}@h/db", f"pa#{SECRET}"),
    (f"postgresql://u:pa/{SECRET}@h/db", f"pa/{SECRET}"),
    (f"postgresql://u:pa?{SECRET}@h/db", f"pa?{SECRET}"),
    (f"postgresql://u:pa@{SECRET}@h/db", f"pa@{SECRET}"),
    (f"postgresql://u:%zz{SECRET}@h/db", f"%zz{SECRET}"),
    (f"postgres://u:{SECRET}@[::1]:5433/db", SECRET),
]
IDS = [f"a{n}" for n in range(len(ADDRESSES))]


@pytest.fixture
def quick_refusal(monkeypatch):
    """A connection to nothing gives up in a second, not after the store's wait."""

    from foreman.store.postgres import PostgresConnection

    original = PostgresConnection.__init__
    monkeypatch.setattr(
        PostgresConnection, "__init__", lambda self, address, busy=30.0: original(self, address, 1.0)
    )


@pytest.mark.parametrize(("address", "password"), ADDRESSES, ids=IDS)
def test_a_redacted_address_and_a_text_holding_one_hide_the_password(address, password):
    assert SECRET not in redacted_address(address)
    assert password not in redacted_address(address)
    assert SECRET not in redact_text(f"could not connect to {address} (twice)")
    assert SECRET not in scrub_secrets(f"invalid percent-encoded token: {password!r}", [address])


def test_the_parts_of_an_address_other_than_the_password_stay_readable():
    assert (
        redacted_address("postgresql://foreman:s3cret@db.example:5433/foreman?sslmode=require")
        == "postgresql://foreman:***@db.example:5433/foreman?sslmode=require"
    )
    assert redacted_address("postgresql://db.example/foreman") == "postgresql://db.example/foreman"
    assert redacted_address("postgresql://u@db.example/foreman") == "postgresql://u@db.example/foreman"
    assert redacted_address("/tmp/some.db") == "/tmp/some.db"


@pytest.mark.parametrize(("address", "password"), ADDRESSES, ids=IDS)
def test_a_command_that_cannot_open_the_address_does_not_print_the_password(
    address, password, capsys, monkeypatch, quick_refusal
):
    """A malformed address makes the driver quote it; the command's message must not."""

    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    # A name no resolver answers, quickly: the failure is the point, not the wait.
    address = address.replace("@h:", "@127.0.0.1:").replace("@h/", "@127.0.0.1:1/").replace("@[::1]:5433", "@127.0.0.1:1")
    for argv in (["status", "--db", address], ["projects", "--json", "--db", address]):
        code = main(argv)
        captured = capsys.readouterr()
        assert code != 0
        assert password not in captured.out + captured.err
        assert SECRET not in captured.out + captured.err


def test_a_malformed_address_is_refused_without_the_password(capsys, quick_refusal):
    """psycopg says ``invalid percent-encoded token`` and quotes what it was given."""

    code = main(["status", "--db", f"postgresql://u:%zz{SECRET}@127.0.0.1:1/db"])
    captured = capsys.readouterr()
    assert code == 1
    assert SECRET not in captured.out + captured.err


def test_the_address_from_the_environment_is_hidden_too(capsys, monkeypatch, quick_refusal):
    monkeypatch.setenv("FOREMAN_DATABASE_URL", f"postgresql://u:%zz{SECRET}@127.0.0.1:1/db")
    code = main(["status"])
    captured = capsys.readouterr()
    assert code == 1
    assert SECRET not in captured.out + captured.err


def test_a_store_on_a_malformed_address_raises_without_the_password(quick_refusal):
    with pytest.raises(Exception) as caught:
        ForemanStore(f"postgresql://u:%zz{SECRET}@127.0.0.1:1/db")
    assert SECRET not in str(caught.value)
    assert SECRET not in repr(caught.value)


def test_the_refusal_log_of_a_postgres_address_is_not_made_from_its_login(tmp_path, monkeypatch):
    """``Path(address).parent`` was ``postgresql:/user:PASSWORD@host:port``."""

    from foreman.cli import engine as engine_cli

    def refuse(_address):
        raise RuntimeError("no server")

    monkeypatch.setattr(engine_cli, "ForemanStore", refuse)
    monkeypatch.chdir(tmp_path)
    engine_cli._log_schema_refusal(f"postgresql://u:{SECRET}@127.0.0.1:1/db", "proj", "refused")
    names = [str(path) for path in tmp_path.rglob("*")]
    assert names, "the refusal is still logged"
    assert not any(SECRET in name or "postgresql" in name for name in names)
    assert not any(SECRET in path.read_text() for path in tmp_path.rglob("*.log"))


def test_a_spawned_engine_gets_a_postgres_address_in_its_environment_not_its_argv(tmp_path, monkeypatch):
    address = f"postgresql://u:{SECRET}@127.0.0.1:1/db"
    command = control.serve_command("proj", address)
    assert "--db" not in command
    assert not any(SECRET in part or is_database_address(part) for part in command)
    assert control.serve_environment(address) == {"FOREMAN_DATABASE_URL": address}

    seen: dict = {}

    class FakeProcess:
        pid = 1

    def fake_popen(argv, **kwargs):
        seen["argv"], seen["env"] = argv, kwargs.get("env")
        return FakeProcess()

    monkeypatch.setattr(control.subprocess, "Popen", fake_popen)
    spawn = control.spawn_serve(command, tmp_path / "serve.log", env=control.serve_environment(address))
    assert not any(SECRET in part for part in seen["argv"])
    assert SECRET not in json.dumps(spawn.command)
    assert seen["env"]["FOREMAN_DATABASE_URL"] == address


def test_a_spawned_engine_on_a_file_still_gets_its_path_as_an_argument(tmp_path):
    path = str(tmp_path / "foreman.db")
    assert control.serve_command("proj", path)[-2:] == ("--db", path)
    assert control.serve_environment(path) is None


# --- With a server (skipped without one: docs/TESTING.md) ---


def _with_password(address: str, password: str) -> tuple[str, str]:
    """The address with a password in its login, and the one that is a secret in it.

    A server that wants a password has one in the address already: that is
    the secret. One that does not (trust) ignores the made-up one.
    """

    parts = urlsplit(address)
    if parts.password:
        return address, parts.password
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{parts.username or 'postgres'}:{password}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)), password


@pytest.fixture
def served_address(postgres_server):
    name, address = postgres_server.new_database(migrated=True)
    yield address
    postgres_server.drop(name)


def test_every_printing_command_hides_the_password_of_a_live_address(
    served_address, capsys, monkeypatch, tmp_path
):
    address, secret = _with_password(served_address, SECRET)
    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    with ForemanStore(address) as store:
        store.initialize()
    commands = [
        ["projects"],
        ["status"],
        ["db", "check"],
        ["init", str(tmp_path), "--name", "Demo", "--spec", "spec.md"],
    ]
    (tmp_path / "spec.md").write_text("spec\n")
    for command in commands:
        for as_option in (True, False):
            if as_option:
                argv = [*command, "--db", address]
            else:
                monkeypatch.setenv("FOREMAN_DATABASE_URL", address)
                argv = list(command)
            try:
                main(argv)
            except SystemExit:
                pass
            captured = capsys.readouterr()
            assert secret not in captured.out + captured.err, command
            monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)


def test_the_query_password_of_a_live_address_is_hidden_in_every_line(served_address, capsys):
    parts = urlsplit(served_address)
    username = parts.username or "postgres"
    host = parts.hostname or ""
    netloc = f"{username}@{host}" + (f":{parts.port}" if parts.port else "")
    base = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    if parts.password:
        address, secret = f"{base}?password={parts.password}", parts.password
    else:
        address, secret = f"{base}?password={SECRET}", SECRET
    main(["status", "--db", address])
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err


def test_a_session_login_is_not_the_servers(served_address):
    login = make_session_login(served_address)
    assert login is not None
    try:
        assert is_database_address(login.location)
        assert login.location != served_address
        # It reads and changes rows, ...
        with ForemanStore(login.location) as session:
            session.initialize()
            session.list_projects()
            assert session._connection.execute("SELECT current_user").fetchone()[0].startswith(
                "foreman_session_"
            )
            # ... and is nothing more than that.
            for sql in (
                "CREATE DATABASE nope",
                "CREATE ROLE nope",
                "DROP TABLE tasks",
                "ALTER TABLE tasks ADD COLUMN nope int",
                "SELECT * FROM api_tokens",
                "DELETE FROM leases",
            ):
                with pytest.raises(Exception, match="(?i)permission|privilege|denied|must be owner"):
                    session._connection.execute(sql)
                    session._connection.rollback()
    finally:
        login.drop()
    with pytest.raises(Exception):
        ForemanStore(login.location, busy_timeout_seconds=2)


def test_a_manager_session_is_given_its_own_login_and_it_ends_with_the_session(
    served_address, monkeypatch, tmp_path
):
    from foreman.domain.models import Project
    from foreman.manager import agent as meta_agent

    with ForemanStore(served_address) as store:
        store.initialize()
        store.save_project(
            Project(id="proj-1", name="Demo", repo_path=str(tmp_path), workflow_id="development")
        )
    seen: dict = {}

    async def fake_run(session_id, prompt, *, repo_path, executable, model, env=None):
        seen["env"] = dict(env or {})
        with ForemanStore(env["FOREMAN_DB"]) as session:
            seen["user"] = session._connection.execute("SELECT current_user").fetchone()[0]
        yield {"type": "text_delta", "text": "ok"}

    monkeypatch.setattr(meta_agent, "_run_claude", fake_run)
    monkeypatch.setattr(meta_agent.shutil, "which", lambda _exe: "/usr/bin/claude")

    async def drain():
        with ForemanStore(served_address) as store:
            project = store.get_project("proj-1")
            return [
                line
                async for line in meta_agent.process_message(
                    "proj-1", "hi", store=store, project=project
                )
            ]

    asyncio.run(drain())
    assert seen["env"]["FOREMAN_DB"] != served_address
    assert seen["user"].startswith("foreman_session_")
    served_user = urlsplit(served_address).username
    assert urlsplit(seen["env"]["FOREMAN_DB"]).username != served_user
    # The role is gone when the session is.
    with ForemanStore(served_address) as store:
        left = store._connection.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'foreman_session_%'"
        ).fetchone()[0]
    assert left == 0


def test_a_manager_session_is_given_no_database_when_no_login_can_be_made(monkeypatch, tmp_path):
    """Nothing falls back to the server's login."""

    from foreman.manager import agent as meta_agent

    assert meta_agent.manager_session_env("p", "t", None) == {
        "FOREMAN_MANAGER_SESSION": "p",
        "FOREMAN_MANAGER_TURN": "t",
    }
