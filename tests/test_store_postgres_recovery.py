"""A Postgres store recovers: connections, the listener, the engine's slow poll, the address's options."""

from __future__ import annotations

import socket
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import pytest

from foreman.store import ForemanStore
from foreman.store.changes import PostgresChangeWatcher

pytestmark = pytest.mark.usefixtures("postgres_server")


@pytest.fixture
def address(postgres_server):
    name, address = postgres_server.new_database(migrated=True)
    yield address
    postgres_server.drop(name)


def _commit_from_elsewhere(address: str) -> None:
    other = ForemanStore(address)
    try:
        other._connection.execute("SELECT 1")
        other._connection.execute("UPDATE schema_migrations SET version = version")
        other._connection.commit()
    finally:
        other.close()


def test_killed_backend_is_recovered_on_next_call(address: str) -> None:
    store = ForemanStore(address)
    try:
        assert store._connection.execute("SELECT 1 AS one").fetchone()["one"] == 1
        killer = ForemanStore(address)
        killer._connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND application_name = ''"
        )
        killer.close()
        assert store._connection.execute("SELECT 2 AS two").fetchone()["two"] == 2
        # A write after recovery works too.
        store._connection.execute("UPDATE schema_migrations SET version = version")
        store._connection.commit()
    finally:
        store.close()


def test_options_in_the_address_are_kept_with_utc(address: str) -> None:
    sep = "&" if "?" in address else "?"
    custom = f"{address}{sep}options=-c%20statement_timeout%3D1234%20-c%20search_path%3Dpublic"
    store = ForemanStore(custom, busy_timeout_seconds=7)
    try:
        show = lambda name: store._connection.execute(f"SHOW {name}").fetchone()[0]  # noqa: E731
        assert show("statement_timeout") == "1234ms"
        assert show("search_path") == "public"
        assert show("timezone") == "UTC"
        # Ours is the store's busy timeout, exactly; a bare "not 0" would pass for any value.
        assert show("lock_timeout") == "7s"
    finally:
        store.close()


def test_a_lock_timeout_in_the_address_is_not_overridden(address: str) -> None:
    sep = "&" if "?" in address else "?"
    store = ForemanStore(f"{address}{sep}options=-c%20lock_timeout%3D1500", busy_timeout_seconds=7)
    try:
        assert store._connection.execute("SHOW lock_timeout").fetchone()[0] == "1500ms"
    finally:
        store.close()


def _kill_listener(address: str) -> None:
    killer = ForemanStore(address)
    try:
        killer._connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND query ILIKE 'LISTEN%'"
        )
    finally:
        killer.close()


def _wait_until(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


@pytest.mark.parametrize("how", ["backend killed", "closed here"])
def test_a_lost_listener_comes_back_and_then_hears_a_commit_by_notice(address: str, how: str) -> None:
    """After the reconnect (which moves the version once), a commit moves it again, well inside the slow poll."""

    store = ForemanStore(address)
    try:
        store.data_version()
        watcher = store._version_watcher  # the store's own: no second watcher
        assert watcher._slow_poll >= 5.0
        before = store.data_version()
        if how == "closed here":
            watcher._listener.close_connection()
        else:
            _kill_listener(address)
        # The reconnect moves the version once ...
        assert _wait_until(lambda: store.data_version() != before, 3.0)
        assert watcher._listener.listening
        settled = store.data_version()
        time.sleep(0.3)
        assert store.data_version() == settled, "nothing moves it while nothing is committed"
        # ... and only the commit moves it after that, by the notice, not the slow poll.
        started = time.monotonic()
        _commit_from_elsewhere(address)
        assert _wait_until(lambda: store.data_version() != settled, 3.0)
        assert time.monotonic() - started < 3.0 < watcher._slow_poll
    finally:
        store.close()


def test_slow_poll_moves_the_version_with_the_listener_up_and_no_notice(address: str) -> None:
    watcher = PostgresChangeWatcher(address, slow_poll_seconds=1.0)
    try:
        assert watcher._listener.listening
        first = watcher.version()
        time.sleep(0.4)
        assert watcher.version() == first, "not before the slow poll is due"
        assert _wait_until(lambda: watcher.version() != first, 2.5)
        assert watcher._listener.listening, "it was the slow poll, not a reconnect"
    finally:
        watcher.close()


def _engine_on(store: ForemanStore, tick: float = 0.05):
    from foreman.domain.models import Project, Sprint, Task
    from foreman.engine.resident import ResidentEngine

    store.save_project(Project(id="p1", name="P", repo_path=".", workflow_id="development"))
    store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active", order_index=0))
    store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T", status="todo"))
    return ResidentEngine(
        store=store, project_id="p1", orchestrator=object(), tick_seconds=tick  # type: ignore[arg-type]
    )


def _after(seconds: float, action) -> threading.Thread:
    thread = threading.Thread(target=lambda: (time.sleep(seconds), action()), daemon=True)
    thread.start()
    return thread


def _change_the_task(address: str) -> None:
    other = ForemanStore(address)
    try:
        task = other.get_task("t1")
        task.status = "blocked"
        other.save_task(task)
    finally:
        other.close()


def test_the_engines_wait_ends_on_the_notice_of_a_commit(address: str) -> None:
    store = ForemanStore(address)
    try:
        engine = _engine_on(store)
        store.data_version()
        store._version_watcher._slow_poll = 60.0  # only a notice can wake it
        thread = _after(0.4, lambda: _change_the_task(address))
        started = time.monotonic()
        assert engine._wait_for_change(5.0) is True
        assert time.monotonic() - started < 3.0
        thread.join()
    finally:
        store.close()


def test_the_engines_wait_ends_by_the_slow_poll_when_a_notice_is_lost(address: str) -> None:
    store = ForemanStore(address)
    try:
        engine = _engine_on(store)
        store.data_version()
        store._version_watcher._slow_poll = 0.6
        # A commit that rings no bell: the script path of the seam does not notify.
        silent = lambda: store._connection.executescript(  # noqa: E731
            "UPDATE tasks SET status = 'blocked' WHERE id = 't1'"
        )
        thread = _after(0.2, silent)
        started = time.monotonic()
        assert engine._wait_for_change(5.0) is True
        assert time.monotonic() - started < 3.0
        assert store._version_watcher._listener.listening
        thread.join()
    finally:
        store.close()


def _address_with(address: str, *, password: str | None = None, database: str | None = None) -> str:
    parts = urlsplit(address)
    netloc = parts.netloc
    if password is not None:
        user = netloc.split("@")[0].split(":")[0]
        netloc = f"{user}:{password}@{netloc.rsplit('@', 1)[1]}"
    path = f"/{database}" if database else parts.path
    return urlunsplit((parts.scheme, netloc, path, parts.query, parts.fragment))


def test_a_wrong_password_fails_within_the_connect_timeout_and_names_the_cause(address: str) -> None:
    import psycopg

    started = time.monotonic()
    with pytest.raises(psycopg.OperationalError) as caught:
        ForemanStore(_address_with(address, password="not-the-password"))
    assert time.monotonic() - started < 5.0
    assert "password authentication failed" in str(caught.value)
    assert "not-the-password" not in str(caught.value)


def test_a_missing_database_and_a_server_that_is_down_fail_fast_with_their_cause(address: str) -> None:
    import psycopg

    started = time.monotonic()
    with pytest.raises(psycopg.OperationalError) as caught:
        ForemanStore(_address_with(address, database="no_such_database_here"))
    assert "does not exist" in str(caught.value)
    parts = urlsplit(address)
    down = urlunsplit((parts.scheme, f"{parts.netloc.rsplit('@', 1)[0]}@127.0.0.1:1", parts.path, "", ""))
    with pytest.raises(psycopg.OperationalError) as caught:
        ForemanStore(down)
    assert time.monotonic() - started < 5.0
    assert "pool initialization" not in str(caught.value)


@pytest.fixture
def blackhole():
    """An address that accepts a connection and never answers: a host that drops packets, for libpq."""

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(0)
    try:
        yield f"postgresql://u:p@127.0.0.1:{listener.getsockname()[1]}/db"
    finally:
        listener.close()


def test_a_listener_reconnect_to_a_host_that_drops_packets_returns_within_a_bound(
    blackhole: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foreman.store.postgres import ChangeListener

    monkeypatch.setattr(ChangeListener, "CONNECT_TIMEOUT_SECONDS", 1)
    outcome: list[float] = []

    def attempt() -> None:
        started = time.monotonic()
        listener = ChangeListener(blackhole)
        listener.wait(0.0)
        outcome.append(time.monotonic() - started)

    thread = threading.Thread(target=attempt, daemon=True)
    thread.start()
    thread.join(8.0)
    assert outcome, "the listener never gave up on the host"
    assert outcome[0] < 6.0


def test_connection_defaults_carry_a_timeout_and_keepalives_unless_the_address_sets_them() -> None:
    from foreman.store.postgres import connection_defaults

    defaults = connection_defaults("postgresql://u@h/db")
    assert defaults["connect_timeout"] >= 1 and defaults["keepalives"] == 1
    kept = connection_defaults("postgresql://u@h/db?connect_timeout=2&keepalives=0")
    assert "connect_timeout" not in kept and "keepalives" not in kept


def test_the_dashboards_stores_share_one_pool_and_leak_no_threads(address: str) -> None:
    from foreman.api.context import open_store
    from foreman.store.postgres import close_shared_pools

    def pool_threads() -> int:
        return sum(1 for t in threading.enumerate() if "pool" in t.name.lower())

    close_shared_pools()
    try:
        with open_store(address) as first:
            first.get_task("none")
            pool = first._connection._raw._pool
        baseline = pool_threads()
        for _ in range(25):
            with open_store(address) as store:
                assert store._connection._raw._pool is pool
                store.get_task("none")
        assert pool_threads() == baseline
        assert not pool.closed, "a store's close leaves the shared pool open"
    finally:
        close_shared_pools()
    assert pool.closed


def _backends(postgres_server, address: str) -> int:
    name = urlsplit(address).path.lstrip("/")
    return postgres_server._admin._connection.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = %s", (name,)
    ).fetchone()[0]


def test_a_dashboard_holds_a_few_connections_under_load_and_lets_idle_ones_go(
    address: str, postgres_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foreman.api.context import open_store
    from foreman.store.postgres import PostgresConnection, close_shared_pools

    assert PostgresConnection.SHARED_POOL_SIZE <= 4
    monkeypatch.setattr(PostgresConnection, "SHARED_MAX_IDLE_SECONDS", 1.0)
    close_shared_pools()

    def request() -> None:
        with open_store(address) as store:
            store._connection.execute("SELECT pg_sleep(0.3)")

    threads = [threading.Thread(target=request) for _ in range(16)]
    for t in threads:
        t.start()
    peak = 0
    while any(t.is_alive() for t in threads):
        peak = max(peak, _backends(postgres_server, address))
        time.sleep(0.05)
    for t in threads:
        t.join()
    # One more may be seen for an instant: the probe that opens the pool, before it closes.
    assert peak <= PostgresConnection.SHARED_POOL_SIZE + 1
    deadline = time.monotonic() + 8
    while _backends(postgres_server, address) > 1 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert _backends(postgres_server, address) <= 1, "idle connections above the pool's one stay open"


def test_a_dashboard_request_with_the_server_down_fails_within_the_connect_timeout_and_recovers_at_once(
    address: str, postgres_server
) -> None:
    import psycopg

    from foreman.api.context import open_store
    from foreman.store.postgres import close_shared_pools

    name = urlsplit(address).path.lstrip("/")
    close_shared_pools()
    with open_store(address) as store:
        store.get_task("none")
    postgres_server._run(f"ALTER DATABASE {name} WITH ALLOW_CONNECTIONS false")
    try:
        postgres_server._run(
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{name}'"
        )
        for _ in range(2):
            started = time.monotonic()
            with pytest.raises(psycopg.OperationalError) as caught:
                with open_store(address) as store:
                    store.get_task("none")
            assert time.monotonic() - started < 12.0
            assert "not currently accepting connections" in str(caught.value) or "not reachable" in str(
                caught.value
            )
    finally:
        postgres_server._run(f"ALTER DATABASE {name} WITH ALLOW_CONNECTIONS true")
    started = time.monotonic()
    with open_store(address) as store:
        store.get_task("none")
    assert time.monotonic() - started < 3.0, "the first request after recovery waited for a pool's backoff"


def test_a_listener_that_cannot_connect_does_not_retry_on_every_wait(
    blackhole: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foreman.store.postgres import ChangeListener

    monkeypatch.setattr(ChangeListener, "CONNECT_TIMEOUT_SECONDS", 1)
    listener = ChangeListener(blackhole)
    started = time.monotonic()
    for _ in range(3):
        listener.wait(0.0)
    assert time.monotonic() - started < 0.9, "each wait tried to connect again"


@pytest.mark.parametrize("kind", ["engine", "cli", "dashboard"])
def test_a_store_of_each_kind_works_again_after_an_outage_longer_than_the_acquire_timeout(
    address: str, postgres_server, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    from foreman.store.postgres import PostgresConnection, close_shared_pools

    monkeypatch.setattr(PostgresConnection, "ACQUIRE_TIMEOUT_SECONDS", 1.0)
    name = urlsplit(address).path.lstrip("/")
    close_shared_pools()
    # One store lives through the outage, as a resident engine's, a CLI's or a
    # dashboard's does; the dashboard's takes the shared pool.
    store = ForemanStore(address, shared_pool=kind == "dashboard")
    try:
        store.get_task("none")
        postgres_server._run(f"ALTER DATABASE {name} WITH ALLOW_CONNECTIONS false")
        try:
            postgres_server._run(
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{name}'"
            )
            for _ in range(2):
                with pytest.raises(psycopg.OperationalError):
                    store.get_task("none")
        finally:
            postgres_server._run(f"ALTER DATABASE {name} WITH ALLOW_CONNECTIONS true")
        for _ in range(3):
            store.get_task("none")
            time.sleep(0.5)
    finally:
        store.close()
        close_shared_pools()


def test_dashboard_reads_wait_behind_a_long_write_and_none_fails_while_the_server_is_up(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writers queued behind the engine's write hold every shared connection: readers wait, as for the lock."""

    from foreman.store.postgres import PostgresConnection, close_shared_pools

    monkeypatch.setattr(PostgresConnection, "ACQUIRE_TIMEOUT_SECONDS", 0.5)
    close_shared_pools()
    errors: list[BaseException] = []
    waited: list[float] = []
    engine = ForemanStore(address)
    try:
        engine.get_task("none")

        def write() -> None:
            try:
                with ForemanStore(address, shared_pool=True) as store, store.atomic():
                    store.get_task("none")
            except BaseException as exc:  # noqa: BLE001 - every failure is the finding
                errors.append(exc)

        def read() -> None:
            started = time.monotonic()
            try:
                with ForemanStore(address, shared_pool=True) as store:
                    store.get_task("none")
            except BaseException as exc:  # noqa: BLE001 - every failure is the finding
                errors.append(exc)
            waited.append(time.monotonic() - started)

        with engine.atomic():
            writers = [threading.Thread(target=write) for _ in range(PostgresConnection.SHARED_POOL_SIZE)]
            for thread in writers:
                thread.start()
            time.sleep(0.5)
            readers = [threading.Thread(target=read) for _ in range(3)]
            for thread in readers:
                thread.start()
            # Four acquire timeouts: each reader's wait times out on a pool
            # that is busy, not on a server that is down.
            time.sleep(2.0)
        for thread in writers + readers:
            thread.join(30)
    finally:
        engine.close()
        close_shared_pools()
    assert errors == []
    assert len(waited) == 3 and min(waited) > 1.0, waited


def test_a_listener_that_cannot_connect_backs_off_and_never_blocks_a_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from foreman.store.postgres import ChangeListener

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    refused = f"postgresql://u:p@127.0.0.1:{probe.getsockname()[1]}/db"
    probe.close()
    attempts: list[float] = []
    original = ChangeListener._connect

    def counted(self) -> bool:
        attempts.append(time.monotonic())
        return original(self)

    monkeypatch.setattr(ChangeListener, "_connect", counted)
    monkeypatch.setattr(ChangeListener, "RECONNECT_SECONDS", 0.2)
    listener = ChangeListener(refused)
    try:
        deadline = time.monotonic() + 3.2
        slowest = 0.0
        while time.monotonic() < deadline:
            started = time.monotonic()
            assert listener.wait(0.0) is None
            slowest = max(slowest, time.monotonic() - started)
            time.sleep(0.02)
        # 0.2, 0.4, 0.8, 1.6 s apart: five attempts in 3.2 s, not sixteen.
        assert 3 <= len(attempts) <= 6, attempts
        gaps = [b - a for a, b in zip(attempts, attempts[1:])]
        assert all(later > earlier for earlier, later in zip(gaps, gaps[1:])), gaps
        assert slowest < 0.1
    finally:
        listener.close()


def test_a_listener_reconnecting_to_a_host_that_drops_packets_never_blocks_a_wait(
    blackhole: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foreman.store.postgres import ChangeListener

    monkeypatch.setattr(ChangeListener, "CONNECT_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(ChangeListener, "RECONNECT_SECONDS", 0.0)
    listener = ChangeListener(blackhole)
    try:
        listener._next_attempt = 0.0
        started = time.monotonic()
        for _ in range(20):
            assert listener.wait(0.05) is None
        # Twenty waits of 0.05 s while an attempt hangs for 1 s on its own thread.
        assert time.monotonic() - started < 1.6
    finally:
        listener.close()


def _add_a_column_from_elsewhere(address: str, table: str) -> None:
    migrator = ForemanStore(address)
    try:
        migrator._connection.executescript(f"ALTER TABLE {table} ADD COLUMN added_later TEXT")
    finally:
        migrator.close()


@pytest.mark.parametrize("in_transaction", [False, True])
def test_a_statement_read_many_times_survives_a_column_added_while_the_store_is_open(
    address: str, in_transaction: bool
) -> None:
    """FOR-F44: a migration run while an engine is up must not fail the engine's next read.

    A statement the connection had prepared (psycopg prepares one after a few
    runs) before the column was added failed with "cached plan must not change
    result type"; the store's connections prepare none, so it is planned again.
    """

    store = ForemanStore(address)
    try:
        for _ in range(20):
            assert store._connection.execute("SELECT * FROM engine_commands").fetchall() == []
        store._connection.commit()
        _add_a_column_from_elsewhere(address, "engine_commands")
        if in_transaction:
            store._connection.execute("UPDATE schema_migrations SET version = version")
        rows = store._connection.execute("SELECT * FROM engine_commands")
        assert "added_later" in [column.name for column in rows.description]
        store._connection.commit()
    finally:
        store.close()
