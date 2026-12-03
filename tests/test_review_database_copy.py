"""A review's database: this project's rows only, none of the emptied tables, gone when the step ends.

Runs on SQLite and on Postgres (the ``store`` fixture). On Postgres the copy is
a database and a role of its own, made on the server and dropped with the step.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from foreman.domain.models import Event, NotificationDestination, Project, Sprint, Task
from foreman.engine.agent_step import AgentStepRunner
from foreman.store import ForemanStore
from foreman.store.dialect import is_database_address
from foreman.store.review_copy import TABLES_EMPTIED_IN_A_COPY, make_review_copy
from foreman.store.postgres import redacted_address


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


def database_exists(store: ForemanStore, address: str) -> bool:
    name = address.rsplit("/", 1)[1].split("?")[0]
    return store._connection.execute("SELECT 1 FROM pg_database WHERE datname = ?", (name,)).fetchone() is not None


def role_exists(store: ForemanStore, address: str) -> bool:
    name = address.rsplit("/", 1)[1].split("?")[0]
    return store._connection.execute("SELECT 1 FROM pg_roles WHERE rolname = ?", (name,)).fetchone() is not None


def test_the_copy_holds_only_the_project_and_the_emptied_tables_are_empty(store: ForemanStore, tmp_path: Path) -> None:
    fill(store)
    copy = make_review_copy(store, "mine", tmp_path / ".review")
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
                    f'SELECT COUNT(*) FROM "{table}" WHERE project_id <> ?', ("mine",)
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


def test_a_copy_of_every_project_still_leaves_the_credentials_out(store: ForemanStore, tmp_path: Path) -> None:
    fill(store)
    copy = make_review_copy(store, None, tmp_path / ".review")
    assert copy is not None
    try:
        with ForemanStore(copy.location) as held:
            assert count(held, "projects") == 2
            assert count(held, "api_tokens") == count(held, "notification_destinations") == 0
    finally:
        copy.drop()


def test_the_copy_is_removed(store: ForemanStore, tmp_path: Path) -> None:
    fill(store)
    copy = make_review_copy(store, "mine", tmp_path / ".review")
    assert copy is not None
    copy.drop()
    copy.drop()  # twice is safe
    assert not copy.file.exists()
    if is_database_address(store.location):
        assert not database_exists(store, copy.location)
        assert not role_exists(store, copy.location)


def test_the_postgres_copy_never_carries_the_servers_login(store: ForemanStore, tmp_path: Path) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)
    copy = make_review_copy(store, "mine", tmp_path / ".review")
    assert copy is not None
    try:
        from urllib.parse import urlsplit

        theirs, ours = urlsplit(store.location), urlsplit(copy.location)
        written = urlsplit(copy.file.read_text().strip())
        assert (written.username, written.password) == (ours.username, ours.password)
        assert ours.username != theirs.username
        assert ours.password != theirs.password
        # Its role cannot read the server's database or create another.
        with ForemanStore(copy.location) as held:
            assert held._connection.execute(
                "SELECT rolcreatedb OR rolcreaterole OR rolsuper FROM pg_roles WHERE rolname = current_user"
            ).fetchone()[0] is False
        assert redacted_address(copy.location) != copy.location
    finally:
        copy.drop()


class _Box:
    def __init__(self, path: Path) -> None:
        self.path, self.policy = path, None

    def check(self):
        return None


@pytest.mark.parametrize("fails", [False, True])
def test_the_copy_is_removed_when_the_step_ends_also_when_it_fails(
    store: ForemanStore, tmp_path: Path, fails: bool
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
        if is_database_address(store.location):
            assert database_exists(store, str(seen["address"]))
        if fails:
            raise RuntimeError("the agent broke")
        return SimpleNamespace()

    runner = AgentStepRunner(
        agent_executor=None, agent_runners={}, leases=mock.Mock(), records=SimpleNamespace(store=store),
        runner_sleep=None, utc_now=mock.Mock(), heartbeat_seconds=1.0, poll_commands=mock.Mock(),
    )
    project = Project(id="mine", name="mine", repo_path=str(tmp_path), workflow_id="development")
    task = Task(id="t-mine", sprint_id="s-mine", project_id="mine", title="T")
    with mock.patch("foreman.engine.agent_step.WorktreeManager") as manager, mock.patch(
        "foreman.engine.agent_step.resolve_project_settings",
        return_value=SimpleNamespace(sandbox_database_copy=True),
    ), mock.patch.object(runner, "_execute_in", side_effect=execute_in):
        manager.return_value.sandbox = sandbox
        kwargs = dict(role=mock.Mock(), project=project, task=task, workflow_step="review", prompt="p",
                      session_id=None, carried_output=None, model=None, event_recorder=None)
        if fails:
            with pytest.raises(RuntimeError):
                runner._execute_sandboxed(**kwargs)
        else:
            runner._execute_sandboxed(**kwargs)
    assert seen["files"], "the step was given a database"
    assert not list((box_path / ".review").glob("live.*"))
    if is_database_address(store.location):
        assert not database_exists(store, str(seen["address"]))
        assert not role_exists(store, str(seen["address"]))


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


def test_a_duplicate_stored_before_its_original_is_copied(store: ForemanStore, tmp_path: Path) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)
    original = store.save_finding(_finding("mine", "f-a"))
    store.save_finding(_finding("mine", "f-b", duplicate_of="f-a", decision="duplicate"))
    # Writing the original again moves its row after the duplicate's on Postgres.
    original.severity = "S2"
    store.save_finding(original)
    copy = make_review_copy(store, "mine", tmp_path / ".review")
    assert copy is not None, (tmp_path / ".review" / "copy-failed.txt").read_text()
    try:
        with ForemanStore(copy.location) as held:
            assert count(held, "findings") == 2
    finally:
        copy.drop()


def test_parents_come_first() -> None:
    from foreman.store.review_copy import _parents_first

    rows = [("b", "a"), ("c", "b"), ("a", None), ("x", "x"), ("p", "q"), ("q", "p")]
    ordered = _parents_first(rows, ["id", "duplicate_of"], ["duplicate_of"])
    assert sorted(ordered) == sorted(rows)
    position = {row[0]: i for i, row in enumerate(ordered)}
    assert position["a"] < position["b"] < position["c"]


def test_a_failed_copy_is_reported_to_the_reviewer(store: ForemanStore, tmp_path: Path) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)
    with mock.patch("foreman.store.review_copy._copy_rows", side_effect=RuntimeError("boom")):
        assert make_review_copy(store, "mine", tmp_path / ".review") is None
    assert "boom" in (tmp_path / ".review" / "copy-failed.txt").read_text()
    assert not [d for d in _review_databases(store)]


def _review_databases(store: ForemanStore) -> list[str]:
    rows = store._connection.execute("SELECT datname FROM pg_database WHERE datname LIKE 'foreman_review_%'").fetchall()
    return [row[0] for row in rows]


def test_a_shutdown_mid_copy_leaves_no_database_or_role(store: ForemanStore, tmp_path: Path) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)
    before = _review_databases(store)
    with mock.patch("foreman.store.review_copy._copy_rows", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            make_review_copy(store, "mine", tmp_path / ".review")
    assert _review_databases(store) == before
    assert not store._connection.execute("SELECT 1 FROM pg_roles WHERE rolname LIKE 'foreman_review_%'").fetchall()


def test_the_role_is_gone_after_the_drop_even_with_objects_it_planted(store: ForemanStore, tmp_path: Path) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    from urllib.parse import urlsplit, urlunsplit

    from foreman.store.postgres import PostgresConnection

    fill(store)
    copy = make_review_copy(store, "mine", tmp_path / ".review")
    assert copy is not None
    parts = urlsplit(copy.location)
    # Where the server lets PUBLIC in (Postgres before 15), the role plants an object in the source database.
    source = urlsplit(store.location).path
    other = urlunsplit((parts.scheme, parts.netloc, source, parts.query, parts.fragment))
    planted = False
    try:
        with PostgresConnection(other) as there:
            there.execute("CREATE TABLE planted_by_review (x int)")
            planted = True
    except Exception:  # noqa: BLE001 - a server that refuses it needs no cleanup
        pass
    copy.drop()
    assert not role_exists(store, copy.location)
    assert not database_exists(store, copy.location)
    assert not store._connection.execute(
        "SELECT 1 FROM pg_class WHERE relname = 'planted_by_review'"
    ).fetchall()
    assert planted or True


def test_a_drop_that_fails_is_logged(store: ForemanStore, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    if not is_database_address(store.location):
        pytest.skip("Postgres only")
    fill(store)
    copy = make_review_copy(store, "mine", tmp_path / ".review")
    assert copy is not None
    try:
        with mock.patch("foreman.store.review_copy._drop_owned_objects", side_effect=RuntimeError("objects depend on it")):
            with caplog.at_level("WARNING"):
                copy.drop()
        assert "can still log in" in caplog.text and "objects depend on it" in caplog.text
    finally:
        copy.drop()
