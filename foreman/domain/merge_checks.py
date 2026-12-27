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
new one. That is the rule merge waivers had. A pass-over of
``CRITERIA_CHANGED`` is also of the criteria the task had when it was given.

``MERGE_STEP`` is not a check of the guard: it is what a move records when it
puts a task past the merge of its workflow (``WorkflowDefinition.merges_left_out``
reads that from the workflow's graph, whatever the target step is called).
The task is then not merged by Foreman, and its end says so.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: The guard's checks, in the order it reads them, each with what passing it
#: over lets through, and nothing more: a check passed over by its name lets
#: the merge past that check alone, and every other check is still read
#: (``refused_checks`` in ``engine/builtins/completion.py``). The manual's
#: table (``docs/MANUAL.md``, "Moving a task") and ``foreman task move
#: --help`` say the same words; ``tests/test_task_move.py`` compares them.
#:
#: The proof (ADR-0018: the tests passed on the branch's head, and an
#: approving code review of the head covers the criteria) is three checks,
#: so that each part of it a person passes over is named in the ledger: the
#: criteria missing, the tests not run, and the rest (``PROOF_CHECKS``).
MERGE_CHECKS: dict[str, str] = {
    "frozen_files_touched": (
        "files an earlier step froze, changed after the freeze (for every kind of task, "
        "whatever the completion guard's setting)"
    ),
    "tests_not_required": (
        "a workflow whose merge step does not require passed tests, for every kind of task; "
        "the tests are read all the same, and refuse by their own name"
    ),
    "no_code_delta": "a feature, fix or refactor task whose branch has no file changes",
    "docs_only_impl_task": (
        "a feature, fix or refactor task whose change is only documentation or tests"
    ),
    "missing_acceptance_criteria": (
        "a feature, fix or refactor task with no acceptance criteria, and nothing else "
        "of its proof"
    ),
    "tests_not_run": (
        "a feature, fix or refactor task whose tests have not run at all; not tests that "
        "failed, nor tests that ran on an older commit or with uncommitted changes"
    ),
    "proof": (
        "the rest of the proof: tests that failed, or ran on an older commit than the "
        "branch's head or with uncommitted changes, a code review's approval of an older commit, acceptance criteria "
        "no approving review covers yet; not missing criteria, criteria changed after an approval, "
        "nor tests that never ran"
    ),
    "code_review": "a code review whose outcome is not an approval, or no code review",
    "security_review": (
        "a security review the task's workflow declares whose outcome is not an approval, "
        "or none"
    ),
    "criteria_changed": (
        "a code or security review's approval of other acceptance criteria than the task has now; "
        "only for the criteria as they are when it is passed over"
    ),
    "merge_approved": (
        "a merge approval the task's workflow requires that neither a person nor policy gave "
        "for the commit"
    ),
}

#: The checks the proof is read as, in the guard's order: each part of it
#: that has a name of its own, and ``proof``, what is left.
PROOF_CHECKS: tuple[str, ...] = ("missing_acceptance_criteria", "tests_not_run", "proof")

#: The checks a merge waiver (``foreman waive-merge --type``) may name: the
#: kinds of waiver there were before a waiver was a move.
WAIVER_CHECKS: frozenset[str] = frozenset(
    {"frozen_files_touched", "no_code_delta", "docs_only_impl_task", "missing_acceptance_criteria"}
)

#: What a move records when it ends a task past its workflow's merge.
MERGE_STEP = "merge"

#: The check that an approval judged the criteria the task has now. Passed
#: over, it also records those criteria (``PassOver.criteria``).
CRITERIA_CHANGED = "criteria_changed"


class PassOverError(ValueError):
    """A check named that the guard does not have."""


def check_names_text() -> str:
    """The names and what passing each over lets through, one per line, for a command's help."""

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
    #: For ``CRITERIA_CHANGED``: the digest of the task's criteria it was given
    #: for. A later change of them is not covered.
    criteria: str | None = None
    transition_id: str | None = None
    actor: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """What the transition records for it."""

        recorded: dict[str, Any] = {"check": self.check}
        for key in ("branch", "commit", "base", "expires_at", "step", "criteria"):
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
            criteria=text("criteria"),
            transition_id=transition_id,
            actor=actor,
        )


def merge_passed_over(moves: Sequence[Any], revoked: Collection[str] = ()) -> PassOver | None:
    """The pass-over of the merge that holds for the task's way through its workflow now, or ``None``.

    ``moves`` is the task's ledger in its order (``Transition`` rows), and
    ``revoked`` the ids of overrides whose pass-overs were revoked. The
    latest override that passed over ``MERGE_STEP`` holds until the task is
    moved into that merge step again (sent back, its merge then runs) or
    the pass-over is revoked. The task's end then says it was not merged
    (``engine/builtins/done.py``).
    """

    ordered = list(moves)
    for index in range(len(ordered) - 1, -1, -1):
        move = ordered[index]
        if move.made_by != "override" or move.id in revoked:
            continue
        for entry in move.passed_over or ():
            if entry.get("check") != MERGE_STEP:
                continue
            step = entry.get("step")
            if any(later.to_step == step for later in ordered[index + 1 :]):
                return None
            return PassOver.from_mapping(entry, transition_id=move.id, actor=move.actor)
    return None
