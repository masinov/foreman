"""The store on both engines: opening, migrating and checking a database.

Each case runs on SQLite and, where a Postgres is set up (docs/TESTING.md), on
Postgres. A module of store tests joins the Postgres run when the store modules
it uses have moved (docs/guide/moving-the-store-to-postgres.md).
"""

from __future__ import annotations

import json

import pytest

from foreman.store import ForemanStore, MigrationError, SchemaVersionError
from foreman.store.postgres import redacted_address, translate_placeholders
from foreman.store.postgres_migrations import POSTGRES_BASELINE_VERSION, POSTGRES_MIGRATIONS
from foreman.store.migrations import MIGRATIONS


def test_a_new_database_is_migrated_to_the_current_schema(blank_database: str) -> None:
    with ForemanStore(blank_database) as store:
        assert store.schema_version() == 0
        applied = store.initialize()
        assert applied == [v for v, _, _ in store._dialect.migrations]
        assert store.schema_version() == store.latest_schema_version()
        store.check_schema()
        assert store.initialize() == []


def test_the_ledger_names_each_applied_migration(store: ForemanStore) -> None:
    rows = store._connection.execute(
        "SELECT version, description FROM schema_migrations ORDER BY version"
    ).fetchall()
    assert [row["version"] for row in rows] == [v for v, _, _ in store._dialect.migrations]
    assert all(row["description"] for row in rows)


def test_upgrade_of_a_current_database_applies_nothing(store: ForemanStore) -> None:
    assert store.upgrade() == []
    assert store.schema_version() == store.latest_schema_version()


def test_an_empty_database_is_refused_by_a_process_that_does_not_migrate(blank_database: str) -> None:
    with ForemanStore(blank_database) as store:
        with pytest.raises(SchemaVersionError, match="foreman db migrate"):
            store.check_schema()


def test_a_database_newer_than_the_code_is_refused(store: ForemanStore) -> None:
    newer = store.latest_schema_version() + 1
    with store._connection:
        store._connection.execute(
            "INSERT INTO schema_migrations (version, description, applied_at)"
            " VALUES (?, 'from the future', '2099-01-01T00:00:00+00:00')",
            (newer,),
        )
    with pytest.raises(SchemaVersionError, match="newer"):
        store.check_schema()


def test_a_failed_migration_leaves_the_database_as_it_was(blank_database: str) -> None:
    with ForemanStore(blank_database) as store:
        store.upgrade()
        before = store.schema_version()
        broken = [(before + 1, "breaks halfway", "CREATE TABLE half (id TEXT); SELECT * FROM nowhere;")]
        with pytest.raises(MigrationError):
            store.migrate(broken)
        assert store.schema_version() == before
        assert "half" not in store._table_names()


def test_a_write_commits_and_a_failed_one_rolls_back(store: ForemanStore) -> None:
    connection = store._connection
    with connection:
        connection.execute(
            "INSERT INTO schema_migrations (version, description, applied_at)"
            " VALUES (?, ?, ?)",
            (9001, "kept", "2026-01-01T00:00:00+00:00"),
        )
    with pytest.raises(RuntimeError):
        with connection:
            connection.execute(
                "INSERT INTO schema_migrations (version, description, applied_at)"
                " VALUES (?, ?, ?)",
                (9002, "lost", "2026-01-01T00:00:00+00:00"),
            )
            raise RuntimeError("stop")
    versions = {row["version"] for row in connection.execute("SELECT version FROM schema_migrations")}
    assert 9001 in versions and 9002 not in versions


def test_atomic_holds_writes_until_it_ends(store: ForemanStore) -> None:
    insert = "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)"
    with store.atomic(commit=False):
        with store._connection:
            store._connection.execute(insert, (9003, "dry run", "2026-01-01T00:00:00+00:00"))
        seen = store._connection.execute("SELECT 1 FROM schema_migrations WHERE version = 9003")
        assert seen.fetchone() is not None
    assert store._connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 9003"
    ).fetchone() is None
    with store.atomic():
        with store._connection:
            store._connection.execute(insert, (9004, "kept", "2026-01-01T00:00:00+00:00"))
    assert store._connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 9004"
    ).fetchone() is not None


def test_rows_read_by_name_and_by_position(store: ForemanStore) -> None:
    row = store._connection.execute(
        "SELECT version, description FROM schema_migrations ORDER BY version LIMIT 1"
    ).fetchone()
    assert row["version"] == row[0]
    assert row["description"] == row[1]
    assert set(row.keys()) == {"version", "description"}
    assert dict(row) == {"version": row[0], "description": row[1]}


def _project(store: ForemanStore, **values: object) -> None:
    columns = {
        "id": "p1", "name": "n", "repo_path": "/r", "workflow_id": "w",
        "settings_json": '{"a": 1}', "created_at": "2026-03-30T10:00:00+00:00",
        "updated_at": "2026-03-30T10:00:00Z", **values,
    }
    marks = ", ".join("?" for _ in columns)
    with store._connection:
        store._connection.execute(
            f"INSERT INTO projects ({', '.join(columns)}) VALUES ({marks})", tuple(columns.values())
        )


def test_times_and_json_read_as_text_on_both_engines(store: ForemanStore) -> None:
    _project(store)
    row = store._connection.execute(
        "SELECT created_at, updated_at, settings_json FROM projects WHERE id = ?", ("p1",)
    ).fetchone()
    assert isinstance(row["created_at"], str)
    assert row["created_at"].startswith("2026-03-30T10:00:00")
    assert row["updated_at"].startswith("2026-03-30T10:00:00")
    assert isinstance(row["settings_json"], str)
    assert json.loads(row["settings_json"]) == {"a": 1}


def test_a_time_is_the_same_instant_and_in_utc_where_the_engine_normalises_it(
    store: ForemanStore, engine: str
) -> None:
    from datetime import datetime, timedelta, timezone

    _project(store, created_at="2026-03-30T12:00:00+02:00")
    value = store._connection.execute("SELECT created_at FROM projects").fetchone()[0]
    # Python before 3.11 does not read a trailing ``Z``; Foreman's own readers
    # turn it into ``+00:00`` first, and so does this test.
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed == datetime(2026, 3, 30, 10, 0, tzinfo=timezone.utc)
    if engine == "postgresql":
        assert parsed.utcoffset() == timedelta(0)
        assert value == "2026-03-30T10:00:00Z"


def test_a_literal_percent_and_a_question_mark_in_text_are_left_alone(store: ForemanStore) -> None:
    _project(store, name="100% sure?")
    row = store._connection.execute(
        "SELECT name FROM projects WHERE name LIKE '%sure?' AND id = ? AND '50%' = '50%'", ("p1",)
    ).fetchone()
    assert row["name"] == "100% sure?"


def test_integrity_rules_hold_on_both_engines(store: ForemanStore) -> None:
    with pytest.raises(Exception) as caught:
        _project(store, autonomy_level="reckless")
    assert "Integrity" in type(caught.value).__name__ or "check" in str(caught.value).lower()
    store._connection.rollback()


def test_the_dialect_fragments_run_on_both_engines(store: ForemanStore) -> None:
    dialect = store._dialect
    _project(store, settings_json='{"sha": "abc"}', updated_at="2026-03-30T10:00:30+00:00")
    _project(store, id="p2", name="m")
    row = store._connection.execute(
        f"SELECT {dialect.json_text('settings_json', 'sha')} AS sha, "
        f"{dialect.seconds_between('updated_at', 'created_at')} AS seconds "
        "FROM projects WHERE id = 'p1'"
    ).fetchone()
    assert row["sha"] == "abc"
    assert round(float(row["seconds"])) == 30
    names = store._connection.execute(
        f"SELECT {dialect.group_concat('name', ', ')} AS names FROM projects"
    ).fetchone()["names"]
    assert sorted(names.split(", ")) == ["m", "n"]


def test_the_baseline_stands_for_a_sqlite_version_and_later_migrations_come_in_pairs() -> None:
    sqlite_versions = {v for v, _, _ in MIGRATIONS}
    postgres_versions = {v for v, _, _ in POSTGRES_MIGRATIONS}
    assert POSTGRES_BASELINE_VERSION in sqlite_versions
    later = {v for v in sqlite_versions if v > POSTGRES_BASELINE_VERSION}
    assert {v for v in postgres_versions if v > POSTGRES_BASELINE_VERSION} == later, (
        "a migration after the Postgres baseline is written for both engines, under one number"
    )
    assert min(postgres_versions) == POSTGRES_BASELINE_VERSION


def test_placeholders_are_translated_outside_quotes_only() -> None:
    assert translate_placeholders("SELECT ? , '?' , \"a?\" FROM t WHERE x LIKE '%a' AND y = ?") == (
        "SELECT %s , '?' , \"a?\" FROM t WHERE x LIKE '%%a' AND y = %s"
    )
    assert translate_placeholders("SELECT 'it''s ?' , ? -- why? 50%\n, ?") == (
        "SELECT 'it''s ?' , %s -- why? 50%%\n, %s"
    )


def test_the_password_of_an_address_is_never_shown() -> None:
    shown = redacted_address("postgresql://foreman:s3cret@db.example:5433/foreman?sslmode=require")
    assert "s3cret" not in shown
    assert shown == "postgresql://foreman:***@db.example:5433/foreman?sslmode=require"
    assert redacted_address("postgresql://db.example/foreman") == "postgresql://db.example/foreman"


def test_foreman_db_migrates_and_reports_a_database_on_either_engine(
    blank_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from foreman.cli import main

    assert main(["db", "version", "--db", blank_database]) == 0
    assert "Schema version: 0" in capsys.readouterr().out
    assert main(["db", "migrate", "--db", blank_database]) == 0
    assert "Applied" in capsys.readouterr().out
    assert main(["db", "version", "--db", blank_database, "--json"]) == 0
    reported = json.loads(capsys.readouterr().out)
    assert reported["up_to_date"] is True
    assert reported["schema_version"] == reported["latest"] > 0
    assert main(["db", "migrate", "--db", blank_database]) == 0
    assert "already up to date" in capsys.readouterr().out


def test_an_address_is_the_database_where_a_path_is_expected(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from foreman.cli.common import resolve_db_path

    address = "postgresql://u:p@localhost:5432/foreman"
    assert resolve_db_path(address) == address
    assert resolve_db_path(str(tmp_path / "a.db")) == (tmp_path / "a.db").resolve()
    monkeypatch.setenv("FOREMAN_DATABASE_URL", address)
    assert resolve_db_path(None) == address
    assert resolve_db_path(None, repo_path=tmp_path) == address
    # An explicit --db still wins over the environment.
    assert resolve_db_path(str(tmp_path / "b.db")) == (tmp_path / "b.db").resolve()
    monkeypatch.delenv("FOREMAN_DATABASE_URL")
    monkeypatch.setenv("FOREMAN_DB", address)
    assert resolve_db_path(None) == address


def test_nothing_outside_the_store_knows_the_driver_or_the_engine() -> None:
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "foreman"
    driver = re.compile(r"^\s*(?:import|from)\s+psycopg", re.MULTILINE)
    engine = re.compile(r"\b(?:_dialect|is_database_address|POSTGRES|SQLITE)\b")
    offenders = []
    for path in sorted(root.rglob("*.py")):
        if "store" in path.relative_to(root).parts[:1]:
            continue
        text = path.read_text(encoding="utf-8")
        if driver.search(text) or engine.search(text):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []


# --- The collation: Postgres sorts text by bytes, as SQLite does (FOR-F34) ---


def test_a_database_that_does_not_sort_by_bytes_is_refused(postgres_server) -> None:
    try:
        name, address = postgres_server.new_database_with_collation("en_US.utf8")
    except Exception as exc:  # noqa: BLE001 - a server without the locale
        pytest.skip(f"the server has no en_US.utf8 locale: {exc}")
    try:
        with ForemanStore(address) as store:
            for refused in (store.initialize, store.check_schema, store.upgrade):
                with pytest.raises(SchemaVersionError, match="LC_COLLATE 'C'"):
                    refused()
            assert store.schema_version() == 0, "nothing was created in it"
    finally:
        postgres_server.drop(name)


def test_a_database_that_sorts_by_bytes_is_opened(blank_database: str) -> None:
    with ForemanStore(blank_database) as store:
        store.initialize()
        if store._dialect.name != "sqlite":
            row = store._connection.execute(
                "SELECT datcollate, datctype FROM pg_database WHERE datname = current_database()"
            ).fetchone()
            assert (row["datcollate"], row["datctype"]) == ("C", "C")


# --- The seam's edge cases (FOR-F37) ---


def test_a_placeholder_is_read_in_code_only() -> None:
    cases = {
        "SELECT ? /* what? 5% */, ?": "SELECT %s /* what? 5%% */, %s",
        "SELECT /* a /* nested ? */ still ? */ ?": "SELECT /* a /* nested ? */ still ? */ %s",
        "SELECT $$ a ? b $$, ?": "SELECT $$ a ? b $$, %s",
        "SELECT $tag$ ? $tag$ || ?": "SELECT $tag$ ? $tag$ || %s",
        "SELECT E'it\\'s ?', ?": "SELECT E'it\\'s ?', %s",
        "SELECT e'\\\\', ?": "SELECT e'\\\\', %s",
        "SELECT payload ?? 'key' FROM t WHERE a = ?": "SELECT payload ? 'key' FROM t WHERE a = %s",
    }
    for given, expected in cases.items():
        assert translate_placeholders(given) == expected, given
    assert translate_placeholders("SELECT ?, ? -- ?", numbered=True) == "SELECT $1, $2 -- ?"


def test_text_that_looks_like_json_is_kept_and_a_json_column_is_cleaned(store: ForemanStore) -> None:
    from foreman.store.postgres import clean_parameter

    assert clean_parameter("[draft] \\u0000 ok") == "[draft] \\u0000 ok"
    assert clean_parameter('["\\ud83d"]', json=True) == '["\\ufffd"]'
    assert clean_parameter("a\x00b") == "a�b"
    note = "[draft] a note quoting \\u0000 and \\ud83d"
    _project(store, name=note, settings_json='{"emoji": "\\ud83d", "nul": "\\u0000"}')
    row = store._connection.execute(
        "SELECT name, settings_json FROM projects WHERE id = 'p1'"
    ).fetchone()
    assert row["name"] == note, "plain text that starts with [ is not a JSON document"
    if store._dialect.name == "sqlite":
        assert json.loads(row["settings_json"]) == {"emoji": "\ud83d", "nul": "\x00"}
    else:
        assert json.loads(row["settings_json"]) == {"emoji": "�", "nul": "�"}


def test_json_text_is_text_whatever_the_value(store: ForemanStore) -> None:
    dialect = store._dialect
    _project(store, settings_json='{"n": 5, "yes": true, "no": false, "s": "x", "none": null, "r": 1.5}')
    row = store._connection.execute(
        "SELECT " + ", ".join(
            f"{dialect.json_text('settings_json', key)} AS {key}"
            for key in ("n", "yes", "no", "s", "none", "r", "missing")
        ) + " FROM projects"
    ).fetchone()
    assert (row["n"], row["yes"], row["no"], row["s"], row["none"], row["r"], row["missing"]) == (
        "5", "true", "false", "x", None, "1.5", None
    )
    nested = store._connection.execute(
        f"SELECT {dialect.json_path_text('settings_json', 'n')} AS n, "
        f"{dialect.json_path_text('settings_json', 'yes')} AS yes FROM projects"
    ).fetchone()
    assert (nested["n"], nested["yes"]) == ("5", "true")


def test_a_statement_that_cannot_be_prepared_does_not_abort_the_open_transaction(store: ForemanStore) -> None:
    """The describe step runs inside the caller's transaction and leaves it as it was (review of f83daf8).

    On Postgres the server cannot type ``? IS NULL`` for describing, though the driver types the
    integer it is run with; the failed describe must not leave the transaction aborted.
    """

    connection = store._connection
    connection.execute("BEGIN")
    row = connection.execute("SELECT CAST(? AS TEXT) AS text, ? IS NULL AS missing", ('{"a":"\\u00e9"}', 5)).fetchone()
    assert row["text"] == '{"a":"\\u00e9"}'
    assert not row["missing"]
    assert connection.execute("SELECT 1 AS one").fetchone()["one"] == 1
    connection.rollback()
