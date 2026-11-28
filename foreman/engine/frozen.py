"""Freezing what a step committed, and noticing a later step change it (ADR-0041 section 3).

A step that sets ``freeze`` freezes the files its own commits added or changed
when it ends without an error: they are kept on the task with the commit they
were frozen at. A later visit of the step freezes again, joining its files and
moving the commit. After a freeze, a step whose own commits changed a frozen
file makes ``frozen_touched`` true. What counts as a step's own commits is what
the write-scope check counts (``repo.git.own_commit_paths``): a commit the
default branch has, or a merge, is not the step's.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..domain.frozen import FrozenTouch
from ..domain.models import Task
from ..repo.git import is_ancestor, own_commit_paths
from .write_scope import branch_head

#: The events: a freeze and a change to a frozen file.
FROZEN_EVENT = "engine.files_frozen"
TOUCHED_EVENT = "engine.frozen_touched"

#: A step ending with this outcome has not completed, so it freezes nothing.
ERROR_OUTCOME = "error"


@dataclass(frozen=True, slots=True)
class FrozenChange:
    """What a step did to the task's frozen files: an event type and its payload."""

    event_type: str
    payload: dict[str, object]
    #: The line the Activity shows for it: "Froze 3 files".
    line: str


def needs_head(task: Task, *, freezes: bool) -> bool:
    """Whether the branch head must be read before a step: it freezes, or something is frozen."""

    return freezes or bool(task.frozen)


def settle_frozen(
    repo_path: str,
    task: Task,
    *,
    step: str,
    freezes: bool,
    outcome: str,
    before: str | None,
    default_branch: str,
) -> FrozenChange | None:
    """Apply a finished step to the task's frozen files; ``task.frozen`` is changed in place.

    ``before`` is the branch head when the step began. Returns what to record,
    or ``None`` when the step neither froze nor touched anything. Raises
    ``GitError`` when git cannot list the step's commits.
    """

    if not task.branch_name or not needs_head(task, freezes=freezes):
        return None
    after = branch_head(repo_path, task.branch_name)
    if after is None:
        return None
    if before is not None and after != before and not is_ancestor(repo_path, before, after):
        # The step rewrote the branch (a reset, an amend, a rebase): its commits
        # cannot be told from the branch's older ones, so nothing is counted.
        # A step with a write scope is blocked for it (engine/write_scope.py).
        return None
    changed = (
        []
        if after == before
        else own_commit_paths(
            repo_path,
            before=before,
            after=after,
            default_branch=default_branch,
            # A merge of the default branch that both sides edited a file for is not a touch.
            edited_merges_only=True,
        )
    )
    if freezes and outcome != ERROR_OUTCOME:
        previous = task.frozen
        joined = previous.frozen_again(changed, commit=after, step=step)
        task.frozen = joined
        if not changed and not previous.touched and joined.files == previous.files:
            # Nothing new to freeze, nothing let go: the commit moved and that is all.
            return None
        return FrozenChange(
            FROZEN_EVENT,
            {
                "step": step,
                "files": list(changed),
                "count": len(changed),
                "total": len(joined.files),
                "commit": after,
                "from_sha": before,
                "accepted": [touch.path for touch in previous.touched],
            },
            line=(
                f"Froze {len(changed)} file{'s' if len(changed) != 1 else ''}"
                if changed
                else f"Froze again at {after[:7]}"
            ),
        )
    frozen = set(task.frozen.files)
    touches = [FrozenTouch(path, step, after) for path in changed if path in frozen]
    if not touches:
        return None
    task.frozen = task.frozen.touched_by(touches)
    return FrozenChange(
        TOUCHED_EVENT,
        {
            "step": step,
            "files": [touch.path for touch in touches],
            "count": len(touches),
            "frozen_commit": task.frozen.commit,
            "frozen_step": task.frozen.step,
            "commit": after,
            "from_sha": before,
        },
        line=(
            f"Changed {len(touches)} frozen file{'s' if len(touches) != 1 else ''}, "
            f"frozen by {task.frozen.step}: " + ", ".join(touch.path for touch in touches)
        ),
    )


__all__ = ["FROZEN_EVENT", "TOUCHED_EVENT", "FrozenChange", "needs_head", "settle_frozen"]
