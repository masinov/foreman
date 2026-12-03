"""The Postgres schema is SQLite's: tables, columns, keys, indexes, defaults, checks, triggers.

The baseline migration (``foreman/store/postgres_migrations.py``) builds on
Postgres what SQLite's migrations built at the same version, and every later
migration is written for both. This compares what the two databases hold, so a
difference in either fails here.

* **Types** are exact. SQLite declares TEXT, INTEGER and REAL; Postgres holds
  them as ``text``, ``bigint`` (SQLite's INTEGER is 64-bit: ``integer`` would
  refuse a priority SQLite takes) and ``double precision``, except the columns
  of ``tests/schema_types.py`` (times, JSON, flags), which name theirs. A
  ``timestamptz`` turned into ``text`` is a difference, as is a ``varchar``.
* **Expressions** (CHECKs, partial-index predicates) are compared as Postgres
  writes them: SQLite's text is given to Postgres, in a scratch table that is
  rolled back, and what it deparses is compared with the constraint or index
  that is there, so layout, casts and ``IN`` against ``= ANY`` do not count and
  a changed operator, literal or grouping does. SQLite keeps some CHECKs as
  ``*_guard`` triggers; the guard's condition negated is the check.
* **Keys and indexes**: foreign key actions (``ON DELETE``, ``ON UPDATE``) and
  whether they are deferrable; an index's method (btree) and each column's order;
  each column's collation (the database's own, byte order).
* **Triggers** that do work (the merge triggers): table, timing, event, the
  function each calls, and that its body is the one the migrations define.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from schema_types import SPECIAL_TYPES
from sqlite_reasons import SCHEMA_COMPARISON

from foreman.store import ForemanStore
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS

pytestmark = pytest.mark.sqlite_only(SCHEMA_COMPARISON)

_ACTIONS = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
#: What SQLite's declared type is in Postgres unless ``SPECIAL_TYPES`` says otherwise.
_PLAIN_PG_TYPE = {"TEXT": "text", "INTEGER": "bigint", "REAL": "double precision"}
#: What a column of ``SPECIAL_TYPES`` is declared as in SQLite.
_SPECIAL_SQLITE_TYPE = {"timestamp with time zone": "TEXT", "json": "TEXT", "boolean": "INTEGER"}
#: The function the SQLite merge triggers stand for.
_MERGE_FUNCTION = "events_record_merge"

_CAST = re.compile(r"::\s*[a-z_]+(?:\s+[a-z_]+)*(?:\[\])?", re.IGNORECASE)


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


def _as_postgres(expression: str) -> str:
    """SQLite's expression in the words Postgres has for it: ``x IS 'a'`` is ``COALESCE(x = 'a', false)``."""

    return re.sub(r"(\w+)\s+IS\s+('[^']*')", r"COALESCE(\1 = \2, false)", expression)


def negated(condition: str) -> str:
    """The CHECK a guard's WHEN condition stands for: its negation, for the two shapes the guards use."""

    text = re.sub(r"\bNEW\.", "", condition).strip()
    if re.search(r"\bNOT\s+IN\b", text, re.IGNORECASE):
        return re.sub(r"\bNOT\s+IN\b", "IN", text, flags=re.IGNORECASE)
    # ``a = 'x' AND b != 'y'`` is the CHECK ``a <> 'x' OR b = 'y'`` (De Morgan).
    swapped = {"=": "<>", "<>": "=", "!=": "="}
    parts = re.split(r"\bAND\b", text, flags=re.IGNORECASE)
    return " OR ".join(
        re.sub(r"<>|!=|=", lambda m: swapped[m.group(0)], part, count=1) for part in parts
    )


def sqlite_check_texts(store: ForemanStore, table: str) -> list[str]:
    """The table's CHECKs, and the vocabulary guards (triggers) as the CHECKs they stand for."""

    connection = store._connection
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()["sql"]
    texts = [
        _balanced(sql, match.end()) for match in re.finditer(r"\bCHECK\s*(?=\()", sql)
    ]
    for row in connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ? AND name LIKE '%_guard'",
        (table,),
    ).fetchall():
        when = re.search(r"\bWHEN\b(.*?)\bBEGIN\b", row["sql"], re.DOTALL | re.IGNORECASE).group(1)
        texts.append(negated(when))
    return texts


def deparsed_checks(postgres_store: ForemanStore, table: str, texts: list[str]) -> set[str]:
    """What Postgres writes for each of ``texts`` as a CHECK of ``table``'s columns."""

    connection = postgres_store._connection
    connection.execute("BEGIN")
    try:
        connection.execute(f'CREATE TEMP TABLE _scratch (LIKE "{table}")')
        for number, text in enumerate(texts):
            connection.execute(f"ALTER TABLE _scratch ADD CONSTRAINT c{number} CHECK ({_as_postgres(text)})")
        rows = connection.execute(
            "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint "
            "WHERE conrelid = '_scratch'::regclass AND contype = 'c'"
        ).fetchall()
        return {row["d"] for row in rows}
    finally:
        connection.rollback()


def deparsed_predicate(postgres_store: ForemanStore, table: str, column: str, text: str) -> str:
    """What Postgres writes for ``text`` as the WHERE of a partial index on ``table``."""

    connection = postgres_store._connection
    connection.execute("BEGIN")
    try:
        connection.execute(f'CREATE TEMP TABLE _scratch (LIKE "{table}")')
        connection.execute(f'CREATE INDEX _scratch_index ON _scratch ("{column}") WHERE {_as_postgres(text)}')
        return connection.execute(
            "SELECT pg_get_expr(indpred, indrelid) AS p FROM pg_index "
            "WHERE indexrelid = '_scratch_index'::regclass"
        ).fetchone()["p"]
    finally:
        connection.rollback()


def _event(text: str) -> str:
    words = text.upper().split(None, 2)
    if words[0] != "UPDATE" or len(words) < 3:
        return words[0]
    return "UPDATE OF " + ",".join(sorted(c.strip().lower() for c in words[2].split(",")))


def _migration_functions() -> dict[str, str]:
    """Each function the Postgres migrations create, by name, with its body."""

    found: dict[str, str] = {}
    pattern = re.compile(
        r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(\w+)\s*\(.*?\bAS\s+(\$\w*\$)(.*?)\2",
        re.DOTALL | re.IGNORECASE,
    )
    for _, _, sql in POSTGRES_MIGRATIONS:
        for name, _, body in pattern.findall(sql):
            found[name] = body.strip()
    return found


def sqlite_triggers(store: ForemanStore) -> set[tuple[Any, ...]]:
    """(table, timing, event, function, body as migrated) of each trigger that does work."""

    found = set()
    for row in store._connection.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'trigger' AND name NOT LIKE '%_guard'"
    ).fetchall():
        match = re.search(
            r"\b(BEFORE|AFTER)\s+(INSERT|DELETE|UPDATE(?:\s+OF\s+[\w,\s]+?)?)\s+ON\b", row["sql"], re.IGNORECASE
        )
        assert row["name"].startswith("events_merge_"), f"a SQLite trigger Postgres has no function for: {row['name']}"
        found.add((row["tbl_name"], match.group(1).upper(), _event(match.group(2)), _MERGE_FUNCTION, True))
    return found


def sqlite_schema(store: ForemanStore, postgres_store: ForemanStore) -> dict[str, Any]:
    """SQLite's schema in the terms Postgres has (``postgres_store`` words its expressions)."""

    connection = store._connection
    tables: dict[str, Any] = {}
    for name in sorted(store._table_names()):
        table_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()["sql"]
        assert "COLLATE" not in table_sql.upper(), f"{name}: a column collation: extend this comparison"
        deferrable = bool(re.search(r"(?<!NOT )DEFERRABLE", table_sql, re.IGNORECASE))
        info = connection.execute(f'PRAGMA table_info("{name}")').fetchall()
        columns = {}
        for row in info:
            declared = row["type"].upper()
            special = SPECIAL_TYPES.get(f"{name}.{row['name']}")
            if special is not None:
                assert _SPECIAL_SQLITE_TYPE[special] == declared, f"{name}.{row['name']}"
            columns[row["name"]] = {
                "type": special or _PLAIN_PG_TYPE[declared],
                # A SQLite key column may hold NULL unless declared otherwise.
                "nullable": not row["notnull"] and not row["pk"],
                "default": normalized_default(row["dflt_value"]),
                "collation": None,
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
                rows[0]["on_delete"].upper(), rows[0]["on_update"].upper(), deferrable,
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
                predicate = (
                    deparsed_predicate(
                        postgres_store, name, columns_of[0], re.split(r"\bWHERE\b", sql, flags=re.IGNORECASE)[1]
                    )
                    if row["partial"] else None
                )
                orders = tuple(
                    "DESC" if x["desc"] else "ASC"
                    for x in connection.execute(f'PRAGMA index_xinfo("{row["name"]}")') if x["key"]
                )
                indexes.add((row["name"], columns_of, bool(row["unique"]), predicate, "btree", orders))
        tables[name] = {
            "columns": columns, "primary_key": primary, "foreign_keys": foreign_keys,
            "unique": unique, "indexes": indexes,
            "checks": deparsed_checks(postgres_store, name, sqlite_check_texts(store, name)),
        }
    tables["<triggers>"] = {"triggers": sqlite_triggers(store)}
    return tables


_PG_CONSTRAINTS = """
SELECT c.relname AS tbl, con.contype AS kind, con.confdeltype AS on_delete,
       con.confupdtype AS on_update, con.condeferrable AS deferrable,
       con.confrelid::regclass::text AS ref_table,
       ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
             ORDER BY k.ord) AS cols,
       ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
             ORDER BY k.ord) AS ref_cols,
       pg_get_constraintdef(con.oid) AS definition
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema() AND con.contype IN ('p', 'f', 'u', 'c')
"""

_PG_INDEXES = """
SELECT t.relname AS tbl, i.relname AS name, x.indisunique AS is_unique,
       pg_get_expr(x.indpred, x.indrelid) AS predicate, am.amname AS method,
       ARRAY(SELECT a.attname::text FROM unnest(x.indkey::int2[]) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
             ORDER BY k.ord) AS cols,
       ARRAY(SELECT CASE WHEN o.opt & 1 = 1 THEN 'DESC' ELSE 'ASC' END
             FROM unnest(x.indoption::int2[]) WITH ORDINALITY o(opt, ord) ORDER BY o.ord) AS orders
FROM pg_index x
JOIN pg_class i ON i.oid = x.indexrelid
JOIN pg_class t ON t.oid = x.indrelid
JOIN pg_am am ON am.oid = i.relam
JOIN pg_namespace n ON n.oid = t.relnamespace
WHERE n.nspname = current_schema() AND NOT x.indisprimary
  AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = x.indexrelid)
"""

_PG_TRIGGERS = """
SELECT c.relname AS tbl, pg_get_triggerdef(t.oid) AS definition, p.proname AS function, p.prosrc AS body
FROM pg_trigger t
JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_proc p ON p.oid = t.tgfoid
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
        "SELECT table_name, column_name, is_nullable, data_type, column_default, collation_name "
        "FROM information_schema.columns WHERE table_schema = current_schema()"
    ).fetchall():
        if row["table_name"] in tables:
            tables[row["table_name"]]["columns"][row["column_name"]] = {
                "type": row["data_type"], "nullable": row["is_nullable"] == "YES",
                "default": normalized_default(row["column_default"]),
                "collation": row["collation_name"],
            }
    for row in connection.execute(_PG_CONSTRAINTS).fetchall():
        table = tables[row["tbl"]]
        columns = tuple(row["cols"])
        if row["kind"] == "p":
            table["primary_key"] = columns
        elif row["kind"] == "u":
            table["unique"].add(columns)
        elif row["kind"] == "c":
            table["checks"].add(row["definition"])
        else:
            table["foreign_keys"].add((
                columns, row["ref_table"], tuple(row["ref_cols"]), _ACTIONS[row["on_delete"]],
                _ACTIONS[row["on_update"]], bool(row["deferrable"]),
            ))
    for row in connection.execute(_PG_INDEXES).fetchall():
        tables[row["tbl"]]["indexes"].add((
            row["name"], tuple(row["cols"]), bool(row["is_unique"]), row["predicate"],
            row["method"], tuple(row["orders"]),
        ))
    migrated = _migration_functions()
    triggers = set()
    for row in connection.execute(_PG_TRIGGERS).fetchall():
        match = re.search(r" (BEFORE|AFTER) (.*?) ON ", row["definition"])
        triggers.add((
            row["tbl"], match.group(1), _event(match.group(2)), row["function"],
            migrated.get(row["function"]) == row["body"].strip(),
        ))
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
    sqlite = sqlite_schema(sqlite_store, postgres_store)
    assert differences(sqlite, postgres_schema(postgres_store)) == []


def test_every_special_type_is_a_column_that_exists(both) -> None:
    _, postgres_store = both
    schema = postgres_schema(postgres_store)
    for key, expected in SPECIAL_TYPES.items():
        table, column = key.split(".")
        assert schema[table]["columns"][column]["type"] == expected, key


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
    # What the second review found the comparison still missed (review of f83daf8):
    # a CHECK with an operator or a literal swapped, or regrouped
    (
        (
            "ALTER TABLE sprints DROP CONSTRAINT sprints_backlog_status",
            "ALTER TABLE sprints ADD CONSTRAINT sprints_backlog_status CHECK (kind = 'backlog' OR status = 'planned')",
        ),
        "sprints checks",
    ),
    (
        (
            "ALTER TABLE projects DROP CONSTRAINT projects_autonomy_level_check",
            "ALTER TABLE projects ADD CONSTRAINT projects_autonomy_level_check CHECK "
            "(autonomy_level IN ('directed', 'supervised', 'automatic'))",
        ),
        "projects checks",
    ),
    (
        (
            "ALTER TABLE findings DROP CONSTRAINT findings_check2",
            "ALTER TABLE findings ADD CONSTRAINT findings_check2 CHECK (duplicate_of IS NULL AND duplicate_of <> id)",
        ),
        "findings checks",
    ),
    # a type that is not the one SQLite's declaration stands for
    (("ALTER TABLE tasks ALTER COLUMN created_at TYPE text USING created_at::text",), "tasks.created_at"),
    (("ALTER TABLE tasks ALTER COLUMN labels_json TYPE text USING labels_json::text",), "tasks.labels_json"),
    (("ALTER TABLE tasks ALTER COLUMN runs_pruned DROP DEFAULT", "ALTER TABLE tasks ALTER COLUMN runs_pruned TYPE integer USING runs_pruned::integer"), "tasks.runs_pruned"),
    (("ALTER TABLE tasks ALTER COLUMN title TYPE varchar(20)",), "tasks.title"),
    # a foreign key's other actions
    (
        (
            "ALTER TABLE tasks DROP CONSTRAINT tasks_sprint_id_fkey",
            "ALTER TABLE tasks ADD CONSTRAINT tasks_sprint_id_fkey FOREIGN KEY (sprint_id) "
            "REFERENCES sprints(id) ON UPDATE CASCADE",
        ),
        "tasks foreign_keys",
    ),
    (
        (
            "ALTER TABLE tasks DROP CONSTRAINT tasks_sprint_id_fkey",
            "ALTER TABLE tasks ADD CONSTRAINT tasks_sprint_id_fkey FOREIGN KEY (sprint_id) "
            "REFERENCES sprints(id) DEFERRABLE INITIALLY DEFERRED",
        ),
        "tasks foreign_keys",
    ),
    # a trigger that calls another function, and a function whose body was changed
    (
        (
            "CREATE FUNCTION another_function() RETURNS trigger LANGUAGE plpgsql AS $b$ BEGIN RETURN NULL; END $b$",
            "DROP TRIGGER events_merge_records ON events",
            "CREATE TRIGGER events_merge_records AFTER INSERT ON events "
            "FOR EACH ROW EXECUTE FUNCTION another_function()",
        ),
        "<triggers>",
    ),
    (
        (
            "CREATE OR REPLACE FUNCTION events_record_merge() RETURNS trigger LANGUAGE plpgsql "
            "AS $b$ BEGIN RETURN NULL; END $b$",
        ),
        "<triggers>",
    ),
    # an index of another method or order, and a column of another collation
    (
        ("DROP INDEX idx_tasks_sprint", "CREATE INDEX idx_tasks_sprint ON tasks USING hash (sprint_id)"),
        "idx_tasks_sprint",
    ),
    (
        ("DROP INDEX idx_events_task", "CREATE INDEX idx_events_task ON events(task_id DESC, timestamp)"),
        "idx_events_task",
    ),
    (('ALTER TABLE tasks ALTER COLUMN title TYPE text COLLATE "POSIX"',), "tasks.title"),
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


@pytest.mark.parametrize(
    ("statements", "expected"), _CHANGES, ids=[f"{n}-{c[0][-1][:50]}" for n, c in enumerate(_CHANGES)]
)
def test_the_comparison_sees_a_difference_in_each_part(both, statements, expected) -> None:
    sqlite_store, postgres_store = both
    sqlite = sqlite_schema(sqlite_store, postgres_store)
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
