"""A Postgres store recovers: connections, the listener, the engine's slow poll, the address's options."""

from __future__ import annotations

import time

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
    store = ForemanStore(custom)
    try:
        show = lambda name: store._connection.execute(f"SHOW {name}").fetchone()[0]  # noqa: E731
        assert show("statement_timeout") == "1234ms"
        assert show("search_path") == "public"
        assert show("timezone") == "UTC"
        assert show("lock_timeout") != "0"
    finally:
        store.close()


def test_listener_killed_next_command_wakes_idle_engine(address: str) -> None:
    store = ForemanStore(address)
    try:
        watcher = PostgresChangeWatcher(address, slow_poll_seconds=0.3)
        assert store.data_version() is not None
        base = store.data_version()
        killer = ForemanStore(address)
        killer._connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND query ILIKE 'LISTEN%'"
        )
        killer.close()
        time.sleep(0.3)
        _commit_from_elsewhere(address)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and store.data_version() == base:
            time.sleep(0.05)
        assert store.data_version() != base
        assert watcher.wait(1.0) is True
        watcher.close()
    finally:
        store.close()


def test_closed_listener_idle_engine_wakes_within_slow_poll(address: str) -> None:
    store = ForemanStore(address)
    try:
        base = store.data_version()
        store._version_watcher._listener.close()
        _commit_from_elsewhere(address)
        start = time.monotonic()
        while time.monotonic() - start < 7.5 and store.data_version() == base:
            time.sleep(0.1)
        assert store.data_version() != base
        assert time.monotonic() - start < 7.0
    finally:
        store.close()
