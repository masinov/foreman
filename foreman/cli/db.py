"""The database: set a server's up, start Foreman's own, its schema version and migrations."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from ..domain.database_config import DatabaseConfig, DatabaseConfigError, config_path, read_config, write_config
from ..domain.settings import DATABASE_ENV
from ..repo.scaffold import DEFAULT_CONTEXT_DIR
from ..store import ForemanStore, redacted_address, scrub_secrets
from ..store.postgres_container import PostgresContainerError
from ..store.move_to_postgres import MoveRefused, move
from ..store.server_database import ServerContainer, check_existing, server_state_dir
from .machine import set_up_machine
from .common import (
    RUNTIME_DIR_REFUSAL,
    _inside_runtime_dir,
    add_db_option,
    add_json_option,
    discover_repo_root,
    iter_parent_paths,
    print_json,
    resolve_db_path_or_print,
    set_handler,
)

#: The legacy SQLite file moved by ``foreman db migrate-to-postgres`` (and
#: refused by ``foreman db setup`` with a pointer to it).
_LEGACY_SQLITE_FILENAME = ".foreman.db"


def handle_db_version(args: argparse.Namespace) -> int:
    """Handle ``foreman db version``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        version = store.schema_version()
        latest = store.latest_schema_version()
    if args.as_json:
        print_json({"schema_version": version, "latest": latest, "up_to_date": version == latest})
        return 0
    if version == 0:
        print(
            "Schema version: 0 "
            "(no migration applied — run `foreman db migrate`)"
        )
        return 0
    if version == latest:
        print(f"Schema version: {version} (up to date)")
    else:
        print(f"Schema version: {version} (latest available: {latest})")
    return 0


def handle_db_migrate(args: argparse.Namespace) -> int:
    """Handle ``foreman db migrate``."""

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1

    with ForemanStore(db_path) as store:
        applied = store.upgrade()
        current_version = store.schema_version()
        descriptions = store.migration_descriptions()

    if not applied:
        print(f"Schema is already up to date at version {current_version}.")
        return 0

    print(f"Applied {len(applied)} migration(s):")
    for v in applied:
        print(f"  [{v}] {descriptions.get(v, '(no description)')}")
    return 0


def _discover_legacy_sqlite_db(start_path: Path | None = None) -> Path | None:
    """Find an old repo-local SQLite file for ``foreman db migrate-to-postgres``."""

    base = start_path or Path.cwd()
    for candidate in iter_parent_paths(base):
        if candidate.name == DEFAULT_CONTEXT_DIR:
            return None
        db_path = candidate / _LEGACY_SQLITE_FILENAME
        if db_path.is_file():
            return db_path
        if (candidate / ".git").exists():
            return None
    return None


def _sqlite_in_use() -> Path | None:
    """The legacy SQLite store here, if any, for ``migrate-to-postgres`` and ``setup``'s refusal."""

    handed = (os.environ.get(DATABASE_ENV) or "").strip()
    if handed and not handed.startswith(("postgresql://", "postgres://")):
        return Path(handed)
    return _discover_legacy_sqlite_db()


def _read_address() -> str:
    """The existing server's address, from standard input: never an argument, which ``ps`` shows."""

    if sys.stdin.isatty():
        return getpass.getpass("The database's postgresql:// address (not shown): ").strip()
    return sys.stdin.readline().strip()


def handle_db_setup(args: argparse.Namespace) -> int:
    """Handle ``foreman db setup``: Foreman's own container, or an existing Postgres."""

    if _inside_runtime_dir(Path.cwd()):
        print(RUNTIME_DIR_REFUSAL, file=sys.stderr)
        return 1
    try:
        current = read_config()
    except DatabaseConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    kind = "container" if args.container else "existing"
    if current is not None and current.kind != kind:
        print(
            f"Foreman is already set up on {'its own container' if current.kind == 'container' else 'an existing server'} "
            f"({config_path()}). Moving to another database is not done by setup: remove that file only once "
            "nothing in the database is still needed.",
            file=sys.stderr,
        )
        return 1
    sqlite = _sqlite_in_use()
    if current is None and sqlite is not None:
        print(
            f"This install's database is the SQLite file {sqlite}. Setting up a server's database here would "
            "leave Foreman on an empty one: move the install with `foreman db migrate-to-postgres`, which "
            "sets the server's database up and copies everything into it.",
            file=sys.stderr,
        )
        return 1
    repo_root = discover_repo_root()
    refuse_inside = (repo_root,) if repo_root is not None else ()
    address = ""
    try:
        if args.container:
            container = ServerContainer(state_dir=current.state_dir if current else None)
            container.ensure_running()
            if args.upgrade and container.upgrade():
                print(f"The container now runs {container.image}; the data was kept.")
            address = container.foreman_address()
            config = DatabaseConfig(kind="container", address=address, state_dir=container.state_dir)
            where = f"Foreman's own Postgres in the container {container.name} (data in the volume {container.volume})"
        else:
            address = _read_address() if current is None or args.address_again else current.address
            if not address.startswith(("postgresql://", "postgres://")):
                print("That is not a postgresql:// address.", file=sys.stderr)
                return 1
            check = check_existing(address)
            for note in check.notes:
                print(f"Note: {note}")
            if check.refusals:
                for refusal in check.refusals:
                    print(refusal, file=sys.stderr)
                return 1
            config = DatabaseConfig(kind="existing", address=address)
            where = f"{redacted_address(address)} (Postgres {check.server_version})"
        with ForemanStore(config.address) as store:
            applied = store.initialize()
            version = store.schema_version()
        path = write_config(config, refuse_inside=refuse_inside)
    except (PostgresContainerError, DatabaseConfigError) as exc:
        print(scrub_secrets(str(exc), [address]), file=sys.stderr)
        return 1
    if args.as_json:
        print_json({"kind": config.kind, "config": str(path), "schema_version": version, "applied": applied})
        return 0
    print(f"Foreman's database: {where}.")
    print(f"Schema version: {version}" + (f" ({len(applied)} migration(s) applied)" if applied else " (up to date)"))
    print(f"The address and its password are in {path} (yours alone); no repository holds them.")
    # The server runs agents' steps too, unless a project sends them to a worker.
    set_up_machine(install=True, ask=True)
    return 0


def handle_db_migrate_to_postgres(args: argparse.Namespace) -> int:
    """Handle ``foreman db migrate-to-postgres``: set a server's database up and move the install into it."""

    if _inside_runtime_dir(Path.cwd()):
        print(RUNTIME_DIR_REFUSAL, file=sys.stderr)
        return 1
    try:
        current = read_config()
    except DatabaseConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if current is not None:
        print(
            f"Foreman is already set up on Postgres ({config_path()}): there is nothing to move.",
            file=sys.stderr,
        )
        return 1
    source = Path(args.source).expanduser().resolve() if args.source else _sqlite_in_use()
    if source is None:
        print(
            "No SQLite database to move was found here: run it in the repository whose `.foreman.db` "
            "Foreman uses, or name the file with --from.",
            file=sys.stderr,
        )
        return 1
    repo_root = discover_repo_root()
    refuse_inside = (repo_root,) if repo_root is not None else ()
    address = ""
    try:
        if args.container:
            container = ServerContainer()
            container.ensure_running()
            address = container.foreman_address()
            config = DatabaseConfig(kind="container", address=address, state_dir=container.state_dir)
            where = f"Foreman's own Postgres in the container {container.name} (data in the volume {container.volume})"
        else:
            address = _read_address()
            if not address.startswith(("postgresql://", "postgres://")):
                print("That is not a postgresql:// address.", file=sys.stderr)
                return 1
            check = check_existing(address)
            for note in check.notes:
                print(f"Note: {note}")
            if check.refusals:
                for refusal in check.refusals:
                    print(refusal, file=sys.stderr)
                return 1
            config = DatabaseConfig(kind="existing", address=address)
            where = f"{redacted_address(address)} (Postgres {check.server_version})"
        print(f"Moving {source} into {where}...")
        report = move(source, config.address)
        path = write_config(config, refuse_inside=refuse_inside)
    except (MoveRefused, PostgresContainerError, DatabaseConfigError) as exc:
        print(scrub_secrets(str(exc), [address]), file=sys.stderr)
        return 1
    for table, rows in report.rows.items():
        if rows:
            print(f"  {table}: {rows}")
    print(f"Moved {report.total} rows in {len(report.rows)} tables; schema version {report.schema_version}.")
    print(f"Foreman now uses that database (its address is in {path}).")
    print(f"The SQLite file {source} is kept as it was; Foreman no longer opens it.")
    return 0


def handle_db_start(args: argparse.Namespace) -> int:
    """Handle ``foreman db start``: Foreman's own container running, upgraded if asked."""

    try:
        config = read_config()
    except DatabaseConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if config is None or config.kind != "container":
        print(
            "Foreman has no container of its own here: `foreman db setup --container` makes one.",
            file=sys.stderr,
        )
        return 1
    container = ServerContainer(state_dir=config.state_dir or server_state_dir())
    try:
        container.ensure_running()
        upgraded = container.upgrade() if args.upgrade else False
    except PostgresContainerError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"The container {container.name} is running" + (f", now on {container.image}." if upgraded else "."))
    return 0


def register_db(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman db` to the parser."""

    db_parser = subparsers.add_parser("db", help="Database management commands.")
    db_commands = db_parser.add_subparsers(dest="db_command", metavar="db_command")

    db_version_parser = db_commands.add_parser(
        "version",
        help="Show the current schema version.",
    )
    add_db_option(db_version_parser)
    add_json_option(db_version_parser)
    set_handler(db_version_parser, handle_db_version, "db version")

    db_migrate_parser = db_commands.add_parser(
        "migrate",
        help="Apply pending schema migrations.",
    )
    add_db_option(db_migrate_parser)
    set_handler(db_migrate_parser, handle_db_migrate, "db migrate")

    db_setup_parser = db_commands.add_parser(
        "setup",
        help="Set up a server's database: Foreman's own Postgres in a container, or an existing one.",
        description=(
            "Set up the database Foreman uses from now on, and migrate it. With --container, "
            "Foreman starts its own Postgres (Docker or Podman), its data in a volume. With "
            "--existing, it reads the postgresql:// address of a database and a role made for it "
            "from standard input (the role owns the database and is no superuser). The address "
            "is kept in Foreman's configuration (~/.config/foreman/database.toml), outside every "
            "repository. Run again, it checks and migrates what is there."
        ),
    )
    chosen = db_setup_parser.add_mutually_exclusive_group(required=True)
    chosen.add_argument("--container", action="store_true", help="Foreman's own Postgres in a container.")
    chosen.add_argument("--existing", action="store_true", help="An existing Postgres; its address on standard input.")
    db_setup_parser.add_argument(
        "--upgrade", action="store_true",
        help="With --container: run the container on the image Foreman names now, keeping the data.",
    )
    db_setup_parser.add_argument(
        "--address-again", action="store_true",
        help="With --existing, when it is set up already: read a new address (a new password).",
    )
    add_json_option(db_setup_parser)
    set_handler(db_setup_parser, handle_db_setup, "db setup")

    db_move_parser = db_commands.add_parser(
        "migrate-to-postgres",
        help="Move this install's SQLite database into Postgres, and use Postgres from now on.",
        description=(
            "With every engine and the dashboard stopped: set up a server's database (as `foreman db "
            "setup` does, --container or --existing) and copy the SQLite database into it, every "
            "table and row, checked by count. Refused while an engine holds a project, when the "
            "SQLite database is not at schema version 48 (the last one SQLite had), or when the Postgres database "
            "is not empty. The SQLite file is only read and is kept."
        ),
    )
    target = db_move_parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--container", action="store_true", help="Into Foreman's own Postgres in a container.")
    target.add_argument("--existing", action="store_true", help="Into an existing Postgres; its address on standard input.")
    db_move_parser.add_argument(
        "--from", dest="source", metavar="PATH",
        help="The SQLite file to move (default: the one Foreman uses here).",
    )
    set_handler(db_move_parser, handle_db_migrate_to_postgres, "db migrate-to-postgres")

    db_start_parser = db_commands.add_parser(
        "start",
        help="Start Foreman's own Postgres container (it also starts when a command needs it).",
    )
    db_start_parser.add_argument(
        "--upgrade", action="store_true",
        help="Run the container on the image Foreman names now, keeping the data.",
    )
    set_handler(db_start_parser, handle_db_start, "db start")

