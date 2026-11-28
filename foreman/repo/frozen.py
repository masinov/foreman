"""Judging by content whether a frozen file was touched (ADR-0041 section 3).

A step that sets ``freeze`` freezes the files its own commits changed: each is
kept on the task as the version it was frozen at (and the commit of the default
branch it was frozen beside). Whether a frozen file was touched is judged by
its content, whenever it is asked, never from who committed what: a rewritten
branch, a conflict resolved to one side, a step blocked before it was accounted
and an unblock that starts the workflow over cannot hide a change. A frozen file
is untouched when its content at the branch head (or uncommitted in the task's
worktree) equals what was frozen, or equals the clean three-way merge of what
was frozen with what the branch has taken from the default branch since.
Anything else is touched, a deletion and a conflict resolved to either side
included.
"""

from __future__ import annotations

import difflib
from pathlib import Path

from ..domain.frozen import FrozenPin, FrozenTouch
from ..domain.models import Task
from .git import (
    GitError,
    blob_at,
    branch_exists,
    head_sha,
    keep_object,
    merge_base,
    merge_file_bytes,
    read_blob,
    uncommitted_paths,
)

#: How much of the changes since the freeze a step's prompt carries.
PROMPT_DIFF_CHARS = 12000


def branch_head(repo_path: str, branch: str | None) -> str | None:
    """The head of the task's branch, or ``None`` when it has none yet."""

    if not branch or not branch_exists(repo_path, branch):
        return None
    return head_sha(repo_path, f"refs/heads/{branch}")


def pin_files(
    repo_path: str, task: Task, paths: list[str], *, ref: str, default_branch: str
) -> dict[str, FrozenPin]:
    """The content of ``paths`` at ``ref``, as a freeze keeps it."""

    base = merge_base(repo_path, default_branch, ref) or ""
    pins: dict[str, FrozenPin] = {}
    for path in paths:
        blob = blob_at(repo_path, ref, path) or ""
        if blob:
            # Kept by a ref, so a rewritten branch or a garbage collection cannot lose it.
            keep_object(repo_path, f"refs/foreman/frozen/{task.id}/{blob}", blob)
        pins[path] = FrozenPin(blob, base)
    return pins


def _current_bytes(repo_path: str, head: str, path: str, worktree: Path | None, dirty: set[str]) -> bytes | None:
    """A file as the task has it: uncommitted in its worktree, else at the branch head."""

    if worktree is not None and path in dirty:
        target = worktree / path
        try:
            return target.read_bytes() if target.is_file() else None
        except OSError:
            return None
    blob = blob_at(repo_path, head, path)
    return read_blob(repo_path, blob) if blob else None


def _dirty_paths(task: Task) -> tuple[Path | None, set[str]]:
    if not task.worktree_path or not Path(task.worktree_path).is_dir():
        return None, set()
    try:
        return Path(task.worktree_path), set(uncommitted_paths(task.worktree_path))
    except GitError:
        return None, set()


def _pin_of(repo_path: str, task: Task, path: str, default_branch: str) -> FrozenPin | None:
    """The version a file was frozen at; a record from before they were kept is read from its commit."""

    pin = task.frozen.pin_of(path)
    if pin is not None:
        return pin
    commit = task.frozen.commit
    if commit and blob_at(repo_path, commit, path) is not None:
        return pin_files(repo_path, task, [path], ref=commit, default_branch=default_branch)[path]
    return None


def judge_touched(repo_path: str, task: Task, default_branch: str) -> list[str]:
    """The frozen files whose content is not what was frozen, nor that merged with the default branch's change.

    Raises ``GitError`` when git cannot say.
    """

    frozen = task.frozen
    if not frozen or not task.branch_name:
        return []
    head = branch_head(repo_path, task.branch_name)
    if head is None:
        return []
    worktree, dirty = _dirty_paths(task)
    # What the branch holds of the default branch: its change to a file since the
    # freeze counts as far as the branch took it, so a branch that is behind is
    # not touched by what it has not yet taken.
    taken = merge_base(repo_path, default_branch, head)
    stored = {touch.path for touch in frozen.touched}
    touched: list[str] = []
    for path in frozen.files:
        pin = _pin_of(repo_path, task, path, default_branch)
        if pin is None:
            # A record the engine cannot read the frozen version of: what it
            # listed as touched stays so; nothing is guessed.
            if path in stored:
                touched.append(path)
            continue
        current = _current_bytes(repo_path, head, path, worktree, dirty)
        frozen_bytes = read_blob(repo_path, pin.blob) if pin.blob else None
        if pin.blob and frozen_bytes is None:
            touched.append(path)
            continue
        if current == frozen_bytes:
            continue
        if _is_clean_merge(repo_path, pin, frozen_bytes, current, path, taken):
            continue
        touched.append(path)
    return touched


def _is_clean_merge(
    repo_path: str, pin: FrozenPin, frozen_bytes: bytes | None, current: bytes | None, path: str, taken: str | None
) -> bool:
    """Whether ``current`` is what merging the frozen file with the default branch's change gives."""

    if frozen_bytes is None or current is None or not pin.base or not taken:
        return False
    base_blob = blob_at(repo_path, pin.base, path)
    taken_blob = blob_at(repo_path, taken, path)
    if not base_blob or not taken_blob:
        return False
    base_bytes = read_blob(repo_path, base_blob)
    taken_bytes = read_blob(repo_path, taken_blob)
    if base_bytes is None or taken_bytes is None:
        return False
    if taken_bytes == base_bytes:
        # The default branch did not change it, so the merge is the frozen content, which it is not.
        return False
    merged = merge_file_bytes(frozen_bytes, base_bytes, taken_bytes)
    return merged is not None and merged == current


def refresh_touched(repo_path: str, task: Task, default_branch: str, *, step: str = "") -> list[FrozenTouch]:
    """Judge the frozen files and store the answer on the task; returns the touches that are new.

    A file already listed keeps the step it was listed with; a new one is
    named for ``step`` (empty when no step is at hand, as at the merge).
    """

    if not task.frozen:
        return []
    paths = judge_touched(repo_path, task, default_branch)
    known = {touch.path: touch for touch in task.frozen.touched}
    head = branch_head(repo_path, task.branch_name) or ""
    touches = [known.get(path) or FrozenTouch(path, step, head) for path in paths]
    task.frozen = task.frozen.with_touched(touches)
    return [touch for touch in touches if touch.path not in known]


def accept_frozen(
    repo_path: str, task: Task, *, default_branch: str, paths: list[str] | None = None
) -> list[str]:
    """Make the current content of the touched frozen files what is frozen; returns the files accepted.

    ``paths`` limits it to some of the touched files (all when ``None``).
    ``task.frozen`` is changed in place. Raises ``ValueError`` for a path that
    is not touched, and ``GitError`` when git cannot say.
    """

    touched = judge_touched(repo_path, task, default_branch)
    chosen = touched if not paths else list(dict.fromkeys(paths))
    unknown = [path for path in chosen if path not in touched]
    if unknown:
        raise ValueError(
            f"Not a touched frozen file: {', '.join(unknown)}. "
            f"Touched: {', '.join(touched) if touched else 'none'}."
        )
    head = branch_head(repo_path, task.branch_name)
    if not chosen or head is None:
        return []
    task.frozen = task.frozen.accepted(
        pin_files(repo_path, task, chosen, ref=head, default_branch=default_branch), commit=head
    )
    refresh_touched(repo_path, task, default_branch)
    return chosen


def frozen_changes_text(repo_path: str, task: Task, default_branch: str) -> str:
    """The touched frozen files with what changed in each since the freeze, for the freezing step's prompt."""

    if not task.frozen or not task.branch_name:
        return ""
    try:
        paths = judge_touched(repo_path, task, default_branch)
        head = branch_head(repo_path, task.branch_name)
    except GitError:
        return ""
    if not paths or head is None:
        return ""
    worktree, dirty = _dirty_paths(task)
    parts: list[str] = []
    for path in paths:
        pin = _pin_of(repo_path, task, path, default_branch)
        was = read_blob(repo_path, pin.blob) if pin is not None and pin.blob else None
        now = _current_bytes(repo_path, head, path, worktree, dirty)
        diff = "".join(
            difflib.unified_diff(
                (was or b"").decode("utf-8", "replace").splitlines(keepends=True),
                (now or b"").decode("utf-8", "replace").splitlines(keepends=True),
                fromfile=f"a/{path} (frozen)" if was is not None else "/dev/null",
                tofile=f"b/{path} (now)" if now is not None else "/dev/null",
            )
        )
        parts.append(f"#### {path}\n```diff\n{diff or '(binary or unreadable content)'}\n```")
    text = (
        "### Frozen files changed since you froze them\n"
        "Another step changed these files after the freeze. They stay touched, and the merge "
        "refuses the branch, until you freeze them again (commit the version you stand by) or "
        "a person accepts the change. Judge each change:\n\n" + "\n\n".join(parts)
    )
    if len(text) > PROMPT_DIFF_CHARS:
        text = text[:PROMPT_DIFF_CHARS] + "\n... (cut)"
    return text


__all__ = [
    "PROMPT_DIFF_CHARS",
    "accept_frozen",
    "branch_head",
    "frozen_changes_text",
    "judge_touched",
    "pin_files",
    "refresh_touched",
]
