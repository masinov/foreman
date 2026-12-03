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
import os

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


# --- The store on both engines (ADR-0047 §2, docs/guide/moving-the-store-to-postgres.md) ---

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
