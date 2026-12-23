"""The record of a working copy Foreman kept because it holds work on no branch.

``engine.worktree_kept`` names the tree (``path``) and what it ``holds``, in
words. It is the task's record, on its latest run, or the project's when no
task claims the tree any more. It is written once for the same tree holding
the same: a kept tree is looked at again at every reclaim and engine start.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..domain.models import Event, Run, Task, utc_now_text
from ..repo.worktrees import WorktreeEntry
from ..store import ForemanStore
from .records import ENGINE_ROLE, new_id

WORKTREE_KEPT_EVENT = "engine.worktree_kept"


def kept_payload(path: str | Path, holds: str) -> dict[str, Any]:
    return {"path": str(path), "holds": holds}


def is_on_record(store: ForemanStore, project_id: str, path: str | Path, holds: str) -> bool:
    """Whether the last thing recorded of the tree at ``path`` is that it holds this."""

    last = store.last_worktree_event(project_id, WORKTREE_KEPT_EVENT, str(path))
    return last is not None and last.payload.get("holds") == holds


def record_kept(
    store: ForemanStore, project_id: str, task_id: str | None, path: str | Path, holds: str
) -> None:
    """Record that the tree at ``path`` was kept, unless that is on record already."""

    if is_on_record(store, project_id, path, holds):
        return
    task = store.get_task(task_id) if task_id else None
    with store.atomic():
        run = _run_to_record_on(store, task) if task is not None else None
        store.save_event(
            Event(
                id=new_id("event"),
                run_id=run.id if run is not None else None,
                task_id=task.id if task is not None else None,
                project_id=project_id,
                event_type=WORKTREE_KEPT_EVENT,
                timestamp=utc_now_text(),
                role_id=ENGINE_ROLE,
                payload=kept_payload(path, holds),
            )
        )


def record_kept_entries(store: ForemanStore, project_id: str, entries: tuple[WorktreeEntry, ...]) -> None:
    """Record each tree a reclaim kept for what it holds."""

    for entry in entries:
        if entry.holds:
            record_kept(store, project_id, entry.task_id, entry.path, entry.holds)


def kept_worktree_of(store: ForemanStore, task: Task) -> dict[str, Any] | None:
    """The tree a finished task left because it holds work, and what it holds; else None.

    Only for a finished task: a live one goes on working in its tree, and
    what it held then is no longer what it holds.
    """

    if task.status not in {"done", "cancelled"} or not task.worktree_path:
        return None
    event = store.last_worktree_event(task.project_id, WORKTREE_KEPT_EVENT, task.worktree_path)
    if event is None or event.task_id != task.id:
        return None
    return {**kept_payload(task.worktree_path, event.payload.get("holds", "")), "at": event.timestamp}


def _run_to_record_on(store: ForemanStore, task: Task) -> Run:
    """The task's latest run, or one made for this when it has none: an event of a task has a run."""

    latest = store.get_latest_run(task.id)
    if latest is not None:
        return latest
    now = utc_now_text()
    run = Run(
        id=new_id("run"),
        task_id=task.id,
        project_id=task.project_id,
        role_id=ENGINE_ROLE,
        workflow_step="worktree",
        agent_backend="orchestrator",
        status="completed",
        outcome="noted",
        outcome_detail="Its working copy was kept.",
        started_at=now,
        completed_at=now,
        created_at=now,
    )
    store.save_run(run)
    return run
