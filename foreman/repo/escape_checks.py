"""Verifying that a task's merge added a check (ADR-0045 section 5).

A check recorded as added in a verified way names a path and the task that
added it. Foreman requires that a recorded merge of that task added or
modified the path, and that the path exists on the default branch now.

The merge event may list only some of a merge's files, so this judges from
git: the diff between the default branch's commit just before the merge
(``target_before``) and the merge's own commit. When git cannot answer (a
commit is gone, git fails, the repository is missing) the check is refused
with the reason, never guessed.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import Path

from ..domain.findings import TaskMerge
from .git import GitError, commit_exists, is_ancestor, run_git


@dataclass(frozen=True, slots=True)
class CheckVerification:
    """The result of verifying one path against a task's merges.

    ``ok`` is True when some merge added or modified the path and the path is
    on the default branch; ``commit`` is that merge's commit. Otherwise
    ``reasons`` has one line for each merge that did not do, or one line when
    the task has none, or when the path itself is refused.
    """

    ok: bool
    commit: str | None = None
    reasons: tuple[str, ...] = ()


def clean_check_path(path: str | None) -> tuple[str | None, str | None]:
    """``(path, None)`` for a path inside the repository, written one way; ``(None, why)`` otherwise."""

    text = (path or "").strip().replace("\\", "/")
    if not text:
        return None, "a path is required"
    if any(ord(char) < 32 for char in text):
        return None, "the path has a control character in it"
    if text.startswith("/") or text.startswith("~"):
        return None, "the path must be relative to the repository"
    normal = posixpath.normpath(text)
    if normal in (".", "") or normal == ".." or normal.startswith("../"):
        return None, "the path must name a file inside the repository"
    return normal, None


def _on_default_branch(repo: Path, default_branch: str, path: str) -> str | None:
    """None when ``path`` is a file on the default branch; the reason when it is not.

    Raises ``GitError`` when git cannot say.
    """

    result = run_git(repo, "ls-tree", "-z", default_branch, "--", path, check=False)
    if result.returncode != 0:
        raise GitError(
            f"git could not read {path} on {default_branch}: "
            f"{result.stderr or result.stdout or 'no reason given'}"
        )
    for entry in result.stdout.split("\0"):
        meta, _, name = entry.partition("\t")
        if name == path and meta.split(" ")[1:2] == ["blob"]:
            return None
    return f"{path} does not exist on {default_branch} (it was deleted, or never a file there)"


def _touched(repo: Path, merge: TaskMerge, path: str) -> bool:
    """Whether the merge's own changes added or modified ``path``. Raises ``GitError``."""

    assert merge.sha and merge.target_before
    result = run_git(
        repo,
        "diff",
        "--no-renames",
        "--name-only",
        "--diff-filter=AM",
        "-z",
        merge.target_before,
        merge.sha,
        "--",
        f":(literal){path}",
        check=False,
    )
    if result.returncode != 0:
        raise GitError(
            f"git could not compare {merge.target_before[:10]} with {merge.sha[:10]}: "
            f"{result.stderr or result.stdout or 'no reason given'}"
        )
    return path in result.stdout.split("\0")


def verify_check(
    repo_path: str | Path,
    default_branch: str,
    merges: list[TaskMerge],
    path: str,
    *,
    task_key: str,
) -> CheckVerification:
    """Whether any of ``merges`` (every merge recorded for ``task_key``) added or modified ``path``.

    ``path`` is already cleaned (``clean_check_path``). The path must also
    exist on the default branch. A merge with no recorded commit, or with no
    default-branch commit before it (``target_before`` is null when git
    failed to read it), cannot be verified from: it is skipped, and the reason
    is given if no other merge verifies.
    """

    repo = Path(repo_path)
    if not merges:
        return CheckVerification(False, reasons=(f"{task_key} has no recorded merge.",))
    reasons: list[str] = []
    try:
        gone = _on_default_branch(repo, default_branch, path)
    except (GitError, OSError) as exc:
        return CheckVerification(False, reasons=(f"git cannot answer: {exc}",))
    if gone is not None:
        return CheckVerification(False, reasons=(f"The path was refused: {gone}.",))
    for merge in merges:
        label = f"{task_key}'s merge of {merge.merged_at}"
        if not merge.sha:
            reasons.append(f"{label} has no recorded commit.")
            continue
        if not merge.target_before:
            reasons.append(
                f"{label} has no default-branch commit before it (git failed to read it "
                "when it merged), so what it changed cannot be told."
            )
            continue
        try:
            if not commit_exists(repo, merge.sha) or not commit_exists(repo, merge.target_before):
                reasons.append(f"{label}: git no longer has its commits.")
                continue
            if not is_ancestor(repo, merge.sha, default_branch):
                reasons.append(f"{label} ({merge.sha[:10]}) is no longer on {default_branch}.")
                continue
            touched = _touched(repo, merge, path)
        except (GitError, OSError) as exc:
            reasons.append(f"git cannot answer for {label}: {exc}")
            continue
        if touched:
            return CheckVerification(True, commit=merge.sha)
        reasons.append(f"{label} ({merge.sha[:10]}) did not add or modify {path}.")
    return CheckVerification(False, reasons=tuple(reasons))
