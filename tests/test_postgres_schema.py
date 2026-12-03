"""The Postgres schema is SQLite's: the same tables, columns, keys and indexes.

The baseline migration (``foreman/store/postgres_migrations.py``) builds on
Postgres what SQLite's migrations built at the same version, and every later
migration is written for both. This compares what the two databases hold, so a
difference in either fails here. Types are compared by kind (text, whole number,
real): times, JSON and flags are text or integers in SQLite and ``timestamptz``,
``json`` and ``boolean`` in Postgres, by design.
"""

from __future__ import annotations

from typing import Any

import pytest

from foreman.store import ForemanStore

# It compares SQLite's own schema with Postgres's. Under FOREMAN_TEST_ENGINE=postgresql
# every store would be Postgres; the other run (SQLite, with a Postgres to compare) covers it.
pytestmark = pytest.mark.sqlite_only

_ACTIONS = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
_PG_KIND = {
    "text": "text",
    "timestamp with time zone": "text",
    "json": "text",
    "jsonb": "text",
    "integer": "integer",
    "bigint": "integer",
    "smallint": "integer",
    "boolean": "integer",
    "double precision": "real",
}
_SQLITE_KIND = {"TEXT": "text", "INTEGER": "integer", "REAL": "real"}


def sqlite_schema(store: ForemanStore) -> dict[str, Any]:
    connection = store._connection
    tables: dict[str, Any] = {}
    for name in sorted(store._table_names()):
        info = connection.execute(f'PRAGMA table_info("{name}")').fetchall()
        columns = {
            row["name"]: {
                "kind": _SQLITE_KIND[row["type"].upper()],
                # A SQLite key column may hold NULL unless declared otherwise.
                "nullable": not row["notnull"] and not row["pk"],
            }
            for row in info
        }
        primary = tuple(row["name"] for row in sorted(info, key=lambda r: r["pk"]) if row["pk"])
        foreign: dict[int, list[Any]] = {}
        for row in connection.execute(f'PRAGMA foreign_key_list("{name}")').fetchall():
            foreign.setdefault(row["id"], []).append(row)
        foreign_keys = set()
        for rows in foreign.values():
            rows.sort(key=lambda r: r["seq"])
            foreign_keys.add((
                tuple(r["from"] for r in rows), rows[0]["table"], tuple(r["to"] for r in rows),
                rows[0]["on_delete"].upper(),
            ))
        unique: set[tuple[str, ...]] = set()
        indexes = set()
        for row in connection.execute(f'PRAGMA index_list("{name}")').fetchall():
            columns_of = tuple(
                c["name"] for c in connection.execute(f'PRAGMA index_info("{row["name"]}")')
            )
            if row["origin"] == "u":
                unique.add(columns_of)
            elif row["origin"] == "c":
                indexes.add((row["name"], columns_of, bool(row["unique"]), bool(row["partial"])))
        tables[name] = {
            "columns": columns, "primary_key": primary, "foreign_keys": foreign_keys,
            "unique": unique, "indexes": indexes,
        }
    return tables


_PG_CONSTRAINTS = """
SELECT c.relname AS tbl, con.contype AS kind, con.confdeltype AS on_delete,
       con.confrelid::regclass::text AS ref_table,
       ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
             ORDER BY k.ord) AS cols,
       ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
             ORDER BY k.ord) AS ref_cols
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema() AND con.contype IN ('p', 'f', 'u')
"""

_PG_INDEXES = """
SELECT t.relname AS tbl, i.relname AS name, x.indisunique AS is_unique,
       x.indpred IS NOT NULL AS partial,
       ARRAY(SELECT a.attname::text FROM unnest(x.indkey::int2[]) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
             ORDER BY k.ord) AS cols
FROM pg_index x
JOIN pg_class i ON i.oid = x.indexrelid
JOIN pg_class t ON t.oid = x.indrelid
JOIN pg_namespace n ON n.oid = t.relnamespace
WHERE n.nspname = current_schema() AND NOT x.indisprimary
  AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = x.indexrelid)
"""

def postgres_schema(store: ForemanStore) -> dict[str, Any]:
    connection = store._connection
    tables: dict[str, Any] = {}
    for name in sorted(store._table_names()):
        tables[name] = {
            "columns": {}, "primary_key": (), "foreign_keys": set(), "unique": set(),
            "indexes": set(),
        }
    for row in connection.execute(
        "SELECT table_name, column_name, is_nullable, data_type FROM information_schema.columns "
        "WHERE table_schema = current_schema()"
    ).fetchall():
        if row["table_name"] in tables:
            tables[row["table_name"]]["columns"][row["column_name"]] = {
                "kind": _PG_KIND[row["data_type"]], "nullable": row["is_nullable"] == "YES",
            }
    for row in connection.execute(_PG_CONSTRAINTS).fetchall():
        table = tables[row["tbl"]]
        columns = tuple(row["cols"])
        if row["kind"] == "p":
            table["primary_key"] = columns
        elif row["kind"] == "u":
            table["unique"].add(columns)
        else:
            table["foreign_keys"].add(
                (columns, row["ref_table"], tuple(row["ref_cols"]), _ACTIONS[row["on_delete"]])
            )
    for row in connection.execute(_PG_INDEXES).fetchall():
        tables[row["tbl"]]["indexes"].add(
            (row["name"], tuple(row["cols"]), bool(row["is_unique"]), bool(row["partial"]))
        )
    return tables


def differences(left: dict[str, Any], right: dict[str, Any]) -> list[str]:
    """Each difference between SQLite's schema (left) and Postgres's (right), as a line."""

    found: list[str] = []
    for table in sorted(set(left) | set(right)):
        if table not in left or table not in right:
            found.append(f"table {table}: only in {'Postgres' if table in right else 'SQLite'}")
            continue
        for part in ("columns", "primary_key", "foreign_keys", "unique", "indexes"):
            if left[table][part] == right[table][part]:
                continue
            if part == "columns":
                for column in sorted(set(left[table][part]) | set(right[table][part])):
                    a, b = left[table][part].get(column), right[table][part].get(column)
                    if a != b:
                        found.append(f"{table}.{column}: SQLite {a}, Postgres {b}")
            elif isinstance(left[table][part], set):
                for item in sorted(left[table][part] - right[table][part], key=repr):
                    found.append(f"{table} {part}: only in SQLite: {item}")
                for item in sorted(right[table][part] - left[table][part], key=repr):
                    found.append(f"{table} {part}: only in Postgres: {item}")
            else:
                found.append(
                    f"{table} {part}: SQLite {left[table][part]}, Postgres {right[table][part]}"
                )
    return found


@pytest.fixture
def both(tmp_path, postgres_server):
    sqlite_store = ForemanStore(tmp_path / "foreman.db")
    sqlite_store.initialize()
    name, address = postgres_server.new_database(migrated=True)
    postgres_store = ForemanStore(address)
    postgres_store.initialize()
    yield sqlite_store, postgres_store
    sqlite_store.close()
    postgres_store.close()
    postgres_server.drop(name)


def test_the_postgres_schema_is_the_sqlite_schema(both) -> None:
    sqlite_store, postgres_store = both
    assert sqlite_store.schema_version() == postgres_store.schema_version()
    assert differences(sqlite_schema(sqlite_store), postgres_schema(postgres_store)) == []


def test_the_comparison_sees_a_difference_in_each_part(both) -> None:
    sqlite_store, postgres_store = both
    sqlite = sqlite_schema(sqlite_store)
    connection = postgres_store._connection
    for statement, expected in (
        ("ALTER TABLE tasks ALTER COLUMN title DROP NOT NULL", "tasks.title"),
        ("ALTER TABLE tasks ADD COLUMN extra TEXT", "tasks.extra"),
        ("ALTER TABLE tasks ALTER COLUMN priority TYPE TEXT", "tasks.priority"),
        ("DROP INDEX idx_tasks_sprint", "idx_tasks_sprint"),
        ("ALTER TABLE tasks DROP CONSTRAINT tasks_sprint_id_fkey", "tasks foreign_keys"),
        ("ALTER TABLE findings DROP CONSTRAINT findings_project_id_finding_key_key", "findings unique"),
        ("ALTER TABLE agent_task_filings DROP CONSTRAINT agent_task_filings_pkey", "agent_task_filings primary_key"),
        ("DROP TABLE task_merges", "task_merges: only in SQLite"),
    ):
        # DDL is transactional on Postgres: each change is looked at, then undone.
        connection.execute("BEGIN")
        connection.execute(statement)
        lines = differences(sqlite, postgres_schema(postgres_store))
        connection.rollback()
        assert any(expected in line for line in lines), (statement, lines)
    assert differences(sqlite, postgres_schema(postgres_store)) == []
