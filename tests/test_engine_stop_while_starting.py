"""A stop asked for at any point after ``serve.started`` is a clean stop (FOR-F334)."""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest

import foreman
from foreman.cli import engine as cli_engine
from foreman.cli import main
from foreman.cli.engine import CONTINUES_ENV
from foreman.engine.errors import OrchestratorError
from foreman.engine.lock import EngineLock
from foreman.engine.resident import ResidentEngine
from foreman.engine.resident.base import ServeResult
from foreman.engine.resident.serve import serve_project
from foreman.runner.process import install_shutdown_handlers, reset_shutdown_handlers
from foreman.store import ForemanStore
from test_serve import _idle, _seed_project, _StubOrchestrator

SIGNALS = [signal.SIGTERM, signal.SIGINT]


class _Log(logging.Handler):
    """The events the engine logged; ``at`` runs something as one is written."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.events: list[str] = []
        self.at: dict[str, Callable[[], None]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        self.events.append(record.getMessage())
        act = self.at.pop(record.getMessage(), None)
        if act is not None:
            act()


@pytest.fixture
def store(database: str, tmp_path: Path) -> Iterator[ForemanStore]:
    with ForemanStore(database) as opened:
        opened.initialize()
        _seed_project(opened, str(tmp_path))
        yield opened


@pytest.fixture
def log() -> Iterator[_Log]:
    handler = _Log()
    logger = logging.getLogger("foreman.test.stop_while_starting")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


@pytest.fixture
def handlers() -> Iterator[None]:
    """The program's own signal handlers: a signal a test sends itself runs them at once."""

    reset_shutdown_handlers()
    assert install_shutdown_handlers()
    yield
    reset_shutdown_handlers()


def _serve(store: ForemanStore, log: _Log, **kwargs: object) -> tuple[ServeResult, _StubOrchestrator]:
    orchestrator = _StubOrchestrator([_idle()], holder_id="holder")
    lock = EngineLock(
        store=store, project_id="project-1", holder_id="holder",
        heartbeat_seconds=0, on_lost=lambda _lock: None,
    )
    result = serve_project(
        store=store, project_id="project-1", lock=lock,
        orchestrator=orchestrator,  # type: ignore[arg-type]
        logger=logging.getLogger("foreman.test.stop_while_starting"),
        **kwargs,  # type: ignore[arg-type]
    )
    return result, orchestrator


def _lock_is_free(store: ForemanStore) -> bool:
    return store.get_active_lease(
        project_id="project-1", resource_type="engine", resource_id="project-1"
    ) is None


def _is_a_clean_stop(store: ForemanStore, log: _Log, result: ServeResult) -> None:
    assert (result.stop_reason, result.exit_code) == ("stopped", 0)
    assert log.events[-3:] == ["serve.stopping", "serve.stopped", "serve.lock_released"]
    assert log.events.count("serve.stopping") == log.events.count("serve.stopped") == 1
    assert "serve.crashed" not in log.events
    assert _lock_is_free(store)


@pytest.mark.parametrize("signum", SIGNALS)
@pytest.mark.parametrize("where", ["list_engine_commands", "clear_backend_waits"])
def test_a_stop_inside_attach_is_a_clean_stop(
    store: ForemanStore, log: _Log, handlers: None, monkeypatch: pytest.MonkeyPatch,
    where: str, signum: signal.Signals,
) -> None:
    real = getattr(store, where)
    sent: list[int] = []

    def stopped(*args: object, **kwargs: object) -> object:
        if not sent:
            sent.append(signum)
            signal.raise_signal(signum)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, where, stopped)
    result, orchestrator = _serve(store, log)
    assert sent and orchestrator.calls == []
    assert signum.name in (result.detail or "")
    _is_a_clean_stop(store, log, result)


@pytest.mark.parametrize("signum", SIGNALS)
def test_a_stop_as_the_start_is_logged_is_a_clean_stop(
    store: ForemanStore, log: _Log, handlers: None, signum: signal.Signals
) -> None:
    log.at["serve.started"] = lambda: signal.raise_signal(signum)
    result, orchestrator = _serve(store, log)
    assert orchestrator.calls == []
    _is_a_clean_stop(store, log, result)


@pytest.mark.parametrize("signum", SIGNALS)
def test_a_stop_before_the_first_pass_is_a_clean_stop(
    store: ForemanStore, log: _Log, handlers: None, monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    """Attached, and in the loop's first turn: its commands are read, no pass has begun."""

    monkeypatch.setattr(
        ResidentEngine, "_deliver_notifications", lambda _self: signal.raise_signal(signum)
    )
    result, orchestrator = _serve(store, log)
    assert (result.passes, orchestrator.calls) == (0, [])
    _is_a_clean_stop(store, log, result)


@pytest.mark.parametrize("again_at", ["serve.stopping", "serve.stopped", "serve.lock_released"])
def test_a_second_signal_while_the_engine_stops_changes_nothing(
    store: ForemanStore, log: _Log, handlers: None, again_at: str
) -> None:
    """Ctrl-C pressed twice: the engine is stopping already."""

    log.at["serve.started"] = lambda: signal.raise_signal(signal.SIGINT)
    log.at[again_at] = lambda: signal.raise_signal(signal.SIGINT)
    result, _ = _serve(store, log)
    _is_a_clean_stop(store, log, result)


def test_a_stop_while_the_engine_ends_for_newer_code_wins_over_the_restart(
    store: ForemanStore, log: _Log, handlers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ResidentEngine, "_new_code_is_ready", lambda _self, **_: True)
    log.at["serve.new_code"] = lambda: signal.raise_signal(signal.SIGTERM)
    _is_a_clean_stop(store, log, _serve(store, log)[0])

    # Later still: the loop is over, and the engine is tidying up.
    log.events.clear()
    monkeypatch.setattr(
        ResidentEngine, "_clear_published_waits", lambda _self: signal.raise_signal(signal.SIGTERM)
    )
    _is_a_clean_stop(store, log, _serve(store, log)[0])


@pytest.mark.parametrize("stopped", [True, False])
def test_the_program_does_not_start_again_after_a_stop_while_it_gave_back_the_lock(
    store: ForemanStore, database: str, handlers: None, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    release = EngineLock.release

    def released(lock: EngineLock) -> bool:
        if stopped:
            signal.raise_signal(signal.SIGTERM)
        return release(lock)

    restarts: list[object] = []
    monkeypatch.setattr(EngineLock, "release", released)
    monkeypatch.setattr(ResidentEngine, "_new_code_is_ready", lambda _self, **_: True)
    monkeypatch.setattr(cli_engine, "configure_json_logging", lambda: None)
    monkeypatch.setattr(cli_engine, "restart_program", lambda argv: restarts.append(argv) or 0)
    monkeypatch.setenv(CONTINUES_ENV, "")  # put back as it was when the test ends
    assert main(["serve", "project-1", "--db", database]) == 0
    assert len(restarts) == (0 if stopped else 1)
    assert _lock_is_free(store)


@pytest.mark.parametrize(
    ("error", "stop_reason", "event"),
    [
        (ValueError("no such column"), "crashed", "serve.crashed"),
        (OrchestratorError("no such project"), "error", "serve.failed"),
    ],
)
def test_a_real_failure_in_attach_is_a_failure(
    store: ForemanStore, log: _Log, monkeypatch: pytest.MonkeyPatch,
    error: Exception, stop_reason: str, event: str,
) -> None:
    def fails(*_: object, **__: object) -> None:
        raise error

    monkeypatch.setattr(store, "list_engine_commands", fails)
    result, orchestrator = _serve(store, log)
    assert (result.stop_reason, result.exit_code) == (stop_reason, 1)
    assert str(error) in (result.detail or "")
    assert orchestrator.calls == []
    assert log.events[-3:] == [event, "serve.stopped", "serve.lock_released"]
    assert "serve.stopping" not in log.events
    assert _lock_is_free(store)


# --- The real program -------------------------------------------------------


def _start(database: str, tmp_path: Path) -> subprocess.Popen[str]:
    env = {**os.environ, "FOREMAN_DB": database, "PYTHONPATH": str(Path(foreman.__file__).parents[1])}
    env.pop(CONTINUES_ENV, None)
    return subprocess.Popen(
        [sys.executable, "-m", "foreman", "serve", "project-1"],
        cwd=tmp_path, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )


def _events(stderr: str) -> list[str]:
    """The events logged; the connection pool may say in plain text that it dropped a connection."""

    return [json.loads(line)["event"] for line in stderr.splitlines() if line.startswith("{")]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no signal to send another process that it can handle")
@pytest.mark.parametrize("signum", SIGNALS)
def test_the_real_program_stopped_in_a_query_of_attach_exits_0(
    store: ForemanStore, database: str, tmp_path: Path, signum: signal.Signals
) -> None:
    """The engine is held in attach's read of the commands by a lock on their table."""

    with psycopg.connect(database) as holding, psycopg.connect(database, autocommit=True) as looking:
        holding.execute("LOCK TABLE engine_commands IN ACCESS EXCLUSIVE MODE")
        engine = _start(database, tmp_path)
        try:
            deadline = time.monotonic() + 60
            while not looking.execute(
                "SELECT 1 FROM pg_locks l WHERE NOT l.granted AND l.relation = 'engine_commands'::regclass"
            ).fetchone():
                assert engine.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            engine.send_signal(signum)
            _, stderr = engine.communicate(timeout=60)
        finally:
            if engine.poll() is None:
                engine.kill()
                engine.wait()
    assert engine.returncode == 0, stderr
    assert "Traceback" not in stderr
    events = _events(stderr)
    assert events == [
        "serve.lock_acquired", "serve.started", "serve.stopping", "serve.stopped", "serve.lock_released",
    ]
    assert _lock_is_free(store)


def test_the_real_program_that_cannot_attach_exits_1(
    store: ForemanStore, database: str, tmp_path: Path
) -> None:
    with psycopg.connect(database, autocommit=True) as breaking:
        breaking.execute("ALTER TABLE engine_commands RENAME TO engine_commands_gone")
    engine = _start(database, tmp_path)
    _, stderr = engine.communicate(timeout=60)
    assert engine.returncode == 1, stderr
    events = _events(stderr)
    assert events[-3:] == ["serve.crashed", "serve.stopped", "serve.lock_released"]
    assert _lock_is_free(store)
