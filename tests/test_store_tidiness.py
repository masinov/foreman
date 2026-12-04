"""Small things the review of sprint 74 found, kept from coming back (FOR-F12, F14, F18)."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "foreman" / "store"


def test_no_downloaded_package_is_committed_at_the_root() -> None:
    """pip-download leftovers (psycopg's and typing_extensions' wheels) were committed once."""

    tracked = subprocess.run(
        ["git", "ls-files", "*.whl", "*.tar.gz"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    assert tracked == []
    assert not list(ROOT.glob("*.whl"))


def test_rows_is_about_rows_and_does_not_import_a_database_driver() -> None:
    tree = ast.parse((STORE / "rows.py").read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 0
    }
    assert "sqlite3" not in imported and "psycopg" not in imported


def test_store_modules_end_with_one_newline_and_the_migration_list_closes_on_its_own_line() -> None:
    for path in sorted(STORE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert text.endswith("\n") and not text.endswith("\n\n"), f"{path.name} ends untidily"
    migrations = (STORE / "postgres_migrations.py").read_text(encoding="utf-8")
    assert "    ),]" not in migrations
    assert "\n    ),\n]\n" in migrations
