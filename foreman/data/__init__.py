"""Files Foreman ships with: role and workflow definitions, scaffold templates.

They live inside the package so an installed Foreman has them. ``DATA_DIR`` is
where they are on disk.

The shipped definitions are part of the program's code, so a process reads
them when it reads its code: once, as this module is imported. A checkout that
moves on under a running engine or dashboard (Foreman merging a change to
itself) then never gives that process a definition its code does not know.
"""

from __future__ import annotations

from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
ROLES_DIR = DATA_DIR / "roles"
WORKFLOWS_DIR = DATA_DIR / "workflows"
TEMPLATES_DIR = DATA_DIR / "templates"


def _read_definitions(directory: Path) -> dict[Path, str]:
    return {path: path.read_text(encoding="utf-8") for path in sorted(directory.glob("*.toml"))}


#: The shipped definitions' files and their text, as this process started with them.
_SHIPPED: dict[Path, dict[Path, str]] = {
    directory: _read_definitions(directory) for directory in (ROLES_DIR, WORKFLOWS_DIR)
}


def definition_files(directory: Path) -> list[Path]:
    """The definition files of ``directory``, sorted: the shipped ones as the process started with them."""

    shipped = _SHIPPED.get(directory)
    return list(shipped) if shipped is not None else sorted(directory.glob("*.toml"))


def definition_text(path: Path) -> str:
    """A definition file's text: a shipped one's as the process started with it."""

    text = _SHIPPED.get(path.parent, {}).get(path)
    return text if text is not None else path.read_text(encoding="utf-8")
