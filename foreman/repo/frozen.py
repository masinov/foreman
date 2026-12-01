"""Judging by content whether a frozen file was touched (ADR-0041 section 3).

A step that sets ``freeze`` freezes the files its own commits changed: each is
kept on the task as the version it was frozen at (content and mode), and the
commit of the default branch it was frozen beside. Whether a frozen file was
touched is judged by its content, whenever it is asked, never from who
committed what: a rewritten branch, a conflict resolved to one side, a step
blocked before it was accounted and an unblock that starts the workflow over
cannot hide a change.

The rule. When the default branch has not changed the file since the freeze's
merge base (as far as the branch has taken the default branch), the file is
untouched when its content equals what was frozen. When it has, the file is
untouched only when it equals the clean three-way merge of what was frozen
with the default branch's change; equal to the frozen content is then touched,
because the task's merge would revert the default branch's change unseen. A
conflict has no clean merge, so a conflict resolved to either side is touched;
so is a deletion, a change of the file's mode, and a file the default branch
renamed or deleted. Both the content at the branch head and the content
uncommitted in the task's worktree are judged: either one failing the rule
makes the file touched.
"""

from __future__ import annotations

import difflib
import os
from dataclasses import dataclass
from pathlib import Path

from ..domain.frozen import FrozenPin, FrozenTouch, normal_path
from ..domain.models import Task
from .git import (
    GitError,
    branch_exists,
    head_sha,
    drop_kept_objects,
    keep_object,
    merge_base,
    merge_file_bytes,
    read_blob,
    tree_entry_at,
    uncommitted_paths,
)

#: How much of the changes since the freeze a step's prompt carries: the diffs
#: share it, each file getting at least ``MIN_DIFF_SHARE`` of it. The list of
#: touched files is never cut.
PROMPT_DIFF_CHARS = 12000
MIN_DIFF_SHARE = 400

#: A file version: its content (``None`` when there is no such file) and its git mode.
Version = tuple[bytes | None, str]
ABSENT: Version = (None, "")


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
        entry = tree_entry_at(repo_path, ref, path)
        mode, blob = entry if entry else ("", "")
        if blob:
            # Kept by a ref, so a rewritten branch or a garbage collection cannot lose it.
            keep_object(repo_path, f"{kept_prefix(task.id)}/{blob}", blob)
        pins[path] = FrozenPin(blob, base, mode)
    return pins


def kept_prefix(task_id: str) -> str:
    """The refs that keep a task's frozen versions, one per version."""

    return f"refs/foreman/frozen/{task_id}"


def forget_frozen(repo_path: str, task: Task) -> str | None:
    """Let go of the refs that keep a task's frozen versions, once the task is done, cancelled, or deleted.

    Best effort: never raises, and returns a warning naming what was left behind when removal failed.
    """

    prefix = kept_prefix(task.id)
    try:
        drop_kept_objects(repo_path, prefix)
    except (GitError, OSError) as exc:
        return f"Warning: could not remove frozen refs {prefix}/*: {exc}."
    return None


def _version_at(repo_path: str, ref: str, path: str) -> Version:
    entry = tree_entry_at(repo_path, ref, path)
    if entry is None:
        return ABSENT
    content = read_blob(repo_path, entry[1])
    if content is None:
        raise GitError(f"git could not read {path} at {ref[:12]} in {repo_path}")
    return content, entry[0]


def _worktree_version(worktree: Path, path: str) -> Version:
    """A file as it is uncommitted in the task's worktree."""

    target = worktree / path
    try:
        if target.is_symlink():
            return os.readlink(target).encode(), "120000"
        if target.is_file():
            return target.read_bytes(), "100755" if os.access(target, os.X_OK) else "100644"
    except OSError:
        pass
    return ABSENT


def _dirty_paths(task: Task) -> tuple[Path | None, set[str]]:
    if not task.worktree_path or not Path(task.worktree_path).is_dir():
        return None, set()
    try:
        return Path(task.worktree_path), set(uncommitted_paths(task.worktree_path))
    except GitError:
        return None, set()


def _pin_of(repo_path: str, task: Task, path: str, default_branch: str) -> FrozenPin | None:
    """The version a file was frozen at; a record from before they were kept is read from its commit.

    Reading writes nothing: no ref is made for a version here.
    """

    pin = task.frozen.pin_of(path)
    if pin is not None:
        return pin
    commit = task.frozen.commit
    entry = tree_entry_at(repo_path, commit, path) if commit else None
    if entry is None:
        return None
    return FrozenPin(entry[1], merge_base(repo_path, default_branch, commit) or "", entry[0])


def _pinned_version(repo_path: str, pin: FrozenPin) -> Version | None:
    """What was frozen, or ``None`` when the repository no longer has it."""

    if not pin.blob:
        return ABSENT
    content = read_blob(repo_path, pin.blob)
    return None if content is None else (content, pin.mode)


@dataclass(frozen=True, slots=True)
class Verdict:
    """What the rule says of one frozen file."""

    path: str
    #: Whether the file at the branch head is as the rule allows.
    committed_ok: bool
    #: The same for the worktree's uncommitted content; ``None`` when it has none.
    uncommitted_ok: bool | None = None

    @property
    def touched(self) -> bool:
        return not self.committed_ok or self.uncommitted_ok is False


def _allowed(repo_path: str, pin: FrozenPin, frozen: Version, path: str, taken: str | None) -> Version | None:
    """The one version the rule lets the file be (``None``: none, a conflict has no clean merge)."""

    base_entry = tree_entry_at(repo_path, pin.base, path) if pin.base else None
    taken_entry = tree_entry_at(repo_path, taken, path) if taken and pin.base else base_entry
    if taken_entry == base_entry:
        # The default branch did not change it (as far as the branch took it).
        return frozen
    base = _entry_version(repo_path, pin.base, path, base_entry)
    theirs = _entry_version(repo_path, taken or "", path, taken_entry)
    content = _merged_content(frozen[0], base[0], theirs[0])
    if content is _CONFLICT:
        return None
    mode = _merged_mode(frozen[1], base[1], theirs[1])
    if mode is None:
        return None
    return content, mode  # type: ignore[return-value]


_CONFLICT = object()


def _entry_version(repo_path: str, ref: str, path: str, entry: tuple[str, str] | None) -> Version:
    if entry is None:
        return ABSENT
    content = read_blob(repo_path, entry[1])
    if content is None:
        raise GitError(f"git could not read {path} at {ref[:12]} in {repo_path}")
    return content, entry[0]


def _merged_content(frozen: bytes | None, base: bytes | None, theirs: bytes | None):
    if frozen == theirs:
        return frozen
    if frozen == base:
        return theirs
    if frozen is None or base is None or theirs is None:
        return _CONFLICT
    merged = merge_file_bytes(frozen, base, theirs)
    return _CONFLICT if merged is None else merged


def _merged_mode(frozen: str, base: str, theirs: str) -> str | None:
    if not frozen:
        return ""  # a record that kept no mode: it is not compared
    if frozen == theirs:
        return frozen
    if frozen == base:
        return theirs
    if theirs == base:
        return frozen
    return None


def _passes(version: Version, allowed: Version | None, *, compare_mode: bool) -> bool:
    if allowed is None:
        return False
    if version[0] != allowed[0]:
        return False
    return not compare_mode or version[1] == allowed[1]


def judge_files(
    repo_path: str, task: Task, default_branch: str, *, commit: str | None = None
) -> list[Verdict]:
    """The rule applied to each frozen file.

    ``commit`` is the version to judge instead of the branch head (what a merge
    is about to land); the task's worktree is then not read, for it is not what
    lands. Raises ``GitError`` when git cannot say.
    """

    frozen = task.frozen
    if not frozen or not task.branch_name:
        return []
    head = commit or branch_head(repo_path, task.branch_name)
    if head is None:
        return []
    worktree, dirty = (None, set()) if commit else _dirty_paths(task)
    # What the branch holds of the default branch: its change to a file since the
    # freeze counts as far as the branch took it, so a branch that is behind is
    # not touched by what it has not yet taken.
    taken = merge_base(repo_path, default_branch, head)
    stored = {touch.path for touch in frozen.touched}
    verdicts: list[Verdict] = []
    for path in frozen.files:
        pin = _pin_of(repo_path, task, path, default_branch)
        if pin is None:
            # A record the engine cannot read the frozen version of: what it
            # listed as touched stays so; nothing is guessed.
            if path in stored:
                verdicts.append(Verdict(path, False))
            continue
        was = _pinned_version(repo_path, pin)
        if was is None:
            verdicts.append(Verdict(path, False))
            continue
        allowed = _allowed(repo_path, pin, was, path, taken)
        compare_mode = bool(pin.mode)
        committed = _passes(_version_at(repo_path, head, path), allowed, compare_mode=compare_mode)
        uncommitted = None
        if worktree is not None and path in dirty:
            uncommitted = _passes(_worktree_version(worktree, path), allowed, compare_mode=compare_mode)
        verdicts.append(Verdict(path, committed, uncommitted))
    return verdicts


def judge_touched(
    repo_path: str, task: Task, default_branch: str, *, commit: str | None = None
) -> list[str]:
    """The frozen files that are not as the rule allows: touched, committed or not.

    Raises ``GitError`` when git cannot say.
    """

    return [verdict.path for verdict in judge_files(repo_path, task, default_branch, commit=commit) if verdict.touched]


def refresh_touched(
    repo_path: str, task: Task, default_branch: str, *, step: str = "", commit: str | None = None
) -> list[FrozenTouch]:
    """Judge the frozen files and store the answer on the task; returns the touches that are new.

    A file already listed keeps the step it was listed with; a new one is
    named for ``step`` (empty when no step is at hand, as at the merge).
    ``commit`` is judged instead of the branch head (see ``judge_files``).
    """

    if not task.frozen:
        return []
    paths = judge_touched(repo_path, task, default_branch, commit=commit)
    known = {touch.path: touch for touch in task.frozen.touched}
    head = commit or branch_head(repo_path, task.branch_name) or ""
    touches = [known.get(path) or FrozenTouch(path, step, head) for path in paths]
    task.frozen = task.frozen.with_touched(touches)
    return [touch for touch in touches if touch.path not in known]


def accept_frozen(
    repo_path: str,
    task: Task,
    *,
    default_branch: str,
    paths: list[str] | None = None,
    expected_head: str | None = None,
) -> list[str]:
    """Make the committed content of the touched frozen files what is frozen; returns the files accepted.

    ``paths`` limits it to some of the touched files (all when ``None``).
    ``expected_head`` is the branch head the person looked at: when the head
    is elsewhere now, nothing is accepted, for what is there is not what they
    saw. ``task.frozen`` is changed in place. Raises ``ValueError`` for a path
    that is not touched, one changed in the worktree and not committed, or a
    head that moved; ``GitError`` when git cannot say.
    """

    head = branch_head(repo_path, task.branch_name)
    if expected_head is not None and head is not None and not _same_commit(expected_head, head):
        raise ValueError(
            f"The branch moved since you looked: you saw {expected_head[:7]}, it is at {head[:7]} now. "
            "Look at the changes again, then accept."
        )
    verdicts = {v.path: v for v in judge_files(repo_path, task, default_branch)}
    touched = [path for path, verdict in verdicts.items() if verdict.touched]
    # ``./tests/x.py`` names ``tests/x.py``, as the plan's check reads it.
    chosen = touched if not paths else list(dict.fromkeys(normal_path(path) for path in paths))
    unknown = [path for path in chosen if path not in touched]
    if unknown:
        raise ValueError(
            f"Not a touched frozen file: {', '.join(unknown)}. "
            f"Touched: {', '.join(touched) if touched else 'none'}."
        )
    if not chosen or head is None:
        return []
    worktree, dirty = _dirty_paths(task)
    uncommitted = [
        path
        for path in chosen
        if worktree is not None
        and path in dirty
        and _worktree_version(worktree, path) != _version_at(repo_path, head, path)
    ]
    if uncommitted:
        raise ValueError(
            f"{', '.join(uncommitted)} {'has' if len(uncommitted) == 1 else 'have'} a change that is not "
            "committed: commit it first (or discard it), so that what is accepted is what the branch holds."
        )
    task.frozen = task.frozen.accepted(
        pin_files(repo_path, task, chosen, ref=head, default_branch=default_branch), commit=head
    )
    refresh_touched(repo_path, task, default_branch)
    return chosen


def _same_commit(left: str, right: str) -> bool:
    left, right = left.strip(), right.strip()
    return bool(left and right) and (left == right or (len(left) >= 7 and right.startswith(left)))


def default_changed_since_pin(
    repo_path: str, task: Task, path: str, default_branch: str, refs: list[str]
) -> bool:
    """Whether the default branch added or changed a frozen file since the base its pin was taken against.

    ``refs`` are what the branch holds of the default branch (its merge bases
    with it): the file is changed when any of them has it otherwise than the
    pin's base did. A file whose frozen version cannot be read counts as
    changed: nothing is exempted on a guess. Raises ``GitError`` when git
    cannot say.
    """

    pin = _pin_of(repo_path, task, path, default_branch)
    if pin is None:
        return True
    base_entry = tree_entry_at(repo_path, pin.base, path) if pin.base else None
    return any(tree_entry_at(repo_path, ref, path) != base_entry for ref in refs)


def _bounded_diffs(diffs: list[str], room: int) -> list[str]:
    """Each diff cut to its share of ``room``: a short one leaves the rest to the others.

    Every diff gets at least ``MIN_DIFF_SHARE`` characters (or all of it), so
    no file goes unshown however many there are.
    """

    shares: dict[int, int] = {}
    left, count = room, len(diffs)
    for index in sorted(range(len(diffs)), key=lambda i: len(diffs[i])):
        share = max(left // count if count else 0, MIN_DIFF_SHARE)
        shares[index] = min(len(diffs[index]), share)
        left -= shares[index]
        count -= 1
    out: list[str] = []
    for index, diff in enumerate(diffs):
        share = shares[index]
        if len(diff) <= share:
            out.append(diff)
            continue
        cut = diff[:share]
        if "\n" in cut:
            cut = cut[: cut.rindex("\n") + 1]
        out.append(f"{cut}... ({len(diff) - len(cut)} more characters of this diff cut)\n")
    return out


def frozen_changes_text(repo_path: str, task: Task, default_branch: str) -> str:
    """The touched frozen files with what changed in each since the freeze, for the freezing step's prompt.

    Every touched file is listed first, whole, however many there are: the
    step must decide each, and a plan that leaves one undecided is refused.
    The diffs follow, sharing ``PROMPT_DIFF_CHARS`` so that each file gets
    some of it (sprint 71: a second file past a single cut went unmentioned,
    and the plan was refused for it).
    """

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
    diffs: list[str] = []
    for path in paths:
        pin = _pin_of(repo_path, task, path, default_branch)
        pinned = _pinned_version(repo_path, pin) if pin is not None else None
        was = pinned[0] if pinned is not None else None
        try:
            now = (
                _worktree_version(worktree, path)[0]
                if worktree is not None and path in dirty
                else _version_at(repo_path, head, path)[0]
            )
        except GitError:
            now = None
        diff = "".join(
            difflib.unified_diff(
                (was or b"").decode("utf-8", "replace").splitlines(keepends=True),
                (now or b"").decode("utf-8", "replace").splitlines(keepends=True),
                fromfile=f"a/{path} (frozen)" if was is not None else "/dev/null",
                tofile=f"b/{path} (now)" if now is not None else "/dev/null",
            )
        )
        diffs.append(diff or "(a change of mode, or binary or unreadable content)\n")
    count = len(paths)
    head_text = (
        "### Frozen files changed since you froze them\n"
        f"{'This file was' if count == 1 else f'These {count} files were'} changed after the freeze:\n"
        + "\n".join(f"- `{path}`" for path in paths)
        + "\n\nDecide every file listed: restore it to the version you froze and commit that, "
        "rewrite it in a commit of your own (that freezes the new version), or name it in `accept` "
        "to keep the change as it is; if you cannot tell, ask. A plan that leaves a listed file "
        "undecided is refused. Until each is decided it stays touched, and the merge refuses the "
        "branch. What changed in each:\n\n"
    )
    frames = [f"#### {path}\n```diff\n" for path in paths]
    closing = "```"
    fixed = len(head_text) + sum(len(frame) + len(closing) + 2 for frame in frames)
    bounded = _bounded_diffs(diffs, max(PROMPT_DIFF_CHARS - fixed, 0))
    return head_text + "\n\n".join(
        f"{frame}{diff.rstrip(chr(10))}\n{closing}" for frame, diff in zip(frames, bounded)
    )


__all__ = [
    "MIN_DIFF_SHARE",
    "PROMPT_DIFF_CHARS",
    "Verdict",
    "accept_frozen",
    "branch_head",
    "default_changed_since_pin",
    "forget_frozen",
    "frozen_changes_text",
    "judge_files",
    "judge_touched",
    "kept_prefix",
    "pin_files",
    "refresh_touched",
]
