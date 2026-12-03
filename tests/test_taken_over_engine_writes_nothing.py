"""A taken-over engine writes nothing (FOR-F42 to FOR-F47).

Each test runs on both engines (the ``store`` fixture) unless it is about one.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest

from foreman.domain.errors import FencedWriteError
from foreman.domain.models import HumanGateDecision, Event, Project, Run, Sprint, Task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.errors import LeaseLostError
from foreman.engine.leasing import TaskLeases
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.store import ForemanStore

NOW = "2026-03-30T10:00:00.000000Z"


def _seed(store: ForemanStore, repo: str = "/repos/p") -> Task:
    store.save_project(Project(
        id="p", name="P", repo_path=repo, workflow_id="development", default_branch="main",
        settings={"completion_guard_enabled": False}, created_at=NOW, updated_at=NOW,
    ))
    store.save_sprint(Sprint(id="s", project_id="p", title="S", created_at=NOW))
    store.save_task(Task(
        id="t", sprint_id="s", project_id="p", title="T", status="in_progress",
        branch_name="feat/x", workflow_current_step="develop", created_at=NOW,
    ))
    store.save_run(_run("r0", "completed"))
    return store.get_task("t")


def _event(event_id: str) -> Event:
    return Event(id=event_id, run_id="r0", task_id="t", project_id="p",
                 event_type="engine.note", timestamp=NOW, payload={})


def _run(run_id: str, status: str = "running") -> Run:
    return Run(id=run_id, task_id="t", project_id="p", role_id="developer",
               workflow_step="develop", agent_backend="builtin", status=status, created_at=NOW)


def _take_over(database: str) -> None:
    with ForemanStore(database) as other:
        other.expire_resource_leases(
            project_id="p", resource_type="task", resource_id="t", force=True
        )
        assert TaskLeases(other, "engine-b").acquire(
            other.get_task("t"), other.get_project("p")
        ) is not None


def _holder(store: ForemanStore) -> TaskLeases:
    leases = TaskLeases(store, "engine-a")
    assert leases.acquire(store.get_task("t"), store.get_project("p")) is not None
    return leases


# --- FOR-F44: the check is inside the write's transaction ---------------------------------


@pytest.mark.parametrize("write", ["event", "run", "task", "assert", "block", "gate"])
def test_the_fence_is_checked_inside_the_writes_transaction(store: ForemanStore, write: str) -> None:
    task = _seed(store)
    task.block_requested = None
    _holder(store)
    seen: list[bool] = []
    real = store._hold_task_lease

    def spy(connection, *args):
        seen.append(bool(connection.in_transaction))
        return real(connection, *args)

    store._hold_task_lease = spy  # type: ignore[method-assign]
    if write == "event":
        store.save_event(_event("e1"))
    elif write == "run":
        store.save_run(_run("r1"))
    elif write == "task":
        store.save_task(task)
    elif write == "assert":
        store.assert_task_fence("t")
    elif write == "block":
        store.apply_requested_block("t")
    else:
        store.save_human_gate_decision(HumanGateDecision(
            id="hg", task_id="t", project_id="p", workflow_step="gate", decision="approve",
            note="n", decided_by="engine", decided_at=NOW,
        ))
    assert seen == [True], f"{write}: the check ran outside a transaction"


@pytest.mark.parametrize("write", ["event", "run", "task"])
def test_a_takeover_waits_for_a_write_in_flight_and_the_next_write_is_refused(
    store: ForemanStore, database: str, write: str
) -> None:
    """The takeover started right after A's check cannot commit before A's write does."""

    task = _seed(store)
    _holder(store)
    real = store._hold_task_lease
    taker = threading.Thread(target=_take_over, args=(database,))
    during: list[bool] = []

    def hooked(connection, *args):
        real(connection, *args)
        store._hold_task_lease = real  # type: ignore[method-assign]
        taker.start()
        time.sleep(0.5)
        during.append(taker.is_alive())

    store._hold_task_lease = hooked  # type: ignore[method-assign]
    if write == "event":
        store.save_event(_event("e-in-flight"))
    elif write == "run":
        store.save_run(_run("r-in-flight"))
    else:
        store.save_task(task)
    taker.join(30)
    assert during == [True], "the takeover committed between the check and the write"
    # The write was the holder's, made while it held the lease; the next one is refused.
    with pytest.raises(FencedWriteError):
        store.save_event(_event("e-after"))
    with pytest.raises(FencedWriteError):
        store.save_run(_run("r-after"))
    assert store.get_run("r-after") is None


# --- FOR-F45 and FOR-F42: the error path ------------------------------------------------


def _taken_over_orchestrator(store: ForemanStore, database: str) -> tuple[ForemanOrchestrator, Task]:
    task = _seed(store)
    orchestrator = ForemanOrchestrator(store, holder_id="engine-a")
    assert orchestrator.leases.acquire(task, store.get_project("p")) is not None
    store.save_run(_run("r-open"))
    _take_over(database)
    return orchestrator, task


def _as_new_holder_has_it(store: ForemanStore) -> None:
    task = store.get_task("t")
    assert task.status == "in_progress" and not task.blocked_reason
    assert sorted(r.id for r in store.list_runs(task_id="t")) == ["r-open", "r0"]
    assert store.list_runs(task_id="t", status="running")[0].id == "r-open"
    lease = store.get_active_lease(project_id="p", resource_type="task", resource_id="t") \
        if hasattr(store, "get_active_lease") else None
    if lease is not None:
        assert lease.holder_id == "engine-b"


def test_an_engine_error_after_a_takeover_is_a_lost_lease_and_changes_nothing(
    store: ForemanStore, database: str
) -> None:
    """FOR-F45: the generic error branch settles runs; refused, it is a lost lease."""

    orchestrator, task = _taken_over_orchestrator(store, database)

    def boom(*args, **kwargs):
        raise RuntimeError("a git failure in a built-in")

    orchestrator.runner._run_workflow_steps = boom  # type: ignore[method-assign]
    workflow = next(iter(orchestrator.workflows.values()))
    with pytest.raises(LeaseLostError):
        orchestrator.runner.run_from_step(
            store.get_project("p"), workflow, task, step="develop", carried_output=None
        )
    _as_new_holder_has_it(store)


def test_a_refused_write_in_a_step_is_a_lost_lease_end_to_end(
    store: ForemanStore, database: str
) -> None:
    """FOR-F42: a FencedWriteError raised by a step's write reaches the caller as LeaseLostError."""

    orchestrator, task = _taken_over_orchestrator(store, database)

    def step_writes(*args, **kwargs):
        store.save_event(_event("e-stale"))

    orchestrator.runner._run_workflow_steps = step_writes  # type: ignore[method-assign]
    workflow = next(iter(orchestrator.workflows.values()))
    with pytest.raises(LeaseLostError):
        orchestrator.runner.run_from_step(
            store.get_project("p"), workflow, task, step="develop", carried_output=None
        )
    assert store.list_events(task_id="t") == []
    _as_new_holder_has_it(store)


def test_the_resident_engines_isolation_does_not_block_a_task_another_engine_holds(
    store: ForemanStore, database: str
) -> None:
    """FOR-F45: block_task_for_error after a takeover writes nothing and does not unfence first."""

    orchestrator, task = _taken_over_orchestrator(store, database)
    with pytest.raises(LeaseLostError):
        orchestrator.block_task_for_error("t", "engine error")
    _as_new_holder_has_it(store)
    assert "t" not in orchestrator.leases.tokens


def test_the_error_block_of_a_live_holder_still_blocks_and_releases(store: ForemanStore) -> None:
    _seed(store)
    orchestrator = ForemanOrchestrator(store, holder_id="engine-a")
    assert orchestrator.leases.acquire(store.get_task("t"), store.get_project("p")) is not None
    orchestrator.block_task_for_error("t", "engine error")
    assert store.get_task("t").status == "blocked"
    assert "t" not in orchestrator.leases.tokens


# --- FOR-F46: every write a holder makes about its task is refused ---------------------------


def test_every_task_write_of_a_stale_holder_is_refused(store: ForemanStore, database: str) -> None:
    task = _seed(store)
    task.block_requested = "later"
    store._connection.execute("UPDATE tasks SET block_requested = 'later' WHERE id = 't'")
    store._connection.commit()
    _holder(store)
    _take_over(database)
    mutations = Mutations(store, via="engine", actor="agent:developer", role="developer")
    project = store.get_project("p")
    with pytest.raises(FencedWriteError):
        store.apply_requested_block("t")
    with pytest.raises(FencedWriteError):
        store.save_human_gate_decision(HumanGateDecision(
            id="hg", task_id="t", project_id="p", workflow_step="gate", decision="approve",
            note="n", decided_by="engine", decided_at=NOW,
        ))
    with pytest.raises(FencedWriteError):
        mutations.report_finding(
            project, title="a defect", severity="S3", detail="d", source="agent",
            reported_by="agent:developer", found_task=task, signal_digest="d1",
        )
    with pytest.raises(FencedWriteError):
        mutations.file_task_by_signal(
            project, task, signal_digest="d2", limit=5, title="follow up", task_type="chore",
        )
    after = store.get_task("t")
    assert after.status == "in_progress" and after.block_requested == "later"
    assert store.list_findings(project.id) == []
    assert store.get_human_gate_decision("t", "gate") is None


# --- FOR-F43: a takeover after the merge's last check, before git's commit ------------------


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def test_the_late_lease_check_stops_a_merge_taken_over_just_before_git(
    tmp_path: Path, store: ForemanStore, database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The takeover lands right before the merge's late check, which refuses it."""

    repo, tree = tmp_path / "repo", tmp_path / "tree"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "checkout", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: base")
    _git(repo, "worktree", "add", "-b", "feat/x", str(tree))
    (tree / "f.txt").write_text("f\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-m", "feat: f")
    before = _git(repo, "rev-parse", "main")

    task = _seed(store, str(repo))
    task.worktree_path = str(tree)
    project = store.get_project("p")
    _holder(store)

    checks: list[int] = []
    real = store.assert_task_fence

    def counting(task_id):
        checks.append(1)
        if len(checks) == 2:
            # After the first check and every other write of the step, in the
            # instant before git commits: only the late check can see it.
            _take_over(database)
        real(task_id)

    monkeypatch.setattr(store, "assert_task_fence", counting)
    with pytest.raises(FencedWriteError):
        BuiltinExecutor().execute(
            "_builtin:merge", project=project, task=task, step_id="merge",
            carried_output=None, store=store, event_recorder=lambda record: None,
        )
    assert len(checks) == 2, "the late check did not run"
    assert _git(repo, "rev-parse", "main") == before


# --- FOR-F47: the Postgres writer lock ------------------------------------------------------


def test_a_tiny_busy_timeout_still_bounds_the_wait() -> None:
    from foreman.store.postgres import connection_options

    options = connection_options("postgresql://u@h/d", 0.0004)
    assert "-c lock_timeout=1" in options.split() or options.endswith("lock_timeout=1")
    assert "lock_timeout=0" not in options


def test_a_failed_commit_releases_the_writer_lock(engine: str, database: str) -> None:
    if engine != "postgresql":
        pytest.skip("the advisory writer lock is Postgres's")
    first = ForemanStore(database)
    second = ForemanStore(database, busy_timeout_seconds=2.0)
    try:
        connection = first._connection._raw if hasattr(first._connection, "_raw") else first._connection
        real_execute = None
        statements: list[str] = []
        with pytest.raises(Exception):
            with first._connection:
                first._connection.execute("UPDATE projects SET name = name WHERE id = 'none'")
                held = connection._held
                real_execute = held.execute

                class Failing:
                    def __getattr__(self, name):
                        return getattr(held, name)

                    def execute(self, sql, params=None):
                        statements.append(str(sql))
                        if str(sql).startswith("COMMIT"):
                            raise RuntimeError("commit failed")
                        return real_execute(sql, params)

                connection._held = Failing()
        assert not connection.in_transaction
        assert "ROLLBACK" in statements, "the failed commit left its transaction to the pool"
        started = time.monotonic()
        second.save_project(Project(
            id="q", name="Q", repo_path="/q", workflow_id="development",
            default_branch="main", created_at=NOW, updated_at=NOW,
        ))
        assert time.monotonic() - started < 2.0
    finally:
        first.close()
        second.close()
