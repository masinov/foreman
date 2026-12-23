"""Who holds a resource, in the words every surface says it (ADR-0051 decision 9)."""

from __future__ import annotations

from ..domain.models import Lease
from ..domain.resources import sprint_of_writer
from ..store import ForemanStore


def holder_words(store: ForemanStore, lease: Lease, project_id: str) -> str:
    """Who holds a resource, as a task or sprint of this project or another's says it."""

    writing = sprint_of_writer(lease.task_id)
    if lease.project_id != project_id:
        return "another project" if lease.task_id is None or writing else "a task of another project"
    if writing is not None:
        sprint = store.get_sprint(writing)
        return f"the commit of sprint {(sprint.title if sprint is not None else writing)!r}"
    if lease.task_id is None and lease.instance_id:
        instance = store.get_workflow_instance(lease.instance_id)
        if instance is not None and instance.owner_kind == "sprint":
            sprint = store.get_sprint(instance.owner_id)
            return f"sprint {sprint.title!r}" if sprint is not None else f"sprint {instance.owner_id}"
        return "a step that is ending"
    task = store.get_task(lease.task_id) if lease.task_id else None
    if task is None:
        return "a step that is ending"
    return task.task_key or task.id


__all__ = ["holder_words"]
