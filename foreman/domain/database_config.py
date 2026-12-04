"""Where a server's database is: Foreman's configuration, outside every repository.

``foreman db setup`` writes it (ADR-0047 §2: nobody sets up Postgres by hand) and
every command that is not told otherwise reads it. It is one file,
``$XDG_CONFIG_HOME/foreman/database.toml`` (else ``~/.config/foreman/``), the
operator's alone (``0600`` in a ``0700`` directory), because the address carries
the password of Foreman's login. A step's sandbox closes the operator's home
directory, so no agent reads it, and the CLI refuses it in a task worktree as it
refuses the repository's own database there.

What it holds:

- ``address``: the ``postgresql://`` address Foreman connects with;
- ``kind``: ``container`` (Foreman's own Postgres, which it starts) or
  ``existing`` (a server a person runs);
- for a container, ``state_dir``, where its superuser's password and its socket
  are.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from .errors import ForemanError

CONFIG_FILENAME = "database.toml"
KINDS = ("container", "existing")


class DatabaseConfigError(ForemanError):
    """The configuration cannot be read or written as it must be."""


@dataclass(frozen=True)
class DatabaseConfig:
    kind: str
    #: A ``postgresql://`` address. Carries a password: never print it whole.
    address: str
    #: Foreman's own container only: its state directory.
    state_dir: Path | None = None


def config_dir() -> Path:
    """``$XDG_CONFIG_HOME/foreman``, else ``~/.config/foreman``."""

    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "foreman"


def config_path() -> Path:
    return config_dir() / CONFIG_FILENAME


def read_config(path: Path | None = None) -> DatabaseConfig | None:
    """The configured database, or ``None`` when there is none."""

    path = path or config_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DatabaseConfigError(f"Foreman's database configuration {path} cannot be read: {exc}") from exc
    try:
        data = tomlkit.parse(text)
    except Exception as exc:  # noqa: BLE001 - tomlkit raises several kinds
        raise DatabaseConfigError(f"Foreman's database configuration {path} is not valid TOML: {exc}") from exc
    kind = str(data.get("kind", ""))
    address = str(data.get("address", ""))
    if kind not in KINDS or not address.startswith(("postgresql://", "postgres://")):
        raise DatabaseConfigError(
            f"Foreman's database configuration {path} must name a kind ({' or '.join(KINDS)}) "
            "and a postgresql:// address; run `foreman db setup` again."
        )
    state = data.get("state_dir")
    return DatabaseConfig(kind=kind, address=address, state_dir=Path(str(state)) if state else None)


def write_config(config: DatabaseConfig, *, path: Path | None = None, refuse_inside: tuple[Path, ...] = ()) -> Path:
    """Write ``config`` for the operator alone; refuse a place inside any of ``refuse_inside``.

    The file is written to a new name with mode ``0600`` and renamed over the old
    one, so it is never readable by others, not even for a moment, and never half
    written.
    """

    path = path or config_path()
    resolved = path.expanduser().resolve()
    for folder in refuse_inside:
        folder = folder.expanduser().resolve()
        if resolved == folder or folder in resolved.parents:
            raise DatabaseConfigError(
                f"Foreman's database configuration would be written inside {folder}, a repository "
                f"Foreman works on ({resolved}). It holds a password: set XDG_CONFIG_HOME to a "
                "directory outside every repository."
            )
    document = tomlkit.document()
    document.add(tomlkit.comment("Written by `foreman db setup`. It holds a password: keep it 0600."))
    document["kind"] = config.kind
    document["address"] = config.address
    if config.state_dir is not None:
        document["state_dir"] = str(config.state_dir)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(tomlkit.dumps(document))
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path
