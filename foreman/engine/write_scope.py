"""The check of a step's commits against its role's write scope (ADR-0041 section 5).

A role may declare what it may change on the task's branch. After a step that
ran on the branch, the paths the step's own commits changed are listed and
the ones outside the scope blocks the task, as the branch-leak check does.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from ..definitions.roles import RoleDefinition, paths_outside_scope, write_scope_text
from ..repo.git import branch_exists, head_sha, own_commit_paths

#: How many offending paths the reason names; the event lists them all.
REASON_PATHS = 10


@dataclass(frozen=True, slots=True)
class WriteScopeViolation:
    """A step that changed paths its role may not."""

    reason: str
    payload: dict[str, object]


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
    exempt: Collection[str] = (),
) -> WriteScopeViolation | None:
    """What the step's own commits changed outside ``role``'s write scope, if anything.

    ``before`` is the branch head when the step began. ``exempt`` are paths
    the scope does not judge: the task's frozen files, whose change is
    ``frozen_touched`` instead (ADR-0041 section 3). Raises ``GitError`` when
    git cannot list the commits' paths.
    """

    scope = role.write_scope
    if scope is None or scope == "all":
        return None
    after = branch_head(repo_path, branch)
    if after is None or after == before:
        return None
    changed = own_commit_paths(
        repo_path, before=before, after=after, default_branch=default_branch
    )
    skipped = set(exempt)
    outside = paths_outside_scope(scope, [path for path in changed if path not in skipped])
    if not outside:
        return None
    shown = ", ".join(outside[:REASON_PATHS])
    more = f" and {len(outside) - REASON_PATHS} more" if len(outside) > REASON_PATHS else ""
    reason = (
        f"Step {step!r} ran role {role.id!r}, whose write scope is "
        f"{write_scope_text(scope)!r}, and its commits changed {len(outside)} path(s) "
        f"outside it: {shown}{more}. Look at the commits on branch {branch!r}; "
        "unblock the task to carry on."
    )
    return WriteScopeViolation(
        reason=reason,
        payload={
            "step": step,
            "role": role.id,
            "write_scope": scope if isinstance(scope, str) else list(scope),
            "branch": branch,
            "from_sha": before,
            "to_sha": after,
            "paths": outside,
            "detail": reason,
        },
    )


__all__ = ["WriteScopeViolation", "branch_head", "check_write_scope", "needs_check"]
