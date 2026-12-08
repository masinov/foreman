"""The merge's checks by name, and a person passing over one (ADR-0053 decision 2).

The completion guard (``engine/builtins/completion.py``) refuses a merge for
one of the reasons below, in this order. Each has a name, and a person passes
over a check only by that name: in ``foreman task move --pass-over``, or as a
merge waiver (``foreman waive-merge --type``), which is the same thing, a
person's override recorded in the ledger of moves (``domain/transitions.py``).

A pass-over is recorded with the commit it was given at: the task branch's
head and the default branch's head, and the branch's name. It holds for that
commit, and for a later one whose own diff against the default branch is the
same (the default branch moved and was merged in, or rebased under it), until
it is revoked (``foreman revoke-waiver``) or, for a waiver given before the
ledger with an end, until then. A change to the branch's own content needs a
new one. That is the rule merge waivers had.

``MERGE_STEP`` is not a check of the guard: it is what a move records when it
ends a task past the merge of a workflow that has one (the task is closed by
hand, its work not merged by Foreman).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: The guard's checks, in the order it reads them, each with what it means.
MERGE_CHECKS: dict[str, str] = {
    "frozen_files_touched": (
        "a file an earlier step froze was changed after the freeze "
        "(for every kind of task, whatever the completion guard's setting)"
    ),
    "no_code_delta": "the task branch has no file changes (feature, fix and refactor tasks)",
    "docs_only_impl_task": (
        "only documentation or tests changed, for a feature, fix or refactor task"
    ),
    "missing_acceptance_criteria": (
        "the task has no acceptance criteria, and that is the only thing its proof lacks"
    ),
    "proof": (
        "the proof is not passed on the branch's head: the tests failed or have not run "
        "on it, or no code review approved it"
    ),
    "code_review": "the code review's outcome is not an approval",
    "security_review": (
        "the workflow declares a security review and its outcome is not an approval"
    ),
}

#: The checks a merge waiver (``foreman waive-merge --type``) may name: the
#: kinds of waiver there were before a waiver was a move.
WAIVER_CHECKS: frozenset[str] = frozenset(
    {"frozen_files_touched", "no_code_delta", "docs_only_impl_task", "missing_acceptance_criteria"}
)

#: What a move records when it ends a task past its workflow's merge.
MERGE_STEP = "merge"


class PassOverError(ValueError):
    """A check named that the guard does not have."""


def check_names_text() -> str:
    """The names and what each means, one per line, for a command's help."""

    return "\n".join(f"  {name}: {meaning}" for name, meaning in MERGE_CHECKS.items())


def known_check(name: str) -> str:
    """``name`` when it is one of the guard's checks; refused otherwise."""

    clean = (name or "").strip()
    if clean not in MERGE_CHECKS:
        raise PassOverError(
            f"{clean!r} is not a check of the merge. The checks are: {', '.join(MERGE_CHECKS)}."
        )
    return clean


@dataclass(frozen=True, slots=True)
class PassOver:
    """One check a person passed over, at the commit they passed it over at.

    ``transition_id`` is the move that recorded it; ``actor`` the person.
    """

    check: str
    branch: str | None = None
    commit: str | None = None
    base: str | None = None
    #: An end a waiver given before the ledger may have had; none is given now.
    expires_at: str | None = None
    #: For ``MERGE_STEP``: the merge step's id.
    step: str | None = None
    transition_id: str | None = None
    actor: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """What the transition records for it."""

        recorded: dict[str, Any] = {"check": self.check}
        for key in ("branch", "commit", "base", "expires_at", "step"):
            value = getattr(self, key)
            if value is not None:
                recorded[key] = value
        return recorded

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any],
        *,
        transition_id: str | None = None,
        actor: str | None = None,
    ) -> "PassOver":
        def text(key: str) -> str | None:
            value = data.get(key)
            return None if value in (None, "") else str(value)

        return cls(
            check=str(data.get("check") or ""),
            branch=text("branch"),
            commit=text("commit"),
            base=text("base"),
            expires_at=text("expires_at"),
            step=text("step"),
            transition_id=transition_id,
            actor=actor,
        )
