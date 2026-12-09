"""What a move of a task is about: its subject, the commit (ADR-0053 decision 3).

One function, :func:`move_subject`, decides it for every move: the engine's
(a step's start, a block, a built-in step that names no commit of its own)
and a person's (block, unblock, cancel, reopen, a close by hand, a question
answered, ``foreman task move``, a merge waiver). In this order:

1. the head of the task's branch, when the branch exists;
2. the commit of the task's latest recorded merge (``task_merges``, kept for
   good), when the task has merged and its branch is gone;
3. the last commit a run of the task recorded, when the branch was named and
   can no longer be read (the head it was last seen at);
4. else :data:`~foreman.domain.transitions.NO_COMMIT`: the task has no
   commit. It is written as such, so a move about no commit is told from one
   written before moves named a subject (``NULL``).

A git error is no error here: a move is never refused for its subject.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..domain.transitions import NO_COMMIT
from ..repo.git import GitError
from .write_scope import branch_head

if TYPE_CHECKING:  # pragma: no cover
    from ..domain.models import Project, Task
    from ..store import ForemanStore


def move_subject(store: "ForemanStore", project: "Project | None", task: "Task") -> str:
    """The commit a move of ``task`` made now is about, or :data:`NO_COMMIT`."""

    if project is not None and task.branch_name:
        try:
            head = branch_head(project.repo_path, task.branch_name)
        except (GitError, OSError):
            head = None
        if head:
            return head
    if task.task_key:
        merged = next(
            (merge.sha for merge in reversed(store.task_merges(task.project_id, task.task_key)) if merge.sha),
            None,
        )
        if merged:
            return merged
    if task.branch_name:
        recorded = next(
            (run.commit_sha for run in reversed(store.list_runs(task_id=task.id)) if run.commit_sha),
            None,
        )
        if recorded:
            return recorded
    return NO_COMMIT


__all__ = ["move_subject"]
