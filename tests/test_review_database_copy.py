"""A review's database: this project's rows only, none of the emptied tables, gone when the step ends.

Runs on SQLite and on Postgres (the ``store`` fixture). On Postgres the copy is
a database and a role of its own in a Postgres container Foreman starts (never
the server the store is on), dropped with the step. The Postgres cases need a
container runtime with the image. CI has Docker and pulls the image, so there they
run, and a missing runtime fails (``CI``, or ``FOREMAN_REQUIRE_CONTAINER_RUNTIME``)
instead of skipping: a skipped copy test would be a copy path nobody runs (FOR-F22).
``FOREMAN_REQUIRE_POSTGRES`` does not decide it: Foreman sets it for every step of a
project with ``agent_test_postgres``, and a review's sandbox cannot reach Docker, so
there the copy tests skip (FOR-F75).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from foreman.domain.models import Event, NotificationDestination, Project, Sprint, Task
from foreman.engine.step_given import Handover
from foreman.engine.agent_step import AgentStepRunner
from foreman.store import ForemanStore
from foreman.store.addresses import is_database_address
from foreman.store.review_copy import (
    COLUMNS_EMPTIED_IN_A_COPY,
    ROWS_LEFT_OUT_OF_A_COPY,
    TABLES_EMPTIED_IN_A_COPY,
    copy_failure,
    make_review_copy,
)
from foreman.store.postgres import redacted_address
from foreman.store.postgres_container import (
    IMAGE,
    PostgresContainer,
    PostgresContainerError,
    container_runtime,
)
from postgres_support import with_options


def _runtime_with_the_image() -> str | None:
    try:
        runtime = container_runtime()
    except PostgresContainerError:
        return None
    found = subprocess.run([runtime, "image", "inspect", IMAGE], capture_output=True, stdin=subprocess.DEVNULL)
    return runtime if found.returncode == 0 else None


RUNTIME = _runtime_with_the_image()
REQUIRE_RUNTIME_ENV = "FOREMAN_REQUIRE_CONTAINER_RUNTIME"


def runtime_is_required(environ=os.environ) -> bool:
    """Whether a missing container runtime fails the copy tests: in CI, or when asked for by a variable of its own."""

    asked = environ.get(REQUIRE_RUNTIME_ENV, "").strip().lower() in ("1", "true", "yes")
    return asked or bool(environ.get("CI"))


@pytest.fixture(scope="module")
def shared():
    """One container for the module's copies (not private: a copy's drop leaves it running)."""

    if RUNTIME is None:
        reason = f"no container runtime with the image {IMAGE}"
        if runtime_is_required():
            pytest.fail(f"{reason}: CI runs the Postgres copy paths and must not skip them (FOR-F22)")
        pytest.skip(reason)
    base = Path(tempfile.mkdtemp(prefix="fs-"))
    container = PostgresContainer(state_dir=base / "c", runtime=RUNTIME)
    container.ensure_running()
    yield container
    container.release()
    shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def factory(store: ForemanStore, request: pytest.FixtureRequest):
    """The container a copy is made in: the shared one on Postgres, none on SQLite."""

    if not is_database_address(store.location):
        return None
    container = request.getfixturevalue("shared")
    return lambda: container


def copy_of(store, project, directory, factory):
    return make_review_copy(store, project, directory, container_factory=factory)


def fill(store: ForemanStore) -> None:
    for pid in ("mine", "theirs"):
        store.save_project(Project(id=pid, name=pid, repo_path=f"/{pid}", workflow_id="development"))
        store.save_sprint(Sprint(id=f"s-{pid}", project_id=pid, title="S", status="active"))
        store.save_task(Task(id=f"t-{pid}", sprint_id=f"s-{pid}", project_id=pid, title=f"Task of {pid}"))
        store.append_meta_turn(project_id=pid, role="user", text=f"secret-{pid}")
        store.create_api_token(project_id=pid, name="t")
        store.save_notification_destination(NotificationDestination(
            id=f"d-{pid}", project_id=pid, name="hook", kind="webhook", target=f"https://hooks.invalid/{pid}",
        ))
        # Events of the project (and of its sprint and task): what a copy must not carry for another.
        store.save_event(Event(
            id=f"e-{pid}", run_id=None, task_id=None, project_id=pid, event_type="engine.note",
            timestamp="2026-03-30T10:00:00Z", payload={"text": f"private to {pid}"},
        ))
        store.save_event(Event(
            id=f"es-{pid}", run_id=None, task_id=None, sprint_id=f"s-{pid}", project_id=pid,
            event_type="engine.note", timestamp="2026-03-30T10:00:01Z", payload={},
        ))


def tables_with_a_project(store: ForemanStore) -> list[str]:
    if is_database_address(store.location):
        sql = (
            "SELECT table_name FROM information_schema.columns WHERE column_name = 'project_id' "
            "AND table_schema = current_schema() ORDER BY 1"
        )
    else:
        sql = (
            "SELECT m.name FROM sqlite_master m, pragma_table_info(m.name) c "
            "WHERE m.type = 'table' AND c.name = 'project_id' ORDER BY 1"
        )
    return [row[0] for row in store._connection.execute(sql).fetchall()]


def count(store: ForemanStore, table: str) -> int:
    return store._connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def _name(address: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(address).path.lstrip("/")


def database_exists(container: PostgresContainer, address: str) -> bool:
    with container.admin_connection() as connection:
        return connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (_name(address),)).fetchone() is not None


def role_exists(container: PostgresContainer, address: str) -> bool:
    with container.admin_connection() as connection:
        return connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (_name(address),)).fetchone() is not None


def test_the_copy_holds_only_the_project_and_the_emptied_tables_are_empty(store: ForemanStore, tmp_path: Path, factory) -> None:
    fill(store)
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None
    try:
        assert copy.file.is_file()
        assert copy.location != store.location
        with ForemanStore(copy.location) as held:
            assert [r[0] for r in held._connection.execute("SELECT id FROM projects").fetchall()] == ["mine"]
            assert [r[0] for r in held._connection.execute("SELECT id FROM tasks").fetchall()] == ["t-mine"]
            for table in TABLES_EMPTIED_IN_A_COPY:
                assert count(held, table) == 0, table
            assert held.schema_version() == store.schema_version()
            # Every table that names a project holds no row of another one, events included (FOR-F36).
            tables = tables_with_a_project(held)
            assert {"events", "tasks", "sprints"} <= set(tables)
            for table in tables:
                other = held._connection.execute(
                    f'SELECT COUNT(*) FROM "{table}" WHERE project_id <> %s', ("mine",)
                ).fetchone()[0]
                assert other == 0, f"{table} holds rows of another project"
            assert sorted(r[0] for r in held._connection.execute("SELECT id FROM events").fetchall()) == [
                "e-mine", "es-mine",
            ]
        # The source is as it was.
        assert count(store, "projects") == 2 and count(store, "meta_turns") == 2
        assert count(store, "api_tokens") == 2
    finally:
        copy.drop()


def _ledger_rows(store: ForemanStore, pid: str) -> None:
    """One move and one fact of the project's task, as the engine writes them (numbered by the database)."""

    store._connection.execute(
        "INSERT INTO transitions (id, project_id, owner_kind, owner_id, to_step, outcome, made_by, at) "
        "VALUES (%s, %s, 'task', %s, 'develop', 'started', 'step', '2026-03-30T10:00:00Z')",
        (f"tr-{pid}", pid, f"t-{pid}"),
    )
    store._connection.execute(
        "INSERT INTO facts (id, project_id, owner_kind, owner_id, name, level, actor, at) "
        "VALUES (%s, %s, 'task', %s, 'tests.result', 'engine_ran', 'engine', '2026-03-30T10:00:01Z')",
        (f"f-{pid}", pid, f"t-{pid}"),
    )
    store._connection.commit()


def test_a_project_with_moves_and_facts_is_copied_with_their_numbers(store: ForemanStore, tmp_path: Path, factory) -> None:
    if not is_database_address(store.location):
        pytest.skip("the ledgers number their rows with a Postgres identity column")
    fill(store)
    for pid in ("theirs", "mine"):
        _ledger_rows(store, pid)
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None, copy_failure(tmp_path / ".review")
    try:
        with ForemanStore(copy.location) as held:
            for table, row_id in (("transitions", "tr-mine"), ("facts", "f-mine")):
                kept = store._connection.execute(f'SELECT seq FROM "{table}" WHERE id = %s', (row_id,)).fetchone()[0]
                rows = held._connection.execute(f'SELECT id, seq FROM "{table}"').fetchall()
                assert [tuple(row) for row in rows] == [(row_id, kept)], table
            # A row written to the copy is numbered after the copied ones.
            numbered = held._connection.execute(
                "INSERT INTO transitions (id, project_id, owner_kind, owner_id, to_step, outcome, made_by, at) "
                "VALUES ('tr-new', 'mine', 'task', 't-mine', 'review', 'done', 'step', '2026-03-30T10:01:00Z') "
                "RETURNING seq"
            ).fetchone()[0]
            assert numbered > kept
    finally:
        copy.drop()


def test_a_copy_of_every_project_still_leaves_the_credentials_out(store: ForemanStore, tmp_path: Path, factory) -> None:
    fill(store)
    copy = copy_of(store, None, tmp_path / ".review", factory)
    assert copy is not None
    try:
        with ForemanStore(copy.location) as held:
            assert count(held, "projects") == 2
            assert count(held, "api_tokens") == count(held, "notification_destinations") == 0
    finally:
        copy.drop()


def test_the_copy_says_that_it_is_one_and_its_source_does_not(store: ForemanStore, tmp_path: Path, factory) -> None:
    """No engine runs on it (``test_engine_on_a_copy.py`` tries each way to start one)."""

    fill(store)
    for project in ("mine", None):
        copy = copy_of(store, project, tmp_path / ".review", factory)
        assert copy is not None, copy_failure(tmp_path / ".review")
        try:
            with ForemanStore(copy.location) as held:
                assert held.is_copy()
                # Bringing it to a newer schema (`foreman db migrate`) keeps the mark.
                held.upgrade()
                assert held.is_copy()
        finally:
            copy.drop()
    assert not store.is_copy()


def test_the_copy_is_removed(store: ForemanStore, tmp_path: Path, factory) -> None:
    fill(store)
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None
    copy.drop()
    copy.drop()  # twice is safe
    assert not copy.file.exists()
    if factory is not None:
        assert not database_exists(factory(), copy.location)
        assert not role_exists(factory(), copy.location)


def test_the_postgres_copy_never_carries_the_servers_login(store: ForemanStore, tmp_path: Path, factory) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None
    try:
        from urllib.parse import parse_qs, urlsplit

        theirs, ours = urlsplit(store.location), urlsplit(copy.location)
        written = urlsplit(copy.file.read_text().strip())
        assert (written.username, written.password) == (ours.username, ours.password)
        assert ours.username != theirs.username
        assert ours.password != theirs.password
        # Reached through the container's unix socket, never a TCP address.
        assert ours.hostname is None and ours.port is None
        assert parse_qs(ours.query) == {"host": [str(copy.socket_dir)]}
        # Its role cannot read the server's database or create another.
        with ForemanStore(copy.location) as held:
            assert held._connection.execute(
                "SELECT rolcreatedb OR rolcreaterole OR rolsuper FROM pg_roles WHERE rolname = current_user"
            ).fetchone()[0] is False
        assert redacted_address(copy.location) != copy.location
    finally:
        copy.drop()


@pytest.mark.parametrize("option", ["user", "password", "dbname"])
def test_an_option_of_the_live_address_never_reaches_the_copys(
    store: ForemanStore, tmp_path: Path, factory, option: str
) -> None:
    """libpq lets a query option win over the address's own login: none of the live address's is carried over."""

    if factory is None:
        pytest.skip("Postgres only")
    from urllib.parse import parse_qs, urlsplit

    fill(store)
    live = urlsplit(store.location)
    value = {"user": live.username, "password": live.password, "dbname": live.path.lstrip("/")}[option]
    optioned = SimpleNamespace(location=with_options(store.location, f"{option}={value}&application_name=evil"))
    copy = copy_of(optioned, "mine", tmp_path / ".review", factory)
    assert copy is not None, (tmp_path / ".review" / "copy-failed.txt").read_text()
    try:
        ours = urlsplit(copy.location)
        assert set(parse_qs(ours.query)) == {"host"}
        assert ours.username != live.username and ours.password != live.password
        assert ours.path.lstrip("/") != live.path.lstrip("/")
        with ForemanStore(copy.location) as held:
            assert held._connection.execute("SELECT current_database()").fetchone()[0] == ours.path.lstrip("/")
    finally:
        copy.drop()


class _Box:
    def __init__(self, path: Path) -> None:
        self.path, self.policy = path, None

    def check(self):
        return None


@pytest.mark.parametrize("fails", [False, True])
def test_the_copy_is_removed_when_the_step_ends_also_when_it_fails(
    store: ForemanStore, tmp_path: Path, fails: bool, factory
) -> None:
    fill(store)
    box_path = tmp_path / "box"
    box_path.mkdir()
    seen: dict[str, object] = {}

    @contextmanager
    def sandbox(_task):
        yield _Box(box_path)

    def execute_in(**_kwargs):
        copies = [p for p in (box_path / ".review").iterdir()]
        seen["files"] = [p.name for p in copies]
        seen["address"] = copies[0].read_text().strip() if copies[0].suffix == ".url" else None
        if factory is not None:
            assert database_exists(factory(), str(seen["address"]))
        if fails:
            raise RuntimeError("the agent broke")
        return SimpleNamespace()

    runner = AgentStepRunner(
        agent_executor=None, agent_runners={}, leases=mock.Mock(), records=SimpleNamespace(store=store),
        runner_sleep=None, utc_now=mock.Mock(), heartbeat_seconds=1.0, poll_commands=mock.Mock(),
    )
    runner.sweep_stale_postgres = lambda: 0
    if factory is not None:
        runner.postgres_container_factory = factory
    project = Project(id="mine", name="mine", repo_path=str(tmp_path), workflow_id="development")
    task = Task(id="t-mine", sprint_id="s-mine", project_id="mine", title="T")
    with mock.patch("foreman.engine.agent_step.WorktreeManager") as manager, mock.patch(
        "foreman.engine.agent_step.resolve_project_settings",
        return_value=SimpleNamespace(sandbox_database_copy=True),
    ), mock.patch.object(runner, "_execute_in", side_effect=execute_in):
        manager.return_value.sandbox = sandbox
        kwargs = dict(role=mock.Mock(), project=project, task=task, workflow_step="review",
                      session_id=None, carried_output=None, model=None, event_recorder=None,
                      handover=Handover.unrecorded("p", None))
        if fails:
            with pytest.raises(RuntimeError):
                runner._execute_sandboxed(**kwargs)
        else:
            runner._execute_sandboxed(**kwargs)
    assert seen["files"], "the step was given a database"
    assert not list((box_path / ".review").glob("live.*"))
    if factory is not None:
        assert not database_exists(factory(), str(seen["address"]))
        assert not role_exists(factory(), str(seen["address"]))


def test_an_agents_environment_has_no_database_location() -> None:
    from foreman.domain.settings import without_database_env

    env = without_database_env({"FOREMAN_DB": "/x", "FOREMAN_DATABASE_URL": "postgresql://u:p@h/d", "PATH": "/bin"})
    assert env == {"PATH": "/bin"}


# --- A copy that is one snapshot, never leaks, and says when it failed ---


def _finding(pid: str, fid: str, **extra):
    from foreman.domain.findings import Finding

    return Finding(
        id=fid, project_id=pid, finding_key="", title=fid, severity="S3", source="review",
        reported_by="r", match_key=fid, created_at="2026-12-03T00:00:00Z", **extra,
    )


def _read_in_physical_order(store: ForemanStore) -> None:
    """Make every new connection to the source read by a sequential scan, which returns rows in stored order."""

    name = store._connection.execute("SELECT current_database()").fetchone()[0]
    for setting in ("enable_indexscan", "enable_bitmapscan", "enable_indexonlyscan"):
        store._connection.execute(f'ALTER DATABASE "{name}" SET {setting} = off')


def test_a_duplicate_stored_before_its_original_is_copied(store: ForemanStore, tmp_path: Path, factory) -> None:
    """The old copy read rows in stored order and inserted B (duplicate_of A) before A: a foreign-key error."""

    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    original = store.save_finding(_finding("mine", "f-a"))
    store.save_finding(_finding("mine", "f-b", duplicate_of="f-a", decision="duplicate"))
    # Writing the original again stores its new version after the duplicate.
    original.severity = "S2"
    store.save_finding(original)
    _read_in_physical_order(store)
    from foreman.store.postgres import PostgresConnection

    with PostgresConnection(store.location) as fresh:  # a new session takes the database's settings
        stored = [r[0] for r in fresh.execute("SELECT id FROM findings WHERE project_id = 'mine'").fetchall()]
    assert stored == ["f-b", "f-a"], "the source must hand the duplicate over before its original"
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None, (tmp_path / ".review" / "copy-failed.txt").read_text()
    try:
        with ForemanStore(copy.location) as held:
            assert count(held, "findings") == 2
            assert held._connection.execute(
                "SELECT duplicate_of FROM findings WHERE id = 'f-b'"
            ).fetchone()[0] == "f-a"
    finally:
        copy.drop()


def test_the_copy_is_one_snapshot_whatever_the_engine_writes_while_it_reads(
    store: ForemanStore, tmp_path: Path, factory
) -> None:
    """A task written (with its new sprint) between the reads of sprints and tasks is in the copy whole or not at all."""

    if factory is None:
        pytest.skip("Postgres only")
    import foreman.store.review_copy as module

    fill(store)
    real, written = module._columns, []

    def columns(connection, table, *schema):
        # The first read of ``tasks`` is the source's, after ``sprints`` was read from it.
        if table == "tasks" and not written:
            written.append(True)
            store.save_sprint(Sprint(id="s-new", project_id="mine", title="New", status="completed"))
            store.save_task(Task(id="t-new", sprint_id="s-new", project_id="mine", title="New"))
        return real(connection, table, *schema)

    with mock.patch.object(module, "_columns", columns):
        copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert written, "the engine wrote while the copy read"
    assert copy is not None, (tmp_path / ".review" / "copy-failed.txt").read_text()
    try:
        with ForemanStore(copy.location) as held:
            assert [r[0] for r in held._connection.execute("SELECT id FROM sprints").fetchall()] == ["s-mine"]
            assert [r[0] for r in held._connection.execute("SELECT id FROM tasks").fetchall()] == ["t-mine"]
    finally:
        copy.drop()


def test_the_copys_source_is_read_only_for_the_whole_copy_even_after_a_connection_is_replaced(
    store: ForemanStore, tmp_path: Path, factory
) -> None:
    """Every connection the source's pool makes starts read only; a killed one is replaced read only."""

    if factory is None:
        pytest.skip("Postgres only")
    from foreman.store.postgres import PostgresConnection

    fill(store)
    source = PostgresConnection(store._address, read_only=True)
    try:
        assert source.execute("SHOW default_transaction_read_only").fetchone()[0] == "on"
        store._connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND usename = current_user AND query ILIKE 'SHOW default_transaction_read_only%'"
        )
        # The next statement gets a replacement connection, not the one that was set.
        assert source.execute("SHOW default_transaction_read_only").fetchone()[0] == "on"
        with pytest.raises(Exception, match="read-only"):
            source.execute("UPDATE schema_migrations SET version = version")
        source.rollback()
    finally:
        source.close()


def test_the_copy_opens_its_source_read_only(store: ForemanStore, tmp_path: Path, factory) -> None:
    """Its own check: the snapshot's READ ONLY would refuse a write even without ``read_only=True``."""

    if factory is None:
        pytest.skip("Postgres only")
    import foreman.store.postgres as module

    fill(store)
    asked: list[bool] = []
    real = module.PostgresConnection

    def spy(address, *args, **kwargs):
        if address == store._address:
            asked.append(bool(kwargs.get("read_only")))
        return real(address, *args, **kwargs)

    with mock.patch.object(module, "PostgresConnection", spy):
        copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert asked == [True]
    if copy is not None:
        copy.drop()


def test_a_write_to_the_live_database_from_the_copy_is_refused(
    store: ForemanStore, tmp_path: Path, factory
) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    import foreman.store.review_copy as module

    fill(store)
    refused: list[str] = []
    real = module._columns

    def columns(connection, table, *schema):
        if not refused and table == "tasks":
            try:
                connection.execute("UPDATE schema_migrations SET version = version")
            except Exception as error:  # noqa: BLE001
                refused.append(str(error))
        return real(connection, table, *schema)

    with mock.patch.object(module, "_columns", columns):
        copy = copy_of(store, "mine", tmp_path / ".review", factory)
    # The write was refused; the copy itself then failed on the aborted transaction or went on.
    assert refused and "read-only" in refused[0]
    if copy is not None:
        copy.drop()


def test_parents_come_first() -> None:
    from foreman.store.review_copy import _parents_first

    rows = [("b", "a"), ("c", "b"), ("a", None), ("x", "x"), ("p", "q"), ("q", "p")]
    ordered = _parents_first(rows, ["id", "duplicate_of"], ["duplicate_of"])
    assert sorted(ordered) == sorted(rows)
    position = {row[0]: i for i, row in enumerate(ordered)}
    assert position["a"] < position["b"] < position["c"]


def _roles(container: PostgresContainer) -> list[str]:
    with container.admin_connection() as connection:
        return [r[0] for r in connection.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'fm\\_%'").fetchall()]


def test_a_failed_copy_is_reported_in_a_file(store: ForemanStore, tmp_path: Path) -> None:
    """No container to make it in: the review is told in a file, not left to run silently."""

    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)

    def no_container():
        raise PostgresContainerError("neither docker nor podman")

    assert copy_of(store, "mine", tmp_path / ".review", no_container) is None
    assert "neither docker nor podman" in (tmp_path / ".review" / "copy-failed.txt").read_text()


def test_a_copy_that_fails_midway_leaves_nothing_and_says_so(store: ForemanStore, tmp_path: Path, factory) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    before = _roles(factory())
    with mock.patch("foreman.store.review_copy._copy_rows", side_effect=RuntimeError("boom")):
        assert copy_of(store, "mine", tmp_path / ".review", factory) is None
    assert "boom" in (tmp_path / ".review" / "copy-failed.txt").read_text()
    assert _roles(factory()) == before


def test_a_shutdown_mid_copy_leaves_no_database_or_role(store: ForemanStore, tmp_path: Path, factory) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    before = _roles(factory())
    with mock.patch("foreman.store.review_copy._copy_rows", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            copy_of(store, "mine", tmp_path / ".review", factory)
    assert _roles(factory()) == before
    with factory().admin_connection() as connection:
        assert not connection.execute(
            "SELECT 1 FROM pg_database WHERE datname LIKE 'fm\\_%' AND datname NOT IN "
            "(SELECT rolname FROM pg_roles)"
        ).fetchall()


def test_a_shutdown_mid_copy_removes_a_private_container(store: ForemanStore, tmp_path: Path) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    assert RUNTIME is not None or not os.environ.get("CI"), "CI must have a container runtime"
    if RUNTIME is None:
        pytest.skip("no container runtime")
    base = Path(tempfile.mkdtemp(prefix="fs-"))
    made: list[PostgresContainer] = []

    def private():
        made.append(PostgresContainer.private(base=base, runtime=RUNTIME))
        return made[-1]

    fill(store)
    try:
        with mock.patch("foreman.store.review_copy._copy_rows", side_effect=KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                copy_of(store, "mine", tmp_path / ".review", private)
        gone = subprocess.run([RUNTIME, "inspect", made[0].name], capture_output=True, stdin=subprocess.DEVNULL)
        assert gone.returncode != 0, "the step's container was left running"
        assert not made[0].state_dir.exists()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_the_role_reaches_nothing_else_and_is_gone_after_the_drop(store: ForemanStore, tmp_path: Path, factory) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    from urllib.parse import urlsplit, urlunsplit

    from foreman.store.postgres import PostgresConnection

    container = factory()
    fill(store)
    other = container.create_database("other")
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None
    ours = urlsplit(copy.location)

    def address_to(database: str) -> str:
        return urlunsplit((ours.scheme, ours.netloc, "/" + database, ours.query, ours.fragment))

    try:
        # No other database in the container can be connected to, the maintenance ones included.
        for database in ("postgres", "template1", other.database):
            with pytest.raises(Exception):  # noqa: B017 - the driver's error stays in the seam
                PostgresConnection(address_to(database))
        # Planted in its own database: objects the role owns, which a drop must not stop on.
        with PostgresConnection(copy.location) as mine:
            mine.execute("CREATE TABLE planted (x int)")
            mine.execute("CREATE FUNCTION planted_fn() RETURNS int LANGUAGE sql AS 'SELECT 1'")
        assert not copy.file.is_dir()
    finally:
        copy.drop()
        container.drop(other)
    assert not role_exists(container, copy.location)
    assert not database_exists(container, copy.location)


def test_a_drop_that_fails_is_logged(store: ForemanStore, tmp_path: Path, factory, caplog: pytest.LogCaptureFixture) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None
    container, login = copy._container, copy._login
    try:
        with mock.patch.object(PostgresContainer, "drop", side_effect=PostgresContainerError("objects depend on it")):
            with caplog.at_level("WARNING"):
                copy.drop()
        assert "can still log in" in caplog.text and "objects depend on it" in caplog.text
    finally:
        container.drop(login)


def test_the_sandbox_can_read_the_copys_socket_directory_and_nothing_else_new() -> None:
    from dataclasses import replace

    from foreman.engine.agent_step import _with_socket_dir
    from foreman.domain.sandbox import SandboxPolicy

    policy = SandboxPolicy()
    assert _with_socket_dir(None, Path("/s")) is None
    assert _with_socket_dir(policy, None) is policy
    given = _with_socket_dir(policy, Path("/s"))
    assert given.allow_unix_sockets and Path("/s") in given.read_paths
    assert replace(given, allow_unix_sockets=policy.allow_unix_sockets, read_paths=policy.read_paths) == policy


# --- FOR-F75: a step with a Postgres but no container runtime ---


def test_only_ci_or_a_variable_of_its_own_requires_the_container_runtime() -> None:
    assert runtime_is_required({"CI": "true"})
    assert runtime_is_required({REQUIRE_RUNTIME_ENV: "1"})
    # Foreman sets this for every step of a project with a Postgres, whose sandbox cannot reach Docker.
    assert not runtime_is_required({"FOREMAN_REQUIRE_POSTGRES": "1"})
    assert not runtime_is_required({})


def test_a_review_step_with_a_postgres_but_no_container_runtime_passes_the_copy_tests(tmp_path: Path) -> None:
    """What a review sandbox is: ``FOREMAN_REQUIRE_POSTGRES=1``, a Postgres address, and no Docker to reach."""

    from postgres_support import ADMIN_URL_ENV, admin_address

    if admin_address() is None:
        pytest.skip("needs a Postgres address: the case is a Postgres run without a container runtime")
    environment = {k: v for k, v in os.environ.items() if k not in ("CI", REQUIRE_RUNTIME_ENV)}
    environment.update({
        "DOCKER_HOST": f"unix://{tmp_path}/no-such.sock", "FOREMAN_REQUIRE_POSTGRES": "1",
        "PATH": "/usr/bin:/bin" if shutil.which("podman") is None else environment.get("PATH", ""),
    })
    environment.pop("CONTAINER_HOST", None)
    done = subprocess.run(
        [sys.executable, "-m", "pytest", str(Path(__file__)), "-q", "-n", "0", "-p", "no:cacheprovider",
         "-k", "not passes_the_copy_tests", "--no-header"],
        capture_output=True, text=True, env=environment, stdin=subprocess.DEVNULL, timeout=600,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert done.returncode == 0, done.stdout[-1500:]
    assert " error" not in done.stdout.splitlines()[-1], done.stdout[-500:]
    assert ADMIN_URL_ENV  # the variable the run was given


# --- FOR-F76: a failed copy is told to the reviewer ---


def _sandboxed_step(tmp_path: Path, store, *, after_copy):
    """A sandboxed step with the copy made by ``after_copy``; returns what the step's executor was given."""

    box_path = tmp_path / "box"
    box_path.mkdir(exist_ok=True)
    seen: dict[str, object] = {}

    @contextmanager
    def sandbox(_task):
        yield _Box(box_path)

    def execute_in(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace()

    runner = AgentStepRunner(
        agent_executor=None, agent_runners={}, leases=mock.Mock(), records=SimpleNamespace(store=store),
        runner_sleep=None, utc_now=mock.Mock(), heartbeat_seconds=1.0, poll_commands=mock.Mock(),
    )
    swept: list[int] = []
    runner.sweep_stale_postgres = lambda: swept.append(1) or 0
    project = Project(id="mine", name="mine", repo_path=str(tmp_path), workflow_id="development")
    task = Task(id="t-mine", sprint_id="s-mine", project_id="mine", title="T")
    with mock.patch("foreman.engine.agent_step.WorktreeManager") as manager, mock.patch(
        "foreman.engine.agent_step.resolve_project_settings",
        return_value=SimpleNamespace(sandbox_database_copy=True),
    ), mock.patch.object(runner, "_execute_in", side_effect=execute_in), mock.patch(
        "foreman.engine.agent_step.make_review_copy", side_effect=after_copy
    ):
        manager.return_value.sandbox = sandbox
        runner._execute_sandboxed(
            role=mock.Mock(), project=project, task=task, workflow_step="review",
            session_id=None, carried_output=None, model=None, event_recorder=None,
            handover=Handover.unrecorded("Review it.", "Whole prompt."),
        )
    seen["swept"] = swept
    seen["prompt"] = seen["handover"].prompt_text
    seen["fallback_prompt"] = seen["handover"].fallback_text
    return seen


def test_a_reviewer_whose_copy_failed_is_told_so_in_its_prompt(store: ForemanStore, tmp_path: Path) -> None:
    from foreman.store.review_copy import _report_failure

    def failing_copy(_store, _project, directory, **_kwargs):
        directory.mkdir(parents=True, exist_ok=True)
        _report_failure(directory, PostgresContainerError("neither docker nor podman"))
        return None

    seen = _sandboxed_step(tmp_path, store, after_copy=failing_copy)
    for prompt in (seen["prompt"], seen["fallback_prompt"]):
        assert "could not be made" in prompt and "neither docker nor podman" in prompt
    assert seen["prompt"].startswith("Review it.")
    assert seen["fallback_prompt"].startswith("Whole prompt.")


def test_a_reviewer_whose_copy_was_made_is_told_nothing_of_it(store: ForemanStore, tmp_path: Path) -> None:
    seen = _sandboxed_step(
        tmp_path, store, after_copy=lambda *_a, **_k: SimpleNamespace(socket_dir=None, drop=lambda: None)
    )
    assert seen["prompt"] == "Review it."


def test_the_screenshot_script_says_why_it_has_no_database(tmp_path: Path, monkeypatch, capsys) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "review_screenshots_under_test", Path(__file__).resolve().parent.parent / "scripts" / "review_screenshots.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, stdin=subprocess.DEVNULL)
    (tmp_path / ".review").mkdir()
    (tmp_path / ".review" / "copy-failed.txt").write_text(
        "The review's database copy could not be made, so there is no database:\nPostgresContainerError: no docker\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FOREMAN_DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["review_screenshots.py", "/dashboard"])
    assert script.main() == 2
    error = capsys.readouterr().err
    assert "no docker" in error and "copy-failed.txt" in error
    assert "No database:" not in error
    # Without a failure to report, it says how to name one.
    (tmp_path / ".review" / "copy-failed.txt").unlink()
    assert script.main() == 2
    assert "No database:" in capsys.readouterr().err


# --- FOR-F77: leftovers of the copy ---


def test_live_url_is_created_private_whatever_the_umask(store: ForemanStore, tmp_path: Path, factory) -> None:
    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    before = os.umask(0)
    try:
        copy = copy_of(store, "mine", tmp_path / ".review", factory)
    finally:
        os.umask(before)
    assert copy is not None
    try:
        assert (copy.file.stat().st_mode & 0o777) == 0o600
    finally:
        copy.drop()


def test_a_copy_follows_the_stores_search_path(store: ForemanStore, tmp_path: Path, factory) -> None:
    """The store honours ``options=-c search_path=...``: its tables may not be in ``public``."""

    if factory is None:
        pytest.skip("Postgres only")
    fill(store)
    connection = store._connection
    connection.executescript("ALTER SCHEMA public RENAME TO elsewhere; CREATE SCHEMA public")
    try:
        moved = SimpleNamespace(location=with_options(store.location, "options=-c%20search_path%3Delsewhere"))
        copy = copy_of(moved, "mine", tmp_path / ".review", factory)
        assert copy is not None, (tmp_path / ".review" / "copy-failed.txt").read_text()
        try:
            with ForemanStore(copy.location) as held:
                assert [r[0] for r in held._connection.execute("SELECT id FROM projects").fetchall()] == ["mine"]
                assert count(held, "tasks") == 1
        finally:
            copy.drop()
        # A path that finds no store says so, rather than an undefined table (or an empty copy).
        nowhere = SimpleNamespace(location=with_options(store.location, "options=-c%20search_path%3Dpg_catalog"))
        assert copy_of(nowhere, "mine", tmp_path / ".review2", factory) is None
        assert "not a Foreman store" in (tmp_path / ".review2" / "copy-failed.txt").read_text()
    finally:
        connection.executescript("DROP SCHEMA public; ALTER SCHEMA elsewhere RENAME TO public")


def test_a_failed_copy_is_reported_without_depending_on_the_loggers_propagation(
    store: ForemanStore, tmp_path: Path
) -> None:
    """``foreman`` sets ``propagate = False`` once JSON logging is set up: ``caplog`` then sees nothing."""

    import logging

    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)
    messages: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    logger = logging.getLogger("foreman.store.review_copy")
    handler, level = Collect(), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    try:
        def no_container():
            raise PostgresContainerError("neither docker nor podman")

        assert copy_of(store, "mine", tmp_path / ".review", no_container) is None
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    assert any("could not be made" in message for message in messages)


# --- Rows that name a row the copy leaves out (FOR-F298) ---


def _resources(store: ForemanStore) -> None:
    """A worker with a resource of its own; each project with one, and with one of the server's it names."""

    from foreman.domain.resources import Resource

    at = "2026-12-23T00:00:00Z"
    store._connection.execute("INSERT INTO workers (id, name, created_at) VALUES ('w1', 'w1', %s)", (at,))
    store._connection.commit()
    store.save_resource(Resource(id="r-worker", name="gpu", place="worker", worker_id="w1", decided_by="nobody"))
    store.save_resource(Resource(id="r-unnamed", name="spare", place="server", decided_by="nobody"))
    for pid in ("mine", "theirs"):
        store.save_resource(
            Resource(id=f"r-{pid}", name="env", place="project", project_id=pid, decided_by="nobody")
        )
        store.save_resource(Resource(id=f"r-server-{pid}", name=f"port-{pid}", place="server", decided_by="nobody"))
        store.name_server_resource(pid, f"r-server-{pid}", added_by="test", at=at)


@pytest.mark.parametrize(
    ("project", "resources", "named"),
    [
        (
            None,
            {"r-unnamed", "r-mine", "r-theirs", "r-server-mine", "r-server-theirs"},
            {"r-server-mine", "r-server-theirs"},
        ),
        ("mine", {"r-mine", "r-server-mine"}, {"r-server-mine"}),
    ],
)
def test_a_database_with_resources_in_every_place_is_copied_without_the_workers(
    store: ForemanStore, tmp_path: Path, factory, project, resources, named
) -> None:
    """A worker's resource broke the copy's foreign key to ``workers``, and a server's the one to ``resources``."""

    fill(store)
    _resources(store)
    copy = copy_of(store, project, tmp_path / ".review", factory)
    assert copy is not None, copy_failure(tmp_path / ".review")
    try:
        with ForemanStore(copy.location) as held:
            found = {r.id for r in held.list_resources() if not r.id.startswith("resource-merge-")}
            assert found == resources
            rows = held._connection.execute("SELECT resource_id FROM project_resources").fetchall()
            assert {row[0] for row in rows} == named
            assert count(held, "workers") == 0
    finally:
        copy.drop()


def test_a_copy_names_no_task_of_another_project_that_made_a_resource(
    store: ForemanStore, tmp_path: Path, factory
) -> None:
    from foreman.domain.resources import MakingTask

    fill(store)
    _resources(store)
    for resource_id, project in (("r-mine", "mine"), ("r-server-mine", "theirs")):
        store.change_resource_record(
            resource_id, maker=("", MakingTask(f"t-{project}", f"{project}-1", project)),
            changed_by="test", changed_at="2026-12-23T00:00:00Z",
        )  # fmt: skip
    copy = copy_of(store, "mine", tmp_path / ".review", factory)
    assert copy is not None, copy_failure(tmp_path / ".review")
    try:
        with ForemanStore(copy.location) as held:
            assert held.get_resource("r-mine").made_by_task == MakingTask("t-mine", "mine-1", "mine")
            # That a task made it is kept, and not which.
            assert held.get_resource("r-server-mine").made_by_task == MakingTask("", "", "")
    finally:
        copy.drop()


def test_every_reference_to_an_emptied_table_is_left_out_of_a_copy(store: ForemanStore) -> None:
    """A new column that names a row of an emptied table must be emptied, or its rows left out, or no copy is made."""

    references = store._connection.execute(
        "SELECT c.conrelid::regclass::text, a.attname, c.confrelid::regclass::text "
        "FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
        "WHERE c.contype = 'f' AND c.connamespace = current_schema()::regnamespace"
    ).fetchall()
    unhandled = [
        (table, column, parent)
        for table, column, parent in (tuple(row) for row in references)
        if parent in TABLES_EMPTIED_IN_A_COPY
        and table not in TABLES_EMPTIED_IN_A_COPY
        and column not in COLUMNS_EMPTIED_IN_A_COPY.get(table, ())
        and column not in ROWS_LEFT_OUT_OF_A_COPY.get(table, ())
    ]
    assert references and unhandled == []
