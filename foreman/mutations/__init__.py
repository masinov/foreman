"""Changes a person makes to projects, sprints and tasks, in one place.

The CLI and the dashboard both let a person accept, edit, block, unblock,
cancel and delete tasks, write guidance and decide gates, create, edit and
move sprints through their lifecycle, and file, decline, plan and unplan
backlog work (ADR-0021). Confirming a manager's proposal (ADR-0022) applies
the same operations. They used to
carry their own copies of the rules, which had drifted apart, and only some
dashboard actions left a trace. ``Mutations`` is the single implementation:
it checks the change is allowed, refuses what a running engine is in the
middle of, writes it, and records an audit event saying who did it and from
where.

Surfaces translate ``MutationError`` into their own error type and decide
how to present the result. Nothing here prints or knows about HTTP.

The rules are kept in a part per area, like the store's: ``projects``,
``tasks``, ``merges`` (a merge a person made, recorded as the task's),
``gates`` (a gate decision), ``moves`` (a person's move of a task to a
step, and a merge waiver, both overrides; ADR-0053), ``questions`` (an
answer to an agent's question), ``backlog``,
``sprints``, ``decision_gates``, ``holds`` (Pause, Stop, Resume, Block;
ADR-0043) and ``findings`` (reporting a finding and a person's decisions on
it; ADR-0045), ``members`` (a project's owners and members), ``mandates``
(the manager put in charge; ADR manager-in-charge) and ``ci`` (a failure of CI
put aside; ADR ci-on-the-default-branch), over ``base``
(who acts, the audit event) and ``authority`` (who may make each change;
ADR-0050 section 2). No surface writes a project, sprint or task row itself; a test
holds that (``tests/test_layers.py``). ``Mutations`` puts them together; every part may call the
others' operations through it, as ``send_back`` unblocks a task.
"""

from __future__ import annotations

from .authority import NotAllowed, guarded
from .backlog import BacklogMutations
from .base import THE_FILER, MutationError
from .ci import CiMutations
from .decision_gates import DecisionGateMutations
from .findings import FindingMutations
from .gates import GateMutations
from .holds import HoldMutations
from .mandates import MandateMutations
from .members import MemberMutations
from .merges import MergeMutations
from .moves import MoveMutations
from .notes import NoteMutations
from .projects import ProjectMutations
from .questions import QuestionMutations
from .sprints import SprintMutations
from .tasks import TaskMutations

__all__ = ["THE_FILER", "MutationError", "Mutations", "NotAllowed"]


@guarded
class Mutations(
    ProjectMutations,
    MemberMutations,
    MandateMutations,
    TaskMutations,
    MergeMutations,
    GateMutations,
    MoveMutations,
    QuestionMutations,
    BacklogMutations,
    SprintMutations,
    DecisionGateMutations,
    HoldMutations,
    FindingMutations,
    NoteMutations,
    CiMutations,
):
    """Operator changes to the tasks and sprints of one store.

    ``via`` names the surface (``"cli"``, ``"dashboard"``, ``"api"``,
    ``"engine"``) and ``actor`` who acted, when known; both are recorded on
    every audit event. ``role`` is the role recorded on the event and on the
    run it hangs from: ``"human"`` for a person, ``"api"`` for another
    system, an agent's role for work an agent files.

    ``proposal_id`` is set while a confirmed proposal is applied (ADR-0022):
    every audit event names it, and edits and gate decisions, which are
    otherwise recorded elsewhere or not at all, get an event of their own.

    ``defer_side_effects`` keeps work outside the database (removing a
    cancelled task's worktree) out of the write: it is queued on
    ``deferred`` for the caller to run once the transaction has committed,
    or to drop.

    ``dry_run`` is set while a proposal is checked, in a transaction that is
    always rolled back: a task's hold is looked at and not taken.
    """
