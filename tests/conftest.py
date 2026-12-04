"""Suite-wide guard: no test leaves an asyncio loop running on its worker.

A running loop is per thread. If one stays set after a test, every later
``asyncio.run()`` on that pytest-xdist worker fails with "asyncio.run() cannot
be called from a running event loop", and the failure lands on an innocent
test (FOR-66). The pytest-playwright plugin does this: its sync API keeps a
loop running on the main thread. This guard fails the test that leaves one,
by name, instead of a bystander.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import shutil
import tempfile
import uuid
from pathlib import Path

import pytest

#: Variables that change what git does. A suite started inside something that
#: sets them (a review sandbox with a push guard in ``GIT_CONFIG_PARAMETERS``)
#: would have its throwaway repositories pick them up: a test's own push hit
#: the guard's hook and was read as the reviewer's push. Removed before any
#: test, in every worker, so the tests see only the git they make themselves.
GIT_ENVIRONMENT_EXACT = frozenset(
    {
        "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_CONFIG", "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_DIR", "GIT_WORK_TREE",
        "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR",
        "GIT_SSH", "GIT_SSH_COMMAND", "GIT_ASKPASS", "GIT_REPLACE_REF_BASE",
        "GIT_NO_REPLACE_OBJECTS", "GIT_SHALLOW_FILE", "GIT_QUARANTINE_PATH",
    }
)
GIT_ENVIRONMENT_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


def scrub_git_environment(environ: "os._Environ[str] | dict[str, str]") -> None:
    for name in list(environ):
        if name in GIT_ENVIRONMENT_EXACT or name.startswith(GIT_ENVIRONMENT_PREFIXES):
            del environ[name]


scrub_git_environment(os.environ)

#: An editor git opens is the test's own business. Foreman gives its agents
#: ``GIT_EDITOR=true``, and a worker started from such a shell passes it to the
#: test step, so a test that ran ``git rebase -i`` passed in both and failed
#: in CI, which has no editor (FOR-135, 2026-11-29). One that always fails
#: makes such a test fail everywhere; a test that needs an editor sets it.
EDITOR_ENVIRONMENT = {"GIT_EDITOR": "false", "GIT_SEQUENCE_EDITOR": "false"}


def refuse_editors(environ: "os._Environ[str] | dict[str, str]") -> None:
    environ.update(EDITOR_ENVIRONMENT)
    for name in ("EDITOR", "VISUAL"):
        environ.pop(name, None)


refuse_editors(os.environ)

# The database a ``foreman`` command opens when given none. Exported where the
# suite runs (an operator's shell, a worker started with it), every test that
# resolves a database by discovery would open it instead (FOR-101 review). A
# test that needs it sets it itself.
os.environ.pop("FOREMAN_DB", None)
os.environ.pop("FOREMAN_DATABASE_URL", None)

# An identity for the commits the tests make in their throwaway repositories,
# so they do not rest on the operator's ~/.gitconfig: a review sandbox cannot
# read it, and four tests failed there for want of one (sprint 68 review).
for _name, _value in (
    ("GIT_AUTHOR_NAME", "Foreman Tests"),
    ("GIT_AUTHOR_EMAIL", "tests@foreman.invalid"),
    ("GIT_COMMITTER_NAME", "Foreman Tests"),
    ("GIT_COMMITTER_EMAIL", "tests@foreman.invalid"),
):
    os.environ.setdefault(_name, _value)

# Browser tests run only with the plugin on (``-o addopts=""``), and it keeps a
# loop running by design; they are run on their own (docs/TESTING.md).
_BROWSER_TESTS = "test_e2e.py"


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


@pytest.fixture(autouse=True)
def no_asyncio_loop_is_left_running(request: pytest.FixtureRequest):
    # A loop already running when the test began was left by another one
    # (a browser test, or one already failed): this test is not blamed.
    before = _running_loop()
    yield
    if request.node.nodeid.split("::")[0].endswith(_BROWSER_TESTS):
        return
    loop = _running_loop()
    if loop is None or loop is before:
        return
    # Cleared, so the tests after this one on the worker run as usual.
    asyncio.events._set_running_loop(None)
    pytest.fail(f"this test left an asyncio loop running on its worker: {loop!r}", pytrace=False)


# --- The ``foreman`` logger as each test found it ---
#
# A test that runs the CLI sets up its JSON logging, which sets ``propagate =
# False`` on the ``foreman`` logger and adds a handler. Left so, every later
# test on that worker gets nothing in ``caplog``: an assertion on a warning
# fails by the order the tests ran in, not by the code.


@pytest.fixture(autouse=True)
def foreman_loggers_are_left_as_found():
    import logging

    def foreman_loggers() -> list[logging.Logger]:
        names = [name for name in logging.Logger.manager.loggerDict if name == "foreman" or name.startswith("foreman.")]
        return [logging.getLogger(name) for name in ("foreman", *names)]

    found = {
        logger.name: (logger, logger.propagate, logger.level, list(logger.handlers))
        for logger in foreman_loggers()
    }
    yield
    for logger in foreman_loggers():
        _, propagate, level, handlers = found.get(logger.name, (logger, True, logging.NOTSET, []))
        for handler in list(logger.handlers):
            if handler not in handlers:
                logger.removeHandler(handler)
                handler.close()
        for handler in handlers:
            if handler not in logger.handlers:
                logger.addHandler(handler)
        logger.propagate, logger.level = propagate, level


# --- Nothing under the real state directory (FOR-F90) ---
#
# A test that started a Postgres container once created
# ``~/.local/state/foreman/postgres`` in the real home. The suite points
# ``XDG_STATE_HOME`` at a short directory of its own (a socket's path is limited
# to 107 bytes), inherited by every process a test starts. And the one place
# that picks the directory, ``postgres_container.default_state_dir``, fails the
# test at once, by name, when it would give one under the real
# ``~/.local/state``: a test that unsets the variable, even for a moment inside
# ``monkeypatch``, cannot make anything there.

REAL_STATE_HOME = Path.home() / ".local" / "state"
_SUITE_STATE_HOME = tempfile.mkdtemp(prefix="fst")
os.environ["XDG_STATE_HOME"] = _SUITE_STATE_HOME
# A container's files may belong to the server's user: what cannot be removed stays.
atexit.register(shutil.rmtree, _SUITE_STATE_HOME, True)

# The database `foreman db setup` configured is in the operator's
# ``~/.config/foreman``: a command a test runs must never find the live one. The
# suite has a configuration directory of its own, empty unless a test writes it.
REAL_CONFIG_HOME = Path.home() / ".config"
_SUITE_CONFIG_HOME = tempfile.mkdtemp(prefix="fsc")
os.environ["XDG_CONFIG_HOME"] = _SUITE_CONFIG_HOME
atexit.register(shutil.rmtree, _SUITE_CONFIG_HOME, True)


def _under_the_real_state_home(path: Path) -> bool:
    real = REAL_STATE_HOME.resolve()
    resolved = path.resolve()
    return resolved == real or real in resolved.parents


@pytest.fixture(autouse=True, scope="session")
def real_state_directory_is_never_chosen():
    from foreman.store import postgres_container

    original = postgres_container.default_state_dir

    def guarded() -> Path:
        chosen = original()
        if _under_the_real_state_home(chosen):
            pytest.fail(
                f"this test would make a Postgres container's state under the real {REAL_STATE_HOME} "
                f"({chosen}): XDG_STATE_HOME was unset or pointed there",
                pytrace=False,
            )
        return chosen

    from foreman.domain import database_config
    from foreman.store import server_database

    original_server = server_database.server_state_dir
    original_config = database_config.config_dir

    def guarded_server() -> Path:
        chosen = original_server()
        if _under_the_real_state_home(chosen):
            pytest.fail(
                f"this test would make a server's Postgres under the real {REAL_STATE_HOME} ({chosen})",
                pytrace=False,
            )
        return chosen

    def guarded_config() -> Path:
        chosen = original_config()
        real = REAL_CONFIG_HOME.resolve()
        if chosen.resolve() == real or real in chosen.resolve().parents:
            pytest.fail(
                f"this test would read or write Foreman's database configuration under the real {real} "
                f"({chosen}): XDG_CONFIG_HOME was unset or pointed there",
                pytrace=False,
            )
        return chosen

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(postgres_container, "default_state_dir", guarded)
        patch.setattr(server_database, "server_state_dir", guarded_server)
        patch.setattr(database_config, "config_dir", guarded_config)
        yield


@pytest.fixture(autouse=True)
def shared_postgres_pools_are_closed():
    """A dashboard's shared pool is a process's: a test that made one closes it, or its connections pile up."""

    yield
    import sys

    module = sys.modules.get("foreman.store.postgres")
    if module is not None and module._SHARED_POOLS:
        module.close_shared_pools()


# --- The store on both engines (ADR-0047 §2, docs/guide/moving-the-store-to-postgres.md) ---

import postgres_support as _postgres_support  # noqa: E402
from postgres_support import SKIP_REASON, _Unreachable, connect_server  # noqa: E402

ENGINES = ("sqlite", "postgresql")


@pytest.fixture(scope="session")
def postgres_server():
    """The throwaway Postgres of this worker, with its template; skips without one."""

    try:
        server = connect_server()
    except _Unreachable as exc:
        pytest.skip(str(exc))
    if server is None:
        pytest.skip(SKIP_REASON)
    yield server
    server.close()


@pytest.fixture
def superuser_server(postgres_server):
    """The server, skipping where its login is not a superuser: roles and sessions of others are not its to make or end."""

    if not postgres_server.is_superuser():
        pytest.skip("the test server's login is not a superuser (it cannot make or end roles)")
    return postgres_server


@pytest.fixture
def createrole_server(postgres_server):
    """The server, skipping where its login may not make roles (a review step's own login may not)."""

    if not postgres_server.can_create_roles():
        pytest.skip("the test server's login cannot make roles (no CREATEROLE)")
    return postgres_server


@pytest.fixture
def served_address(postgres_server):
    name, address = postgres_server.new_database(migrated=True)
    yield address
    postgres_server.drop(name)


@pytest.fixture
def served_login(superuser_server):
    """(address, password): a login of its own, with a password found nowhere else in any output."""

    postgres_server = superuser_server
    name, _address = postgres_server.new_database(migrated=True)
    address, password = postgres_server.new_login(name)
    yield address, password
    postgres_server.drop(name)


@pytest.fixture(params=ENGINES)
def engine(request: pytest.FixtureRequest) -> str:
    """The engine this case runs on; the Postgres case is skipped where there is none."""

    if request.param == "postgresql":
        request.getfixturevalue("postgres_server")
    return request.param


@pytest.fixture
def blank_database(engine: str, request: pytest.FixtureRequest, tmp_path):
    """The location of a database with no tables: a SQLite path or a ``postgresql://`` address."""

    if engine == "sqlite":
        yield str(tmp_path / "blank.db")
        return
    server = request.getfixturevalue("postgres_server")
    name, address = server.new_database(migrated=False)
    yield address
    server.drop(name)


@pytest.fixture
def database(engine: str, request: pytest.FixtureRequest, tmp_path):
    """The location of a database at the current schema: a SQLite path or an address.

    A test that needs a second connection to the store's database opens it here.
    """

    from foreman.store import ForemanStore

    if engine == "sqlite":
        location = str(tmp_path / "foreman.db")
        with ForemanStore(location) as created:
            created.initialize()
        yield location
        return
    server = request.getfixturevalue("postgres_server")
    name, address = server.new_database(migrated=True)
    yield address
    server.drop(name)


@pytest.fixture
def store(database: str):
    """A store at the current schema, on each engine in turn."""

    from foreman.store import ForemanStore

    opened = ForemanStore(database)
    opened.initialize()
    yield opened
    opened.close()


# --- The whole suite on Postgres (FOREMAN_TEST_ENGINE=postgresql) ---------------
#
# Most tests make a store from a file path. With ``FOREMAN_TEST_ENGINE=postgresql``
# a store opened on a path opens a Postgres database of its own instead, one for
# each distinct path (so two stores on one path share it, as two on one file do),
# empty until ``initialize()`` as a new file is. The databases are dropped when
# the worker ends. A test that reads or writes the file itself (``sqlite3``, the
# file's size, a CLI run in a subprocess on the path) is SQLite's by nature and
# carries ``@pytest.mark.sqlite_only``; CI runs the suite once on each engine.

ENGINE_UNDER_TEST = os.environ.get("FOREMAN_TEST_ENGINE", "sqlite").strip().lower()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "sqlite_only(reason): the test works on the SQLite file itself or its history; skipped on "
        "Postgres. The reason is one of tests/sqlite_reasons.py, and the test is listed in "
        "tests/test_sqlite_only_marks.py",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        mark = item.get_closest_marker("sqlite_only")
        if mark is not None and not (mark.args and isinstance(mark.args[0], str) and mark.args[0].strip()):
            raise pytest.UsageError(
                f"{item.nodeid}: a sqlite_only mark gives its reason (tests/sqlite_reasons.py)"
            )
    if ENGINE_UNDER_TEST != "postgresql":
        return
    skip = pytest.mark.skip(reason="works on the SQLite file itself (FOREMAN_TEST_ENGINE=postgresql)")
    for item in items:
        if item.get_closest_marker("sqlite_only") is not None:
            item.add_marker(skip)


if ENGINE_UNDER_TEST == "postgresql":
    # Inherited by every command a test starts: the session names the databases
    # of this worker, and the start-up hook makes the command open them.
    os.environ[_postgres_support.SESSION_ENV] = uuid.uuid4().hex[:10]
    os.environ["PYTHONPATH"] = os.pathsep.join(
        part
        for part in (
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "pg_redirect"),
            os.environ.get("PYTHONPATH", ""),
        )
        if part
    )

    @pytest.fixture(scope="session", autouse=True)
    def _stores_on_postgres(postgres_server):
        redirect = _postgres_support.PathRedirect(
            postgres_server.admin, os.environ[_postgres_support.SESSION_ENV]
        )
        undo = _postgres_support.install_path_redirect(redirect)
        yield
        undo()
        redirect.drop_all()
