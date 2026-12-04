"""Moving an install's SQLite database into Postgres: every table, every row, compared after the move."""

from __future__ import annotations

import io
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

from foreman.cli.parser import main
from foreman.domain.database_config import DatabaseConfig, read_config
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.store import ForemanStore
from foreman.store.move_to_postgres import MoveRefused, move

pytestmark = pytest.mark.usefixtures("postgres_server", "sqlite_files_are_sqlite")


@pytest.fixture
def sqlite_files_are_sqlite(monkeypatch):
    """A path opens the SQLite file itself, even where the suite runs its stores on Postgres."""

    import inspect

    from foreman.store.base import StoreBase

    # Every redirect installed (a worker's start-up hook and the suite's own) is peeled off.
    monkeypatch.setattr(StoreBase, "__init__", inspect.unwrap(StoreBase.__init__))

_IN_LIST = re.compile(r"(\w+)\s+(?:NOT\s+)?IN\s*\(([^)]*)\)", re.IGNORECASE)


def _allowed_values(sqlite: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """For each (table, column) a CHECK or a guard trigger limits, the first value it allows."""

    allowed: dict[tuple[str, str], str] = {}
    for kind, table, sql in sqlite.execute("SELECT type, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL"):
        if kind not in ("table", "trigger"):
            continue
        for column, values in _IN_LIST.findall(sql):
            column = column.split(".")[-1]
            first = re.findall(r"'([^']*)'", values)
            if first:
                allowed.setdefault((table, column), first[0])
    return allowed


def _value(table: str, column: str, kind: str, allowed: dict, row: int) -> object:
    """A value for ``table.column`` of the Postgres type ``kind``, as SQLite stores it."""

    if (table, column) in allowed:
        return allowed[(table, column)]
    if kind == "timestamp with time zone":
        return f"2026-03-30T10:00:0{row}.123456Z"
    if kind == "json":
        return json.dumps({"row": row, "text": "café \u2014 ok", "nested": [1, True, None]})
    if kind == "boolean":
        return row % 2
    if kind in ("bigint", "integer", "smallint"):
        return row * 7
    if kind in ("double precision", "real", "numeric"):
        return row + 0.5
    return f"{table}-{column}-{row}"


#: Columns the generic rows leave empty, because a CHECK rules out every one being set.
_LEFT_EMPTY = {"events": {"sprint_id"}, "findings": {"decision", "task_key", "duplicate_of"}}


def _fill_every_table(path: Path, types: dict[tuple[str, str], str]) -> None:
    """A store at the current schema with rows in every table, made from what the schema says."""

    with ForemanStore(path) as store:
        store.initialize()
        # Rows made as Foreman makes them: a project, its sprint and task, a merge event
        # (whose trigger records the merge and its review collection).
        store.save_project(Project(id="p1", name="P", repo_path="/p", workflow_id="development"))
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", task_key="P-1"))
        store.save_run(Run(
            id="r1", task_id="t1", project_id="p1", role_id="_builtin:merge", workflow_step="merge",
            agent_backend="builtin", status="completed", outcome="success", record={"kind": "merge", "fields": {}},
        ))
        store.save_event(Event(
            id="e-merge", run_id="r1", task_id="t1", project_id="p1", event_type="engine.merge",
            timestamp="2026-03-30T10:00:00Z", payload={"sha": "a" * 40, "target_before": "b" * 40},
        ))
        store.append_meta_turn(project_id="p1", role="user", text="hello\x00there")
    sqlite = sqlite3.connect(path)
    sqlite.execute("PRAGMA foreign_keys = ON")
    allowed = _allowed_values(sqlite)
    tables = [
        row[0]
        for row in sqlite.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT IN ('schema_migrations', 'sqlite_sequence')"
        )
    ]
    # Parents first, from the foreign keys.
    parents = {t: {fk[2] for fk in sqlite.execute(f'PRAGMA foreign_key_list("{t}")') if fk[2] != t} for t in tables}
    ordered: list[str] = []
    while len(ordered) < len(tables):
        ready = [t for t in tables if t not in ordered and parents[t] <= set(ordered)]
        ordered.extend(sorted(ready) or sorted(set(tables) - set(ordered)))
    for table in ordered:
        info = list(sqlite.execute(f'PRAGMA table_info("{table}")'))
        keys = {fk[3]: (fk[2], fk[4]) for fk in sqlite.execute(f'PRAGMA foreign_key_list("{table}")')}
        for row in (1, 2):
            # A row that a unique key refuses takes other parents, until one is free.
            for attempt in range(6):
                values = {}
                for _, column, declared, notnull, _default, primary in info:
                    if column in _LEFT_EMPTY.get(table, ()):
                        values[column] = None
                    elif row == 2 and not notnull and not primary:
                        values[column] = None  # the second row leaves out what may be left out
                    elif column in keys:
                        parent, parent_column = keys[column]
                        found = sqlite.execute(
                            f'SELECT "{parent_column}" FROM "{parent}" WHERE "{parent_column}" IS NOT NULL '
                            f'ORDER BY rowid LIMIT 1 OFFSET {attempt}'
                        ).fetchone()
                        values[column] = found[0] if found else None
                    else:
                        values[column] = _value(table, column, types[(table, column)], allowed, row)
                listed = ", ".join(f'"{c}"' for c in values)
                try:
                    sqlite.execute(
                        f'INSERT INTO "{table}" ({listed}) VALUES ({", ".join("?" for _ in values)})',
                        list(values.values()),
                    )
                    break
                except sqlite3.IntegrityError as exc:
                    if "UNIQUE" not in str(exc) or attempt == 5:
                        raise
    sqlite.commit()
    empty = [t for t in tables if sqlite.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] == 0]
    sqlite.close()
    assert not empty, f"the test made no row in {empty}"


def _normal(value: object) -> object:
    """A value as both engines' rows can be compared: an instant for a time, the replaced NUL."""

    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str):
        if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", value):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value.replace("\x00", "\ufffd")
    return value


def _rows(store: ForemanStore, table: str, columns: list[str]) -> list[tuple]:
    listed = ", ".join(f'"{c}"' for c in columns)
    rows = [tuple(_normal(v) for v in row) for row in store._connection.execute(f'SELECT {listed} FROM "{table}"').fetchall()]
    return sorted(rows, key=repr)


@pytest.fixture
def postgres_types(postgres_server) -> dict[tuple[str, str], str]:
    """Each column's type in a Postgres store at the current schema."""

    name, address = postgres_server.new_database(migrated=True)
    try:
        with ForemanStore(address) as store:
            return {
                (table, column): kind
                for table, column, kind in store._connection.execute(
                    "SELECT table_name, column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = current_schema()"
                ).fetchall()
            }
    finally:
        postgres_server.drop(name)


@pytest.fixture
def empty_target(postgres_server):
    name, address = postgres_server.new_database(migrated=False)
    yield address
    postgres_server.drop(name)


def test_every_row_of_every_table_is_in_postgres_after_the_move(tmp_path, empty_target, postgres_types) -> None:
    source = tmp_path / ".foreman.db"
    _fill_every_table(source, postgres_types)
    report = move(source, empty_target)
    sqlite = sqlite3.connect(source)
    tables = [
        r[0] for r in sqlite.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT IN ('sqlite_sequence')"
        )
    ]
    sqlite.close()
    assert set(report.rows) == set(tables) - {"schema_migrations"}
    with ForemanStore(source) as before, ForemanStore(empty_target) as after:
        assert after.schema_version() == before.schema_version() == report.schema_version
        # The migration ledger is each engine's own (Postgres's starts at its baseline): the versions are compared.
        for table in [t for t in tables if t != "schema_migrations"]:
            columns = [r[1] for r in before._connection.execute(f'PRAGMA table_info("{table}")').fetchall()]
            assert _rows(after, table, columns) == _rows(before, table, columns), table
        # The merge was recorded once: the trigger did not record it again.
        assert after._connection.execute("SELECT count(*) FROM task_merges WHERE event_id = 'e-merge'").fetchone()[0] == 1
        # And it works on: a new merge event is recorded by the trigger, as before.
        after.save_event(Event(
            id="e-merge-2", run_id="r1", task_id="t1", project_id="p1", event_type="engine.merge",
            timestamp="2026-03-31T10:00:00Z", payload={"sha": "c" * 40},
        ))
        assert after._connection.execute("SELECT count(*) FROM task_merges WHERE event_id = 'e-merge-2'").fetchone()[0] == 1


def test_the_move_refuses_a_target_with_tables_and_a_source_an_engine_holds(tmp_path, empty_target) -> None:
    source = tmp_path / ".foreman.db"
    with ForemanStore(source) as store:
        store.initialize()
        store.save_project(Project(id="p1", name="P", repo_path="/p", workflow_id="development"))
        store.acquire_lease(
            project_id="p1", resource_type="engine", resource_id="p1", holder_id="engine-1", lease_token="x"
        )
    with pytest.raises(MoveRefused, match="engine holds the project"):
        move(source, empty_target)
    with ForemanStore(source) as store:
        store._connection.execute("UPDATE leases SET status = 'released'")
        store._connection.commit()
    with ForemanStore(empty_target) as target:
        target._connection.execute("CREATE TABLE already_here (x int)")
        target._connection.commit()
    with pytest.raises(MoveRefused, match="already holds tables"):
        move(source, empty_target)


def test_a_source_behind_the_codes_schema_is_refused(tmp_path, empty_target) -> None:
    source = tmp_path / ".foreman.db"
    with ForemanStore(source) as store:
        store.initialize()
        store._connection.execute("DELETE FROM schema_migrations WHERE version = (SELECT max(version) FROM schema_migrations)")
        store._connection.commit()
    with pytest.raises(MoveRefused, match="foreman db migrate"):
        move(source, empty_target)


@pytest.fixture
def foremans_own_empty(createrole_server):
    """An empty database and a role made for Foreman that owns it (not a superuser): its address."""

    import uuid

    from postgres_support import login_address

    server = createrole_server
    role, password = f"fm_move_{uuid.uuid4().hex[:8]}", f"Pw{uuid.uuid4().hex}"
    name = f"foreman_move_{uuid.uuid4().hex[:8]}"
    server._run(f"CREATE ROLE \"{role}\" LOGIN CREATEROLE PASSWORD '{password}'")
    server._run(f'GRANT "{role}" TO CURRENT_USER')
    server._run(
        f'CREATE DATABASE "{name}" OWNER "{role}" TEMPLATE template0 ENCODING \'UTF8\' '
        "LC_COLLATE 'C' LC_CTYPE 'C'"
    )
    yield login_address(server.admin, role, password, name)
    server._run(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    server._run(f'DROP ROLE IF EXISTS "{role}"')


def test_the_command_moves_the_install_and_configures_it(tmp_path, foremans_own_empty, monkeypatch, capsys) -> None:
    empty_target = foremans_own_empty
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("FOREMAN_DB", raising=False)
    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    with ForemanStore(repo / ".foreman.db") as store:
        store.initialize()
        store.save_project(Project(id="p1", name="P", repo_path=str(repo), workflow_id="development"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(empty_target + "\n"))
    code = main(["db", "migrate-to-postgres", "--existing"])
    said = capsys.readouterr()
    assert code == 0, said.err
    assert empty_target.split(":")[2].split("@")[0] not in said.out + said.err  # never the password
    assert read_config() == DatabaseConfig(kind="existing", address=empty_target)
    assert (repo / ".foreman.db").is_file()  # kept as it was
    assert main(["projects", "--json"]) == 0
    assert '"p1"' in capsys.readouterr().out
