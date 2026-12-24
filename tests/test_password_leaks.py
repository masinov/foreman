"""The Postgres password never leaks (FOR-F20, FOR-F32, FOR-F285, FOR-F286).

Addresses with the password in the userinfo, in ``?password=``, with an
unencoded ``#``, ``/`` or ``@`` and with malformed escapes go through every
place that prints or builds something from an address; the password must be in
none of them. A session that runs a model gets a role of its own.
"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit, urlunsplit

import pytest

from foreman.cli.common import format_transcript_payload, print_lines
from foreman.cli.parser import main
from foreman.domain.models import Event
from foreman.engine import control
from foreman.store import (
    ForemanStore,
    is_database_address,
    redact_json,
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
    (f"postgresql://h?password={SECRET}@y", f"{SECRET}@y"),
]
IDS = [f"a{n}" for n in range(len(ADDRESSES))]


@pytest.fixture
def quick_refusal(monkeypatch):
    """A connection to nothing gives up in a second, not after the store's wait."""

    from foreman.store.postgres import PostgresConnection

    original = PostgresConnection.__init__
    monkeypatch.setattr(
        PostgresConnection, "__init__", lambda self, address, busy=30.0, **options: original(self, address, 1.0, **options)
    )


@pytest.mark.parametrize(("address", "password"), ADDRESSES, ids=IDS)
def test_a_redacted_address_and_a_text_holding_one_hide_the_password(address, password):
    assert SECRET not in redacted_address(address)
    assert password not in redacted_address(address)
    assert SECRET not in redact_text(f"could not connect to {address} (twice)")
    assert SECRET not in scrub_secrets(f"invalid percent-encoded token: {password!r}", [address])


@pytest.mark.parametrize(("address", "password"), ADDRESSES, ids=IDS)
@pytest.mark.parametrize("before", ["x\n", "x\t", "x\r\n", "x\u0001", "x"], ids=["n", "t", "rn", "u0001", "letter"])
def test_an_address_after_an_escape_in_a_text_that_holds_json_is_redacted(before, address, password):
    """FOR-F272: an encoded line break puts its ``n`` directly before the address."""

    once = json.dumps({"o": before + address})
    for text in (once, json.dumps({"preview": once})):
        assert SECRET not in redact_text(text)
        assert "postgres" in redact_text(text)
        # The same text inside a document printed with --json, which stays valid.
        printed = redact_json(json.dumps({"preview": text}))
        assert SECRET not in printed
        assert json.loads(printed)["preview"] == redact_text(text)


@pytest.mark.parametrize("first", ["postgresql://a:one@h1/db1", "postgresql://h1/db1", "postgresql://a:one@h1/db1?sslmode=require"])
@pytest.mark.parametrize("between", ["\\n", "\\t", ",", '","'])
def test_the_second_of_two_addresses_with_no_space_between_is_redacted(first, between):
    shown = redact_text(f"{first}{between}postgresql://b:{SECRET}@h2/db2")
    assert SECRET not in shown and ":one@" not in shown
    assert shown.endswith("postgresql://b:***@h2/db2")


@pytest.mark.parametrize(("address", "password"), ADDRESSES, ids=IDS)
@pytest.mark.parametrize("driver", ["", "+psycopg", "+psycopg2", "+asyncpg", "+psycopg_async"])
@pytest.mark.parametrize("slash", ["/", "\\/", "\\\\\\/"], ids=["plain", "escaped", "escaped-twice"])
def test_an_address_with_a_driver_or_escaped_slashes_is_redacted(slash, driver, address, password):
    """FOR-F285: SQLAlchemy names a driver in the scheme, and some JSON encoders write ``\\/``."""

    scheme, _, rest = address.partition("://")
    written = f"{scheme}{driver}://{rest}".replace("/", slash)
    for text in (f"url={written} (twice)", f'{{"url": "{written}"}}', f"x\\n{written}"):
        shown = redact_text(text)
        assert SECRET not in shown
        assert f"{scheme}{driver}:{slash}{slash}" in shown
        assert SECRET not in redact_json(json.dumps({"preview": text}))


def test_an_address_is_shown_in_the_spelling_it_was_found_in():
    for before, after in [
        (f"postgresql+psycopg://u:{SECRET}@h/db", "postgresql+psycopg://u:***@h/db"),
        (f'"postgresql:\\/\\/u:{SECRET}@h\\/db",', '"postgresql:\\/\\/u:***@h\\/db",'),
        ("postgresql+psycopg://h/db?sslmode=require", "postgresql+psycopg://h/db?sslmode=require"),
    ]:
        assert redact_text(before) == after
    encoded = json.dumps({"url": f"postgresql://u:{SECRET}@h/db"}).replace("/", "\\/")
    assert json.loads(redact_json(encoded)) == {"url": "postgresql://u:***@h/db"}


@pytest.mark.parametrize("inner", ["postgres://x", "postgresql+psycopg://x/d", "postgres://v:one@x:5432/d", "postgres://x?a=1"])
@pytest.mark.parametrize("option", ["password", "sslpassword", "PASSWORD", "%70assword"])
@pytest.mark.parametrize("value", [SECRET, f"{SECRET}@y", f"a?{SECRET}", f"a/{SECRET}"])
@pytest.mark.parametrize("slash", ["/", "\\/"], ids=["plain", "escaped"])
def test_a_password_after_an_address_in_an_option_is_redacted(slash, value, option, inner):
    """FOR-F286: the address in the option ends the one around it, whose password comes after."""

    address = f"postgresql://u@h/db?application_name={inner}&sslmode=require&{option}={value}&connect_timeout=3"
    shown = redact_text(address.replace("/", slash))
    assert SECRET not in shown and ":one@" not in shown


def test_what_stands_around_an_address_in_an_option_stays_readable():
    assert (
        redact_text(f"postgresql://u@h/db?application_name=postgres://x&password={SECRET}&sslmode=require")
        == "postgresql://u@h/db?application_name=postgres://x&password=***&sslmode=require"
    )


@pytest.mark.parametrize("option", ["password", "sslpassword"])
@pytest.mark.parametrize("before", ["", "x"])
def test_a_password_option_that_holds_an_address_is_hidden_whole(before, option):
    assert SECRET not in redact_text(f"postgresql://u@h/db?{option}={before}postgres://{SECRET}&sslmode=require")


def test_a_login_that_reads_like_a_password_option_is_not_shown():
    shown = redact_text(f"postgresql://u:{SECRET}&password=b@h/db")
    assert shown == "postgresql://***"


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("agent.tool_result", {"preview": f"env:\npostgresql://u:{SECRET}@h/db"}),
        ("agent.raw_output", {"stream": "stdout", "message": {"text": f"env:\npostgresql://u:{SECRET}@h/db"}}),
    ],
)
def test_the_plain_transcript_hides_the_password_after_a_line_break(event_type, payload, capsys):
    """FOR-F271: the transcript prints a payload as encoded JSON."""

    event = Event(id="e", task_id="t", run_id="r", project_id="p", event_type=event_type, payload=payload)
    print_lines(*format_transcript_payload(event))
    printed = capsys.readouterr().out
    assert SECRET not in printed
    assert "env:\\npostgresql://u:***@h/db" in printed


def test_the_parts_of_an_address_other_than_the_password_stay_readable():
    assert (
        redacted_address("postgresql://foreman:s3cret@db.example:5433/foreman?sslmode=require")
        == "postgresql://foreman:***@db.example:5433/foreman?sslmode=require"
    )
    assert redacted_address("postgresql://db.example/foreman") == "postgresql://db.example/foreman"
    assert redacted_address("postgresql://u@db.example/foreman") == "postgresql://u@db.example/foreman"
    from foreman.store import NotADatabaseAddressError

    with pytest.raises(NotADatabaseAddressError):
        redacted_address("/tmp/some.db")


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


def test_a_spawned_engine_refuses_a_file_path(tmp_path):
    from foreman.store import NotADatabaseAddressError

    path = str(tmp_path / "foreman.db")
    with pytest.raises(NotADatabaseAddressError):
        control.serve_command("proj", path)
    with pytest.raises(NotADatabaseAddressError):
        control.serve_environment(path)


# --- With a server (skipped without one: docs/TESTING.md) ---


def test_every_printing_command_hides_the_password_of_a_live_address(
    served_login, capsys, monkeypatch, tmp_path
):
    address, secret = served_login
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


def test_the_query_password_of_a_live_address_is_hidden_in_every_line(served_login, capsys):
    address, secret = served_login
    parts = urlsplit(address)
    host = parts.hostname or ""
    base = urlunsplit((parts.scheme, f"{host}:{parts.port}" if parts.port else host, parts.path, "", ""))
    # The password in the query, after a ``@`` in another option (it was shown whole).
    spelled = f"{base}?user={parts.username}&password={secret}&application_name=a@b"
    for argv in (["status", "--db", spelled], ["projects", "--db", spelled], ["db", "version", "--db", spelled]):
        main(argv)
        captured = capsys.readouterr()
        assert secret not in captured.out + captured.err


def test_a_session_login_is_not_the_servers(superuser_server, served_address):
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
    superuser_server, served_address, monkeypatch, tmp_path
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
                    "proj-1", "hi", open_store=lambda: ForemanStore(served_address), project=project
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
            "SELECT count(*) FROM pg_roles WHERE rolname = %s",
            (urlsplit(seen["env"]["FOREMAN_DB"]).username,),
        ).fetchone()[0]
    assert left == 0


def test_a_manager_session_is_given_no_database_when_no_login_can_be_made(monkeypatch, tmp_path):
    """Nothing falls back to the server's login."""

    from foreman.manager import agent as meta_agent

    assert meta_agent.manager_session_env("p", "t", None) == {
        "FOREMAN_MANAGER_SESSION": "p",
        "FOREMAN_MANAGER_TURN": "t",
    }
