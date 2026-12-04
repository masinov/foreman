"""Why a test is SQLite's alone: the reasons a ``sqlite_only`` mark may give.

``@pytest.mark.sqlite_only(REASON)`` skips a test when the suite runs on
Postgres (``FOREMAN_TEST_ENGINE=postgresql``), so it is a test nobody runs
there. A mark carries one of these reasons and is listed in
``tests/test_sqlite_only_marks.py``; a test that is not about the SQLite file
or its history does not carry one (FOR-F35).
"""

OLD_SCHEMA = (
    "old schema: builds a database at an earlier SQLite schema version with sqlite3 and "
    "migrates it up (Postgres has one baseline migration, no history)"
)
PRAGMA = "SQLite PRAGMA, WAL or busy-timeout behaviour of the database file"
FILE_BYTES = "reads or compares the bytes of the SQLite database file"
REPO_LOCAL = "repo-local discovery: the command finds a .foreman.db file in the repository"
CATALOG = (
    "reads SQLite's own catalog (sqlite_master, PRAGMA table_info/index_list/foreign_key_list, "
    "EXPLAIN QUERY PLAN); tests/test_postgres_schema.py compares the two engines' schemas"
)
REVIEW_COPY = "SQLite review copy: works on the copy file with sqlite3"
SQLITE_STORE = (
    "a store on a file path: the test is about a SQLite store never starting a container, "
    "and under FOREMAN_TEST_ENGINE=postgresql every path store is Postgres"
)
DROPS_A_GUARD = "drops a SQLite trigger (the vocabulary guard); a Postgres CHECK is not dropped that way"
MIGRATION_HISTORY = (
    "SQLite's migration numbers and a failed migration of its history; "
    "tests/test_store_engines.py covers both engines"
)
SCHEMA_COMPARISON = (
    "compares SQLite's own schema with Postgres's; under FOREMAN_TEST_ENGINE=postgresql every "
    "store would be Postgres, and the SQLite run (with a Postgres to compare) covers it"
)

REASONS = {
    name: text for name, text in globals().items() if name.isupper() and isinstance(text, str)
}
