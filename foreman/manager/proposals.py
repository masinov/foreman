"""Changes the manager proposes, and a person confirms or a mandate lets through (ADR-0022).

A proposal is an ordered list of operations from a fixed vocabulary, each of
which is one operation of the mutation service (``foreman.mutations.base``), with
a one-paragraph reason. Nothing in it happens until a person confirms it.

- ``Proposals.create`` checks the shape of every operation, that every task
  and sprint it names exists in the project, and then applies the operations
  in order inside a transaction that is always rolled back: a dry run, so an
  operation that depends on an earlier one (accept, then plan) is judged on
  the state the earlier one leaves. A refusal is reported with the
  operation's position and the reason, and nothing is stored.
- ``Proposals.confirm`` applies them again, in order, in one transaction,
  with the confirming person as the actor. If one is refused the transaction
  is rolled back, nothing is applied, and the proposal is marked ``failed``
  saying which operation and why.
- ``Proposals.decline`` records who declined it.
- ``Proposals.settle`` is what happens to the manager's own proposal while a
  person has put it in charge (ADR manager-in-charge): one whose operations
  are all the manager's to decide (``foreman.manager.alone``) is applied at
  once, as the manager's, in the transaction that reads the mandate. Any
  other waits for a person, whole, and says which operation made it wait.

What an operation is about is kept on it when it is made, so that a person
confirms what the manager saw: the version at a gate (``approve_gate``), the
question an agent asked (``answer_question``). A finding decided after the
proposal was made refuses the confirmation too.

Surfaces translate ``ProposalError`` into their own error type. Nothing here
prints or knows about HTTP.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from ..history.routes import resolve_route
from ..definitions.gate_steps import HUMAN_GATE_ROLE
from ..definitions.task_workflow import task_workflow
from ..domain.actors import person_actor, person_id_of
from ..domain.errors import ForemanError
from ..domain.findings import Finding, is_finding_key, parse_time
from ..domain.mandates import MANAGER_ACTOR, MANAGER_ROLE, Mandate, MandateDecision, decided_under
from ..domain.models import PROPOSAL_STATES, Project, Proposal
from ..domain.people import Person
from ..domain.rests_on import DocumentRef, RestsOnError, parse_documents
from ..mutations import MutationError, Mutations
from ..mutations.findings import fix_title
from ..mutations.gates import gate_version_now
from ..mutations.mandates import end_if_over, giver_of, why_over
from ..mutations.questions import pending_question
from ..repo.rests_on import name_documents
from ..store import ForemanStore
from .alone import Case, said

#: Default page size for a project's proposals.
PROPOSAL_PAGE_LIMIT = 25

#: Set by the runner of a manager turn (``foreman.manager.agent``): the project
#: the session belongs to, and the conversation turn it is answering.
MANAGER_SESSION_ENV = "FOREMAN_MANAGER_SESSION"
MANAGER_TURN_ENV = "FOREMAN_MANAGER_TURN"
#: The same said to the server, with every request a terminal marked as a
#: project's manager session makes: it may then read, and propose for that
#: project, and nothing else.
MANAGER_SESSION_HEADER = "X-Foreman-Manager-Session"

#: Who a proposal made inside a manager session is from.
MANAGER = "manager"

#: What an agent's question is about, as an answer to it must say
#: (``answer_question``'s ``about``), and how a person reads it.
QUESTION_IS_ABOUT: dict[str, str] = {
    "work": "how the work is done",
    "product": "what the product does",
}


class ProposalError(ForemanError):
    """A proposal, or one of its operations, was refused. The message says why."""

    def __init__(self, message: str, *, index: int | None = None, kind: str | None = None) -> None:
        super().__init__(message)
        self.index = index
        self.kind = kind


class _WaitsForAPerson(Exception):
    """An operation the manager does not decide alone: nothing of the proposal is applied."""

    def __init__(self, index: int, kind: str, why: str) -> None:
        super().__init__(why)
        self.index = index
        self.kind = kind
        self.why = why


class ProposalNotFound(ProposalError):
    """No proposal, project, task, sprint or finding by that id."""


@dataclass(frozen=True)
class _Field:
    name: str
    type: str  # "id", "text", "words", "int", "bool", "ids", "id_list", "documents", "new_sprint", "choice"
    required: bool = False
    #: The values of a "choice", and what each means.
    choices: Mapping[str, str] | None = None

    def expects(self) -> str:
        """The values of a "choice", in words; empty for any other type."""

        return " or ".join(f"{value!r} ({words})" for value, words in (self.choices or {}).items())


@dataclass(frozen=True)
class OperationKind:
    """One kind of operation: its fields, and how a person says it."""

    kind: str
    words: str
    fields: tuple[_Field, ...]
    #: At least one of these optional fields must be given.
    one_of: tuple[str, ...] = ()
    #: Exactly one of these must be given.
    exactly_one: tuple[str, ...] = ()


def _req(name: str, type_: str) -> _Field:
    return _Field(name, type_, True)


def _opt(name: str, type_: str) -> _Field:
    return _Field(name, type_, False)


_TASK_EDITS = (
    _opt("title", "words"),
    _opt("task_type", "words"),
    _opt("description", "text"),
    _opt("acceptance_criteria", "text"),
    _opt("rests_on", "documents"),
    _opt("priority", "int"),
    _opt("depends_on_task_ids", "id_list"),
)

#: The vocabulary, in the order the ADR lists it.
OPERATION_KINDS: dict[str, OperationKind] = {
    spec.kind: spec
    for spec in (
        OperationKind(
            "create_sprint",
            "create a sprint",
            # ``ref``: a name later operations of the same proposal use for
            # this sprint, which has no id until the proposal is confirmed.
            (_req("title", "words"), _opt("goal", "text"), _opt("ref", "words")),
        ),
        OperationKind(
            "edit_sprint",
            "edit a sprint",
            (_req("sprint_id", "id"), _opt("title", "words"), _opt("goal", "text")),
            one_of=("title", "goal"),
        ),
        OperationKind("activate_sprint", "activate a sprint", (_req("sprint_id", "id"),)),
        OperationKind("finish_sprint", "finish a sprint", (_req("sprint_id", "id"),)),
        OperationKind(
            "file_task",
            "file a task in the backlog",
            (
                _req("title", "words"),
                _opt("task_type", "words"),
                _opt("description", "text"),
                _opt("acceptance_criteria", "text"),
                _opt("rests_on", "documents"),
                _opt("priority", "int"),
                _opt("accept", "bool"),
                _opt("ref", "words"),
            ),
        ),
        OperationKind(
            "add_task",
            "add a task to a sprint",
            (
                _req("sprint_id", "id"),
                _req("title", "words"),
                _opt("task_type", "words"),
                _opt("description", "text"),
                _opt("acceptance_criteria", "text"),
                _opt("rests_on", "documents"),
                _opt("priority", "int"),
                # A name other operations of the same proposal use for this
                # task, which has no id until the proposal is confirmed.
                _opt("ref", "words"),
                # Each a ``ref`` of an earlier add_task here, or a task id.
                _opt("waits_for", "id_list"),
            ),
        ),
        OperationKind("accept_task", "accept filed work", (_req("task_id", "id"),)),
        OperationKind("decline_task", "decline filed work", (_req("task_id", "id"), _opt("reason", "text"))),
        OperationKind(
            "plan_tasks",
            "plan tasks into a sprint",
            (_req("task_ids", "ids"), _opt("sprint_id", "id"), _opt("new_sprint", "new_sprint")),
            exactly_one=("sprint_id", "new_sprint"),
        ),
        OperationKind("unplan_task", "move a task back to the backlog", (_req("task_id", "id"),)),
        OperationKind(
            "edit_task",
            "edit a task",
            (_req("task_id", "id"), *_TASK_EDITS),
            one_of=tuple(field.name for field in _TASK_EDITS),
        ),
        OperationKind("block_task", "block a task", (_req("task_id", "id"), _req("reason", "words"))),
        OperationKind("unblock_task", "unblock a task", (_req("task_id", "id"),)),
        OperationKind("cancel_task", "cancel a task", (_req("task_id", "id"),)),
        OperationKind(
            "complete_task",
            "mark a task done by hand",
            (_req("task_id", "id"), _req("reason", "words")),
        ),
        OperationKind("reopen_task", "reopen a closed task", (_req("task_id", "id"),)),
        OperationKind(
            "send_back", "send a task back with guidance", (_req("task_id", "id"), _req("guidance", "words"))
        ),
        OperationKind(
            "approve_gate",
            "approve a waiting gate",
            # The version at the gate when it was proposed (the branch's head,
            # or the plan's fingerprint); Foreman fills it in. Confirming is
            # refused when the gate has moved on since.
            (_req("task_id", "id"), _opt("version", "text")),
        ),
        OperationKind(
            "answer_question",
            "answer an agent's question",
            (
                _req("task_id", "id"),
                # Stated by whoever proposes the answer: Foreman cannot judge it.
                _Field("about", "choice", True, QUESTION_IS_ABOUT),
                _opt("option", "int"),
                _opt("text", "text"),
                # The run that asked the question the task waited on when this
                # was proposed; Foreman fills it in. Confirming is refused when
                # that question was answered or another was asked since.
                _opt("question_run_id", "id"),
            ),
        ),
        # Findings are named by key (``FOR-F12``) or id; kept by id.
        OperationKind(
            "accept_findings",
            "accept findings",
            # ``title``: the new task's; Foreman fills in the one it would have.
            (_req("finding_ids", "ids"), _opt("title", "words")),
        ),
        OperationKind(
            "decline_findings",
            "decline findings",
            (_req("finding_ids", "ids"), _req("reason", "words")),
        ),
    )
}


def manager_session() -> str | None:
    """The project of the manager session this process runs in, or None."""

    return (os.environ.get(MANAGER_SESSION_ENV) or "").strip() or None


def manager_turn() -> str | None:
    """The manager turn this process runs in, or None."""

    return (os.environ.get(MANAGER_TURN_ENV) or "").strip() or None


# ── shape ────────────────────────────────────────────────────────────────


def _label(index: int, kind: str | None) -> str:
    spec = OPERATION_KINDS.get(kind or "")
    return f"Operation {index + 1}" + (f" ({spec.words})" if spec else "")


def _check_value(field: _Field, value: Any, where: str) -> Any:
    if field.type == "id" or field.type == "words":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{where}: {field.name} must be a non-empty string.")
        return value.strip()
    if field.type == "text":
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{where}: {field.name} must be a string.")
        return value
    if field.type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{where}: {field.name} must be an integer.")
        return value
    if field.type == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{where}: {field.name} must be true or false.")
        return value
    if field.type == "ids":
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and item.strip() for item in value)
        ):
            raise ValueError(f"{where}: {field.name} must be a non-empty list of ids.")
        return [item.strip() for item in value]
    if field.type == "id_list":
        # May be empty: an empty list is how a task is made to wait for nothing.
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ValueError(f"{where}: {field.name} must be a list of ids.")
        return [item.strip() for item in value]
    if field.type == "choice":
        if not isinstance(value, str) or value.strip() not in (field.choices or {}):
            raise ValueError(f"{where}: {field.name} must be {field.expects()}.")
        return value.strip()
    if field.type == "documents":
        # May be empty: an empty list clears them. Whether each path exists on
        # the default branch is checked, and its commit stamped, when the
        # proposal is made (``_stamp_documents``); a commit given here is dropped.
        if not isinstance(value, list):
            raise ValueError(f"{where}: {field.name} must be a list of documents.")
        try:
            return [{"path": ref.path, "heading": ref.heading} for ref in parse_documents(value)]
        except RestsOnError as exc:
            raise ValueError(f"{where}: {field.name}: {exc}") from exc
    if field.type == "new_sprint":
        if not isinstance(value, Mapping):
            raise ValueError(f"{where}: new_sprint must be an object with a title.")
        unknown = sorted(set(value) - {"title", "goal"})
        if unknown:
            raise ValueError(f"{where}: new_sprint has unknown fields: {', '.join(unknown)}.")
        title = value.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"{where}: new_sprint.title must be a non-empty string.")
        goal = value.get("goal")
        if goal is not None and not isinstance(goal, str):
            raise ValueError(f"{where}: new_sprint.goal must be a string.")
        return {"title": title.strip(), **({"goal": goal} if goal is not None else {})}
    raise AssertionError(field.type)


def normalize_operations(operations: Any) -> list[dict[str, Any]]:
    """Return the operations with their shape checked, or raise ``ProposalError``."""

    if not isinstance(operations, list) or not operations:
        raise ProposalError("A proposal needs at least one operation (a non-empty list).")
    normalized: list[dict[str, Any]] = []
    for index, operation in enumerate(operations):
        if not isinstance(operation, Mapping):
            raise ProposalError(f"Operation {index + 1} must be an object.", index=index)
        kind = operation.get("kind")
        spec = OPERATION_KINDS.get(kind) if isinstance(kind, str) else None
        if spec is None:
            raise ProposalError(
                f"Operation {index + 1}: unknown kind {kind!r}. Expected one of: "
                f"{', '.join(OPERATION_KINDS)}.",
                index=index,
            )
        where = _label(index, kind)
        known = {field.name: field for field in spec.fields}
        unknown = sorted(set(operation) - set(known) - {"kind"})
        if unknown:
            raise ProposalError(
                f"{where}: unknown fields: {', '.join(unknown)}.", index=index, kind=kind
            )
        clean: dict[str, Any] = {"kind": kind}
        try:
            for field in spec.fields:
                if field.name not in operation or operation[field.name] is None and not field.required:
                    if field.required:
                        expects = field.expects()
                        raise ValueError(
                            f"{where}: {field.name} is required" + (f": {expects}." if expects else ".")
                        )
                    continue
                clean[field.name] = _check_value(field, operation[field.name], where)
        except ValueError as exc:
            raise ProposalError(str(exc), index=index, kind=kind) from exc
        if spec.one_of and not any(name in clean for name in spec.one_of):
            raise ProposalError(
                f"{where}: name at least one of {', '.join(spec.one_of)} to change.",
                index=index,
                kind=kind,
            )
        if spec.exactly_one and sum(name in clean for name in spec.exactly_one) != 1:
            raise ProposalError(
                f"{where}: give exactly one of {' or '.join(spec.exactly_one)}.",
                index=index,
                kind=kind,
            )
        normalized.append(clean)
    return normalized


def _named_ids(operation: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The task ids and sprint ids an operation names."""

    tasks = list(operation.get("task_ids") or [])
    if operation.get("task_id"):
        tasks.append(operation["task_id"])
    sprints = [operation["sprint_id"]] if operation.get("sprint_id") else []
    return tasks, sprints


# ── applying ─────────────────────────────────────────────────────────────


def _stamp_documents(store: ForemanStore, project: Project, operations: list[dict[str, Any]]) -> None:
    """Stamp each operation's documents with the default branch's commit now.

    A proposal names documents when the manager proposes it, not when a
    person confirms it: a merge in between then changes a document the task
    already rests on, and the task is told. A document the edited task
    already names keeps its own commit. A path that is not a file on the
    default branch is refused here, with the reason.
    """

    for index, operation in enumerate(operations):
        if not operation.get("rests_on"):
            continue
        already: list[DocumentRef] = []
        if operation["kind"] == "edit_task":
            target = store.get_task(str(operation.get("task_id") or ""))
            if target is not None and target.project_id == project.id:
                already = list(target.rests_on)
        try:
            named = name_documents(project.repo_path, project.default_branch, operation["rests_on"], already)
        except RestsOnError as exc:
            where = _label(index, operation["kind"])
            raise ProposalError(f"{where}: rests_on: {exc}", index=index, kind=operation["kind"]) from exc
        operation["rests_on"] = [ref.as_dict() for ref in named]


def _stamped(value: Any) -> list[DocumentRef] | None:
    """An operation's documents as stamped when it was proposed, for the mutation to keep.

    A proposal stored before documents were stamped has no commit on them:
    those are stamped when it is confirmed.
    """

    if value is None:
        return None
    return [
        DocumentRef(str(item.get("path") or ""), str(item.get("heading") or ""), str(item.get("commit") or ""))
        for item in value
        if isinstance(item, Mapping)
    ]


def _task(store: ForemanStore, project: Project, task_id: str, where: str, index: int, kind: str):
    task = store.get_task(task_id)
    if task is None or task.project_id != project.id:
        raise ProposalError(
            f"{where}: there is no task {task_id} in project {project.id}.", index=index, kind=kind
        )
    return task


def _sprint(store: ForemanStore, project: Project, sprint_id: str, where: str, index: int, kind: str):
    sprint = store.get_sprint(sprint_id)
    if sprint is None or sprint.project_id != project.id:
        raise ProposalError(
            f"{where}: there is no sprint {sprint_id} in project {project.id}.",
            index=index,
            kind=kind,
        )
    return sprint


def _finding(
    store: ForemanStore, project: Project, ref: str, where: str, index: int, kind: str
) -> Finding:
    """A finding of the project by id or key, as the command line names one."""

    found = store.get_finding(ref)
    if found is None and is_finding_key(ref):
        found = next(iter(store.find_findings_by_key(ref, project_id=project.id)), None)
    if found is None or found.project_id != project.id:
        raise ProposalError(
            f"{where}: there is no finding {ref} in project {project.id}.", index=index, kind=kind
        )
    return found


def _decided_since(store: ForemanStore, finding: Finding, proposed_at: str | None) -> str | None:
    """That a finding was decided after ``proposed_at``, in a sentence; None when it was not.

    A decision that no longer stands counts too (its task was cancelled, say):
    a person decided the finding, and what was proposed did not know it.
    """

    decided, proposed = parse_time(finding.decided_at), parse_time(proposed_at)
    if finding.decision is None or decided is None or proposed is None or decided <= proposed:
        return None
    if finding.decision == "accepted":
        how = f"accepted into {finding.task_key}"
    elif finding.decision == "duplicate":
        original = store.get_finding(finding.duplicate_of or "")
        how = f"marked a duplicate of {original.finding_key if original is not None else finding.duplicate_of}"
    else:
        how = finding.decision
    return f"{finding.finding_key} was decided after this was proposed: {how}."


def apply_operation(
    store: ForemanStore,
    project: Project,
    mutations: Mutations,
    operation: Mapping[str, Any],
    index: int,
    refs: dict[str, str] | None = None,
    proposed_at: str | None = None,
) -> dict[str, Any]:
    """Apply one operation through the mutation service; return what it did.

    Reads every task, sprint and finding afresh, so it sees what earlier
    operations did. ``proposed_at`` is given on confirming: a finding decided
    after it is refused. A refusal is a ``ProposalError`` naming the operation.
    """

    kind = str(operation["kind"])
    where = _label(index, kind)
    result: dict[str, Any] = {"index": index, "kind": kind}
    if refs is None:
        refs = {}

    # A sprint or task id may be the ``ref`` an earlier operation of the same
    # proposal gave what it created.
    def task(task_id: str):
        return _task(store, project, refs.get(task_id, task_id), where, index, kind)

    def sprint(sprint_id: str):
        return _sprint(store, project, refs.get(sprint_id, sprint_id), where, index, kind)

    def findings() -> list[Finding]:
        found = [
            _finding(store, project, finding_id, where, index, kind)
            for finding_id in operation["finding_ids"]
        ]
        for finding in found:
            decided = _decided_since(store, finding, proposed_at)
            if decided is not None:
                raise MutationError(decided)
        return found

    def name_created(created_id: str) -> None:
        name = operation.get("ref")
        if name:
            refs[name] = created_id

    name = operation.get("ref")
    if name and name in refs:
        raise ProposalError(
            f"{where}: two things in this proposal are called {name!r}.", index=index, kind=kind
        )

    try:
        if kind == "create_sprint":
            created = mutations.create_sprint(project, title=operation["title"], goal=operation.get("goal"))
            name_created(created.id)
            result["sprint_id"] = created.id
        elif kind == "edit_sprint":
            changes = {name: operation[name] for name in ("title", "goal") if name in operation}
            result["sprint_id"] = mutations.edit_sprint(sprint(operation["sprint_id"]), changes).id
        elif kind in ("activate_sprint", "finish_sprint"):
            target = "active" if kind == "activate_sprint" else "completed"
            result["sprint_id"] = mutations.transition_sprint(sprint(operation["sprint_id"]), target).id
        elif kind == "file_task":
            filed = mutations.file_task(
                project,
                title=operation["title"],
                task_type=operation.get("task_type", "feature"),
                description=operation.get("description"),
                acceptance_criteria=operation.get("acceptance_criteria"),
                rests_on=_stamped(operation.get("rests_on")),
                priority=operation.get("priority", 0),
                accept=bool(operation.get("accept", False)),
            )
            name_created(filed.task.id)
            result["task_id"] = filed.task.id
        elif kind == "add_task":
            target_sprint = sprint(operation["sprint_id"])
            filed = mutations.file_task(
                project,
                title=operation["title"],
                task_type=operation.get("task_type", "feature"),
                description=operation.get("description"),
                acceptance_criteria=operation.get("acceptance_criteria"),
                rests_on=_stamped(operation.get("rests_on")),
                priority=operation.get("priority", 0),
                accept=True,
            )
            mutations.plan_tasks([filed.task], sprint=target_sprint)
            waits_for = [refs.get(item, item) for item in operation.get("waits_for", [])]
            if waits_for:
                mutations.edit_task(task(filed.task.id), {"depends_on_task_ids": waits_for})
            name_created(filed.task.id)
            result["task_id"] = filed.task.id
            result["sprint_id"] = target_sprint.id
        elif kind == "accept_task":
            result["task_id"] = mutations.accept_task(task(operation["task_id"])).id
        elif kind == "decline_task":
            result["task_id"] = mutations.decline_task(
                task(operation["task_id"]), operation.get("reason")
            ).id
        elif kind == "plan_tasks":
            tasks = [task(task_id) for task_id in operation["task_ids"]]
            new_sprint = operation.get("new_sprint")
            planned = mutations.plan_tasks(
                tasks,
                sprint=sprint(operation["sprint_id"]) if operation.get("sprint_id") else None,
                new_sprint_title=new_sprint["title"] if new_sprint else None,
                new_sprint_goal=new_sprint.get("goal") if new_sprint else None,
            )
            result["sprint_id"] = planned.sprint.id
            result["created_sprint"] = planned.created_sprint
            result["task_ids"] = [planned_task.id for planned_task in planned.tasks]
        elif kind == "unplan_task":
            result["task_id"] = mutations.unplan_task(task(operation["task_id"])).id
        elif kind == "edit_task":
            changes = {field: operation[field] for field in OPERATION_KINDS[kind].one_of if field in operation}
            if "rests_on" in changes:
                changes["rests_on"] = _stamped(changes["rests_on"])
            if "depends_on_task_ids" in changes:
                changes["depends_on_task_ids"] = [refs.get(item, item) for item in changes["depends_on_task_ids"]]
            target = task(operation["task_id"])
            mutations.edit_task(target, changes)
            result["task_id"] = target.id
        elif kind == "block_task":
            result["task_id"] = mutations.block_task(task(operation["task_id"]), operation["reason"]).id
        elif kind == "unblock_task":
            result["task_id"] = mutations.unblock_task(task(operation["task_id"])).id
        elif kind == "cancel_task":
            removal = mutations.cancel_task(task(operation["task_id"]))
            result["task_id"] = removal.task.id
        elif kind == "complete_task":
            result["task_id"] = mutations.complete_task(
                task(operation["task_id"]), operation["reason"]
            ).id
        elif kind == "reopen_task":
            result["task_id"] = mutations.reopen_task(task(operation["task_id"])).id
        elif kind == "send_back":
            result["task_id"] = mutations.send_back(task(operation["task_id"]), operation["guidance"]).id
        elif kind == "approve_gate":
            target = task(operation["task_id"])
            if target.status != "blocked":
                raise MutationError(
                    f"Task {target.id} is {target.status}, not waiting at a gate."
                )
            decision = mutations.decide_gate(
                target, "approve", seen_version=operation.get("version")
            )
            result["task_id"] = decision.task.id
            result["next_step"] = decision.next_step
        elif kind == "answer_question":
            answered = mutations.answer_question(
                task(operation["task_id"]),
                option=operation.get("option"),
                text=operation.get("text"),
                question_run_id=operation.get("question_run_id"),
            )
            result["task_id"] = answered.task.id
            result["next_step"] = answered.step
        elif kind == "accept_findings":
            accepted = mutations.accept_findings(findings(), title=operation.get("title"))
            result["task_id"] = accepted.task.id
            result["finding_ids"] = [finding.id for finding in accepted.findings]
        elif kind == "decline_findings":
            result["finding_ids"] = [
                mutations.decline_finding(finding, operation["reason"]).id for finding in findings()
            ]
        else:  # pragma: no cover - normalize_operations refuses unknown kinds
            raise ProposalError(f"{where}: unknown kind {kind!r}.", index=index, kind=kind)
    except MutationError as exc:
        raise ProposalError(f"{where}: {exc}", index=index, kind=kind) from exc
    return result


def _name_gate_versions(
    store: ForemanStore, project: Project, operations: Sequence[dict[str, Any]]
) -> None:
    """Give each approval the version at its gate now, unless it names one.

    A person confirms what the manager saw when it proposed: if the branch
    moved or the plan changed before then, the confirmation is refused.
    """

    for operation in operations:
        if operation["kind"] != "approve_gate" or operation.get("version"):
            continue
        task = store.get_task(operation["task_id"])
        if task is None or task.project_id != project.id:
            continue
        token = gate_version_now(store, project, task).token
        if token:
            operation["version"] = token


def _name_questions(
    store: ForemanStore, project: Project, operations: Sequence[dict[str, Any]]
) -> None:
    """Give each answer the question its task waits on now, unless it names one.

    As an approval keeps the version at its gate: an answer confirmed after
    the question was answered, or another was asked, is refused.
    """

    for operation in operations:
        if operation["kind"] != "answer_question" or operation.get("question_run_id"):
            continue
        task = store.get_task(operation["task_id"])
        if task is None or task.project_id != project.id:
            continue
        asked = pending_question(store, task)
        if asked is not None:
            operation["question_run_id"] = asked[0].id


def _name_findings(
    store: ForemanStore, project: Project, operations: Sequence[dict[str, Any]]
) -> None:
    """Turn the findings each operation names into ids, and title the task that accepts them.

    The title is the one accepting them would give when none is proposed, so
    that the person confirming reads what the new task is called.
    """

    for index, operation in enumerate(operations):
        kind = operation["kind"]
        if kind not in ("accept_findings", "decline_findings"):
            continue
        where = _label(index, kind)
        found = [_finding(store, project, ref, where, index, kind) for ref in operation["finding_ids"]]
        ids = [finding.id for finding in found]
        for finding in found:
            if ids.count(finding.id) > 1:
                raise ProposalError(
                    f"{where}: {finding.finding_key} is named twice.", index=index, kind=kind
                )
        operation["finding_ids"] = ids
        if kind == "accept_findings":
            operation.setdefault("title", fix_title(found))


def _gate_of(store: ForemanStore, project: Project, task: Any) -> dict[str, Any] | None:
    """Where a task waiting at a human gate goes on approval and on denial.

    None when it is not waiting at one, or the workflow cannot be read: the
    card then says less, never something made up.
    """

    if task.status != "blocked" or not task.workflow_current_step:
        return None

    try:
        workflow = task_workflow(store, task, project=project)
    except Exception:  # noqa: BLE001 - a broken definition only costs the card its detail
        return None
    step = workflow.get_step(task.workflow_current_step) if workflow is not None else None
    if step is None or step.role != HUMAN_GATE_ROLE:
        return None
    # Where a decision leads for this task: the route its facts choose.
    try:
        approve, _ = resolve_route(workflow, project, task, step.id, "completion:approve", store=store)
        deny, _ = resolve_route(workflow, project, task, step.id, "completion:deny", store=store)
    except Exception:  # noqa: BLE001 - git out of reach only costs the card its detail
        return None
    return {
        "step": step.id,
        "policy": step.policy,
        "approve_to": approve.to_step if approve is not None else None,
        "deny_to": deny.to_step if deny is not None else None,
    }


def _names(store: ForemanStore, project: Project, operations: Sequence[Mapping[str, Any]], leaves: Sequence[str]) -> dict[str, Any]:
    """Titles and keys of what a proposal names, as they are now.

    A task waiting at a human gate also carries ``gate``: the step, its
    policy and where approving and denying lead, so the card can say "to
    Develop". A task whose question is answered carries ``question``: what
    was asked, its options and the step that asked.
    """

    gated = {
        operation["task_id"]
        for operation in operations
        if operation["kind"] in ("send_back", "approve_gate")
    }
    answered = {operation["task_id"] for operation in operations if operation["kind"] == "answer_question"}

    tasks: dict[str, Any] = {}
    sprints: dict[str, Any] = {}
    task_ids: list[str] = list(leaves)
    sprint_ids: list[str] = []
    # What the proposal creates has no id yet: it is named by its ``ref``.
    for operation in operations:
        name = operation.get("ref")
        if not name:
            continue
        if operation["kind"] == "create_sprint":
            sprints[name] = {"title": operation["title"], "status": "planned", "backlog": False, "new": True}
        elif operation["kind"] in ("file_task", "add_task"):
            tasks[name] = {"key": None, "title": operation["title"], "status": None, "sprint_id": None, "new": True}
    for operation in operations:
        named_tasks, named_sprints = _named_ids(operation)
        task_ids += named_tasks
        sprint_ids += named_sprints
    for task_id in task_ids:
        if task_id in tasks:
            continue
        found = store.get_task(task_id)
        if found is not None and found.project_id == project.id:
            tasks[task_id] = {
                "key": found.task_key or None,
                "title": found.title,
                "status": found.status,
                "sprint_id": found.sprint_id,
            }
            gate = _gate_of(store, project, found) if task_id in gated else None
            if gate is not None:
                tasks[task_id]["gate"] = gate
            asked = pending_question(store, found) if task_id in answered else None
            if asked is not None:
                tasks[task_id]["question"] = {
                    "question": asked[1]["question"],
                    "options": list(asked[1].get("options") or []),
                    "step": asked[0].workflow_step,
                }
            sprint_ids.append(found.sprint_id)
    for sprint_id in sprint_ids:
        if sprint_id in sprints:
            continue
        found = store.get_sprint(sprint_id)
        if found is not None and found.project_id == project.id:
            sprints[sprint_id] = {
                "title": found.title,
                "status": found.status,
                "backlog": found.is_backlog,
            }
    findings: dict[str, Any] = {}
    for operation in operations:
        for finding_id in operation.get("finding_ids") or ():
            finding = store.get_finding(finding_id)
            if finding is not None:
                findings[finding_id] = {"key": finding.finding_key, "title": finding.title}
    return {"tasks": tasks, "sprints": sprints, "findings": findings}


class Proposals:
    """Create, confirm and decline proposals for the projects of one store.

    ``via`` and ``actor`` are the surface and the person deciding, recorded
    on the proposal and, through the mutation service, on every change a
    confirmation makes.
    """

    def __init__(
        self,
        store: ForemanStore,
        *,
        via: str,
        actor: str | None = None,
        now: Callable[[], datetime] | None = None,
        person: Person | None = None,
    ) -> None:
        self.store = store
        self.via = via
        self.actor = actor
        #: The signed-in person confirming: a proposal changes only what they
        #: may change themselves (ADR-0050 section 4).
        self.person = person
        self._now = now or (lambda: datetime.now(timezone.utc))

    def create(
        self,
        project: Project,
        *,
        reason: Any,
        operations: Any,
        leaves: Any = None,
        proposed_by: str,
        session_id: str | None = None,
        turn_id: str | None = None,
    ) -> Proposal:
        """Check a proposal by applying it in a transaction that is rolled back, then store it."""

        clean_reason = reason.strip() if isinstance(reason, str) else ""
        if not clean_reason:
            raise ProposalError("A proposal needs a reason: one paragraph saying why.")
        normalized = normalize_operations(operations)
        _stamp_documents(self.store, project, normalized)
        if leaves is None:
            leaves = []
        if not isinstance(leaves, list) or not all(isinstance(item, str) and item.strip() for item in leaves):
            raise ProposalError("leaves must be a list of task ids.")
        clean_leaves = [item.strip() for item in leaves]
        _name_gate_versions(self.store, project, normalized)
        _name_questions(self.store, project, normalized)
        _name_findings(self.store, project, normalized)
        for task_id in clean_leaves:
            found = self.store.get_task(task_id)
            if found is None or found.project_id != project.id:
                raise ProposalError(f"leaves: there is no task {task_id} in project {project.id}.")

        now = self._now()
        proposal = Proposal(
            id=f"prop-{now.strftime('%Y%m%d%H%M%S%f')}-{uuid4().hex[:8]}",
            project_id=project.id,
            proposed_by=proposed_by,
            reason=clean_reason,
            operations=normalized,
            leaves=clean_leaves,
            names=_names(self.store, project, normalized, clean_leaves),
            session_id=session_id,
            turn_id=turn_id,
            created_at=now.isoformat(),
            # The manager proposes for the person whose message it answers.
            on_behalf_of=person_id_of(self.store.meta_turn_actor(turn_id)) if turn_id else None,
        )
        dry_run = self._mutations(proposal, dry_run=True)
        with self.store.atomic(commit=False):
            refs: dict[str, str] = {}
            for index, operation in enumerate(normalized):
                apply_operation(self.store, project, dry_run, operation, index, refs)
        return self.store.save_proposal(proposal)

    def confirm(self, proposal_id: str) -> Proposal:
        """Apply a proposal, whole or not at all, as the confirming person.

        Returns it ``confirmed``, or ``failed`` with the refused operation and
        why when one was refused; then nothing was applied.
        """

        proposal = self._require_open(proposal_id)
        project = self.store.get_project(proposal.project_id)
        if project is None:
            raise ProposalNotFound(f"Project not found: {proposal.project_id}")
        mutations = self._mutations(proposal)
        total = len(proposal.operations)
        try:
            with self.store.atomic():
                # Re-read inside the transaction: two people confirming at once
                # must not both apply it.
                proposal = self._require_open(proposal_id)
                refs: dict[str, str] = {}
                applied = [
                    apply_operation(
                        self.store, project, mutations, operation, index, refs, proposed_at=proposal.created_at
                    )
                    for index, operation in enumerate(proposal.operations)
                ]
                self._decide(
                    proposal,
                    "confirmed",
                    {
                        "applied": applied,
                        "sentence": f"Applied {_count(total, 'operation')}.",
                    },
                )
        except ProposalError as exc:
            if exc.index is None:
                raise
            return self._fail(proposal_id, exc, total)
        return self._after(proposal, mutations)

    def settle(self, proposal_id: str) -> Proposal:
        """Apply the manager's own proposal under the mandate that runs, or leave it to a person.

        Judged and applied in one transaction that holds the mandate's row
        and the writers' lock: a mandate somebody ends comes before all of it
        or after all of it. Returned as it stands afterwards: ``confirmed``,
        decided by the manager; ``failed``, when an operation it may decide
        was refused as it would be to anybody; or still ``proposed``, with
        ``waits`` saying what made it wait. Without a mandate nothing happens.

        ``via`` is the surface; who decides is the manager whatever the
        surface was given, and only what the manager proposed is settled.
        """

        proposal = self.store.get_proposal(proposal_id)
        if proposal is None:
            raise ProposalNotFound(f"Proposal not found: {proposal_id}")
        if proposal.state != "proposed" or proposal.proposed_by != MANAGER:
            return proposal
        project = self.store.get_project(proposal.project_id)
        if project is None or self.store.running_mandate(project.id) is None:
            return proposal
        manager = Proposals(self.store, via=self.via, actor=MANAGER_ACTOR, now=self._now)
        total = len(proposal.operations)
        try:
            with self.store.atomic():
                proposal = self._require_open(proposal_id)
                mandate = self.store.running_mandate(project.id, hold=True)
                if mandate is None:
                    return proposal
                now = self._now()
                over = why_over(self.store, mandate, now)
                if over is not None:
                    end_if_over(self.store, project.id, now=now)
                    return self._wait(proposal, None, None, f"The manager is no longer in charge. {over[1]}")
                mutations = manager._mutations(proposal, mandate=mandate)
                with decided_under(mandate, proposal_id=proposal.id, why=proposal.reason):
                    applied, decisions = _apply_alone(self.store, project, mutations, proposal, mandate, now)
                self.store.add_mandate_decisions(decisions)
                proposal.mandate_id = mandate.id
                proposal.on_behalf_of = mandate.giver_id
                manager._decide(
                    proposal,
                    "confirmed",
                    {"applied": applied, "sentence": " ".join(item.what for item in decisions)},
                )
        except _WaitsForAPerson as waits:
            # What the earlier operations wrote was rolled back with the transaction.
            return self._wait(self._require_open(proposal_id), waits.index, waits.kind, waits.why)
        except ProposalError as exc:
            if exc.index is None:
                # A person decided it meanwhile: theirs stands.
                return self.store.get_proposal(proposal_id) or proposal
            return manager._fail(proposal_id, exc, total)
        return manager._after(proposal, mutations)

    def _wait(self, proposal: Proposal, index: int | None, kind: str | None, why: str) -> Proposal:
        """Keep on a proposal what made it wait for a person while the manager is in charge."""

        proposal.waits = {"index": index, "kind": kind, "why": why}
        return self.store.save_proposal(proposal)

    def _fail(self, proposal_id: str, exc: ProposalError, total: int) -> Proposal:
        """Mark a proposal ``failed``: one of its operations was refused and nothing was applied."""

        failed = self._require_open(proposal_id)
        spec = OPERATION_KINDS.get(exc.kind or "")
        self._decide(
            failed,
            "failed",
            {
                "applied": [],
                "failed": {
                    "index": exc.index,
                    "kind": exc.kind,
                    "reason": _reason_of(exc),
                },
                "sentence": (
                    f"Operation {(exc.index or 0) + 1} of {total}"
                    + (f" ({spec.words})" if spec else "")
                    + f" was refused: {_reason_of(exc)} Nothing was applied."
                ),
            },
        )
        return failed

    def _after(self, proposal: Proposal, mutations: Mutations) -> Proposal:
        """Do what was left until the changes were written, and keep what could not be done."""

        warnings = [warning for warning in (run() for run in mutations.deferred) if warning]
        if warnings:
            proposal.outcome["warnings"] = warnings
            self.store.save_proposal(proposal)
        return proposal

    def decline(self, proposal_id: str, *, sentence: str = "Declined. Nothing was changed.") -> Proposal:
        """Record that a person declined a proposal. Nothing else changes."""

        proposal = self._require_open(proposal_id)
        self._decide(proposal, "declined", {"applied": [], "sentence": sentence})
        return proposal

    def _decide(self, proposal: Proposal, state: str, outcome: dict[str, Any]) -> None:
        proposal.state = state
        # Who, when known; the dashboard has no identity yet, and the surface
        # is not a person, so it is kept apart in the outcome.
        proposal.decided_by = self.actor
        proposal.decided_at = self._now().isoformat()
        proposal.outcome = {"via": self.via, **outcome}
        self.store.save_proposal(proposal)

    def _require_open(self, proposal_id: str) -> Proposal:
        proposal = self.store.get_proposal(proposal_id)
        if proposal is None:
            raise ProposalNotFound(f"Proposal not found: {proposal_id}")
        if proposal.state != "proposed":
            raise ProposalError(
                f"Proposal {proposal_id} is already {proposal.state}"
                + (f" by {proposal.decided_by}" if proposal.decided_by else "")
                + "; only a proposed one can be confirmed or declined."
            )
        return proposal

    def _mutations(
        self, proposal: Proposal, *, dry_run: bool = False, mandate: Mandate | None = None
    ) -> Mutations:
        if mandate is not None:
            # Under the manager's name, with the rights of who put it in charge.
            return Mutations(
                self.store,
                via=self.via,
                actor=MANAGER_ACTOR,
                role=MANAGER_ROLE,
                now=self._now,
                proposal_id=proposal.id,
                defer_side_effects=True,
                person=giver_of(self.store, mandate),
                on_behalf_of=mandate.giver_id,
                mandate=mandate,
            )
        return Mutations(
            self.store,
            via=self.via,
            actor=self.actor,
            now=self._now,
            proposal_id=proposal.id,
            defer_side_effects=True,
            dry_run=dry_run,
            person=self.person,
        )


def _apply_alone(
    store: ForemanStore,
    project: Project,
    mutations: Mutations,
    proposal: Proposal,
    mandate: Mandate,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[MandateDecision]]:
    """Apply a proposal's operations, each judged first on the state the earlier ones left.

    Raises ``_WaitsForAPerson`` at the first the manager does not decide alone.
    """

    refs: dict[str, str] = {}
    case = Case(store, project, mandate, proposal.operations, refs)
    applied: list[dict[str, Any]] = []
    decisions: list[MandateDecision] = []
    for index, operation in enumerate(proposal.operations):
        why = case.why_it_waits(index)
        if why is not None:
            raise _WaitsForAPerson(index, operation["kind"], why)
        result = apply_operation(
            store, project, mutations, operation, index, refs, proposed_at=proposal.created_at
        )
        applied.append(result)
        stood = case.decided[-1]
        tasks = [result["task_id"]] if result.get("task_id") else list(result.get("task_ids") or ())
        decisions.append(
            MandateDecision(
                id=f"{proposal.id}-{index}",
                mandate_id=mandate.id,
                project_id=project.id,
                proposal_id=proposal.id,
                position=index,
                kind=operation["kind"],
                what=said(case, operation, result),
                why=proposal.reason,
                on_behalf_of=mandate.given_by,
                at=now.isoformat(),
                task_ids=tuple(tasks),
                sprint_id=result.get("sprint_id"),
                step=stood.step,
                subject=stood.subject,
            )
        )
    return applied, decisions


def _reason_of(exc: ProposalError) -> str:
    """The refusal without the "Operation N (...): " prefix, ending with a full stop."""

    text = str(exc)
    if exc.index is not None:
        prefix = _label(exc.index, exc.kind) + ": "
        if text.startswith(prefix):
            text = text[len(prefix) :]
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


# ── reading ──────────────────────────────────────────────────────────────


def serialize_proposal(proposal: Proposal) -> dict[str, Any]:
    """One proposal as the API and ``--json`` show it."""

    return {
        "id": proposal.id,
        "project_id": proposal.project_id,
        "state": proposal.state,
        "proposed_by": proposal.proposed_by,
        "on_behalf_of": person_actor(proposal.on_behalf_of) if proposal.on_behalf_of else None,
        "session_id": proposal.session_id,
        "turn_id": proposal.turn_id,
        "reason": proposal.reason,
        "operations": proposal.operations,
        "leaves": proposal.leaves,
        "names": proposal.names,
        "created_at": proposal.created_at,
        "decided_by": proposal.decided_by,
        "decided_at": proposal.decided_at,
        "outcome": proposal.outcome or None,
        # Applied by the manager itself, in charge under this mandate.
        "mandate_id": proposal.mandate_id,
        "waits": _shown_waits(proposal),
    }


def _shown_waits(proposal: Proposal) -> dict[str, Any] | None:
    """What made a proposal wait for a person while the manager is in charge, with the sentence that says it."""

    if not proposal.waits:
        return None
    index, kind = proposal.waits.get("index"), proposal.waits.get("kind")
    why = proposal.waits["why"]
    spec = OPERATION_KINDS.get(kind or "")
    if index is None:
        sentence = f"It waits for a person. {why}"
    else:
        sentence = (
            f"It waits for a person because of operation {index + 1}"
            + (f" ({spec.words})" if spec else "")
            + f": {why}"
        )
    return {"index": index, "kind": kind, "why": why, "sentence": sentence}


def read_proposals(
    store: ForemanStore,
    project: Project,
    *,
    states: Sequence[str] | None = None,
    limit: int | None = PROPOSAL_PAGE_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """One page of a project's proposals, newest first, and how many match."""

    unknown = sorted(set(states or ()) - set(PROPOSAL_STATES))
    if unknown:
        raise ProposalError(
            f"state: unknown {', '.join(unknown)}; expected {', '.join(PROPOSAL_STATES)}."
        )
    proposals, total = store.page_proposals(
        project.id, states=list(states or ()), limit=limit, offset=offset
    )
    return {
        "project_id": project.id,
        "proposals": [serialize_proposal(proposal) for proposal in proposals],
        "total": total,
    }
