"""Who may make a change: the table of ADR-0050 section 2, in one place.

A person is a project's owner or its member, or an administrator of the
server, who is an owner everywhere. ``REQUIRED`` names, for every operation
of ``Mutations``, what the person making it must be; ``guarded`` checks it
before the operation runs, so the dashboard, the CLI and the manager's
proposals are held to the same table. A test holds that no operation is
missing from it (``tests/test_project_members.py``).

A change made with no person is made by the server itself: the engine, a
policy, another system's token, or a command at the server's own terminal
until the CLI signs in (ADR-0050 section 5). Nothing is checked for those.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Iterable
from typing import Any, TypeVar

from ..domain.errors import ForemanError
from ..domain.models import Project
from ..domain.people import Person
from ..store import ForemanStore

#: Anyone signed in.
ANYONE = "anyone"
#: An owner or a member of the project, or an administrator.
MEMBER = "member"
#: An owner of the project, or an administrator.
OWNER = "owner"
#: An administrator of the server.
ADMINISTRATOR = "administrator"

_RANK = {None: 0, MEMBER: 1, OWNER: 2, ADMINISTRATOR: 3}


class NotAllowed(ForemanError):
    """The person may not make this change (ADR-0050 section 2). The message says who may."""


#: What the person making each operation of ``Mutations`` must be.
REQUIRED: dict[str, str] = {
    # Anyone signed in creates a project, and owns it.
    "register_project": ANYONE,
    # Settings: the repository, the workflow, policy.
    "reregister_project": OWNER,
    "change_project": OWNER,
    # A project's people.
    "add_member": OWNER,
    "set_member_role": OWNER,
    "remove_member": OWNER,
    # The manager put in charge (ADR manager-in-charge).
    "give_mandate": OWNER,
    "change_mandate": OWNER,
    "end_mandate": OWNER,
    # Tasks.
    "accept_task": MEMBER,
    "block_task": MEMBER,
    "settle_requested_block": MEMBER,
    "unblock_task": MEMBER,
    "set_block_scope": MEMBER,
    "accept_frozen": MEMBER,
    "cancel_task": MEMBER,
    "complete_task": MEMBER,
    "reopen_task": MEMBER,
    "delete_task": MEMBER,
    "edit_task": MEMBER,
    "reorder_task": MEMBER,
    "restamp_document": MEMBER,
    "record_guidance": MEMBER,
    "add_task": MEMBER,
    # A member gives up their own task; naming a person is an owner's, asked
    # for inside ``set_responsible``.
    "set_responsible": MEMBER,
    "record_merge_of_done_task": MEMBER,
    "correct_merge": MEMBER,
    "answer_question": MEMBER,
    # Gates. Approving a merge asks for more inside ``decide_gate``.
    "authorize_gate_decision": MEMBER,
    "decide_gate": MEMBER,
    "send_back": MEMBER,
    # A person's override (ADR-0053 decision 2): a move of a task to a step,
    # a merge waiver, revoking one. Each asks for more inside: the task's
    # responsible person or an owner, as approving its merge does.
    "move_task_to_step": MEMBER,
    "waive_merge": MEMBER,
    "revoke_waiver": ANYONE,
    "raise_decision_gate": MEMBER,
    "resolve_decision_gate": MEMBER,
    # The backlog and sprints.
    "file_task": MEMBER,
    "decline_task": MEMBER,
    "plan_tasks": MEMBER,
    "unplan_task": MEMBER,
    "transition_sprint": MEMBER,
    # The other answer at a sprint's gate: as completing it.
    "send_back_sprint": MEMBER,
    "create_sprint": MEMBER,
    "edit_sprint": MEMBER,
    "move_sprint": MEMBER,
    "delete_sprint": MEMBER,
    # Pause, Stop, Resume and Block of a task or a sprint.
    "pause_task": MEMBER,
    "resume_task": MEMBER,
    "pause_sprint": MEMBER,
    "resume_sprint": MEMBER,
    "block_sprint": MEMBER,
    "unblock_sprint": MEMBER,
    "join_sprint_pause": MEMBER,
    # The same over every project of the server.
    "pause_all": ADMINISTRATOR,
    "resume_all": ADMINISTRATOR,
    "block_all": ADMINISTRATOR,
    "unblock_all": ADMINISTRATOR,
    # Findings.
    "report_finding": MEMBER,
    "file_task_by_signal": MEMBER,
    "collect_review_findings": MEMBER,
    "record_review_collection_failed": MEMBER,
    "correct_severity": MEMBER,
    "accept_findings": MEMBER,
    "mark_duplicate": MEMBER,
    "decline_finding": MEMBER,
    "undo_finding_decision": MEMBER,
    "set_escape": MEMBER,
    "record_check_added": MEMBER,
    "clear_check_added": MEMBER,
    # Notes (ADR-0053 decision 7). A person who keeps a note for other
    # projects must be of each too (or an administrator for all), asked for
    # inside ``add_note`` and ``keep_note``.
    "add_note": MEMBER,
    "write_note_by_signal": MEMBER,
    "report_note_wrong": MEMBER,
    "keep_note": MEMBER,
    "discard_note": MEMBER,
    "fix_note": MEMBER,
    "end_notes_for_closed_task": MEMBER,
    # CI of the default branch (ADR ci-on-the-default-branch).
    "put_ci_aside": MEMBER,
}

_WHO = {
    OWNER: "an owner of the project or an administrator",
    ADMINISTRATOR: "an administrator",
}

#: What a refusal calls the operations a member may not make.
_TO = {
    "reregister_project": "register the project again",
    "change_project": "change the project's settings",
    "add_member": "add a person to the project",
    "set_member_role": "change a person's role in the project",
    "remove_member": "remove a person from the project",
    "give_mandate": "put the manager in charge",
    "change_mandate": "change what the manager is in charge of",
    "end_mandate": "end the manager's being in charge",
    "pause_all": "pause or stop every project",
    "resume_all": "resume every project",
    "block_all": "block every project",
    "unblock_all": "unblock every project",
}


def role_in(store: ForemanStore, person: Person, project_id: str) -> str | None:
    """What ``person`` is in a project: ``administrator``, ``owner``, ``member`` or nothing."""

    if person.is_administrator:
        return ADMINISTRATOR
    member = store.get_project_member(project_id, person.id)
    return member.role if member is not None else None


def person_of_project(
    store: ForemanStore, person_id: str | None, project_id: str
) -> Person | None:
    """The person, if they can sign in and are in the project; else nothing.

    Who a task's responsible person may be (ADR-0050 section 3).
    """

    if not person_id:
        return None
    person = store.get_person(person_id)
    if person is None or person.is_disabled:
        return None
    return person if role_in(store, person, project_id) is not None else None


def allows(role: str | None, need: str) -> bool:
    """Whether a person who is ``role`` in a project may do what asks for ``need``."""

    return need == ANYONE or _RANK[role] >= _RANK[need]


def require(
    store: ForemanStore,
    person: Person | None,
    project_id: str | None,
    need: str,
    *,
    to: str = "do this",
) -> None:
    """Refuse unless ``person`` is at least ``need`` in the project.

    ``project_id`` is ``None`` for what belongs to no project (``ANYONE``
    and ``ADMINISTRATOR``). Nothing is checked when no person acts.
    """

    if person is None or need == ANYONE:
        return
    if need == ADMINISTRATOR or project_id is None:
        role = ADMINISTRATOR if person.is_administrator else None
        need = ADMINISTRATOR
    else:
        role = role_in(store, person, project_id)
    if allows(role, need):
        return
    if need == MEMBER or (need == OWNER and role is None):
        raise NotAllowed("You are not a person of this project.")
    raise NotAllowed(f"Only {_WHO[need]} can {to}.")


def _project_ids(subject: Any) -> Iterable[str]:
    """The projects an operation's first argument belongs to."""

    if isinstance(subject, Project):
        return (subject.id,)
    project_id = getattr(subject, "project_id", None)
    if isinstance(project_id, str):
        return (project_id,)
    if isinstance(subject, (list, tuple)):
        return tuple(dict.fromkeys(pid for item in subject for pid in _project_ids(item)))
    raise TypeError(f"No project can be read from {type(subject).__name__}.")


_C = TypeVar("_C", bound=type)


def _guard(cls: type, name: str, need: str) -> Callable[..., Any]:
    operation = getattr(cls, name)
    first = next(iter(list(inspect.signature(operation).parameters)[1:]), None)
    to = _TO.get(name, "do this")

    @functools.wraps(operation)
    def checked(self: Any, *args: Any, **kwargs: Any) -> Any:
        person = self.person
        if person is not None and need != ANYONE:
            if need == ADMINISTRATOR:
                require(self.store, person, None, need, to=to)
            else:
                subject = args[0] if args else kwargs[first]
                for project_id in _project_ids(subject):
                    self._require(project_id, need, to=to)
        # Found again on each call, so the part that defines the operation
        # stays the one place it is written (and replaced, in a test).
        return getattr(super(cls, self), name)(*args, **kwargs)

    return checked


def guarded(cls: _C) -> _C:
    """Check ``REQUIRED`` before every operation of ``cls``."""

    for name, need in REQUIRED.items():
        setattr(cls, name, _guard(cls, name, need))
    return cls
