"""The lease's fencing token guards a task's merges, events and runs (FOR-F17, FOR-F27).

A holder whose lease lapsed, taken over or not, and a holder whose lease a newer
one replaced, are refused when they write the task, record an event or a run for
it, and when they would merge its branch.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from foreman.domain.errors import FencedWriteError
from foreman.domain.models import Event, Project, Run, Sprint, Task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.leasing import TaskLeases
from foreman.store import ForemanStore

NOW = "2026-03-30T10:00:00.000000Z"


def _seed(store: ForemanStore, repo: str = "/repos/p") -> Task:
    store.save_project(Project(
        id="p", name="P", repo_path=repo, workflow_id="development", default_branch="main",
        settings={"completion_guard_enabled": False}, created_at=NOW, updated_at=NOW,
    ))
    store.save_sprint(Sprint(id="s", project_id="p", title="S", created_at=NOW))
    task = Task(
        id="t", sprint_id="s", project_id="p", title="T", status="in_progress",
        branch_name="feat/x", created_at=NOW,
    )
    store.save_task(task)
    store.save_run(_run("r0"))
    return store.get_task("t")


def _event(event_id: str) -> Event:
    return Event(
        id=event_id, run_id="r0", task_id="t", project_id="p", event_type="engine.merge",
        timestamp=NOW, payload={},
    )


def _run(run_id: str) -> Run:
    return Run(
        id=run_id, task_id="t", project_id="p", role_id="_builtin:merge", workflow_step="merge",
        agent_backend="builtin", status="running", created_at=NOW,
    )


def _take_over(database: str) -> None:
    """Engine B, a store of its own, takes the task after engine A's lease is expired."""

    with ForemanStore(database) as other:
        other.expire_resource_leases(
            project_id="p", resource_type="task", resource_id="t", force=True
        )
        taken = TaskLeases(other, "engine-b").acquire(other.get_task("t"), other.get_project("p"))
        assert taken is not None


def test_a_lapsed_holder_is_refused_before_any_takeover(store: ForemanStore) -> None:
    """FOR-F17: a lease past its expiry stops the holder's writes, with nobody having taken over."""

    task = _seed(store)
    lease = store.acquire_lease(
        project_id="p", resource_type="task", resource_id="t", holder_id="a",
        lease_token="tok", duration_seconds=0.0,
    )
    time.sleep(0.01)
    task.branch_name = "by-the-lapsed-holder"
    with pytest.raises(FencedWriteError):
        store.update_task_engine_state(task, fencing_token=lease.fencing_token)
    assert store.get_task("t").branch_name == "feat/x"


def test_a_live_holder_is_not_refused(store: ForemanStore) -> None:
    task = _seed(store)
    leases = TaskLeases(store, "engine-a")
    assert leases.acquire(task, store.get_project("p")) is not None
    store.save_event(_event("e1"))
    store.save_run(_run("r1"))
    task.branch_name = "mine"
    assert store.update_task_engine_state(task, fencing_token=leases.fencing_token_for("t")) is True


def test_a_stale_holders_events_runs_and_saves_are_refused_after_takeover(store: ForemanStore, database: str) -> None:
    """FOR-F27: the token guards events, runs and the save_task fallback, not task state alone."""

    task = _seed(store)
    stale = TaskLeases(store, "engine-a")
    assert stale.acquire(task, store.get_project("p")) is not None
    # Engine B holds the task through a store of its own, as another process would.
    _take_over(database)
    with pytest.raises(FencedWriteError):
        store.save_event(_event("e-stale"))
    with pytest.raises(FencedWriteError):
        store.save_run(_run("r-stale"))
    with pytest.raises(FencedWriteError):
        store.save_task(task)
    assert store.get_run("r-stale") is None
    assert [e.id for e in store.list_events(task_id="t")] == []


def test_releasing_the_lease_lifts_the_guard(store: ForemanStore) -> None:
    task = _seed(store)
    leases = TaskLeases(store, "engine-a")
    leases.acquire(task, store.get_project("p"))
    leases.release(task, store.get_project("p"))
    store.save_event(_event("after-release"))


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def test_a_takeover_during_the_merge_step_refuses_the_stale_holders_merge_and_events(
    tmp_path: Path, store: ForemanStore, database: str
) -> None:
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
    (tree / "feature.txt").write_text("feature\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-m", "feat: feature")
    main_before = _git(repo, "rev-parse", "main")

    task = _seed(store, str(repo))
    task.worktree_path = str(tree)
    project = store.get_project("p")
    stale = TaskLeases(store, "engine-a")
    assert stale.acquire(task, project) is not None
    # Engine A stalls past its lease; B takes the task; A wakes inside the merge step.
    _take_over(database)

    recorded: list[str] = []

    def record(event_record) -> None:
        recorded.append(event_record.event_type)
        store.save_event(_event(f"e-{len(recorded)}"))

    with pytest.raises(FencedWriteError):
        BuiltinExecutor().execute(
            "_builtin:merge", project=project, task=task, step_id="merge",
            carried_output=None, store=store, event_recorder=record,
        )
    assert _git(repo, "rev-parse", "main") == main_before, "the stale holder's merge landed"
    assert recorded == []
    assert store.list_events(task_id="t") == []
