"""The check of a step's commits against its role's write scope (ADR-0041 section 5).

A role may declare what it may change on the task's branch. After a step that
ran on the branch, the paths the step's own commits changed are listed and
the ones outside the scope blocks the task, as the branch-leak check does.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from ..definitions.roles import RoleDefinition, paths_outside_scope, write_scope_text
from ..repo.git import (
    NESTED_REPOSITORY,
    branch_exists,
    commit_exists,
    head_sha,
    is_ancestor,
    is_nested_repository,
    own_commit_paths,
    uncommitted_snapshot,
)

#: How many offending paths the reason names.
REASON_PATHS = 10
#: How many paths an event lists; it also says how many there were.
PAYLOAD_PATHS = 200


@dataclass(frozen=True, slots=True)
class WriteScopeViolation:
    """A step that changed paths its role may not."""

    reason: str
    payload: dict[str, object]


#: Run scopes whose steps work in a clone or nowhere, never in the task's worktree.
NO_WORKTREE_SCOPES = ("sandbox", "none")


def needs_check(role: RoleDefinition | None) -> bool:
    """Whether a role's steps are checked: it declares a scope narrower than ``all``."""

    return role is not None and role.write_scope is not None and role.write_scope != "all"


def branch_head(repo_path: str, branch: str | None) -> str | None:
    """The head of the task's branch, or ``None`` when it has none yet."""

    if not branch or not branch_exists(repo_path, branch):
        return None
    return head_sha(repo_path, f"refs/heads/{branch}")


def check_write_scope(
    repo_path: str,
    *,
    role: RoleDefinition,
    step: str,
    branch: str,
    default_branch: str,
    before: str | None,
    worktree_path: str | None = None,
    dirty_before: Mapping[str, str] | None = None,
    exempt: Collection[str] = (),
) -> WriteScopeViolation | None:
    """What the step did outside ``role``'s write scope, if anything.

    ``before`` is the branch head when the step began (kept on the task until
    the check has run, so a step that was cut off is checked when it resumes).
    Three things are checked: that the branch still holds ``before`` (a reset,
    an amend or a rebase rewrote it, and its commits cannot be told), the
    paths the step's own commits changed (a merge counts only what it changed
    itself), and the paths the step left uncommitted in the task's worktree:
    the ones missing from ``dirty_before`` (the uncommitted files, with their
    content hashes, the worktree held when the step began) or changed since,
    so a file another step left, or one accepted by an unblock, is not this
    step's. A role that never works in the worktree (``run_scope`` ``sandbox``
    or ``none``) has no uncommitted files to check. Raises ``GitError`` when
    git cannot say. ``exempt`` are paths the scope does not
    judge, committed or not: the task's frozen files, whose change is
    ``frozen_touched`` instead (ADR-0041 section 3).
    """

    scope = role.write_scope
    if scope is None or scope == "all":
        return None
    after = branch_head(repo_path, branch)
    base_payload: dict[str, object] = {
        "step": step,
        "role": role.id,
        "write_scope": scope if isinstance(scope, str) else list(scope),
        "branch": branch,
        "from_sha": before,
        "to_sha": after,
    }
    prefix = f"Step {step!r} ran role {role.id!r}, whose write scope is {write_scope_text(scope)!r}"
    unblock = (
        "Unblocking the task accepts them and starts the workflow over; files left "
        "uncommitted are then not blamed on a later step, so commit or remove them "
        "if they should not stay."
    )

    if before is not None and after != before and (
        after is None
        # A start head git no longer knows (a reset, then a garbage collection)
        # is no ancestor of anything: history was rewritten, not a git error.
        or not commit_exists(repo_path, before)
        or not is_ancestor(repo_path, before, after)
    ):
        now = after[:12] if after else "none"
        reason = (
            f"{prefix}, and the step rewrote the branch's history: the branch {branch!r} "
            f"was at {before[:12]} when the step began and is at {now} now, which does not "
            "contain it (a reset, an amend or a rebase). Which commits the step made cannot "
            "be told, so none was checked. Look at the branch; unblocking the task accepts "
            "its state and starts the workflow over."
        )
        return WriteScopeViolation(
            reason=reason,
            payload={**base_payload, "kind": "history", "paths": [], "path_count": 0, "detail": reason},
        )

    skipped = set(exempt)
    committed: list[str] = []
    if after is not None and after != before:
        committed = paths_outside_scope(
            scope,
            [
                path
                for path in own_commit_paths(
                    repo_path, before=before, after=after, default_branch=default_branch
                )
                if path not in skipped
            ],
        )
    loose: list[str] = []
    nested: list[str] = []
    if worktree_path and role.run_scope not in NO_WORKTREE_SCOPES and dirty_before is not None:
        # No snapshot of the start (a start noted before snapshots, or while the
        # role was unscoped) cannot tell which loose files are the step's: none
        # is blamed on it; the next start takes one (``_note_step_start``).
        earlier = dirty_before
        now = uncommitted_snapshot(worktree_path)
        loose = paths_outside_scope(
            scope,
            [
                path
                for path, digest in now.items()
                if earlier.get(path) != digest
                and path not in skipped
                # A start noted before nested repositories carried a digest
                # cannot tell whether the step changed one: not blamed.
                and not (earlier.get(path) == NESTED_REPOSITORY and is_nested_repository(digest))
            ],
        )
    if not committed and not loose:
        return None
    if loose:
        nested = [path for path in loose if is_nested_repository(now.get(path))]

    everything = committed + [p for p in loose if p not in committed]
    parts: list[str] = []
    if committed:
        parts.append(f"its commits changed {len(committed)} path(s) outside it: {_shown(committed)}")
    if loose:
        parts.append(f"it left {len(loose)} uncommitted path(s) outside it: {_shown(loose)}")
    if nested:
        parts.append(
            f"{_shown(nested)} is a submodule or nested repository, which is named and not "
            "checked: its content cannot be read"
        )
    reason = (
        f"{prefix}, and {' and '.join(parts)}. Look at branch {branch!r} and its worktree. "
        f"{unblock.replace('accepts them', 'accepts those commits and files')}"
    )
    return WriteScopeViolation(
        reason=reason,
        payload={
            **base_payload,
            "kind": "paths",
            "paths": everything[:PAYLOAD_PATHS],
            "path_count": len(everything),
            "committed_paths": committed[:PAYLOAD_PATHS],
            "committed_count": len(committed),
            "uncommitted_paths": loose[:PAYLOAD_PATHS],
            "uncommitted_count": len(loose),
            "detail": reason,
        },
    )


def _shown(paths: list[str]) -> str:
    shown = ", ".join(paths[:REASON_PATHS])
    more = f" and {len(paths) - REASON_PATHS} more" if len(paths) > REASON_PATHS else ""
    return f"{shown}{more}"


__all__ = ["NO_WORKTREE_SCOPES", "PAYLOAD_PATHS", "WriteScopeViolation", "branch_head", "check_write_scope", "needs_check"]
