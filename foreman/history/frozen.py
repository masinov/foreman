"""Freezing what a step committed, and judging by content whether it was touched (ADR-0041 section 3).

A step that sets ``freeze`` freezes the files its own commits added or changed
when it ends without an error: each is kept on the task as the version it was
frozen at (and the commit of the default branch it was frozen beside). A later
visit of the step freezes the files its own commits changed again, at their new
content, and joins them to the set.

Whether a frozen file was touched is judged by its content, whenever it is
asked, never from who committed what: a rewritten branch, a conflict resolved
to one side, a step blocked before it was accounted and an unblock that starts
the workflow over cannot hide a change. A frozen file is untouched when its
content at the branch head (or uncommitted in the task's worktree) equals what
was frozen, unless the default branch changed that file since the freeze (as
far as the branch took it): then it is untouched only when it equals the clean
three-way merge of what was frozen with the default branch's change. Anything
else is touched, a deletion, a change of mode and a conflict resolved to either
side included (``repo/frozen.py`` has the rule).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..domain.models import Task
from ..repo.frozen import branch_head, pin_files, refresh_touched
from ..repo.git import is_ancestor, own_commit_paths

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


def _files(count: int) -> str:
    return f"{count} file{'s' if count != 1 else ''}"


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

    ``before`` is the branch head when the step began. A freezing step that
    ended without an error freezes the files its own commits changed; then the
    frozen files are judged by their content, and the ones that are touched
    now and were not before are what the step did. Returns what to record, or
    ``None`` when there is nothing to. Raises ``GitError`` when git cannot say.
    """

    if not task.branch_name or not needs_head(task, freezes=freezes):
        return None
    if freezes and outcome == ERROR_OUTCOME:
        # Neither a freeze nor a touch: the step did not complete. What it left
        # is judged by its content when a route or the merge asks.
        return None
    after = branch_head(repo_path, task.branch_name)
    if after is None:
        return None
    if freezes:
        changed: list[str] = []
        rewritten = before is not None and after != before and not is_ancestor(repo_path, before, after)
        if after != before and not rewritten:
            # A rewrite (a reset, an amend, a rebase) hides which commits are the
            # step's own; it freezes nothing then, and the write-scope check says so.
            changed = own_commit_paths(
                repo_path,
                before=before,
                after=after,
                default_branch=default_branch,
                # A merge of the default branch that both sides edited a file for is not a touch.
                edited_merges_only=True,
            )
        previous = task.frozen
        task.frozen = previous.frozen_again(
            pin_files(repo_path, task, changed, ref=after, default_branch=default_branch),
            commit=after,
            step=step,
        )
        refresh_touched(repo_path, task, default_branch, step=step)
        remaining = [touch.path for touch in task.frozen.touched]
        if not changed and not remaining and task.frozen.files == previous.files:
            # Nothing new to freeze, nothing touched: the commit moved and that is all.
            return None
        stays = f"; touched files stay touched: {', '.join(remaining)}" if remaining else ""
        if not previous.files:
            line = f"Froze {_files(len(changed))}"
        elif changed:
            line = f"Froze again {_files(len(changed))}: {', '.join(changed)}"
        else:
            line = f"Froze again at {after[:7]}"
        return FrozenChange(
            FROZEN_EVENT,
            {
                "step": step,
                "files": list(changed),
                "count": len(changed),
                "total": len(task.frozen.files),
                "commit": after,
                "from_sha": before,
                "still_touched": remaining,
            },
            line=line + stays,
        )
    new = refresh_touched(repo_path, task, default_branch, step=step)
    if not new:
        return None
    return FrozenChange(
        TOUCHED_EVENT,
        {
            "step": step,
            "files": [touch.path for touch in new],
            "count": len(new),
            "frozen_commit": task.frozen.commit,
            "frozen_step": task.frozen.step,
            "commit": after,
            "from_sha": before,
        },
        line=(
            f"Found {len(new)} frozen file{'s' if len(new) != 1 else ''} changed after the freeze "
            f"(noticed after {step}; frozen by {task.frozen.step}): " + ", ".join(touch.path for touch in new)
        ),
    )



__all__ = [
    "FROZEN_EVENT",
    "TOUCHED_EVENT",
    "FrozenChange",
    "needs_head",
    "settle_frozen",
]
