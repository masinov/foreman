"""The Postgres password really never leaks (FOR-181: findings F55 to F64).

Every spelling libpq accepts for an address, the API, the environments of
agents and other children, the handed-out logins, the session role's end, and
a manager session with no login of its own.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from foreman.domain.childenv import child_environment, run_clean, without_database_env
from foreman.domain.settings import SettingsError, ProjectSettings
from foreman.manager import agent as meta_agent
from foreman.runner.base import PreflightError
from foreman.runner.env import agent_environment, resolve_env
from foreman.store import ForemanStore, redact_text, redacted_address, scrub_secrets
from foreman.store.addresses import address_secrets, handed_out_address
from foreman.store.session_login import lacks_session_database, make_session_login, sweep_session_roles
from postgres_support import login_address
from sign_in_support import signed_in_dashboard_app

PW = "Zq9Vx7Lm"

#: Every spelling found to show a password, each with the password it holds.
SPELLINGS = [
    f"postgresql://h/db?password={PW}&application_name=a@b",
    f"postgresql://h/db?password={PW}@y",
    f"postgresql:///db?host=/tmp&password={PW}&user=me@corp",
    f"postgresql://h/db?%70assword={PW}",
    f"postgresql://h/db?sslpassword={PW}",
    f"postgresql://u:{PW}@h/db?sslpassword={PW}",
    f'postgresql://u:{PW[:3]}"{PW[3:]}@h/db',
    f"postgresql://u:{PW}@h:5432/db?application_name=a@b",
    f"postgresql://u:{PW[:2]}@{PW[2:]}@h/db",
    f"postgresql://u:{PW}@[::1]:5432/db",
    f"postgres://u@h/db?PASSWORD={PW}&sslmode=require",
]


@pytest.mark.parametrize("address", SPELLINGS)
def test_every_shown_form_of_an_address_hides_its_password(address, tmp_path):
    secrets_found = address_secrets(address)
    assert secrets_found, "the password is known to be in the address"
    shown = [
        redacted_address(address),
        redact_text(f"could not connect to {address} (twice)"),
        redact_text(f'{{"database": "{address}", "x": 1}}'),
        scrub_secrets(f"driver said {address!r}", [address]),
    ]
    for text in shown:
        assert PW not in text and PW[:3] + '"' not in text, text


def test_the_shown_address_is_read_by_libpqs_rules_not_by_hand():
    assert redacted_address("postgresql://u:sec@h:5/db?sslmode=require") == "postgresql://u:***@h:5/db?sslmode=require"
    assert redacted_address("postgresql://db.example/foreman") == "postgresql://db.example/foreman"
    # An address libpq cannot read is hidden whole, not shown.
    assert PW not in redacted_address(f"postgresql://u:{PW}@h/db?bogus")


def test_a_text_with_an_address_is_redacted_where_it_stands():
    text = redact_text(f'connection to "postgresql://u:{PW}@h/db", retrying (see postgres://v:{PW}@h2/x).')
    assert PW not in text
    assert text.startswith('connection to "postgresql://u:***@h/db"')


# --- F62: the login handed out is its own ---


@pytest.mark.parametrize(
    "live",
    [
        "postgresql://admin:AdminPw1@h:5/live?password=Other2&user=sneaky&dbname=other&passfile=/x&sslmode=require",
        "postgresql://h/live?user=admin&password=AdminPw1&application_name=a@b",
        "postgresql://h/live?password=AdminPw1&user=me@corp",
    ],
)
def test_the_address_given_to_an_agent_carries_only_its_own_login(live):
    handed = handed_out_address(live, "foreman_session_x", "its-own-pw", database="copy")
    parts = urlsplit(handed)
    assert (parts.username, parts.password) == ("foreman_session_x", "its-own-pw")
    assert parts.path == "/copy"
    for leaked in ("AdminPw1", "Other2", "sneaky", "admin", "passfile", "dbname", "me%40corp"):
        assert leaked not in handed
    # The server and the other options stay.
    assert ("sslmode=require" in handed) == ("sslmode=require" in live)


def test_the_review_copys_address_file_is_created_private(tmp_path):
    """Not written with default permissions and then restricted."""

    source = Path(__file__).resolve().parent.parent / "foreman" / "store" / "review_copy.py"
    text = source.read_text(encoding="utf-8")
    assert "0o600" in text and "os.O_EXCL" in text
    assert "write_text(copy_address" not in text


# --- F55: every printed database line is wrapped ---


def test_every_database_line_of_the_cli_is_redacted_where_it_is_printed():
    root = Path(__file__).resolve().parent.parent / "foreman" / "cli"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in re.finditer(r"Database: \{([^}]*)\}", line):
                if not match.group(1).startswith("redacted_address("):
                    offenders.append(f"{path.name}:{number}")
    assert offenders == []


def test_print_lines_redacts_what_it_prints(capsys):
    from foreman.cli.common import print_lines, print_stream_lines

    print_lines(f"x postgresql://u:{PW}@h/db y")
    print_stream_lines(f"x postgresql://u:{PW}@h/db y")
    assert PW not in capsys.readouterr().out


def test_an_error_of_a_command_is_scrubbed_of_the_address_it_was_given(capsys, monkeypatch):
    from foreman.cli import parser as cli_parser

    def boom(_args):
        raise RuntimeError(f"cannot reach postgresql://u:{PW}@h/db and {PW} again")

    monkeypatch.setattr(cli_parser, "build_parser", lambda: _parser_running(boom))
    code = cli_parser.main(["x", "--db", f"postgresql://u:{PW}@h/db"])
    captured = capsys.readouterr()
    assert code != 0
    assert PW not in captured.out + captured.err


def _parser_running(handler):
    import argparse

    parser = argparse.ArgumentParser(prog="foreman")
    sub = parser.add_subparsers()
    command = sub.add_parser("x")
    command.add_argument("--db")
    command.set_defaults(handler=handler, command_path=None)
    return parser


# --- F60: no child gets the address ---

ADDRESS = f"postgresql://postgres:{PW}@127.0.0.1:5432/foreman"


def test_a_variable_holding_the_address_is_dropped_whatever_it_is_called(monkeypatch):
    from foreman.domain import childenv

    monkeypatch.setattr(childenv, "_OPENED_ADDRESSES", set())
    monkeypatch.setattr(childenv, "_OPENED_SECRETS", set())
    childenv.register_database_address(ADDRESS, [PW])
    environ = {
        "FOREMAN_DATABASE_URL": ADDRESS,
        "FOREMAN_DB": "/x.db",
        "FOREMAN_DASHBOARD_DB_PATH": ADDRESS,
        "DBX": ADDRESS,
        "WRAPPED": f"host=1 url={ADDRESS}",
        "PGPASSWORD": PW,
        "KEEP": "1",
        # The code a project builds has a database address of its own.
        "DATABASE_URL": "postgres://app:other@db/app",
    }
    assert without_database_env(environ) == {"KEEP": "1", "DATABASE_URL": "postgres://app:other@db/app"}


def test_a_role_cannot_hand_the_address_to_its_agent(monkeypatch):
    monkeypatch.setenv("FOREMAN_DATABASE_URL", ADDRESS)
    monkeypatch.setenv("FOREMAN_DASHBOARD_DB_PATH", ADDRESS)
    for name in ("FOREMAN_DATABASE_URL", "FOREMAN_DB", "FOREMAN_DASHBOARD_DB_PATH"):
        with pytest.raises(PreflightError):
            resolve_env({"DBX": f"env:{name}"})
        with pytest.raises(PreflightError):
            resolve_env({"DBX": f"env:{name}?fallback"})
    # A project cannot pass them through either.
    for name in ("FOREMAN_DATABASE_URL", "FOREMAN_DB", "FOREMAN_DASHBOARD_DB_PATH"):
        with pytest.raises(SettingsError):
            ProjectSettings.from_raw({"agent_env_passthrough": [name]})


def test_no_agent_step_environment_holds_the_stores_address(monkeypatch):
    from foreman.domain.childenv import register_database_address
    from foreman.engine import agent_step

    register_database_address(ADDRESS)
    monkeypatch.setenv("OPENAI_SPELLING", ADDRESS)  # a prefix the runner passes through
    environment = agent_environment(agent_step.without_database_env({"EXTRA": ADDRESS, "X": "1"}))
    assert not [v for v in environment.values() if PW in v]


def test_the_children_of_the_engine_are_given_no_address(monkeypatch):
    monkeypatch.setenv("FOREMAN_DATABASE_URL", ADDRESS)
    monkeypatch.setenv("FOREMAN_DASHBOARD_DB_PATH", ADDRESS)
    monkeypatch.setenv("SOMETHING_ELSE", ADDRESS)
    from foreman.domain.childenv import register_database_address

    register_database_address(ADDRESS)
    assert PW not in "".join(child_environment().values())
    done = run_clean(["env"], capture_output=True, text=True)
    assert PW not in done.stdout and "SOMETHING_ELSE" not in done.stdout
    # git, which runs hooks, is one of them.
    from foreman.repo import git

    seen: dict = {}
    real = subprocess.run

    def spy(*args, **kwargs):
        seen["env"] = kwargs.get("env")
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    git.run_git(".", "--version")
    assert seen["env"] is not None and PW not in "".join(seen["env"].values())
    assert seen["env"]["FOREMAN_AGENT_STEP"] == "1"


# --- F58: the API ---


def test_no_api_response_carries_a_database_addresss_password(served_login):
    import httpx

    from foreman.store import database_display

    address, password = served_login
    with ForemanStore(address) as store:
        store.initialize()
    assert password not in database_display(address)
    app = signed_in_dashboard_app(address)
    seen = []

    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8123") as client:
            for path, operations in app.openapi()["paths"].items():
                if "get" in operations and "{" not in path:
                    response = await client.get(path)
                    seen.append(path)
                    assert password not in response.text, path

    asyncio.run(run())
    assert any(path.endswith("/machine") for path in seen)


# --- F59: the session role ---


def _role_exists(address: str, role: str) -> bool:
    with ForemanStore(address) as store:
        return store._connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is not None


def test_a_session_role_that_planted_objects_is_still_dropped_and_cannot_create_in_public(superuser_server, served_address):
    from foreman.store.addresses import address_for_database

    login = make_session_login(served_address)
    assert login is not None
    role = urlsplit(login.location).username
    try:
        with ForemanStore(login.location) as session:
            for sql in (
                "CREATE TABLE public.planted (x int)",
                "CREATE FUNCTION public.lower(varchar) RETURNS varchar LANGUAGE sql AS $$ SELECT 'x'::varchar $$",
            ):
                with pytest.raises(Exception, match="(?i)permission denied"):
                    session._connection.execute(sql)
        # Another database of the server is not Foreman's to change: the role
        # may be able to create there (before Postgres 15), and the drop cleans it.
        other = address_for_database(login.location, "postgres")
        planted_elsewhere = False
        try:
            with _connect(other) as connection:
                connection.execute(f"CREATE TABLE public.planted_by_{role} (x int)")
                planted_elsewhere = True
        except Exception:  # noqa: BLE001 - Postgres 15 and later refuse it, which is as good
            pass
        assert login.drop() is True
        assert not _role_exists(served_address, role)
        if planted_elsewhere:
            with _connect(address_for_database(served_address, "postgres")) as connection:
                left = connection.execute(
                    "SELECT 1 FROM pg_tables WHERE tablename = %s", (f"planted_by_{role}",)
                ).fetchone()
                assert left is None
    finally:
        login.drop()


def _connect(address: str):
    from contextlib import closing

    from foreman.store.postgres import PostgresConnection

    return closing(PostgresConnection(address))


def test_an_expired_session_role_left_by_a_crash_is_swept_and_only_this_installs(createrole_server, served_address):
    import uuid

    from foreman.store.session_login import session_role_prefix

    with ForemanStore(served_address) as store:
        database = store._connection.execute("SELECT current_database()").fetchone()[0]
        unique = uuid.uuid4().hex[:12]
        role = f"{session_role_prefix(database)}{unique}"
        live = f"{session_role_prefix(database)}live{unique}"
        # Another install's role (another database's name), long past its time.
        other = f"{session_role_prefix(database + '_other')}{unique}"
        store._connection.execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD 'x' VALID UNTIL '2020-01-01 00:00:00+00'")
        store._connection.execute(f"CREATE ROLE \"{live}\" LOGIN PASSWORD 'x' VALID UNTIL '2999-01-01 00:00:00+00'")
        store._connection.execute(f"CREATE ROLE \"{other}\" LOGIN PASSWORD 'x' VALID UNTIL '2020-01-01 00:00:00+00'")
    try:
        # Exactly this database's own expired role: no other worker's or install's sweep shares its name.
        assert sweep_session_roles(served_address) == 1
        assert not _role_exists(served_address, role)
        # Another manager's live session is not touched, nor is another install's role.
        assert _role_exists(served_address, live)
        assert _role_exists(served_address, other)
    finally:
        with ForemanStore(served_address) as store:
            for name in (live, role, other):
                store._connection.execute(f'DROP ROLE IF EXISTS "{name}"')


def test_a_session_login_under_a_createrole_login_that_is_no_superuser_is_dropped_or_refused(createrole_server):
    """The setup NO_SESSION_LOGIN tells people to make: CREATEROLE, no superuser, owns the database (FOR-F78)."""

    postgres_server = createrole_server

    import uuid

    from foreman.store.postgres import PostgresConnection
    from foreman.store.session_login import session_role_prefix

    name, admin_address = postgres_server.new_database(migrated=True)
    manager = f"mgr_{uuid.uuid4().hex[:10]}"
    password = f"Pw{uuid.uuid4().hex}"
    postgres_server._run(f"CREATE ROLE \"{manager}\" LOGIN CREATEROLE NOSUPERUSER PASSWORD '{password}'")
    postgres_server._run(f'ALTER DATABASE "{name}" OWNER TO "{manager}"')
    with ForemanStore(admin_address) as store:
        # From Postgres 15 ``public`` is the database owner's, so the login may make tables
        # in it now; before, everyone may unless the server took it away.
        if not store._connection.execute(
            "SELECT has_schema_privilege(%s, 'public', 'CREATE')", (manager,)
        ).fetchone()[0]:
            store._connection.execute(f'GRANT CREATE ON SCHEMA public TO "{manager}"')
        # What a deploy as that login would have made: tables it owns.
        store._connection.execute(
            "DO $$ DECLARE r record; BEGIN "
            "FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP "
            f"EXECUTE format('ALTER TABLE public.%I OWNER TO \"{manager}\"', r.tablename); END LOOP; "
            "FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP "
            f"EXECUTE format('ALTER SEQUENCE public.%I OWNER TO \"{manager}\"', r.sequencename); END LOOP; END $$"
        )
    address = login_address(admin_address, manager, password)
    login = None
    try:
        login = make_session_login(address)
        if login is not None:
            # A server whose ``public`` the login owns (Postgres 15 and later).
            with ForemanStore(login.location) as session:
                with pytest.raises(Exception, match="(?i)permission denied"):
                    session._connection.execute("CREATE TABLE public.planted (x int)")
            assert login.drop() is True
        # Never a role left behind, whichever way it went.
        left = PostgresConnection(address)
        try:
            rows = left.execute(
                "SELECT rolname FROM pg_roles WHERE rolname LIKE %s",
                (session_role_prefix(name).replace("_", "\\_") + "%",),
            ).fetchall()
        finally:
            left.close()
        assert rows == []
    finally:
        postgres_server.drop(name)
        postgres_server._run(f'DROP ROLE IF EXISTS "{manager}"')


def test_the_session_login_is_not_overridden_by_the_live_addresss_options(served_login):
    address, password = served_login
    user = urlsplit(address).username
    live = address + f"?user={user}&password={password}&application_name=a@b"
    login = make_session_login(live)
    try:
        assert login is not None
        assert password not in login.location
        assert urlsplit(login.location).username.startswith("foreman_session_")
        with ForemanStore(login.location) as session:
            assert session._connection.execute("SELECT current_user").fetchone()[0].startswith("foreman_session_")
    finally:
        if login:
            login.drop()


# --- F56, F63: a manager with no login of its own ---


def test_which_sessions_lack_a_database():
    assert lacks_session_database("postgresql://u:p@h/db", None) is True
    assert lacks_session_database("postgresql://u:p@h/db", "postgresql://r:q@h/db") is False
    assert lacks_session_database("/x/foreman.db", "/x/foreman.db") is False
    assert lacks_session_database(None, None) is False


def test_a_manager_session_without_a_login_says_so_and_runs_nothing(monkeypatch, tmp_path, database: str):
    ran: list = []

    async def fake_run(*args, **kwargs):
        ran.append(kwargs)
        yield {"type": "text_delta", "text": "must not run"}

    monkeypatch.setattr(meta_agent, "_run_claude", fake_run)
    monkeypatch.setattr(meta_agent.shutil, "which", lambda _exe: "/usr/bin/claude")
    monkeypatch.setattr(meta_agent, "session_database", lambda _location: (None, None))
    # A stale local file that the session's commands would have found.
    (tmp_path / ".foreman.db").write_bytes(b"")

    with ForemanStore(database) as real:
        real.initialize()
        from foreman.domain.models import Project

        real.save_project(Project(id="p", name="P", repo_path=str(tmp_path), workflow_id="development"))
        project = real.get_project("p")

        class OnServer:
            """The store, seen as one on a Postgres server."""

            location = "postgresql://u:p@h/db"

            def __getattr__(self, name):
                return getattr(real, name)

        async def drain():
            return [line async for line in meta_agent.process_message("p", "hi", open_store=OnServer, project=project)]

        lines = asyncio.run(drain())
    assert ran == []
    joined = "".join(lines)
    assert "CREATEROLE" in joined and '"type": "error"' in joined
    assert "must not run" not in joined


# --- F79: other spellings of the same login ---


def _registered(monkeypatch):
    from foreman.domain import childenv

    monkeypatch.setattr(childenv, "_OPENED_ADDRESSES", set())
    monkeypatch.setattr(childenv, "_OPENED_SECRETS", set())
    childenv.register_database_address(ADDRESS, [PW])


def test_every_spelling_that_holds_the_password_is_dropped(monkeypatch):
    _registered(monkeypatch)
    environ = {
        "URL": f"postgres://postgres:{PW}@127.0.0.1:5432/foreman",
        "CONNINFO": f"host=127.0.0.1 user=postgres password={PW}",
        "ANTHROPIC_NOTE": f"token then {PW} then more",
        "PGPASSFILE": "/home/x/.pgpass",
        "PGSERVICE": "prod",
        "KEEP": "1",
    }
    assert without_database_env(environ) == {"KEEP": "1"}
    assert agent_environment({k: v for k, v in environ.items() if k != "KEEP"}, host={"ANTHROPIC_NOTE": environ["ANTHROPIC_NOTE"]}) is not None
    assert PW not in "".join(agent_environment({}, host={"ANTHROPIC_NOTE": environ["ANTHROPIC_NOTE"]}).values())


def test_a_short_password_does_not_drop_an_unrelated_variable(monkeypatch):
    from foreman.domain import childenv

    monkeypatch.setattr(childenv, "_OPENED_ADDRESSES", set())
    monkeypatch.setattr(childenv, "_OPENED_SECRETS", set())
    childenv.register_database_address("postgresql://foreman:foreman@h/db", ["foreman"])
    environ = {"USER": "foreman", "CONN": "host=h user=foreman password=foreman", "URL": "pg://foreman:foreman@h/x"}
    assert without_database_env(environ) == {"USER": "foreman"}


def test_a_session_login_refused_over_schema_public_says_how_to_fix_it(createrole_server, caplog):
    """A refusal over ``public`` is logged with its fix, and the manager's message names both causes (FOR-F78)."""

    postgres_server = createrole_server

    import uuid

    from foreman.manager.agent import NO_SESSION_LOGIN

    assert "CREATEROLE" in NO_SESSION_LOGIN
    assert "REVOKE CREATE ON SCHEMA public FROM PUBLIC" in NO_SESSION_LOGIN
    name, admin_address = postgres_server.new_database(migrated=True)
    manager = f"mgr_{uuid.uuid4().hex[:10]}"
    password = f"Pw{uuid.uuid4().hex}"
    postgres_server._run(f"CREATE ROLE \"{manager}\" LOGIN CREATEROLE NOSUPERUSER PASSWORD '{password}'")
    with ForemanStore(admin_address) as store:
        # A deploy as that login: it owns the tables. ``public`` stays the
        # server's, with CREATE for everyone, which the login cannot revoke (as
        # before Postgres 15, where ``public`` was not the database owner's).
        if store._connection.execute(
            "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'public'"
        ).fetchone()[0] == "pg_database_owner":
            store._connection.execute("ALTER SCHEMA public OWNER TO CURRENT_USER")
        store._connection.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
        store._connection.execute(
            "DO $$ DECLARE r record; BEGIN "
            "FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP "
            f"EXECUTE format('ALTER TABLE public.%I OWNER TO \"{manager}\"', r.tablename); END LOOP; "
            "FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP "
            f"EXECUTE format('ALTER SEQUENCE public.%I OWNER TO \"{manager}\"', r.sequencename); END LOOP; END $$"
        )
    postgres_server._run(f'ALTER DATABASE "{name}" OWNER TO "{manager}"')
    address = login_address(admin_address, manager, password)
    try:
        with caplog.at_level("WARNING", logger="foreman.store.session_login"):
            assert make_session_login(address) is None
        assert "REVOKE CREATE ON SCHEMA public FROM PUBLIC" in caplog.text
        assert password not in caplog.text
    finally:
        postgres_server.drop(name)
        postgres_server._run(f'DROP ROLE IF EXISTS "{manager}"')
