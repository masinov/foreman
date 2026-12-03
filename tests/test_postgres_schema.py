"""The Postgres schema is SQLite's: tables, columns, keys, indexes, defaults, checks, triggers.

The baseline migration (``foreman/store/postgres_migrations.py``) builds on
Postgres what SQLite's migrations built at the same version, and every later
migration is written for both. This compares what the two databases hold, so a
difference in either fails here. Types are compared by kind (text, whole number,
real): times, JSON and flags are text or integers in SQLite and ``timestamptz``,
``json`` and ``boolean`` in Postgres, by design. A whole number's width is
compared: SQLite's INTEGER holds 64 bits, so Postgres's must be ``bigint``
(``integer`` would refuse a priority SQLite takes).

Also compared: each column's default; each table's CHECKs (SQLite keeps some as
``*_guard`` triggers, the guard's condition negated is the check); each index's
WHERE; and the triggers that do work (the merge triggers), by table, timing and
event. A trigger's body is behaviour, and the merge tests run on both engines.
"""

from __future__ import annotations

from typing import Any

import re

import pytest
from sqlite_reasons import SCHEMA_COMPARISON

from foreman.store import ForemanStore

pytestmark = pytest.mark.sqlite_only(SCHEMA_COMPARISON)

_ACTIONS = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
_PG_KIND = {
    "text": "text",
    "timestamp with time zone": "text",
    "json": "text",
    "jsonb": "text",
    "integer": "integer, 32 bits",
    "bigint": "integer",
    "smallint": "integer, 16 bits",
    "boolean": "integer",
    "double precision": "real",
}
_SQLITE_KIND = {"TEXT": "text", "INTEGER": "integer", "REAL": "real"}


# --- Comparing expressions: defaults, CHECKs, predicates --------------------------------
#
# The two engines write the same expression differently (``x IN ('a')`` and
# ``x = ANY (ARRAY['a'::text])``, ``0`` and ``false``). Both are cut into tokens and
# the casts, parentheses and the spelling of IN dropped; what is left (names,
# literals, operators) is compared as a sorted list, so a changed literal, column or
# operator shows and a different layout does not.

_CAST = re.compile(r"::\s*[a-z_]+(?:\s+[a-z_]+)*(?:\[\])?", re.IGNORECASE)
_ANY_ARRAY = re.compile(r"=\s*ANY\s*\(\s*(?:\()?ARRAY\[(.*?)\](?:\)(?:::text\[\])?)?\s*\)", re.IGNORECASE | re.DOTALL)
_NULL_SAFE = re.compile(r"COALESCE\(\(?\s*(\w+)\s*=\s*('[^']*')\s*\)?\s*,\s*false\s*\)", re.IGNORECASE)
_TOKEN = re.compile(r"'(?:[^']|'')*'|<>|!=|<=|>=|=|<|>|\w+")
_SYNONYMS = {"false": "0", "true": "1", "!=": "<>"}


def normalized(expression: str) -> tuple[str, ...]:
    text = _CAST.sub("", expression)
    text = _ANY_ARRAY.sub(lambda m: f" IN ({m.group(1)}) ", text)
    # SQLite's null-safe ``x IS 'a'`` is Postgres's ``COALESCE(x = 'a', false)``.
    text = _NULL_SAFE.sub(lambda m: f"{m.group(1)} IS {m.group(2)}", text)
    tokens = [_SYNONYMS.get(t.lower(), t) if not t.startswith("'") else t for t in _TOKEN.findall(text)]
    tokens = [t.lower() if not t.startswith("'") else t for t in tokens]
    return tuple(sorted(tokens))


def normalized_default(default: str | None) -> Any:
    if default is None:
        return None
    text = _CAST.sub("", default).strip()
    lowered = text.lower()
    if lowered in ("false", "true"):
        text = "1" if lowered == "true" else "0"
    try:
        return repr(float(text))
    except ValueError:
        return text


def _balanced(text: str, start: int) -> str:
    """The text inside the parentheses that open at ``start``."""

    depth, quote = 0, False
    for index in range(start, len(text)):
        char = text[index]
        if char == "'":
            quote = not quote
        elif not quote and char == "(":
            depth += 1
        elif not quote and char == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index]
    raise ValueError(text)


def sqlite_checks(store: ForemanStore, table: str) -> set[tuple[str, ...]]:
    """The table's CHECKs, and the vocabulary guards (triggers) as the CHECKs they stand for."""

    connection = store._connection
    checks: set[tuple[str, ...]] = set()
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()["sql"]
    for match in re.finditer(r"\bCHECK\s*(?=\()", sql):
        checks.add(normalized(_balanced(sql, match.end())))
    for row in connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ? AND name LIKE '%_guard'",
        (table,),
    ).fetchall():
        when = re.search(r"\bWHEN\b(.*?)\bBEGIN\b", row["sql"], re.DOTALL | re.IGNORECASE).group(1)
        checks.add(negated(when))
    return checks


def negated(condition: str) -> tuple[str, ...]:
    """The CHECK a guard's WHEN condition stands for: its negation, for the two shapes used."""

    text = re.sub(r"\bNEW\.", "", condition)
    if re.search(r"\bNOT\s+IN\b", text, re.IGNORECASE):
        return normalized(re.sub(r"\bNOT\s+IN\b", "IN", text, flags=re.IGNORECASE))
    # ``a = 'x' AND b != 'y'`` is the CHECK ``a <> 'x' OR b = 'y'`` (De Morgan).
    swapped = {"=": "<>", "<>": "=", "!=": "="}
    parts = re.split(r"\bAND\b", text, flags=re.IGNORECASE)
    flipped = []
    for part in parts:
        flipped.append(re.sub(r"<>|!=|=", lambda m: swapped[m.group(0)], part, count=1))
    return normalized(" OR ".join(flipped))


def sqlite_triggers(store: ForemanStore) -> set[tuple[str, str, str]]:
    """(table, timing, event) of each trigger that does work; the guards are checks."""

    found = set()
    for row in store._connection.execute(
        "SELECT tbl_name, sql FROM sqlite_master WHERE type = 'trigger' AND name NOT LIKE '%_guard'"
    ).fetchall():
        match = re.search(r"\b(BEFORE|AFTER)\s+(INSERT|DELETE|UPDATE(?:\s+OF\s+[\w,\s]+?)?)\s+ON\b", row["sql"], re.IGNORECASE)
        found.add((row["tbl_name"], match.group(1).upper(), _event(match.group(2))))
    return found


def _event(text: str) -> str:
    words = text.upper().split(None, 2)
    if words[0] != "UPDATE" or len(words) < 3:
        return words[0]
    return "UPDATE OF " + ",".join(sorted(c.strip().lower() for c in words[2].split(",")))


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
                "default": normalized_default(row["dflt_value"]),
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
                sql = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?", (row["name"],)
                ).fetchone()["sql"]
                predicate = normalized(re.split(r"\bWHERE\b", sql, flags=re.IGNORECASE)[1]) if row["partial"] else ()
                indexes.add((row["name"], columns_of, bool(row["unique"]), predicate))
        tables[name] = {
            "columns": columns, "primary_key": primary, "foreign_keys": foreign_keys,
            "unique": unique, "indexes": indexes, "checks": sqlite_checks(store, name),
        }
    tables["<triggers>"] = {"triggers": sqlite_triggers(store)}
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
       pg_get_expr(x.indpred, x.indrelid) AS predicate,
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

_PG_CHECKS = """
SELECT c.relname AS tbl, pg_get_constraintdef(con.oid) AS definition
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema() AND con.contype = 'c'
"""

_PG_TRIGGERS = """
SELECT c.relname AS tbl, pg_get_triggerdef(t.oid) AS definition
FROM pg_trigger t
JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema() AND NOT t.tgisinternal
"""


def postgres_schema(store: ForemanStore) -> dict[str, Any]:
    connection = store._connection
    tables: dict[str, Any] = {}
    for name in sorted(store._table_names()):
        tables[name] = {
            "columns": {}, "primary_key": (), "foreign_keys": set(), "unique": set(),
            "indexes": set(), "checks": set(),
        }
    for row in connection.execute(
        "SELECT table_name, column_name, is_nullable, data_type, column_default "
        "FROM information_schema.columns WHERE table_schema = current_schema()"
    ).fetchall():
        if row["table_name"] in tables:
            tables[row["table_name"]]["columns"][row["column_name"]] = {
                "kind": _PG_KIND[row["data_type"]], "nullable": row["is_nullable"] == "YES",
                "default": normalized_default(row["column_default"]),
            }
    for row in connection.execute(_PG_CHECKS).fetchall():
        if row["tbl"] in tables:
            tables[row["tbl"]]["checks"].add(normalized(row["definition"].removeprefix("CHECK")))
    triggers = set()
    for row in connection.execute(_PG_TRIGGERS).fetchall():
        match = re.search(r" (BEFORE|AFTER) (.*?) ON ", row["definition"])
        triggers.add((row["tbl"], match.group(1), _event(match.group(2))))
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
        predicate = normalized(row["predicate"]) if row["predicate"] else ()
        tables[row["tbl"]]["indexes"].add(
            (row["name"], tuple(row["cols"]), bool(row["is_unique"]), predicate)
        )
    tables["<triggers>"] = {"triggers": triggers}
    return tables


def differences(left: dict[str, Any], right: dict[str, Any]) -> list[str]:
    """Each difference between SQLite's schema (left) and Postgres's (right), as a line."""

    found: list[str] = []
    for table in sorted(set(left) | set(right)):
        if table not in left or table not in right:
            found.append(f"table {table}: only in {'Postgres' if table in right else 'SQLite'}")
            continue
        for part in left[table]:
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


_CHANGES = (
    (("ALTER TABLE tasks ALTER COLUMN title DROP NOT NULL",), "tasks.title"),
    (("ALTER TABLE tasks ADD COLUMN extra TEXT",), "tasks.extra"),
    (("ALTER TABLE tasks ALTER COLUMN priority TYPE TEXT",), "tasks.priority"),
    (("DROP INDEX idx_tasks_sprint",), "idx_tasks_sprint"),
    (("ALTER TABLE tasks DROP CONSTRAINT tasks_sprint_id_fkey",), "tasks foreign_keys"),
    (("ALTER TABLE findings DROP CONSTRAINT findings_project_id_finding_key_key",), "findings unique"),
    (("ALTER TABLE agent_task_filings DROP CONSTRAINT agent_task_filings_pkey",), "agent_task_filings primary_key"),
    (("DROP TABLE task_merges",), "task_merges: only in SQLite"),
    # What the first version of this comparison did not see (FOR-F34):
    (("ALTER TABLE tasks ALTER COLUMN status SET DEFAULT 'blocked'",), "tasks.status"),
    (("ALTER TABLE tasks ALTER COLUMN labels_json DROP DEFAULT",), "tasks.labels_json"),
    (("ALTER TABLE tasks ALTER COLUMN priority TYPE INTEGER",), "tasks.priority"),
    (("ALTER TABLE runs ALTER COLUMN token_count TYPE INTEGER",), "runs.token_count"),
    (("ALTER TABLE tasks DROP CONSTRAINT tasks_status_check",), "tasks checks"),
    (
        (
            "ALTER TABLE tasks DROP CONSTRAINT tasks_status_check",
            "ALTER TABLE tasks ADD CONSTRAINT tasks_status_check CHECK (status IN ('todo', 'done'))",
        ),
        "tasks checks",
    ),
    (("ALTER TABLE sprints DROP CONSTRAINT sprints_backlog_status",), "sprints checks"),
    (("ALTER TABLE findings DROP CONSTRAINT findings_check",), "findings checks"),
    (("DROP TRIGGER events_merge_records ON events",), "<triggers>"),
    (("DROP TRIGGER events_merge_records_on_update ON events",), "<triggers>"),
    (
        (
            "DROP INDEX idx_leases_expires",
            "CREATE INDEX idx_leases_expires ON leases(expires_at) WHERE status = 'released'",
        ),
        "idx_leases_expires",
    ),
    (
        (
            "DROP INDEX idx_tasks_task_key_unique",
            "CREATE UNIQUE INDEX idx_tasks_task_key_unique ON tasks(project_id, task_key)",
        ),
        "idx_tasks_task_key_unique",
    ),
)


@pytest.mark.parametrize(("statements", "expected"), _CHANGES, ids=[c[0][0][:60] for c in _CHANGES])
def test_the_comparison_sees_a_difference_in_each_part(both, statements, expected) -> None:
    sqlite_store, postgres_store = both
    sqlite = sqlite_schema(sqlite_store)
    connection = postgres_store._connection
    # DDL is transactional on Postgres: the change is looked at, then undone.
    connection.execute("BEGIN")
    for statement in statements:
        connection.execute(statement)
    lines = differences(sqlite, postgres_schema(postgres_store))
    connection.rollback()
    assert any(expected in line for line in lines), (statements, lines)
    assert differences(sqlite, postgres_schema(postgres_store)) == []


def test_a_priority_that_fits_on_sqlite_fits_on_postgres(both) -> None:
    """The reason integer width is compared: SQLite's INTEGER is 64-bit."""

    from foreman.domain.models import Project, Sprint, Task

    for store in both:
        store.save_project(Project(id="p", name="P", repo_path="/tmp/p", workflow_id="w"))
        store.save_sprint(Sprint(id="s", project_id="p", title="S"))
        store.save_task(Task(id="t", sprint_id="s", project_id="p", title="T", priority=3_000_000_000))
        assert store.get_task("t").priority == 3_000_000_000
