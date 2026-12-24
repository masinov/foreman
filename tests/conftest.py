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
import unittest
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

# An agent runs the suite inside its step, where the command line refuses a
# person's commands (FOR-320). The suite's commands act on databases of its own.
os.environ.pop("FOREMAN_AGENT_STEP", None)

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

#: Set where the browser tests must run (their CI job): one that would be
#: skipped, whatever the reason, fails. A run that skips them all passes
#: otherwise, and nobody sees that they went out of date (FOR-F275).
REQUIRE_BROWSER_TESTS_ENV = "FOREMAN_REQUIRE_BROWSER_TESTS"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item):
    report = yield
    if (
        report.skipped
        and not hasattr(report, "wasxfail")
        and item.path.name == _BROWSER_TESTS
        and os.environ.get(REQUIRE_BROWSER_TESTS_ENV) == "1"
    ):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"{REQUIRE_BROWSER_TESTS_ENV}=1, and this test was not run: {reason}"
    return report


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


# --- The store's Postgres (ADR-0047 §2, docs/TESTING.md) ---

from postgres_support import SKIP_REASON, _Unreachable, connect_server  # noqa: E402


@pytest.fixture(scope="session")
def _test_server():
    """(server, None) for this worker's throwaway Postgres with its template, or (None, why there is none)."""

    try:
        server = connect_server()
    except _Unreachable as exc:
        yield None, str(exc)
        return
    if server is None:
        yield None, SKIP_REASON
        return
    yield server, None
    server.close()


@pytest.fixture(scope="session")
def postgres_server(_test_server):
    """The throwaway Postgres of this worker; skips without one."""

    server, reason = _test_server
    if server is None:
        pytest.skip(reason)
    return server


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


@pytest.fixture
def blank_database(postgres_server):
    """The address of a database with no tables."""

    name, address = postgres_server.new_database(migrated=False)
    yield address
    postgres_server.drop(name)


@pytest.fixture
def database(postgres_server):
    """The address of a database at the current schema.

    A test that needs a second connection to the store's database opens it here.
    """

    name, address = postgres_server.new_database(migrated=True)
    yield address
    postgres_server.drop(name)


@pytest.fixture
def make_database(postgres_server):
    """Factory creating one or more Postgres databases for a test, dropped when it ends."""

    created: list[str] = []

    def _make(*, migrated: bool = True) -> str:
        name, address = postgres_server.new_database(migrated=migrated)
        created.append(name)
        return address

    yield _make
    for name in reversed(created):
        postgres_server.drop(name)


@pytest.fixture
def store(database: str):
    """A store at the current schema."""

    from foreman.store import ForemanStore

    opened = ForemanStore(database)
    opened.initialize()
    yield opened
    opened.close()


# --- Databases for unittest.TestCase subclasses ---
#
# Every test gets its Postgres database(s) as postgresql:// addresses from the
# session's throwaway server and drops them on teardown. Lazy: a TestCase that
# never asks for a database runs even without a Postgres (e.g. the Windows
# worker CI job); one that asks without a server skips with ``SKIP_REASON``.


@pytest.fixture(scope="class", autouse=True)
def _class_databases(request: pytest.FixtureRequest, _test_server):
    """Bind ``cls.new_class_database`` on ``unittest.TestCase`` subclasses for ``setUpClass``."""

    if request.cls is None or not issubclass(request.cls, unittest.TestCase):
        yield
        return
    server, reason = _test_server
    created: list[str] = []

    def _make(*, migrated: bool = True) -> str:
        if server is None:
            pytest.skip(reason)
        name, address = server.new_database(migrated=migrated)
        created.append(name)
        return address

    request.cls.new_class_database = staticmethod(_make)
    yield
    if server is not None:
        for name in reversed(created):
            server.drop(name)


@pytest.fixture(autouse=True)
def _test_databases(request: pytest.FixtureRequest, _test_server):
    """Bind ``self.new_database`` on ``unittest.TestCase`` instances."""

    instance = request.instance
    if not isinstance(instance, unittest.TestCase):
        yield
        return
    server, reason = _test_server
    created: list[str] = []

    def _make(*, migrated: bool = True) -> str:
        if server is None:
            pytest.skip(reason)
        name, address = server.new_database(migrated=migrated)
        created.append(name)
        return address

    instance.new_database = _make
    yield
    if server is not None:
        for name in reversed(created):
            server.drop(name)


def pytest_terminal_summary(terminalreporter) -> None:
    """On GitHub, say each failure as an annotation of the job: it is read there without the log."""

    if not os.environ.get("GITHUB_ACTIONS"):
        return
    counts = {kind: len(terminalreporter.stats.get(kind, [])) for kind in ("passed", "failed", "error", "skipped")}
    skipped = ", ".join(str(report.nodeid).split("::")[-1] for report in terminalreporter.stats.get("skipped", [])[:20])
    terminalreporter.write_line(f"::notice title=pytest::{counts}" + (f" skipped: {skipped}" if skipped else ""))
    for kind in ("failed", "error"):
        for report in terminalreporter.stats.get(kind, [])[:10]:
            text = getattr(report, "longreprtext", "") or str(getattr(report, "longrepr", ""))
            message = "\n".join(text.splitlines()[-40:])
            for raw, coded in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
                message = message.replace(raw, coded)
            title = str(getattr(report, "nodeid", kind)).replace(",", " ").replace("::", " ")
            terminalreporter.write_line(f"::error title={title}::{message}")
