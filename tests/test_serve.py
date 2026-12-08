"""Coverage for the resident engine, the project engine lock, and JSON logs."""

from __future__ import annotations

import io
import json
import logging
import re
import subprocess
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
import tempfile

from foreman.domain.transitions import move_task
from foreman.engine.lock import (
    EngineBusyError,
    EngineLock,
    EngineLockLostError,
)
import foreman
from foreman.history.logs import (
    AGENT_LIFECYCLE_EVENT_TYPES,
    HIGH_VOLUME_EVENT_TYPES,
    JsonLinesFormatter,
    configure_json_logging,
    event_log_level,
    log_event,
)
from foreman.domain.models import Project, Run, Sprint, Task
from foreman.engine.orchestrator import (
    ForemanOrchestrator,
)
from foreman.engine.errors import (
    OrchestratorError,
)
from foreman.engine.results import (
    ProjectRunResult,
)
from foreman.engine.errors import (
    TaskExecutionError,
)
from foreman.runner.base import AgentEvent, AgentRunConfig
from foreman.runner.process import EngineShutdown
from foreman.engine.resident import ResidentEngine
from foreman.engine.resident.base import ServeResult
from foreman.engine.resident.serve import serve_project
from foreman.store import ForemanStore


def _seed_project(store: ForemanStore, repo_path: str, *, tasks: int = 0) -> Project:
    """Persist a project with an active sprint and ``tasks`` todo tasks."""

    project = Project(
        id="project-1",
        name="Foreman Demo",
        repo_path=repo_path,
        workflow_id="development",
    )
    sprint = Sprint(
        id="sprint-1",
        project_id=project.id,
        title="Resident engine",
        status="active",
        order_index=0,
    )
    store.save_project(project)
    store.save_sprint(sprint)
    for index in range(tasks):
        store.save_task(
            Task(
                id=f"task-{index + 1}",
                sprint_id=sprint.id,
                project_id=project.id,
                title=f"Task {index + 1}",
                status="todo",
                order_index=index,
            )
        )
    return project


class _StubOrchestrator:
    """Orchestrator stand-in that replays scripted pass results.

    The loop under test only needs ``run_project`` and ``holder_id``; using a
    stub keeps timing assertions deterministic and never launches an agent.
    """

    def __init__(self, results, holder_id: str = "holder-stub") -> None:
        self._results = list(results)
        self.holder_id = holder_id
        self.calls: list[bool] = []
        self.targets: list[str | None] = []
        self.blocked: list[tuple[str, str]] = []
        self.stopped: list[tuple[str, str]] = []
        self.released: list[str] = []
        self.engine_events: list[tuple[str, dict]] = []
        self.command_poll = None
        #: Set by the engine; what it said at each pass of Codex (whose
        #: window the scripted results spend) is in ``models``, and of
        #: Claude Code in ``other_models``.
        self.backend_available = None
        self.models: list[bool | None] = []
        self.other_models: list[bool | None] = []

    def run_project(
        self, project_id: str, *, task_id: str | None = None, maintenance: bool = True
    ):
        self.calls.append(maintenance)
        self.targets.append(task_id)
        self.models.append(
            None if self.backend_available is None else self.backend_available("codex")
        )
        self.other_models.append(
            None
            if self.backend_available is None
            else self.backend_available("claude_code")
        )
        if not self._results:
            raise EngineShutdown("SIGTERM")
        outcome = self._results.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def block_task_for_error(self, task_id: str, reason: str, **_: object) -> None:
        self.blocked.append((task_id, reason))

    def stop_task(self, task_id: str, *, reason: str) -> None:
        self.stopped.append((task_id, reason))

    def release_task(self, task_id: str) -> None:
        self.released.append(task_id)

    def record_engine_event(self, *, project_id, event_type, payload, **_: object):
        self.engine_events.append((event_type, payload))
        return None


def _heard(store: ForemanStore, write):
    """Run ``write`` (from another connection), and on Postgres wait until ``store`` has heard it.

    On SQLite the engine's ``data_version`` moves when the other connection
    commits. On Postgres it moves when the commit's ``NOTIFY`` reaches the
    store's listener, a moment later. A test on a fake clock spends no real
    time between ticks, so without this wait the engine would read before the
    notice arrives and the test would depend on timing.
    """

    if not store.location.startswith("postgres"):
        return write()
    before = store.data_version()
    result = write()
    deadline = time.monotonic() + 5.0
    while store.data_version() == before and time.monotonic() < deadline:
        time.sleep(0.01)
    return result


def _idle(project_id: str = "project-1") -> ProjectRunResult:
    return ProjectRunResult(
        project_id=project_id,
        executed_task_ids=(),
        blocked_task_ids=(),
        stop_reason="idle",
    )


def _executed(*task_ids: str, project_id: str = "project-1") -> ProjectRunResult:
    return ProjectRunResult(
        project_id=project_id,
        executed_task_ids=tuple(task_ids),
        blocked_task_ids=(),
        stop_reason="idle",
    )


def _quota_exhausted(*task_ids: str, retry_after: str | None = "2026-09-04T13:20:00Z") -> ProjectRunResult:
    return ProjectRunResult(
        project_id="project-1",
        executed_task_ids=tuple(task_ids),
        blocked_task_ids=(),
        stop_reason="quota_exhausted",
        retry_after=retry_after,
        detail="You've hit your session limit",
        backend="codex",
    )


class _RecordingHandler(logging.Handler):
    """Collect (event, level) pairs emitted through a logger."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[tuple[str, int]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append((record.getMessage(), record.levelno))


class _FakeClock:
    """Monotonic clock advanced only by the sleeps the engine performs."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now

    @property
    def total_slept(self) -> float:
        return sum(self.sleeps)


class EngineLockTests(unittest.TestCase):
    """The per-project engine lease: refusal, renewal, loss, release."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.repo_path = self._temp.name
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self.repo_path)

    def _lock(self, holder_id: str, **kwargs: object) -> EngineLock:
        kwargs.setdefault("heartbeat_seconds", 0)
        kwargs.setdefault("on_lost", lambda _lock: None)
        return EngineLock(
            store=self.store,
            project_id=self.project.id,
            holder_id=holder_id,
            **kwargs,  # type: ignore[arg-type]
        )

    def test_second_engine_is_refused_and_told_who_holds_the_lock(self) -> None:
        first = self._lock("holder-a")
        first.acquire()
        self.addCleanup(first.release)

        with self.assertRaises(EngineBusyError) as caught:
            self._lock("holder-b").acquire()

        self.assertEqual(caught.exception.holder_id, "holder-a")
        self.assertIn("holder-a", str(caught.exception))
        self.assertIn(self.project.id, str(caught.exception))

    def test_lock_is_reacquirable_after_release(self) -> None:
        first = self._lock("holder-a")
        first.acquire()
        self.assertTrue(first.release())

        second = self._lock("holder-b")
        second.acquire()
        self.addCleanup(second.release)
        self.assertTrue(second.held)

    def test_expired_lock_can_be_taken_over(self) -> None:
        # A crashed engine leaves an active lease behind; it must not hold the
        # project past its expiry.
        first = self._lock("holder-crashed", duration_seconds=-1.0)
        first.acquire()

        second = self._lock("holder-b")
        second.acquire()
        self.addCleanup(second.release)
        self.assertTrue(second.held)

    def test_heartbeat_thread_renews_on_its_own_connection(self) -> None:
        opened: list[ForemanStore] = []

        def factory() -> ForemanStore:
            store = ForemanStore(self.db_path)
            opened.append(store)
            return store

        renewed = threading.Event()
        original_renew = ForemanStore.renew_lease

        def observed_renew(self_store, **kwargs):  # type: ignore[no-untyped-def]
            result = original_renew(self_store, **kwargs)
            if kwargs.get("resource_type") == "engine":
                renewed.set()
            return result

        lock = self._lock(
            "holder-a",
            heartbeat_seconds=0.01,
            store_factory=factory,
        )
        with unittest.mock.patch.object(ForemanStore, "renew_lease", observed_renew):
            lock.acquire()
            self.addCleanup(lock.release)
            self.assertTrue(renewed.wait(timeout=5.0), "heartbeat never renewed the lease")

        self.assertEqual(len(opened), 1, "heartbeat must open exactly one own connection")
        self.assertIsNot(opened[0], self.store)
        self.assertFalse(lock.lost)

        lease = self.store.get_active_lease(
            project_id=self.project.id,
            resource_type="engine",
            resource_id=self.project.id,
        )
        assert lease is not None
        self.assertEqual(lease.holder_id, "holder-a")

    def test_refused_renewal_marks_the_lock_lost_and_calls_back(self) -> None:
        lost = threading.Event()
        lock = self._lock(
            "holder-a",
            heartbeat_seconds=0.01,
            on_lost=lambda _lock: lost.set(),
        )
        lock.acquire()
        self.addCleanup(lock.release)

        # Force-expire the lease out from under the heartbeat, exactly as a
        # takeover by a second engine would.
        self.store.expire_resource_leases(
            project_id=self.project.id,
            resource_type="engine",
            resource_id=self.project.id,
            force=True,
        )

        self.assertTrue(lost.wait(timeout=5.0), "lock loss was never signalled")
        self.assertTrue(lock.lost)
        self.assertFalse(lock.held)
        self.assertIn("refused on renewal", lock.lost_reason or "")
        with self.assertRaises(EngineLockLostError):
            lock.check()

    def test_lost_lock_release_does_not_steal_a_successor(self) -> None:
        lost = threading.Event()
        lock = self._lock(
            "holder-a",
            heartbeat_seconds=0.01,
            on_lost=lambda _lock: lost.set(),
        )
        lock.acquire()
        self.store.expire_resource_leases(
            project_id=self.project.id,
            resource_type="engine",
            resource_id=self.project.id,
            force=True,
        )
        self.assertTrue(lost.wait(timeout=5.0))

        successor = self._lock("holder-b")
        successor.acquire()
        self.addCleanup(successor.release)

        self.assertFalse(lock.release())
        lease = self.store.get_active_lease(
            project_id=self.project.id,
            resource_type="engine",
            resource_id=self.project.id,
        )
        assert lease is not None
        self.assertEqual(lease.holder_id, "holder-b")

    def test_context_manager_releases_on_unhandled_error(self) -> None:
        with self.assertRaises(RuntimeError):
            with self._lock("holder-a"):
                raise RuntimeError("boom")

        self.assertIsNone(
            self.store.get_active_lease(
                project_id=self.project.id,
                resource_type="engine",
                resource_id=self.project.id,
            )
        )


class ResidentEngineLoopTests(unittest.TestCase):
    """Pass sequencing, maintenance gating, idle waking, and backoff."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name)
        self.clock = _FakeClock()

    def _engine(self, orchestrator, **kwargs: object) -> ResidentEngine:
        kwargs.setdefault("poll_seconds", 5.0)
        return ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            **kwargs,  # type: ignore[arg-type]
        )

    def test_once_runs_exactly_one_pass_and_exits_zero(self) -> None:
        orchestrator = _StubOrchestrator([_idle()])
        result = self._engine(orchestrator).run(once=True)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stop_reason, "once")
        self.assertEqual(result.passes, 1)
        self.assertEqual(orchestrator.calls, [True], "startup pass must run maintenance")
        self.assertEqual(self.clock.sleeps, [], "--once must not wait")

    def test_maintenance_runs_at_startup_and_after_work_but_not_on_idle_wakes(self) -> None:
        orchestrator = _StubOrchestrator(
            [_idle(), _idle(), _executed("task-1"), _idle()]
        )
        self._engine(orchestrator).run()

        # startup, idle wake, idle wake, pass after work executed, then the
        # scripted results run out and the stub raises EngineShutdown.
        self.assertEqual(orchestrator.calls, [True, False, False, True, False])

    def test_idle_engine_only_polls_data_version_between_wakes(self) -> None:
        orchestrator = _StubOrchestrator([_idle()])
        reads = {"count": 0}
        real_data_version = self.store.data_version

        def counting_data_version() -> int:
            reads["count"] += 1
            return real_data_version()

        engine = self._engine(orchestrator, poll_seconds=5.0, tick_seconds=0.5)
        with unittest.mock.patch.object(
            self.store, "data_version", counting_data_version
        ):
            engine.run()

        # One idle wait of 5s in 0.5s ticks: one baseline read plus ten ticks.
        # No task selection happens in between — the stub was called twice, once
        # for the idle pass and once for the shutdown that ends the loop.
        self.assertEqual(len(orchestrator.calls), 2)
        self.assertEqual(reads["count"], 11)
        self.assertAlmostEqual(self.clock.total_slept, 5.0, places=6)

    def test_idle_wake_is_immediate_when_another_connection_commits(self) -> None:
        orchestrator = _StubOrchestrator([_idle()])
        writer = ForemanStore(self.db_path)
        self.addCleanup(writer.close)

        engine = self._engine(orchestrator, poll_seconds=60.0, tick_seconds=0.5)

        original_sleep = self.clock.sleep
        state = {"ticks": 0}

        def sleep_then_write(seconds: float) -> None:
            original_sleep(seconds)
            state["ticks"] += 1
            if state["ticks"] == 2:
                # Another process queues work while this engine is idle.
                _heard(
                    self.store,
                    lambda: writer.save_task(
                        Task(
                            id="task-late",
                            sprint_id="sprint-1",
                            project_id=self.project.id,
                            title="Arrived after the engine went idle",
                            status="todo",
                        )
                    ),
                )

        engine._sleep = sleep_then_write
        engine.run()

        # The engine woke on the commit at 1.0s, far inside the 60s poll, and
        # ran another pass immediately.
        self.assertAlmostEqual(self.clock.total_slept, 1.0, places=6)
        self.assertEqual(len(orchestrator.calls), 2)

    def test_poll_interval_bounds_the_idle_wait_without_any_commit(self) -> None:
        orchestrator = _StubOrchestrator([_idle(), _idle()])
        engine = self._engine(orchestrator, poll_seconds=2.0, tick_seconds=0.5)
        engine.run()

        self.assertAlmostEqual(self.clock.total_slept, 4.0, places=6)

    def test_quota_exhaustion_waits_for_the_reset_then_resumes_without_maintenance(self) -> None:
        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator(
            [_quota_exhausted("task-1"), _idle(), _executed("task-1")]
        )
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 12, 33, 47, tzinfo=timezone.utc),
        )

        result = engine.run()

        # 13:20:00 - 12:33:47 = 2773 s, plus the grace period.
        self.assertGreaterEqual(self.clock.total_slept, 2778.0)
        self.assertLess(self.clock.total_slept, 2778.0 + 10.0)
        self.assertEqual(orchestrator.calls, [True, False, False, True])
        # Right after the quota, a pass with agent steps held (FOR-F4); after
        # the reset, agent steps again.
        self.assertEqual(orchestrator.models, [True, False, True, True])
        self.assertEqual(result.executed_task_ids, ("task-1", "task-1"))
        self.assertEqual(result.blocked_task_ids, ())

    def test_a_change_during_a_quota_wait_runs_a_pass_without_agent_steps(self) -> None:
        """FOR-F4: a merge approved during the wait does not wait for the reset."""

        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator(
            [_quota_exhausted("task-1"), _idle(), _executed("task-2"), _idle()]
        )
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        writer = ForemanStore(self.db_path)
        self.addCleanup(writer.close)
        original_sleep = self.clock.sleep
        state = {"ticks": 0}

        def sleep_then_write(seconds: float) -> None:
            original_sleep(seconds)
            state["ticks"] += 1
            if state["ticks"] == 3:
                # A person decides on another task while the window is spent.
                _heard(
                    self.store,
                    lambda: writer.save_task(
                        Task(
                            id="task-2",
                            sprint_id="sprint-1",
                            project_id=self.project.id,
                            title="Approved",
                            status="in_progress",
                            workflow_current_step="merge",
                        )
                    ),
                )

        engine._sleep = sleep_then_write
        result = engine.run()

        # The pass that ran task-2 came on the change, three seconds into a
        # six-hour wait: agent steps were still held then.
        self.assertEqual(orchestrator.models[:4], [True, False, False, False])
        self.assertEqual(orchestrator.models[4:], [True])
        self.assertIn("task-2", result.executed_task_ids)

    def test_quota_exhaustion_with_once_exits_zero_and_keeps_the_task(self) -> None:
        orchestrator = _StubOrchestrator([_quota_exhausted("task-1")])

        result = self._engine(orchestrator).run(once=True)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stop_reason, "once")
        self.assertEqual(orchestrator.blocked, [])
        self.assertEqual(self.clock.total_slept, 0.0)

    def test_idle_is_narrated_once_then_demoted_to_debug(self) -> None:
        handler = _RecordingHandler()
        logger = logging.getLogger("test.serve.idle")
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        orchestrator = _StubOrchestrator([_idle(), _idle(), _idle(), _executed("task-1"), _idle()])
        self._engine(orchestrator, logger=logger, tick_seconds=1.0).run()

        idle_levels = [level for event, level in handler.records if event == "serve.idle"]
        pass_levels = [level for event, level in handler.records if event == "serve.pass_completed"]
        self.assertEqual(idle_levels, [logging.INFO, logging.DEBUG, logging.DEBUG, logging.INFO])
        self.assertEqual(
            pass_levels,
            [logging.INFO, logging.DEBUG, logging.DEBUG, logging.INFO, logging.INFO],
        )

    def test_task_failure_is_isolated_with_a_doubling_backoff(self) -> None:
        from foreman.engine.errors import TaskExecutionError

        orchestrator = _StubOrchestrator(
            [
                TaskExecutionError("task-1", OrchestratorError("first boom")),
                TaskExecutionError("task-2", RuntimeError("second boom")),
                TaskExecutionError("task-3", RuntimeError("third boom")),
            ]
        )
        result = self._engine(orchestrator, tick_seconds=1.0).run()

        self.assertEqual(
            orchestrator.blocked,
            [
                ("task-1", "first boom"),
                ("task-2", "second boom"),
                ("task-3", "third boom"),
            ],
        )
        self.assertAlmostEqual(self.clock.total_slept, 5.0 + 10.0 + 20.0, places=6)
        self.assertEqual(
            result.blocked_task_ids, ("task-1", "task-2", "task-3")
        )

    def test_backoff_resets_after_a_successful_pass(self) -> None:
        from foreman.engine.errors import TaskExecutionError

        orchestrator = _StubOrchestrator(
            [
                TaskExecutionError("task-1", RuntimeError("boom")),
                TaskExecutionError("task-2", RuntimeError("boom")),
                _executed("task-3"),
                TaskExecutionError("task-4", RuntimeError("boom")),
            ]
        )
        self._engine(orchestrator, poll_seconds=0.0, tick_seconds=1.0).run()

        # 5 + 10 (doubling), then a clean pass resets, so the fourth failure
        # waits 5 again rather than 20.
        self.assertAlmostEqual(self.clock.total_slept, 5.0 + 10.0 + 5.0, places=6)

    def test_backoff_is_capped(self) -> None:
        from foreman.engine.resident.base import MAX_BACKOFF_SECONDS, _Backoff

        backoff = _Backoff()
        delays = [backoff.record_failure() for _ in range(12)]
        self.assertEqual(delays[:4], [5.0, 10.0, 20.0, 40.0])
        self.assertTrue(all(delay <= MAX_BACKOFF_SECONDS for delay in delays))
        self.assertEqual(delays[-1], MAX_BACKOFF_SECONDS)

    def test_shutdown_stops_cleanly_with_exit_zero(self) -> None:
        orchestrator = _StubOrchestrator([_idle(), EngineShutdown("SIGTERM")])
        result = self._engine(orchestrator, poll_seconds=0.0).run()

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stop_reason, "stopped")
        self.assertIn("SIGTERM", result.detail or "")

    def test_keyboard_interrupt_stops_cleanly(self) -> None:
        orchestrator = _StubOrchestrator([KeyboardInterrupt()])
        result = self._engine(orchestrator).run()

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stop_reason, "stopped")

    def test_project_level_error_ends_the_service_non_zero(self) -> None:
        orchestrator = _StubOrchestrator([OrchestratorError("Unknown project 'x'.")])
        result = self._engine(orchestrator).run()

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stop_reason, "error")

    def test_lost_lock_stops_the_loop_non_zero(self) -> None:
        class _LostLock:
            lost = True
            lost_reason = "Engine lock was taken over."

        orchestrator = _StubOrchestrator([_idle()])
        engine = self._engine(orchestrator, lock=_LostLock())
        result = engine.run()

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stop_reason, "lock_lost")
        self.assertEqual(orchestrator.calls, [], "no pass may start without the lock")


class ResidentEngineIsolationTests(unittest.TestCase):
    """The real orchestrator path: a failing task is blocked, not fatal."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name, tasks=2)

    def _orchestrator(self, error: BaseException) -> ForemanOrchestrator:
        outer = self

        class _FailingOrchestrator(ForemanOrchestrator):
            """Real selection, leasing, and blocking; the step itself explodes.

            Nothing here launches an agent: ``run_task`` is replaced before any
            runner or executor is reached.
            """

            def run_task(self, project, task):  # type: ignore[override]
                outer.attempted.append(task.id)
                raise error

        self.attempted: list[str] = []
        return _FailingOrchestrator(self.store)

    def test_failed_task_is_blocked_with_reason_and_attention_event(self) -> None:
        orchestrator = self._orchestrator(OrchestratorError("git checkout failed"))
        clock = _FakeClock()
        engine = ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
        result = engine.run(once=True)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(self.attempted, ["task-1"])

        blocked = self.store.get_task("task-1")
        assert blocked is not None
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocked_reason, "git checkout failed")

        attention = [
            event
            for event in self.store.list_events(task_id="task-1")
            if event.event_type == "engine.attention_needed"
        ]
        self.assertEqual(len(attention), 1)
        self.assertEqual(attention[0].payload["trigger"], "task_blocked")

        system_runs = self.store.list_runs(task_id="task-1")
        self.assertTrue(
            any(run.outcome == "blocked" for run in system_runs),
            "the block must leave a system run behind for the digest",
        )

    def test_service_continues_with_the_next_task_after_a_failure(self) -> None:
        orchestrator = self._orchestrator(RuntimeError("agent exploded"))
        clock = _FakeClock()
        engine = ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
        # Two todo tasks, both failing. Once both are parked, end the loop the
        # way a takeover would, so the test does not depend on a signal.
        class _Lock:
            def __init__(self) -> None:
                self.lost = False
                self.lost_reason = None

            def trip(self) -> None:
                self.lost = True
                self.lost_reason = "test stop"

        lock = _Lock()
        engine.lock = lock  # type: ignore[assignment]

        def sleeper(seconds: float) -> None:
            clock.sleep(seconds)
            if len(self.attempted) >= 2:
                lock.trip()

        engine._sleep = sleeper
        engine.run()

        self.assertEqual(self.attempted, ["task-1", "task-2"])
        for task_id in ("task-1", "task-2"):
            task = self.store.get_task(task_id)
            assert task is not None
            self.assertEqual(task.status, "blocked")
            self.assertEqual(task.blocked_reason, "agent exploded")

    def test_a_task_asked_for_by_name_runs_next_not_after_the_queue(self) -> None:
        """What happened on 2026-11-12: a `run-task` waited 38 minutes behind
        every queued task, and ran only after the engine was restarted."""

        _seed_more = Task(
            id="task-3", sprint_id="sprint-1", project_id=self.project.id,
            title="Task 3", status="todo", order_index=2,
        )
        self.store.save_task(_seed_more)
        outer = self
        ran: list[str] = []

        class _Orchestrator(ForemanOrchestrator):
            def run_task(self, project, task):  # type: ignore[override]
                ran.append(task.id)
                if task.id == "task-1":
                    # Someone asks for task-3 while task-1 is running; the
                    # running step hears it at its next tick.
                    outer.store.enqueue_engine_command(
                        project_id=project.id, command="run_task",
                        task_id="task-3", requested_by="alice",
                    )
                    self._poll_commands(task.id)
                task.status = "done"
                move_task(task, None, made_by="step", outcome="test", again=True)
                self.store.save_task(task)
                self.leases.release(task, project)
                return task

        clock = _FakeClock()
        engine = ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_Orchestrator(self.store),
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )

        class _Lock:
            lost = False
            lost_reason = None

        lock = _Lock()
        engine.lock = lock  # type: ignore[assignment]

        def sleeper(seconds: float) -> None:
            clock.sleep(seconds)
            if len(ran) >= 3:
                lock.lost = True
                lock.lost_reason = "test stop"

        engine._sleep = sleeper
        engine.run()

        self.assertEqual(ran, ["task-1", "task-3", "task-2"])

    def test_a_requested_task_that_is_closed_by_its_turn_is_not_run(self) -> None:
        ran: list[str] = []
        outer = self

        class _Orchestrator(ForemanOrchestrator):
            def run_task(self, project, task):  # type: ignore[override]
                ran.append(task.id)
                if task.id == "task-1":
                    outer.requested = outer.store.enqueue_engine_command(
                        project_id=project.id, command="run_task",
                        task_id="task-2", requested_by="alice",
                    )
                    self._poll_commands(task.id)
                    # A person cancels task-2 before task-1 has finished.
                    other = self.store.get_task("task-2")
                    other.status = "cancelled"
                    self.store.save_task(other)
                task.status = "done"
                self.store.save_task(task)
                self.leases.release(task, project)
                return task

        clock = _FakeClock()
        engine = ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_Orchestrator(self.store),
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )

        class _Lock:
            lost = False
            lost_reason = None

        lock = _Lock()
        engine.lock = lock  # type: ignore[assignment]

        def sleeper(seconds: float) -> None:
            clock.sleep(seconds)
            lock.lost = True
            lock.lost_reason = "test stop"

        engine._sleep = sleeper
        engine.run()

        self.assertEqual(ran, ["task-1"])
        settled = self.store.get_engine_command(self.requested.id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")
        self.assertIn("'cancelled' now", settled.result_detail)

    def test_a_single_pass_is_not_cut_short_by_a_waiting_request(self) -> None:
        ran: list[str] = []
        outer = self

        class _Orchestrator(ForemanOrchestrator):
            def run_task(self, project, task):  # type: ignore[override]
                ran.append(task.id)
                if task.id == "task-1":
                    outer.store.enqueue_engine_command(
                        project_id=project.id, command="pause", requested_by="alice",
                    )
                task.status = "done"
                self.store.save_task(task)
                self.leases.release(task, project)
                return task

        clock = _FakeClock()
        ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_Orchestrator(self.store),
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        ).run(once=True)

        self.assertEqual(ran, ["task-1", "task-2"])

    def test_blocking_a_failed_task_releases_its_lease(self) -> None:
        orchestrator = self._orchestrator(RuntimeError("boom"))
        clock = _FakeClock()
        ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        ).run(once=True)

        self.assertIsNone(
            self.store.get_active_lease(
                project_id=self.project.id,
                resource_type="task",
                resource_id="task-1",
            )
        )


class ServeProjectTests(unittest.TestCase):
    """`serve_project` acquires, holds, and always releases the engine lock."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name)

    def _engine_lease(self):
        return self.store.get_active_lease(
            project_id=self.project.id,
            resource_type="engine",
            resource_id=self.project.id,
        )

    def _lock(self, holder_id: str) -> EngineLock:
        return EngineLock(
            store=self.store,
            project_id=self.project.id,
            holder_id=holder_id,
            heartbeat_seconds=0,
            on_lost=lambda _lock: None,
        )

    def test_once_pass_releases_the_lock_on_exit(self) -> None:
        orchestrator = _StubOrchestrator([_idle()], holder_id="holder-serve")
        result = serve_project(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            once=True,
            lock=self._lock("holder-serve"),
        )

        self.assertIsInstance(result, ServeResult)
        self.assertEqual(result.exit_code, 0)
        self.assertIsNone(self._engine_lease(), "the lock must be released on exit")

    def test_shutdown_releases_the_lock(self) -> None:
        orchestrator = _StubOrchestrator([EngineShutdown("SIGTERM")])
        result = serve_project(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            lock=self._lock("holder-serve"),
        )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stop_reason, "stopped")
        self.assertIsNone(self._engine_lease())

    def test_unhandled_error_releases_the_lock(self) -> None:
        class _Exploding(_StubOrchestrator):
            def run_project(self, project_id, *, task_id=None, maintenance=True):
                raise ValueError("unexpected")

        result = serve_project(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_Exploding([]),  # type: ignore[arg-type]
            lock=self._lock("holder-serve"),
        )

        # A bug in the engine ends the service with a failure a supervisor
        # can act on, not with what looks like a clean stop.
        self.assertEqual(result.stop_reason, "crashed")
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.detail, "ValueError: unexpected")
        self.assertIsNone(self._engine_lease())

    def test_second_serve_is_refused_while_the_first_holds_the_lock(self) -> None:
        held = self._lock("holder-resident")
        held.acquire()
        self.addCleanup(held.release)

        stream = io.StringIO()
        logger = logging.getLogger("foreman.serve.busytest")
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonLinesFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(logger.removeHandler, handler)

        with self.assertRaises(EngineBusyError) as caught:
            serve_project(
                store=self.store,
                project_id=self.project.id,
                orchestrator=_StubOrchestrator([_idle()]),  # type: ignore[arg-type]
                once=True,
                lock=self._lock("holder-second"),
                logger=logger,
            )

        self.assertIn("holder-resident", str(caught.exception))

        # A supervisor reading only the process log must be able to tell a
        # refused start from a crash.
        logged = [
            json.loads(line) for line in stream.getvalue().splitlines() if line
        ]
        self.assertEqual([entry["event"] for entry in logged], ["serve.lock_busy"])
        self.assertEqual(logged[0]["level"], "ERROR")
        self.assertEqual(logged[0]["project_id"], self.project.id)
        self.assertEqual(logged[0]["holder_id"], "holder-resident")
        self.assertTrue(logged[0]["expires_at"])

    def test_run_project_is_refused_while_a_resident_engine_holds_the_lock(self) -> None:
        held = self._lock("holder-resident")
        held.acquire()
        self.addCleanup(held.release)

        orchestrator = ForemanOrchestrator(self.store)
        lock = EngineLock(
            store=self.store,
            project_id=self.project.id,
            holder_id=orchestrator.holder_id,
            heartbeat_seconds=0,
            on_lost=lambda _lock: None,
        )
        with self.assertRaises(EngineBusyError) as caught:
            lock.acquire()

        self.assertIn("holder-resident", str(caught.exception))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _git_workspace(test: unittest.TestCase) -> tuple[Path, Path]:
    """A committed git repo and a database path beside it, cleaned up with the test."""

    temp_dir = tempfile.TemporaryDirectory()
    test.addCleanup(temp_dir.cleanup)
    root = Path(temp_dir.name)
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "checkout", "-b", "main")
    _git(repo, "config", "user.email", "foreman-tests@example.com")
    _git(repo, "config", "user.name", "Foreman Tests")
    (repo / "README.md").write_text("# repo\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo, root / "foreman.db"


class ServeShutdownTests(unittest.TestCase):
    """SIGTERM during an agent step: settle, release, exit 0."""

    def _workspace(self) -> tuple[Path, Path]:
        return _git_workspace(self)

    def test_shutdown_mid_step_settles_the_run_and_releases_the_lock(self) -> None:
        repo, db_path = self._workspace()

        class _ShutdownRunner:
            """Fake agent runner: starts, then the engine is told to stop."""

            def run(self, config: AgentRunConfig):
                yield AgentEvent("agent.started", payload={"command": "fake"})
                raise EngineShutdown("SIGTERM")

        with ForemanStore(db_path) as store:
            store.initialize()
            project = Project(
                id="project-1",
                name="Resident",
                repo_path=str(repo),
                workflow_id="development",
                default_branch="main",
                settings={
                    "task_selection_mode": "directed",
                    "test_command": "true",
                    "default_model": "m",
                },
            )
            store.save_project(project)
            store.save_sprint(
                Sprint(id="sprint-1", project_id=project.id, title="S", status="active")
            )
            store.save_task(
                Task(
                    id="task-1",
                    sprint_id="sprint-1",
                    project_id=project.id,
                    title="Implement",
                    status="todo",
                    acceptance_criteria="Implemented.",
                )
            )

            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={"claude_code": _ShutdownRunner()},
                native_step_heartbeat_seconds=0.0001,
            )
            lock = EngineLock(
                store=store,
                project_id=project.id,
                holder_id=orchestrator.holder_id,
                heartbeat_seconds=0,
                on_lost=lambda _lock: None,
            )

            with unittest.mock.patch(
                "foreman.runner.process.terminate_all", return_value=0
            ) as terminated:
                result = serve_project(
                    store=store,
                    project_id=project.id,
                    orchestrator=orchestrator,
                    lock=lock,
                )

            # A requested stop is not a failure.
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(result.stop_reason, "stopped")
            terminated.assert_called_once()

            runs = [
                run
                for run in store.list_runs(task_id="task-1")
                if run.role_id != "_builtin:orchestrator"
            ]
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].status, "killed")
            killed = [
                event
                for event in store.list_events(run_id=runs[0].id)
                if event.event_type == "agent.killed"
            ]
            self.assertEqual(killed[0].payload["gate_type"], "shutdown")

            resumable = store.get_task("task-1")
            assert resumable is not None
            self.assertEqual(resumable.status, "in_progress")
            self.assertEqual(resumable.workflow_current_step, "develop")

            self.assertIsNone(
                store.get_active_lease(
                    project_id=project.id,
                    resource_type="engine",
                    resource_id=project.id,
                ),
                "the engine lock must be released on a shutdown",
            )


class JsonLogFormatterTests(unittest.TestCase):
    """One JSON object per line on stderr, with the engine's identity fields."""

    def _capture(self, name: str = "foreman.test") -> tuple[logging.Logger, io.StringIO]:
        stream = io.StringIO()
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonLinesFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(logger.removeHandler, handler)
        return logger, stream

    def _lines(self, stream: io.StringIO) -> list[dict]:
        return [json.loads(line) for line in stream.getvalue().splitlines() if line]

    def test_each_event_is_one_json_object_with_the_expected_fields(self) -> None:
        logger, stream = self._capture()
        log_event(
            logger,
            "serve.pass_completed",
            project_id="project-1",
            task_id="task-1",
            run_id="run-1",
            step="develop",
            stop_reason="idle",
        )

        lines = self._lines(stream)
        self.assertEqual(len(lines), 1)
        entry = lines[0]
        self.assertEqual(entry["event"], "serve.pass_completed")
        self.assertEqual(entry["level"], "INFO")
        self.assertEqual(entry["project_id"], "project-1")
        self.assertEqual(entry["task_id"], "task-1")
        self.assertEqual(entry["run_id"], "run-1")
        self.assertEqual(entry["step"], "develop")
        self.assertEqual(entry["stop_reason"], "idle")
        self.assertTrue(entry["ts"].endswith("Z"))

    def test_unknown_identity_fields_are_omitted_not_null(self) -> None:
        logger, stream = self._capture()
        log_event(logger, "serve.started", project_id="project-1")

        entry = self._lines(stream)[0]
        self.assertNotIn("task_id", entry)
        self.assertNotIn("run_id", entry)
        self.assertNotIn("step", entry)

    def test_multiline_and_oversized_values_stay_on_one_line(self) -> None:
        logger, stream = self._capture()
        log_event(
            logger,
            "serve.task_failed",
            level=logging.ERROR,
            project_id="project-1",
            reason="line one\nline two\n" + ("x" * 5000),
        )

        raw = stream.getvalue().strip()
        self.assertEqual(len(raw.splitlines()), 1)
        entry = json.loads(raw)
        self.assertEqual(entry["level"], "ERROR")
        self.assertLess(len(entry["reason"]), 700)
        self.assertIn("+", entry["reason"])

    def test_unserializable_values_do_not_lose_the_line(self) -> None:
        logger, stream = self._capture()
        log_event(logger, "serve.started", project_id="p", weird=object())

        entry = self._lines(stream)[0]
        self.assertIn("object object at", entry["weird"])

    def test_configure_json_logging_is_idempotent(self) -> None:
        stream = io.StringIO()
        configure_json_logging(stream=stream, logger_name="foreman.configtest")
        configure_json_logging(stream=stream, logger_name="foreman.configtest")
        logger = logging.getLogger("foreman.configtest")
        self.addCleanup(lambda: [logger.removeHandler(h) for h in list(logger.handlers)])

        log_event(logger, "serve.started", project_id="project-1")

        self.assertEqual(len(stream.getvalue().splitlines()), 1)

    def test_orchestrator_mirrors_persisted_events_to_the_process_log(self) -> None:
        stream = io.StringIO()
        configure_json_logging(stream=stream, logger_name="foreman.orchestrator")
        logger = logging.getLogger("foreman.orchestrator")
        self.addCleanup(lambda: [logger.removeHandler(h) for h in list(logger.handlers)])

        with tempfile.TemporaryDirectory() as temp_dir:
            with ForemanStore(Path(temp_dir) / "foreman.db") as store:
                store.initialize()
                project = _seed_project(store, temp_dir, tasks=1)
                orchestrator = ForemanOrchestrator(store)
                task = store.get_task("task-1")
                assert task is not None
                orchestrator.block_task_for_error(task.id, "database was unreachable")

        events = [
            entry
            for entry in self._lines(stream)
            if entry["event"] == "engine.attention_needed"
        ]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["project_id"], project.id)
        self.assertEqual(events[0]["task_id"], "task-1")
        self.assertEqual(events[0]["payload"]["trigger"], "task_blocked")


class EventLogLevelTests(unittest.TestCase):
    """The narrative is mirrored at INFO; the agent firehose at DEBUG."""

    def test_narrative_families_are_info(self) -> None:
        for event_type in (
            "engine.attention_needed",
            "engine.merge",
            "workflow.step_started",
            "workflow.model_selected",
            "gate.cost_exceeded",
            "signal.task_created",
        ):
            with self.subTest(event_type=event_type):
                self.assertEqual(event_log_level(event_type), logging.INFO)

    def test_agent_lifecycle_events_are_info(self) -> None:
        for event_type in (
            "agent.started",
            "agent.session",
            "agent.message",
            "agent.command",
            "agent.file_change",
            "agent.completed",
            "agent.error",
            "agent.infra_error",
            "agent.killed",
            "agent.rate_limit",
        ):
            with self.subTest(event_type=event_type):
                self.assertEqual(event_log_level(event_type), logging.INFO)

    def test_high_volume_agent_events_are_debug(self) -> None:
        for event_type in (
            "agent.raw_output",
            "agent.prompt",
            "agent.tool_use",
            "agent.tool_result",
            "agent.cost_update",
            "agent.tick",
        ):
            with self.subTest(event_type=event_type):
                self.assertEqual(event_log_level(event_type), logging.DEBUG)

    def test_unknown_event_types_default_to_debug(self) -> None:
        self.assertEqual(event_log_level("something.unheard_of"), logging.DEBUG)

    def test_every_emitted_agent_event_is_classified_explicitly(self) -> None:
        """`agent.*` is enumerated, so a new one must be placed deliberately.

        The other four families are prefix-matched and need no maintenance. This
        one does: a runner change that adds an `agent.*` event would otherwise
        fall through to the DEBUG default and quietly vanish from the resident
        engine's log. `fix/runner-progress-lines` added three
        (`agent.session`, `agent.tick`, `agent.tool_result`) — this test is what
        makes the next three deliberate too.
        """

        package = Path(foreman.__file__).parent
        emitted: set[str] = set()
        for source in package.rglob("*.py"):
            emitted.update(
                re.findall(r'"(agent\.[a-z_]+)"', source.read_text(encoding="utf-8"))
            )

        self.assertTrue(emitted, "found no agent event literals to check")
        classified = AGENT_LIFECYCLE_EVENT_TYPES | HIGH_VOLUME_EVENT_TYPES
        self.assertEqual(
            emitted - classified,
            set(),
            "unclassified agent event types: add each to AGENT_LIFECYCLE_EVENT_TYPES "
            "(the step narrative) or HIGH_VOLUME_EVENT_TYPES (the output firehose) "
            "in foreman/logs.py",
        )

    def test_raw_output_is_not_mirrored_at_info_but_a_workflow_event_is(self) -> None:
        """A resident engine's log must not drown in agent output."""

        stream = io.StringIO()
        configure_json_logging(
            stream=stream, level=logging.INFO, logger_name="foreman.orchestrator"
        )
        logger = logging.getLogger("foreman.orchestrator")
        self.addCleanup(lambda: [logger.removeHandler(h) for h in list(logger.handlers)])

        with tempfile.TemporaryDirectory() as temp_dir:
            with ForemanStore(Path(temp_dir) / "foreman.db") as store:
                store.initialize()
                project = _seed_project(store, temp_dir, tasks=1)
                orchestrator = ForemanOrchestrator(store)
                run = Run(
                    id="run-1",
                    task_id="task-1",
                    project_id=project.id,
                    role_id="developer",
                    workflow_step="develop",
                    agent_backend="claude_code",
                    status="running",
                )
                store.save_run(run)

                orchestrator.records.emit_event(
                    run, "agent.raw_output", {"text": "chatter " * 50}
                )
                orchestrator.records.emit_event(
                    run, "workflow.step_started", {"step": "develop"}
                )

                # Both are still persisted in full; only the mirroring differs.
                persisted = {
                    event.event_type for event in store.list_events(run_id=run.id)
                }
                self.assertEqual(
                    persisted, {"agent.raw_output", "workflow.step_started"}
                )

        logged = [
            json.loads(line) for line in stream.getvalue().splitlines() if line
        ]
        self.assertEqual([entry["event"] for entry in logged], ["workflow.step_started"])
        self.assertEqual(logged[0]["level"], "INFO")

    def test_raw_output_is_mirrored_when_the_handler_drops_to_debug(self) -> None:
        stream = io.StringIO()
        configure_json_logging(
            stream=stream, level=logging.DEBUG, logger_name="foreman.orchestrator"
        )
        logger = logging.getLogger("foreman.orchestrator")
        self.addCleanup(lambda: [logger.removeHandler(h) for h in list(logger.handlers)])

        with tempfile.TemporaryDirectory() as temp_dir:
            with ForemanStore(Path(temp_dir) / "foreman.db") as store:
                store.initialize()
                project = _seed_project(store, temp_dir, tasks=1)
                orchestrator = ForemanOrchestrator(store)
                run = Run(
                    id="run-1",
                    task_id="task-1",
                    project_id=project.id,
                    role_id="developer",
                    workflow_step="develop",
                    agent_backend="claude_code",
                    status="running",
                )
                store.save_run(run)
                orchestrator.records.emit_event(run, "agent.raw_output", {"text": "chatter"})

        logged = [
            json.loads(line) for line in stream.getvalue().splitlines() if line
        ]
        self.assertEqual([entry["event"] for entry in logged], ["agent.raw_output"])
        self.assertEqual(logged[0]["level"], "DEBUG")


class QuotaWaitTests(unittest.TestCase):
    def test_wait_is_derived_from_the_reset_time_with_grace_and_bounds(self) -> None:
        from datetime import datetime, timezone

        from foreman.engine.resident.base import (
            DEFAULT_QUOTA_WAIT_SECONDS,
            MAX_QUOTA_WAIT_SECONDS,
            MIN_QUOTA_WAIT_SECONDS,
            quota_wait_seconds,
        )

        now = datetime(2026, 9, 4, 12, 33, 47, tzinfo=timezone.utc)
        self.assertEqual(quota_wait_seconds("2026-09-04T13:20:00Z", now=now), 2773.0 + 5.0)
        self.assertEqual(quota_wait_seconds("2026-09-04T12:00:00Z", now=now), MIN_QUOTA_WAIT_SECONDS)
        self.assertEqual(quota_wait_seconds("2026-09-06T12:00:00Z", now=now), MAX_QUOTA_WAIT_SECONDS)
        self.assertEqual(quota_wait_seconds(None, now=now), DEFAULT_QUOTA_WAIT_SECONDS)
        self.assertEqual(quota_wait_seconds("not a time", now=now), DEFAULT_QUOTA_WAIT_SECONDS)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


class EngineCommandStartupTests(unittest.TestCase):
    """What a starting engine does with commands left behind by a dead one."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name, tasks=1)
        self.clock = _FakeClock()

    def _engine(self, orchestrator, **kwargs: object) -> ResidentEngine:
        kwargs.setdefault("poll_seconds", 5.0)
        return ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            **kwargs,  # type: ignore[arg-type]
        )

    def _enqueue(self, command: str, **kwargs: object):
        return self.store.enqueue_engine_command(
            project_id=self.project.id,
            command=command,
            requested_by=kwargs.pop("requested_by", "alice"),
            **kwargs,  # type: ignore[arg-type]
        )

    def test_stale_pause_stop_task_and_shutdown_are_rejected_at_startup(self) -> None:
        pause = self._enqueue("pause")
        stop = self._enqueue("stop_task", task_id="task-1")
        shutdown = self._enqueue("shutdown")

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        for command in (pause, stop, shutdown):
            settled = self.store.get_engine_command(command.id)
            assert settled is not None
            self.assertEqual(settled.status, "rejected", command.command)
            self.assertTrue(settled.completed_at)
        # A retired command says where it went (ADR-0043); a stale one says why.
        self.assertIn("ADR-0043", self.store.get_engine_command(pause.id).result_detail)
        self.assertIn("ADR-0043", self.store.get_engine_command(stop.id).result_detail)
        self.assertEqual(self.store.get_engine_command(shutdown.id).result_detail, "no engine was resident")

    def test_a_rejected_stale_command_does_not_pause_the_starting_engine(self) -> None:
        self._enqueue("pause")
        orchestrator = _StubOrchestrator([_idle()])

        result = self._engine(orchestrator).run(once=True)

        self.assertEqual(result.passes, 1, "the engine must still run its pass")
        self.assertEqual(len(orchestrator.calls), 1)

    def test_a_pending_resume_is_rejected_as_retired(self) -> None:
        """Resuming is a hold on the work now (ADR-0043); the rejection says so."""
        resume = self._enqueue("resume")

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        settled = self.store.get_engine_command(resume.id)
        assert settled is not None
        self.assertEqual(settled.status, "rejected")
        self.assertIn("ADR-0043", settled.result_detail)
        self.assertIn("foreman resume", settled.result_detail)

    def test_a_pending_run_task_survives_startup_and_targets_the_first_pass(self) -> None:
        command = self._enqueue("run_task", task_id="task-1")
        orchestrator = _StubOrchestrator([_executed("task-1")])

        self._engine(orchestrator).run(once=True)

        settled = self.store.get_engine_command(command.id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")
        self.assertEqual(orchestrator.targets, ["task-1"])

    def test_an_old_applied_engine_pause_does_not_hold_a_restarted_engine(self) -> None:
        """What holds work is a user's holds on it (ADR-0043), read by the
        orchestrator; a pause the command log remembers is history."""
        applied = self._enqueue("pause")
        self.store.mark_engine_command(applied.id, "completed", detail="Engine paused.")
        orchestrator = _StubOrchestrator([_idle()])

        result = self._engine(orchestrator).run(once=True)

        self.assertEqual(result.passes, 1)

    def test_a_run_task_the_dead_engine_had_accepted_is_run_by_the_next_one(self) -> None:
        command = self._enqueue("run_task", task_id="task-1")
        self.store.mark_engine_command(
            command.id, "acknowledged", detail="Task 'task-1' will run next."
        )
        orchestrator = _StubOrchestrator([_executed("task-1")])

        self._engine(orchestrator).run(once=True)

        self.assertEqual(orchestrator.targets, ["task-1"])
        settled = self.store.get_engine_command(command.id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")
        self.assertIn("was run", settled.result_detail)

    def test_a_half_applied_stop_from_a_dead_engine_is_closed_with_the_reason(self) -> None:
        command = self._enqueue("stop_task", task_id="task-1")
        self.store.mark_engine_command(command.id, "acknowledged")

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        settled = self.store.get_engine_command(command.id)
        assert settled is not None
        self.assertEqual(settled.status, "rejected")
        self.assertIn("stopped before it finished", settled.result_detail)

    def test_a_one_shot_run_refuses_run_requests(self) -> None:
        applied = self._enqueue("pause")
        self.store.mark_engine_command(applied.id, "completed", detail="Engine paused.")
        request = self._enqueue("run_task", task_id="task-1")
        orchestrator = _StubOrchestrator([])
        engine = self._engine(orchestrator, accepts_run_requests=False)

        engine.attach()
        self.assertIsNotNone(orchestrator.command_poll)
        orchestrator.command_poll("task-1")

        settled = self.store.get_engine_command(request.id)
        assert settled is not None
        self.assertEqual(settled.status, "rejected")
        self.assertIn("one-shot", settled.result_detail)

    def test_rejection_is_recorded_as_an_engine_event(self) -> None:
        self._enqueue("pause")
        orchestrator = _StubOrchestrator([_idle()])

        self._engine(orchestrator).run(once=True)

        kinds = [event_type for event_type, _ in orchestrator.engine_events]
        self.assertIn("engine.command_rejected", kinds)


class EngineCommandLoopTests(unittest.TestCase):
    """Command semantics against an idle engine, with a scripted orchestrator."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name, tasks=2)
        self.clock = _FakeClock()

    def _engine(self, orchestrator, **kwargs: object) -> ResidentEngine:
        kwargs.setdefault("poll_seconds", 5.0)
        return ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            **kwargs,  # type: ignore[arg-type]
        )

    def _enqueue(self, command: str, *, store=None, **kwargs: object):
        return (store or self.store).enqueue_engine_command(
            project_id=self.project.id,
            command=command,
            requested_by=kwargs.pop("requested_by", "alice"),
            **kwargs,  # type: ignore[arg-type]
        )

    def _settled(self, command):
        settled = self.store.get_engine_command(command.id)
        assert settled is not None
        return settled

    def _schedule(self, engine, schedule: dict) -> dict:
        """Queue commands from another connection at given idle ticks.

        `pause`, `stop_task`, and `shutdown` only mean something to an engine
        that is already resident — queued beforehand they are rejected as
        stale — so these tests hand them to the engine mid-loop, exactly as a
        dashboard or a second terminal would.
        """

        writer = ForemanStore(self.db_path)
        self.addCleanup(writer.close)
        state: dict = {"ticks": 0, "queued": []}
        original_sleep = engine._sleep

        def sleeper(seconds: float) -> None:
            original_sleep(seconds)
            state["ticks"] += 1
            entry = schedule.get(state["ticks"])
            if entry is not None:
                name, kwargs = entry
                state["queued"].append(
                    _heard(self.store, lambda: self._enqueue(name, store=writer, **kwargs))
                )

        engine._sleep = sleeper
        return state

    def test_a_pause_sent_to_a_running_engine_is_rejected_and_changes_nothing(self) -> None:
        """Pausing is a hold on the work (ADR-0043), not an engine command."""

        orchestrator = _StubOrchestrator([_idle(), _idle(), _idle(), _idle()])
        engine = self._engine(orchestrator, poll_seconds=60.0, tick_seconds=0.5)
        state = self._schedule(
            engine,
            {1: ("pause", {}), 5: ("shutdown", {"requested_by": "bob"})},
        )

        result = engine.run()

        pause, shutdown = state["queued"]
        self.assertEqual(self._settled(pause).status, "rejected")
        self.assertIn("foreman pause", self._settled(pause).result_detail)
        self.assertEqual(self._settled(shutdown).status, "completed")
        self.assertGreaterEqual(result.passes, 2, "the engine keeps working")
        self.assertEqual(result.exit_code, 0)

    def test_shutdown_while_idle_exits_zero_and_stops_the_loop(self) -> None:
        orchestrator = _StubOrchestrator([_idle(), _idle(), _idle()])
        engine = self._engine(orchestrator, poll_seconds=60.0, tick_seconds=0.5)
        state = self._schedule(engine, {1: ("shutdown", {})})

        result = engine.run()

        (shutdown,) = state["queued"]
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stop_reason, "stopped")
        self.assertEqual(
            result.passes, 1, "the shutdown must end the loop, not start a pass"
        )
        settled = self._settled(shutdown)
        self.assertEqual(settled.status, "completed")
        self.assertIn("shutting down", settled.result_detail or "")

    def test_run_task_targets_the_next_pass_regardless_of_sprint_order(self) -> None:
        command = self._enqueue("run_task", task_id="task-2")
        orchestrator = _StubOrchestrator([_executed("task-2"), _idle()])

        self._engine(orchestrator).run(once=True)

        self.assertEqual(orchestrator.targets, ["task-2"])
        settled = self._settled(command)
        self.assertEqual(settled.status, "completed")
        self.assertIn("task-2", settled.result_detail or "")

    def test_a_run_task_is_completed_when_the_engine_starts_the_task(self) -> None:
        command = self._enqueue("run_task", task_id="task-2")
        seen: list[str] = []
        outer = self

        class _Orchestrator(_StubOrchestrator):
            def run_project(self, project_id, *, task_id=None, maintenance=True):
                seen.append(outer._settled(command).status)
                engine._poll_commands("task-2")  # the engine is on the task
                seen.append(outer._settled(command).status)
                return super().run_project(
                    project_id, task_id=task_id, maintenance=maintenance
                )

        orchestrator = _Orchestrator([_executed("task-2"), _idle()])
        engine = self._engine(orchestrator)
        engine.run(once=True)

        self.assertEqual(seen, ["acknowledged", "completed"])
        settled = self._settled(command)
        self.assertEqual(settled.status, "completed")
        self.assertIn("started", settled.result_detail or "")

    def test_a_targeted_task_is_only_run_once(self) -> None:
        self._enqueue("run_task", task_id="task-2")
        orchestrator = _StubOrchestrator([_executed("task-2"), _idle()])

        self._engine(orchestrator).run()

        self.assertEqual(
            orchestrator.targets[:2],
            ["task-2", None],
            "the second pass must fall back to normal sprint selection",
        )

    def test_run_task_is_rejected_for_a_task_in_another_project(self) -> None:
        self.store.save_project(
            Project(
                id="project-2",
                name="Other",
                repo_path=self._temp.name,
                workflow_id="development",
            )
        )
        self.store.save_sprint(
            Sprint(id="sprint-2", project_id="project-2", title="S", status="active")
        )
        self.store.save_task(
            Task(
                id="foreign-task",
                sprint_id="sprint-2",
                project_id="project-2",
                title="Not ours",
                status="todo",
            )
        )
        command = self._enqueue("run_task", task_id="foreign-task")
        orchestrator = _StubOrchestrator([_idle()])

        self._engine(orchestrator).run(once=True)

        settled = self._settled(command)
        self.assertEqual(settled.status, "rejected")
        self.assertIn("project-2", settled.result_detail or "")
        self.assertEqual(orchestrator.targets, [None])

    def test_run_task_is_rejected_for_a_blocked_task(self) -> None:
        task = self.store.get_task("task-1")
        assert task is not None
        task.status = "blocked"
        task.blocked_reason = "needs a human"
        self.store.save_task(task)
        command = self._enqueue("run_task", task_id="task-1")

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        settled = self._settled(command)
        self.assertEqual(settled.status, "rejected")
        self.assertIn("blocked", settled.result_detail or "")

    def test_run_task_is_rejected_for_an_unknown_task(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id=self.project.id,
            command="run_task",
            requested_by="alice",
            task_id=None,
        )

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        self.assertEqual(self._settled(command).status, "rejected")

    def test_run_task_accepts_a_resumable_in_progress_task(self) -> None:
        task = self.store.get_task("task-1")
        assert task is not None
        task.status = "in_progress"
        move_task(task, "develop", made_by="step", outcome="test", again=True)
        self.store.save_task(task)
        command = self._enqueue("run_task", task_id="task-1")

        orchestrator = _StubOrchestrator([_executed("task-1")])
        self._engine(orchestrator).run(once=True)

        self.assertEqual(self._settled(command).status, "completed")
        self.assertEqual(orchestrator.targets, ["task-1"])

    def test_run_task_is_rejected_for_an_in_progress_task_with_no_resume_point(self) -> None:
        task = self.store.get_task("task-1")
        assert task is not None
        task.status = "in_progress"
        move_task(task, None, made_by="step", outcome="test", again=True)
        self.store.save_task(task)
        command = self._enqueue("run_task", task_id="task-1")

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        self.assertEqual(self._settled(command).status, "rejected")

    def test_a_stop_task_command_is_rejected_as_retired(self) -> None:
        """A Stop is a pause with mode `now` on the task now (ADR-0043)."""
        orchestrator = _StubOrchestrator([_idle(), _idle(), _idle()])
        engine = self._engine(orchestrator, poll_seconds=60.0, tick_seconds=0.5)
        state = self._schedule(
            engine,
            {
                1: ("stop_task", {"task_id": "task-1"}),
                3: ("shutdown", {"requested_by": "bob"}),
            },
        )

        engine.run()

        command = state["queued"][0]
        settled = self._settled(command)
        self.assertEqual(settled.status, "rejected")
        self.assertIn("foreman pause --now", settled.result_detail or "")
        task = self.store.get_task("task-1")
        assert task is not None
        self.assertEqual(task.status, "todo", "a rejected stop must not touch the task")

    def test_every_command_is_acknowledged_before_it_is_applied(self) -> None:
        command = self._enqueue("run_task", task_id="task-1")

        self._engine(_StubOrchestrator([_idle()])).run(once=True)

        settled = self._settled(command)
        self.assertTrue(
            settled.acknowledged_at,
            "the engine must record that it picked the command up",
        )
        self.assertTrue(settled.completed_at)

    def test_an_applied_command_is_recorded_as_an_engine_event(self) -> None:
        self._enqueue("run_task", task_id="task-1")
        orchestrator = _StubOrchestrator([_executed("task-1")])

        self._engine(orchestrator).run(once=True)

        applied = [
            payload
            for event_type, payload in orchestrator.engine_events
            if event_type == "engine.command_applied"
        ]
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]["command"], "run_task")
        self.assertEqual(applied[0]["requested_by"], "alice")

    def test_commands_are_applied_oldest_first(self) -> None:
        self._enqueue("pause")
        self._enqueue("resume")
        orchestrator = _StubOrchestrator([_idle()])

        result = self._engine(orchestrator).run(once=True)

        # Both are retired (ADR-0043): each is rejected, and the pass happens.
        self.assertEqual(result.passes, 1)
        self.assertEqual(len(orchestrator.calls), 1)

    def test_enqueuing_from_another_connection_wakes_an_idle_engine(self) -> None:
        """The insert commits elsewhere, so the data_version wait sees it."""

        writer = ForemanStore(self.db_path)
        self.addCleanup(writer.close)
        orchestrator = _StubOrchestrator([_idle(), _idle()])
        engine = self._engine(orchestrator, poll_seconds=60.0, tick_seconds=0.5)

        state = {"ticks": 0, "command": None}
        original_sleep = self.clock.sleep

        def sleep_then_enqueue(seconds: float) -> None:
            original_sleep(seconds)
            state["ticks"] += 1
            if state["ticks"] == 2:
                state["command"] = _heard(
                    self.store,
                    lambda: self._enqueue("shutdown", store=writer, requested_by="dashboard"),
                )

        engine._sleep = sleep_then_enqueue
        result = engine.run()

        # Woken at 1.0s — two 0.5s ticks — not at the 60s poll deadline.
        self.assertAlmostEqual(self.clock.total_slept, 1.0, places=6)
        self.assertEqual(result.stop_reason, "stopped")
        settled = self.store.get_engine_command(state["command"].id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")


class _StepNeverInterrupted(BaseException):
    """Raised when the command poll failed to stop a blocked agent step.

    A ``BaseException`` so the orchestrator's ``except Exception`` fallbacks
    cannot turn a broken command poll into a quietly failed agent step: the
    test must fail loudly instead.
    """


class _CommandingRunner:
    """Fake agent runner that blocks on ticks until a command stops it.

    The agent step never finishes on its own: it emits ``agent.tick`` events,
    which is what a real backend does while an agent works quietly. On a
    scheduled tick it queues a command *from another connection*, the way a
    dashboard or a second terminal would, and the engine's ``command_poll``
    picks it up on the next tick. No `claude` or `codex` binary is launched.
    """

    #: Enough ticks to prove the poll fired, few enough to fail fast if it did not.
    MAX_TICKS = 30

    def __init__(
        self,
        db_path: Path,
        *,
        project_id: str,
        schedule: dict[int, tuple[str, str | None, str]],
    ) -> None:
        self.db_path = db_path
        self.project_id = project_id
        self.schedule = schedule
        #: Commands queued so far, in order, across every step of every task.
        self.queued: list = []
        self.ticks = 0

    @classmethod
    def for_command(
        cls,
        db_path: Path,
        *,
        project_id: str,
        command: str,
        requested_by: str,
        task_id: str | None = None,
    ) -> "_CommandingRunner":
        """A runner that queues exactly one command on its first tick."""

        return cls(
            db_path,
            project_id=project_id,
            schedule={0: (command, task_id, requested_by)},
        )

    @property
    def command_id(self) -> str | None:
        return self.queued[0].id if self.queued else None

    def run(self, config: AgentRunConfig):
        yield AgentEvent("agent.started", payload={"command": "fake"})
        for index in range(self.MAX_TICKS):
            entry = self.schedule.pop(index, None)
            if entry is not None:
                name, task_id, requested_by = entry
                with ForemanStore(self.db_path) as writer:
                    self.queued.append(
                        writer.enqueue_engine_command(
                            project_id=self.project_id,
                            command=name,
                            requested_by=requested_by,
                            task_id=task_id,
                        )
                    )
            self.ticks += 1
            yield AgentEvent("agent.tick", payload={"elapsed_seconds": index})
        raise _StepNeverInterrupted(
            f"the command poll never stopped the agent step ({self.MAX_TICKS} ticks)"
        )


class _StoppingRunner:
    """Fake agent runner on whose first tick a user stops its task.

    The Stop is written from another connection through the mutations, the
    way the dashboard or `foreman pause --now` writes it; the engine reads it
    on the next tick and cuts the step.
    """

    MAX_TICKS = 30

    def __init__(self, db_path: Path, *, task_id: str, by: str) -> None:
        self.db_path = db_path
        self.task_id = task_id
        self.by = by
        self.ticks = 0

    def run(self, config: AgentRunConfig):
        from foreman.mutations import Mutations as MutationService

        yield AgentEvent("agent.started", payload={"command": "fake"})
        for index in range(self.MAX_TICKS):
            if index == 0:
                with ForemanStore(self.db_path) as writer:
                    task = writer.get_task(self.task_id)
                    assert task is not None
                    MutationService(writer, via="dashboard", actor=self.by).pause_task(
                        task, mode="now"
                    )
            self.ticks += 1
            yield AgentEvent("agent.tick", payload={"elapsed_seconds": index})
        raise _StepNeverInterrupted(
            f"the Stop never cut the agent step ({self.MAX_TICKS} ticks)"
        )


class EngineCommandDuringAgentStepTests(unittest.TestCase):
    """A user's Stop, steer_task, and shutdown against a running agent step."""

    def _serve(self, runner: _CommandingRunner, db_path: Path, store: ForemanStore, **kwargs):
        orchestrator = ForemanOrchestrator(
            store,
            agent_runners={"claude_code": runner},
            native_step_heartbeat_seconds=0.0001,
        )
        lock = EngineLock(
            store=store,
            project_id="project-1",
            holder_id=orchestrator.holder_id,
            heartbeat_seconds=0,
            on_lost=lambda _lock: None,
        )
        return serve_project(
            store=store,
            project_id="project-1",
            orchestrator=orchestrator,
            lock=lock,
            **kwargs,
        )

    def _seed(self, store: ForemanStore, repo: Path) -> None:
        store.initialize()
        project = Project(
            id="project-1",
            name="Resident",
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={
                "task_selection_mode": "directed",
                "test_command": "true",
                "default_model": "m",
            },
        )
        store.save_project(project)
        store.save_sprint(
            Sprint(id="sprint-1", project_id=project.id, title="S", status="active")
        )
        store.save_task(
            Task(
                id="task-1",
                sprint_id="sprint-1",
                project_id=project.id,
                title="Implement",
                status="todo",
                acceptance_criteria="Implemented.",
            )
        )

    @staticmethod
    def _agent_runs(store: ForemanStore) -> list[Run]:
        return [
            run
            for run in store.list_runs(task_id="task-1")
            if run.role_id != "_builtin:orchestrator"
        ]

    def test_a_stop_cuts_the_agent_step_and_leaves_the_task_paused_at_it(self) -> None:
        """A user's Stop is a pause with mode `now` on the task (ADR-0043)."""
        repo, db_path = _git_workspace(self)
        with ForemanStore(db_path) as store:
            self._seed(store, repo)
            runner = _StoppingRunner(db_path, task_id="task-1", by="dana")

            with unittest.mock.patch(
                "foreman.runner.process.terminate_task", return_value=1
            ) as terminated, unittest.mock.patch(
                "foreman.runner.process.terminate_all", return_value=1
            ) as terminated_all:
                result = self._serve(runner, db_path, store, once=True)

            # The Stop ends this task's processes, not every task's.
            terminated.assert_called()
            self.assertEqual(terminated.call_args.args, ("task-1",))
            terminated_all.assert_not_called()
            self.assertEqual(result.exit_code, 0)

            runs = self._agent_runs(store)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].status, "killed")
            killed = [
                event
                for event in store.list_events(run_id=runs[0].id)
                if event.event_type == "agent.killed"
            ]
            self.assertEqual(killed[0].payload["gate_type"], "command")

            # Paused at the step that was cut, resumable, the visit not counted.
            task = store.get_task("task-1")
            assert task is not None
            self.assertEqual((task.status, task.workflow_current_step), ("in_progress", "develop"))
            self.assertIsNone(task.blocked_reason)
            self.assertEqual((task.pause_mode, task.paused_by), ("now", "dana"))
            self.assertEqual(task.step_visit_counts.get("develop", 0), 0)
            self.assertIsNone(
                store.get_active_lease(
                    project_id="project-1", resource_type="task", resource_id="task-1"
                )
            )
            stopped = [
                event
                for event in store.list_events(task_id="task-1")
                if event.event_type == "engine.task_stopped"
            ]
            self.assertEqual(len(stopped), 1)
            self.assertEqual(stopped[0].payload["requested_by"], "dana")
            self.assertEqual(store.list_engine_commands("project-1"), [])

    def test_a_stopped_task_is_not_started_again_until_resumed(self) -> None:
        from foreman.mutations import Mutations as MutationService

        repo, db_path = _git_workspace(self)
        with ForemanStore(db_path) as store:
            self._seed(store, repo)
            with unittest.mock.patch("foreman.runner.process.terminate_task", return_value=1):
                self._serve(_StoppingRunner(db_path, task_id="task-1", by="dana"), db_path, store, once=True)

            seen: list[str] = []

            class _Reading:
                def run(self, config: AgentRunConfig):
                    seen.append(config.prompt)
                    yield AgentEvent("agent.started", payload={"command": "fake"})
                    raise EngineShutdown("SIGTERM")

            held = self._serve(_Reading(), db_path, store, once=True)
            self.assertEqual(seen, [], "a held task must not be started")
            self.assertEqual(held.last_pass_reason, "held")

            task = store.get_task("task-1")
            assert task is not None
            MutationService(store, via="cli", actor="dana").resume_task(task)
            self._serve(_Reading(), db_path, store, once=True)
            self.assertEqual(len(seen), 1, "Resume runs the cut step again")

    def test_steer_task_interrupts_the_step_and_it_starts_again_with_the_guidance(self) -> None:
        from foreman.mutations import Mutations as MutationService

        repo, db_path = _git_workspace(self)
        with ForemanStore(db_path) as store:
            self._seed(store, repo)
            task = store.get_task("task-1")
            assert task is not None
            MutationService(store, via="dashboard", actor="dana").record_guidance(
                task, "Use the existing parser, do not write a new one."
            )
            runner = _CommandingRunner.for_command(
                db_path,
                project_id="project-1",
                command="steer_task",
                requested_by="dana",
                task_id="task-1",
            )

            with unittest.mock.patch(
                "foreman.runner.process.terminate_task", return_value=1
            ) as terminated, unittest.mock.patch(
                "foreman.runner.process.terminate_all", return_value=1
            ) as terminated_all:
                result = self._serve(runner, db_path, store, once=True)

            # A steer ends its own task's processes, not every task's.
            terminated.assert_called()
            self.assertEqual(terminated.call_args.args, ("task-1",))
            terminated_all.assert_not_called()
            self.assertEqual(result.exit_code, 0)
            # (Recording the note is itself a run, of the step "message".)
            develop = lambda: [run for run in self._agent_runs(store) if run.workflow_step == "develop"]
            self.assertEqual([run.status for run in develop()], ["killed"])

            # The task is where it was, not parked, and the visit is not counted.
            task = store.get_task("task-1")
            assert task is not None
            self.assertEqual((task.status, task.workflow_current_step), ("in_progress", "develop"))
            self.assertIsNone(task.blocked_reason)
            self.assertEqual(task.step_visit_counts.get("develop", 0), 0)
            self.assertIsNone(
                store.get_active_lease(project_id="project-1", resource_type="task", resource_id="task-1")
            )

            assert runner.command_id is not None
            command = store.get_engine_command(runner.command_id)
            assert command is not None
            self.assertEqual(command.status, "completed")
            self.assertIn("starts again", command.result_detail or "")

            # The engine was not paused: its next pass runs the same step, and
            # the guidance is in what the agent is given.
            seen: list[str] = []

            class _Reading:
                def run(self, config: AgentRunConfig):
                    seen.append(config.prompt)
                    yield AgentEvent("agent.started", payload={"command": "fake"})
                    raise EngineShutdown("SIGTERM")

            self._serve(_Reading(), db_path, store, once=True)

            self.assertEqual(len(seen), 1)
            self.assertIn("Guidance from a user", seen[0])
            self.assertIn("Use the existing parser, do not write a new one.", seen[0])
            self.assertEqual(len(develop()), 2)

    def test_steer_task_when_nothing_is_running_interrupts_nothing(self) -> None:
        repo, db_path = _git_workspace(self)
        with ForemanStore(db_path) as store:
            self._seed(store, repo)
            task = store.get_task("task-1")
            assert task is not None
            task.status = "blocked"
            task.blocked_reason = "Waiting"
            store.save_task(task)
            runner = _CommandingRunner(db_path, project_id="project-1", schedule={})
            lock_holder = "probe"
            with ForemanStore(db_path) as writer:
                queued = writer.enqueue_engine_command(
                    project_id="project-1", command="steer_task", requested_by=lock_holder, task_id="task-1"
                )

            # Queued before the engine starts, it is stale by then: nothing is running to interrupt.
            self._serve(runner, db_path, store, once=True)

            command = store.get_engine_command(queued.id)
            assert command is not None
            self.assertEqual(command.status, "rejected")
            task = store.get_task("task-1")
            assert task is not None
            self.assertEqual(task.status, "blocked")

    def test_shutdown_kills_the_step_releases_the_lock_and_exits_zero(self) -> None:
        repo, db_path = _git_workspace(self)
        with ForemanStore(db_path) as store:
            self._seed(store, repo)
            runner = _CommandingRunner.for_command(
                db_path, project_id="project-1", command="shutdown", requested_by="ops"
            )

            with unittest.mock.patch("foreman.runner.process.terminate_all", return_value=1):
                result = self._serve(runner, db_path, store)

            self.assertEqual(result.exit_code, 0)
            self.assertEqual(result.stop_reason, "stopped")

            runs = self._agent_runs(store)
            self.assertEqual(runs[0].status, "killed")

            task = store.get_task("task-1")
            assert task is not None
            self.assertEqual(task.status, "in_progress")
            self.assertEqual(task.workflow_current_step, "develop")

            self.assertIsNone(
                store.get_engine_lock("project-1"),
                "shutdown must release the engine lock",
            )
            assert runner.command_id is not None
            command = store.get_engine_command(runner.command_id)
            assert command is not None
            self.assertEqual(command.status, "completed")


class EngineRunTaskQueueTests(unittest.TestCase):
    """Two `run_task` requests are two requests, not one overwriting the other."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name, tasks=2)
        self.clock = _FakeClock()

    def test_two_queued_run_tasks_both_run_in_order(self) -> None:
        for task_id in ("task-2", "task-1"):
            self.store.enqueue_engine_command(
                project_id=self.project.id,
                command="run_task",
                requested_by="alice",
                task_id=task_id,
            )

        orchestrator = _StubOrchestrator(
            [_executed("task-2"), _executed("task-1"), _idle()]
        )
        ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
        ).run()

        self.assertEqual(
            orchestrator.targets[:3],
            ["task-2", "task-1", None],
            "both requested tasks must run, oldest first, before normal selection",
        )
        for command in self.store.list_engine_commands(self.project.id):
            self.assertEqual(command.status, "completed")
            self.assertIn("was run", command.result_detail)

    def test_a_run_request_is_not_completed_until_its_task_has_run(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id=self.project.id,
            command="run_task",
            requested_by="alice",
            task_id="task-1",
        )
        seen: list[str] = []
        store = self.store

        class _Watching(_StubOrchestrator):
            def run_project(self, project_id, *, task_id=None, maintenance=True):
                seen.append(store.get_engine_command(command.id).status)
                return super().run_project(
                    project_id, task_id=task_id, maintenance=maintenance
                )

        ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_Watching([_executed("task-1")]),  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
        ).run(once=True)

        self.assertEqual(seen, ["acknowledged"])
        self.assertEqual(self.store.get_engine_command(command.id).status, "completed")

    def test_a_run_request_that_could_not_start_is_rejected_with_the_reason(self) -> None:
        command = self.store.enqueue_engine_command(
            project_id=self.project.id,
            command="run_task",
            requested_by="alice",
            task_id="task-1",
        )

        ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_StubOrchestrator(  # type: ignore[arg-type]
                [OrchestratorError("Task 'task-1' is leased by another engine.")]
            ),
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
        ).run(once=True)

        settled = self.store.get_engine_command(command.id)
        assert settled is not None
        self.assertEqual(settled.status, "rejected")
        self.assertIn("leased by another engine", settled.result_detail)


class IdleWakeTests(unittest.TestCase):
    """An idle engine wakes for its own project's changes, not for any commit."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name, tasks=1)
        self.other = ForemanStore(self.db_path)
        self.addCleanup(self.other.close)

    def _engine(self, on_tick) -> ResidentEngine:
        clock = _FakeClock()

        def sleep(seconds: float) -> None:
            clock.sleep(seconds)
            on_tick()

        return ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=_StubOrchestrator([]),  # type: ignore[arg-type]
            sleep=sleep,
            monotonic=clock.monotonic,
        )

    def test_a_commit_about_something_else_does_not_end_the_wait(self) -> None:
        ticks = []

        def unrelated_commit() -> None:
            ticks.append(1)
            # Any other connection committing moves data_version: here, an
            # unrelated project being registered.
            self.other.save_project(
                Project(
                    id=f"other-{len(ticks)}",
                    name="Other",
                    repo_path=self._temp.name,
                    workflow_id="development",
                )
            )

        woke = self._engine(unrelated_commit)._wait_for_change(2.0)

        self.assertFalse(woke)
        self.assertGreater(len(ticks), 1, "the wait must run to its timeout")

    def test_a_change_to_this_projects_tasks_ends_the_wait(self) -> None:
        ticks = []

        def task_becomes_runnable() -> None:
            ticks.append(1)
            task = self.other.get_task("task-1")
            task.status = "blocked" if task.status == "todo" else "todo"
            _heard(self.store, lambda: self.other.save_task(task))

        woke = self._engine(task_becomes_runnable)._wait_for_change(60.0)

        self.assertTrue(woke)
        self.assertEqual(len(ticks), 1)

    def test_a_queued_command_ends_the_wait(self) -> None:
        def command_arrives() -> None:
            self.other.enqueue_engine_command(
                project_id=self.project.id, command="pause", requested_by="alice"
            )

        self.assertTrue(self._engine(command_arrives)._wait_for_change(60.0))


class EngineCommandsDuringLongWaitsTests(unittest.TestCase):
    """A long wait must not make the engine deaf to commands.

    A failure backoff reaches five minutes and a quota wait reaches six hours.
    Both are exactly when an operator is most likely to want the engine paused
    or shut down, so a queued command has to cut the wait short.
    """

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.db_path = Path(self._temp.name) / "foreman.db"
        self.store = ForemanStore(self.db_path)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = _seed_project(self.store, self._temp.name, tasks=1)
        self.clock = _FakeClock()
        self.writer = ForemanStore(self.db_path)
        self.addCleanup(self.writer.close)

    def _engine(self, orchestrator, **kwargs: object) -> ResidentEngine:
        kwargs.setdefault("poll_seconds", 5.0)
        return ResidentEngine(
            store=self.store,
            project_id=self.project.id,
            orchestrator=orchestrator,  # type: ignore[arg-type]
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            **kwargs,  # type: ignore[arg-type]
        )

    def _enqueue_at(self, engine: ResidentEngine, schedule: dict[int, object]) -> dict:
        """Queue commands from another connection at given sleep ticks.

        A command is its name, or its name and the backend it names.
        """

        state: dict = {"ticks": 0, "queued": {}}
        original_sleep = engine._sleep

        def sleeper(seconds: float) -> None:
            original_sleep(seconds)
            state["ticks"] += 1
            entry = schedule.get(state["ticks"])
            if entry is not None:
                name, backend = entry if isinstance(entry, tuple) else (entry, None)
                state["queued"][name] = _heard(
                    self.store,
                    lambda: self.writer.enqueue_engine_command(
                        project_id=self.project.id,
                        command=name,
                        requested_by="ops",
                        backend=backend,
                    ),
                )

        engine._sleep = sleeper
        return state

    def test_a_shutdown_cuts_a_six_hour_quota_wait_short(self) -> None:
        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator([_quota_exhausted("task-1"), _idle()])
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        # The reset is far enough out that the wait clamps to the six-hour cap.
        state = self._enqueue_at(engine, {3: "shutdown"})

        result = engine.run()

        self.assertLess(
            self.clock.total_slept,
            60.0,
            "the shutdown must end the quota wait, not ride it out",
        )
        self.assertEqual(result.stop_reason, "stopped")
        self.assertEqual(result.exit_code, 0)
        settled = self.store.get_engine_command(state["queued"]["shutdown"].id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")

    def test_retry_lifts_a_quota_wait_and_runs_agent_steps_now(self) -> None:
        """FOR-F4: a person who fixed the account says 'try again now'."""

        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator(
            [_quota_exhausted("task-1"), _idle(), _executed("task-1")]
        )
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        state = self._enqueue_at(engine, {3: "retry"})

        engine.run()

        self.assertLess(self.clock.total_slept, 60.0, "retry must end the wait")
        self.assertEqual(orchestrator.models, [True, False, True, True])
        # Codex's spent window never held Claude Code's steps (ADR-0051).
        self.assertEqual(orchestrator.other_models, [True, True, True, True])
        settled = self.store.get_engine_command(state["queued"]["retry"].id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")
        self.assertIn("lifted", settled.result_detail or "")
        self.assertIn("codex", settled.result_detail or "")
        # The wait's start and end are on the project's record, which tells the pages.
        waits = [
            (event_type, payload)
            for event_type, payload in orchestrator.engine_events
            if event_type.startswith("engine.usage_window_")
        ]
        self.assertEqual(
            [(event_type, payload["backend"]) for event_type, payload in waits],
            [("engine.usage_window_spent", "codex"), ("engine.usage_window_back", "codex")],
        )
        # Six hours at most from 06:00, before the reported 13:20 reset.
        self.assertEqual(waits[0][1]["until"], "2026-09-04T12:00:00Z")
        self.assertEqual(waits[1][1]["reason"], "retry")
        self.assertEqual(waits[1][1]["requested_by"], settled.requested_by)

    def test_a_spent_window_is_published_for_status_while_the_engine_waits(self) -> None:
        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator([_quota_exhausted("task-1"), _idle()])
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 12, 0, 0, tzinfo=timezone.utc),
        )
        seen: list = []
        original_sleep = engine._sleep

        def sleeper(seconds: float) -> None:
            original_sleep(seconds)
            if not seen:
                seen.extend(self.writer.list_backend_waits(self.project.id))
                _heard(
                    self.store,
                    lambda: self.writer.enqueue_engine_command(
                        project_id=self.project.id, command="shutdown", requested_by="ops"
                    ),
                )

        engine._sleep = sleeper
        engine.run()

        self.assertEqual([wait.backend for wait in seen], ["codex"])
        self.assertEqual(seen[0].holder_id, "holder-stub")
        self.assertEqual(seen[0].retry_after, "2026-09-04T13:20:00Z")
        # The reported reset, and the grace after it.
        self.assertTrue(seen[0].until_at.startswith("2026-09-04"))
        self.assertIn("13:20:05", seen[0].until_at)
        self.assertEqual(self.store.list_backend_waits(self.project.id), [], "a stopped engine keeps no wait")

    def test_a_retry_naming_another_backend_leaves_the_spent_ones_wait(self) -> None:
        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator(
            [_quota_exhausted("task-1"), _idle(), _idle(), _idle()]
        )
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        state = self._enqueue_at(engine, {3: ("retry", "claude_code"), 6: "shutdown"})

        engine.run()

        settled = self.store.get_engine_command(state["queued"]["retry"].id)
        assert settled is not None
        self.assertEqual(settled.backend, "claude_code")
        self.assertIn("not waiting for the usage window of claude_code", settled.result_detail or "")
        self.assertNotIn(True, orchestrator.models[1:], "Codex's wait was not lifted")

    def test_a_retry_naming_the_spent_backend_lifts_its_wait(self) -> None:
        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator(
            [_quota_exhausted("task-1"), _idle(), _executed("task-1")]
        )
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        state = self._enqueue_at(engine, {3: ("retry", "codex")})

        engine.run()

        self.assertEqual(orchestrator.models, [True, False, True, True])
        settled = self.store.get_engine_command(state["queued"]["retry"].id)
        assert settled is not None
        self.assertIn("usage window of codex was lifted", settled.result_detail or "")

    def test_retry_without_a_quota_wait_says_there_was_nothing_to_retry(self) -> None:
        orchestrator = _StubOrchestrator([_idle(), _idle()])
        engine = self._engine(orchestrator, tick_seconds=1.0)
        state = self._enqueue_at(engine, {2: "retry"})

        engine.run()

        settled = self.store.get_engine_command(state["queued"]["retry"].id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")
        self.assertIn("nothing to retry", settled.result_detail or "")
        self.assertEqual(orchestrator.models, [True, True, True])

    def test_a_run_task_during_a_quota_wait_runs_its_agent_steps(self) -> None:
        from datetime import datetime, timezone

        orchestrator = _StubOrchestrator(
            [_quota_exhausted("task-1"), _idle(), _executed("task-1"), _idle()]
        )
        engine = self._engine(
            orchestrator,
            tick_seconds=1.0,
            utc_now=lambda: datetime(2026, 9, 4, 6, 0, 0, tzinfo=timezone.utc),
        )
        original_sleep = engine._sleep
        ticks = {"n": 0}

        def sleeper(seconds: float) -> None:
            original_sleep(seconds)
            ticks["n"] += 1
            if ticks["n"] == 3:
                _heard(
                    self.store,
                    lambda: self.writer.enqueue_engine_command(
                        project_id=self.project.id,
                        command="run_task",
                        requested_by="ops",
                        task_id="task-1",
                    ),
                )

        engine._sleep = sleeper
        engine.run()

        self.assertEqual(orchestrator.targets[2], "task-1")
        # The request runs the agent step; the passes after it still wait.
        self.assertEqual(orchestrator.models[:4], [True, False, True, False])

    def test_a_command_cuts_a_failure_backoff_short(self) -> None:
        orchestrator = _StubOrchestrator(
            [TaskExecutionError("task-1", RuntimeError("boom")), _idle(), _idle()]
        )
        engine = self._engine(orchestrator, tick_seconds=1.0)
        # The shutdown lands mid-backoff.
        state = self._enqueue_at(engine, {2: "shutdown"})

        engine.run()

        # Riding the 5 s backoff out would sleep 5 s before the shutdown was
        # even seen. Landing under that proves the wait ended early.
        self.assertLess(self.clock.total_slept, 5.0)
        settled = self.store.get_engine_command(state["queued"]["shutdown"].id)
        assert settled is not None
        self.assertEqual(settled.status, "completed")
        self.assertEqual(orchestrator.calls, [True], "a stopped engine runs no further pass")

    def test_a_wait_with_no_command_still_runs_its_full_course(self) -> None:
        """The early return must trigger on a command, not on any commit."""

        orchestrator = _StubOrchestrator(
            [TaskExecutionError("task-1", RuntimeError("boom")), _idle()]
        )
        engine = self._engine(orchestrator, tick_seconds=1.0)
        original_sleep = engine._sleep
        state = {"ticks": 0}

        def sleep_then_commit_something_else(seconds: float) -> None:
            original_sleep(seconds)
            state["ticks"] += 1
            if state["ticks"] == 2:
                # Another connection commits, but it is not a command.
                self.writer.save_task(
                    Task(
                        id="task-late",
                        sprint_id="sprint-1",
                        project_id=self.project.id,
                        title="Unrelated work",
                        status="todo",
                    )
                )

        engine._sleep = sleep_then_commit_something_else
        engine.run()

        self.assertGreaterEqual(
            self.clock.total_slept,
            5.0,
            "an unrelated commit must not cut the backoff short",
        )
