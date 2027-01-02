"""What the manager may decide alone while a person has put it in charge (ADR manager-in-charge).

Foreman judges it, when it applies a proposal and in the same transaction;
never the prompt. Every kind of operation is in one of two tables: in
:data:`ALONE` with the rule that lets it through, or in :data:`ASKS` with why
it waits for a person. A test goes through the vocabulary and fails for a kind
in neither; at run time such a kind waits.

An operation is judged on the state the earlier ones of its proposal leave,
just before it is applied. One that waits makes the whole proposal wait.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..domain.blocks import Block
from ..domain.mandates import Mandate
from ..domain.models import FINISHED_TASK_STATUSES, Project, Sprint, Task
from ..domain.transitions import commit_of
from ..history.blocks import block_of
from ..history.subjects import move_subject
from ..mutations.questions import pending_question
from ..repo.git import GitError, commits_made_since
from ..store import ForemanStore

#: The decisions that go round in circles when nothing comes of them.
_CIRCLING: tuple[str, ...] = ("answer_question", "unblock_task", "send_back")

#: The blocks the manager lifts alone: what stopped the task is tried again, and
#: every check is made again. Any other waits for a person: one that stands for a
#: check that failed (``domain/blocks.py`` ``FAILED_CHECK_KINDS``), one with no
#: record of why, and a kind added later. A gate is sent back and a question
#: answered; ``foreman task unblock`` refuses both.
RETRIED_KINDS: frozenset[str] = frozenset(
    {
        "gate",
        "question",
        "step_cap",
        "step_lost",
        "step_timed_out",
        "project_limit",
        "models_exhausted",
        "route_unreadable",
        "person",
        "engine_error",
        "plan_refused",
        "asks_exceeded",
        "resource_refused",
        "no_route",
        "agent_blocker",
    }
)

#: How many of them the manager makes of one task at one step with no new commit in between.
CIRCLE_LIMIT = 2


@dataclass(frozen=True)
class Decided:
    """What is kept of a decision about a task: where the task stood when it was made."""

    kind: str
    task_id: str | None = None
    step: str | None = None
    subject: str | None = None


@dataclass
class Case:
    """One proposal being judged under a mandate, operation after operation."""

    store: ForemanStore
    project: Project
    mandate: Mandate
    operations: Sequence[Mapping[str, Any]]
    #: The ids the names of the proposal's own new work stand for, filled as it is applied.
    refs: Mapping[str, str]
    decided: list[Decided] = field(default_factory=list)

    def why_it_waits(self, index: int) -> str | None:
        """Why this operation waits for a person, or None: the manager decides it."""

        operation = self.operations[index]
        kind = str(operation.get("kind"))
        rule = ALONE.get(kind)
        why = ASKS.get(kind, _UNDECIDED) if rule is None else rule(self, operation, index)
        if why is None:
            self.decided.append(self._standing(kind, operation))
        return why

    # ── reading ──────────────────────────────────────────────────────────

    def task(self, task_id: str) -> Task | None:
        found = self.store.get_task(self.refs.get(task_id, task_id))
        return found if found is not None and found.project_id == self.project.id else None

    def sprint(self, sprint_id: str) -> Sprint | None:
        found = self.store.get_sprint(self.refs.get(sprint_id, sprint_id))
        return found if found is not None and found.project_id == self.project.id else None

    def _standing(self, kind: str, operation: Mapping[str, Any]) -> Decided:
        task = self.task(str(operation.get("task_id"))) if operation.get("task_id") else None
        if task is None:
            return Decided(kind)
        return Decided(kind, task.id, _step_of(self.store, task), move_subject(self.store, self.project, task))


def _name(task: Task) -> str:
    return task.task_key or task.title


def _step_of(store: ForemanStore, task: Task) -> str | None:
    """The step a task stands at: the one its block concerns, else the one it is at."""

    asked = pending_question(store, task)
    if asked is not None:
        return asked[0].workflow_step
    block = block_of(store, task) if task.status == "blocked" else None
    return (block.step if block is not None else None) or task.workflow_current_step


# ── the rules ────────────────────────────────────────────────────────────

_UNDECIDED = "Nobody has said that the manager may decide this alone."


def _not_covered(case: Case, operation: Mapping[str, Any]) -> str | None:
    task = case.task(operation["task_id"])
    if task is None or not case.mandate.covers(task.sprint_id):
        name = _name(task) if task is not None else operation["task_id"]
        return f"{name} is not in a sprint the manager is in charge of."
    return None


def _in_circles(case: Case, operation: Mapping[str, Any]) -> str | None:
    """The third answer, unblock or send-back of a task at a step that no new commit came of."""

    task = case.task(operation["task_id"])
    if task is None:
        return None
    step = _step_of(case.store, task)
    now = commit_of(move_subject(case.store, case.project, task))
    earlier = [
        item.subject
        for item in case.store.list_task_mandate_decisions(task.id, kinds=_CIRCLING, step=step)
    ]
    earlier += [item.subject for item in case.decided if item.kind in _CIRCLING and item.task_id == task.id and item.step == step]
    if len(earlier) < CIRCLE_LIMIT or _new_commits(case.project, commit_of(earlier[-CIRCLE_LIMIT]), now):
        return None
    return (
        f"The manager has answered, unblocked or sent back {_name(task)} at {step or 'the start'} "
        f"{CIRCLE_LIMIT} times already and no new commit came of it."
    )


def _new_commits(project: Project, before: str | None, now: str | None) -> bool:
    """Whether the task's branch has a commit of its own that it had not at ``before``.

    The commits that bring the branch up to date with the default branch are
    the engine's, and no work of the task's. Where git cannot say, another
    commit is a new one.
    """

    if now is None or now == before:
        return False
    try:
        return commits_made_since(project.repo_path, now, before, project.default_branch) > 0
    except (GitError, OSError):
        return True


def _edit_task(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    others = sorted(set(operation) - {"kind", "task_id", "priority", "depends_on_task_ids"})
    if others:
        return (
            "It changes more than the task's priority and what it waits for "
            f"({', '.join(name.replace('_', ' ') for name in others)}): what a task is asks a person."
        )
    return _not_covered(case, operation)


def _block_task(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    return _not_covered(case, operation)


def _unblock_task(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    return _not_covered(case, operation) or _accepts_unchecked(case, operation) or _in_circles(case, operation)


def _accepts_unchecked(case: Case, operation: Mapping[str, Any]) -> str | None:
    """Lifting some blocks passes over a check that failed: that asks a person.

    Judged by the block's record. Only a kind in :data:`RETRIED_KINDS`, with
    nothing that a check found added to it, is lifted by the manager alone.
    """

    task = case.task(operation["task_id"])
    block: Block | None = block_of(case.store, task) if task is not None and task.status == "blocked" else None
    if task is None or block is None:
        return None
    if block.kind in RETRIED_KINDS and not block.stands_for_a_failed_check:
        return None
    return f"{_name(task)} is blocked {_found(block)}. Skipping a check that failed asks a person."


def _found(block: Block) -> str:
    """What lifting a block that the manager does not lift alone would pass over."""

    if block.write_scope is not None or block.kind == "write_scope":
        return "because its step changed files outside what its role may change"
    if block.range_unchecked:
        return "with commits that Foreman could not check"
    if block.kind == "branch":
        return "because its commits reached the default branch before the merge, or its branch or working copy is wrong"
    if block.kind == "step_start":
        return "because a check of a step that was cut off found something"
    if block.kind == "unrecorded":
        return "with no record of why, so a check may have failed"
    return "in a way that nobody has said the manager may lift alone"


def _answer_question(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    if operation.get("about") != "work":
        return "The question is about what the product does, not about how the work is done."
    return _not_covered(case, operation) or _accepts_unchecked(case, operation) or _in_circles(case, operation)


def _findings(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    return None


def _file_task(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    if operation.get("accept"):
        return "It accepts the work it files: new work waits in the backlog for a person."
    return None


def _plan_tasks(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    if not operation.get("sprint_id"):
        return "Making a sprint asks a person."
    sprint = case.sprint(operation["sprint_id"])
    if sprint is None or not case.mandate.covers(sprint.id):
        name = f"The sprint {sprint.title!r}" if sprint is not None else operation["sprint_id"]
        return f"{name} is not one the manager is in charge of."
    for task_id in operation["task_ids"]:
        task = case.task(task_id)
        if task is None or not _made_of_findings(case, task):
            name = _name(task) if task is not None else task_id
            return f"{name} was not made of accepted findings: planning other work asks a person."
        if task.status != "todo":
            return f"{_name(task)} is not accepted work that is still to start."
        backlog = case.store.get_backlog(task.project_id)
        if backlog is None or task.sprint_id != backlog.id:
            return f"{_name(task)} is in a sprint already: taking work out of one asks a person."
    return None


def _made_of_findings(case: Case, task: Task) -> bool:
    if not task.task_key:
        return False
    link = (task.project_id, task.task_key)
    return bool(case.store.findings_of_tasks([link]).get(link))


def _activate_sprint(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    sprint = case.sprint(operation["sprint_id"])
    if sprint is None or not case.mandate.covers(sprint.id):
        name = f"The sprint {sprint.title!r}" if sprint is not None else operation["sprint_id"]
        return f"{name} is not one the manager is in charge of."
    if sprint.status != "planned":
        return f"The sprint {sprint.title!r} is {sprint.status}: only one that is planned is started."
    return None


def _finish_sprint(case: Case, operation: Mapping[str, Any], index: int) -> str | None:
    sprint = case.sprint(operation["sprint_id"])
    if sprint is None or not case.mandate.covers(sprint.id):
        name = f"The sprint {sprint.title!r}" if sprint is not None else operation["sprint_id"]
        return f"{name} is not one the manager is in charge of."
    left = [task for task in case.store.list_tasks(sprint_id=sprint.id) if task.status not in FINISHED_TASK_STATUSES]
    if left:
        return f"{_name(left[0])} of the sprint {sprint.title!r} is neither done nor cancelled."
    following = next(
        (
            other
            for other in case.store.list_sprints(case.project.id)
            if other.status == "planned" and other.id != sprint.id and case.mandate.covers(other.id)
        ),
        None,
    )
    if following is None:
        return f"{sprint.title!r} is the last sprint the manager is in charge of: a person closes it."
    started = {
        case.refs.get(str(later.get("sprint_id")), later.get("sprint_id"))
        for later in case.operations[index + 1 :]
        if later.get("kind") == "activate_sprint"
    }
    if following.id not in started:
        return (
            f"The manager closes a sprint only to start the next one it was given, {following.title!r}, "
            "in the same proposal."
        )
    return None


#: What the manager decides alone: the rule says what of it still waits.
ALONE: dict[str, Callable[[Case, Mapping[str, Any], int], str | None]] = {
    "activate_sprint": _activate_sprint,
    "finish_sprint": _finish_sprint,
    "file_task": _file_task,
    "plan_tasks": _plan_tasks,
    "edit_task": _edit_task,
    "block_task": _block_task,
    "unblock_task": _unblock_task,
    "send_back": _unblock_task,
    "answer_question": _answer_question,
    "accept_findings": _findings,
    "decline_findings": _findings,
}

#: What always waits for a person, and why.
ASKS: dict[str, str] = {
    "create_sprint": "Making a sprint asks a person.",
    "edit_sprint": "What a sprint is asks a person.",
    "add_task": "New work asks a person before it goes into a sprint.",
    "accept_task": "Accepting filed work asks a person.",
    "decline_task": "Declining filed work asks a person.",
    "unplan_task": "Taking work out of a sprint asks a person.",
    "cancel_task": "Cancelling a task asks a person.",
    "complete_task": "Marking a task done by hand asks a person.",
    "reopen_task": "Reopening a closed task asks a person.",
    "approve_gate": "Approving a gate asks a person.",
}


# ── what was done, in words ──────────────────────────────────────────────


def said(case: Case, operation: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """What an applied operation did, as a record of it says."""

    kind = operation["kind"]

    def task(task_id: Any) -> str:
        found = case.task(str(task_id))
        return _name(found) if found is not None else str(task_id)

    def sprint(sprint_id: Any) -> str:
        found = case.sprint(str(sprint_id))
        return repr(found.title) if found is not None else str(sprint_id)

    def findings() -> str:
        known = case.store.findings_by_ids(operation["finding_ids"])
        return _and([known[item].finding_key if item in known else item for item in operation["finding_ids"]])

    if kind == "edit_task":
        did = []
        if "priority" in operation:
            did.append(f"set the priority of {task(operation['task_id'])} to {operation['priority']}")
        if "depends_on_task_ids" in operation:
            waits = [task(item) for item in operation["depends_on_task_ids"]]
            did.append(f"made {task(operation['task_id'])} wait for {_and(waits) if waits else 'nothing'}")
        return _sentence(" and ".join(did))
    if kind == "block_task":
        return _sentence(f"blocked {task(operation['task_id'])}: {operation['reason']}")
    if kind == "unblock_task":
        found = case.task(operation["task_id"])
        if found is not None and found.status == "blocked":
            return _sentence(f"tried to unblock {_name(found)}, which stays blocked")
        return _sentence(f"unblocked {task(operation['task_id'])}")
    if kind == "send_back":
        return _sentence(f"sent {task(operation['task_id'])} back: {operation['guidance']}")
    if kind == "answer_question":
        return _sentence(f"answered the question of {task(operation['task_id'])}: {_answer(case, operation)}")
    if kind == "accept_findings":
        return _sentence(f"accepted {findings()} as {task(result.get('task_id'))}")
    if kind == "decline_findings":
        return _sentence(f"declined {findings()}: {operation['reason']}")
    if kind == "plan_tasks":
        return _sentence(f"planned {_and([task(item) for item in operation['task_ids']])} into {sprint(operation['sprint_id'])}")
    if kind == "file_task":
        return _sentence(f"filed {task(result.get('task_id'))} in the backlog: {operation['title']}")
    if kind == "activate_sprint":
        return _sentence(f"started the sprint {sprint(operation['sprint_id'])}")
    if kind == "finish_sprint":
        return _sentence(f"finished the sprint {sprint(operation['sprint_id'])}")
    return _sentence(kind.replace("_", " "))


def _answer(case: Case, operation: Mapping[str, Any]) -> str:
    """The answer as the agent reads it: the option chosen, what was written, or both."""

    parts = []
    if operation.get("option") is not None:
        run = case.store.get_run(operation.get("question_run_id") or "")
        options = ((run.record or {}).get("fields") or {}).get("options") if run is not None else None
        number = int(operation["option"])
        named = isinstance(options, list) and 0 < number <= len(options)
        parts.append(str(options[number - 1]) if named else f"option {number}")
    if (operation.get("text") or "").strip():
        parts.append(operation["text"].strip())
    return ". ".join(parts) or "as recorded"


def _and(names: Sequence[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _sentence(text: str) -> str:
    text = text.strip()
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


__all__ = ["ALONE", "ASKS", "CIRCLE_LIMIT", "RETRIED_KINDS", "Case", "Decided", "said"]
