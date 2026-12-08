"""Which route a task takes, and the facts that chose it (ADR-0041 section 1).

The facts a route may name are listed in ``foreman.definitions.routes``. Here
they are read off a real task: its labels and criteria, the number of times
each step has been visited, and what its branch changed. What a change is: the
paths changed between the merge base of the task's branch with the default
branch and the branch's head, a rename counting as both its paths. Git is
asked once, and only when a route asks.

Every place that moves a task along its workflow chooses its route here
(``resolve_route``): the engine after a step, a person's decision at a gate,
the branch-moved retest, and what a card says a decision leads to. Choosing
the first route instead skipped what the workflow required (sprint 69 review:
a gate's approval took ``when ["label:hotfix"]`` for a task without the label).
It lives below the engine for that reason, beside the records it writes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..definitions.routes import (
    CHANGED,
    CHANGED_ONLY,
    FROZEN_TOUCHED,
    LABEL,
    NO_CRITERIA,
    PLANNED,
    VISITS,
    Fact,
    parse_fact,
)
from ..definitions.routes import route_line
from ..definitions.workflows import WorkflowDefinition, WorkflowTransition
from ..domain.labels import changed_in, changed_only_in, groups_of_paths
from ..domain.models import Project, Task
from ..domain.transitions import RouteRecord
from ..domain.settings import settings_of
from ..repo.frozen import judge_touched
from ..repo.git import GitError, branch_changes, head_sha, merge_base
from .plans import applied_plan_run_ids

#: The event a route chosen by facts is recorded with.
ROUTE_TAKEN_EVENT = "workflow.route_taken"

#: The most paths a route's record lists of each kind; the count is kept whole.
RECORDED_PATHS_CAP = 50


class TaskFacts:
    """The facts of one task, read when a route asks."""

    def __init__(
        self,
        project: Project,
        task: Task,
        *,
        store: Any = None,
        plan_applied: bool | None = None,
        frozen_touched: bool | None = None,
    ) -> None:
        self.project = project
        self.task = task
        #: The store the ``planned`` fact reads the task's events from; or the
        #: answer itself, when a caller already has it (``plan_applied``).
        self.store = store
        self._plan_applied = plan_applied
        #: The answer to ``frozen_touched`` when a caller supposes it (a cap's
        #: reason names the step as it will be once the change is accepted).
        self._frozen_touched_answer = frozen_touched
        self._groups_of_paths: dict[str, frozenset[str]] | None = None
        #: What the change facts were read from, once read: the branch's head
        #: and merge base, and the project's path groups at that moment.
        self._head: str | None = None
        self._merge_base: str | None = None
        self._path_groups: dict[str, tuple[str, ...]] = {}

    def holds(self, fact: Fact) -> bool:
        """Whether the fact holds, ``not:`` included."""

        return self._base(fact) != fact.negated

    def value(self, fact: Fact) -> Any:
        """The value the fact was read as, for the record: a count for ``visits:``, else whether it held."""

        if fact.kind == VISITS:
            return int(self.task.step_visit_counts.get(fact.names[0], 0))
        return self.holds(fact)

    def _base(self, fact: Fact) -> bool:
        if fact.kind == NO_CRITERIA:
            return not (self.task.acceptance_criteria or "").strip()
        if fact.kind == LABEL:
            return fact.names[0] in (self.task.labels or [])
        if fact.kind == PLANNED:
            return self._planned()
        if fact.kind == VISITS:
            return int(self.task.step_visit_counts.get(fact.names[0], 0)) >= fact.count
        if fact.kind == FROZEN_TOUCHED:
            # By content, as the merge judges it, not from a record kept as steps ended.
            return self._frozen_touched()
        if fact.kind == CHANGED:
            return changed_in(self._changed(), fact.names[0])
        if fact.kind == CHANGED_ONLY:
            return changed_only_in(self._changed(), fact.names)
        raise ValueError(f"Unsupported fact {fact.text!r}.")

    def _planned(self) -> bool:
        """Whether a plan was applied to the task: an event, read once."""

        if self._plan_applied is None:
            if self.store is None:
                raise ValueError("The fact `planned` is read from the task's events: give the facts a store.")
            self._plan_applied = bool(applied_plan_run_ids(self.store.list_events(task_id=self.task.id)))
        return self._plan_applied

    def _frozen_touched(self) -> bool:
        if self._frozen_touched_answer is not None:
            return self._frozen_touched_answer
        if not self.task.frozen:
            return False
        try:
            return bool(judge_touched(self.project.repo_path, self.task, self.project.default_branch))
        except GitError as exc:
            raise GitError(
                f"Could not judge the task's frozen files, which a route depends on: {exc}"
            ) from exc

    def _changed(self) -> dict[str, frozenset[str]]:
        if self._groups_of_paths is None:
            paths: list[str] = []
            branch = self.task.branch_name
            head = head_sha(self.project.repo_path, f"refs/heads/{branch}") if branch else None
            if head:
                try:
                    # The commit read, not the branch name: the record names
                    # what was compared even if the branch moves meanwhile.
                    changes = branch_changes(
                        self.project.repo_path,
                        base_branch=self.project.default_branch,
                        branch_name=head,
                    )
                except GitError as exc:
                    raise GitError(
                        f"Could not read what branch {branch!r} changed, which a route depends on: {exc}"
                    ) from exc
                # A rename is a change of both its paths: moving code out of
                # ``src`` into ``docs`` is not "only docs changed".
                paths = [
                    path
                    for change in changes
                    for path in (change.old_path, change.path)
                    if path
                ]
                self._merge_base = merge_base(self.project.repo_path, self.project.default_branch, head)
            self._head = head
            self._path_groups = {
                name: tuple(patterns)
                for name, patterns in settings_of(self.project).path_groups.items()
            }
            self._groups_of_paths = groups_of_paths(paths, self._path_groups)
        return self._groups_of_paths

    def changes_read(self, facts: Iterable[Fact]) -> dict[str, Any] | None:
        """What the change facts among ``facts`` were read from, for the record.

        None when none of them asks what changed. Otherwise the branch's head
        and merge base, the groups those facts name with their patterns as
        evaluated, the changed paths that fell in those groups and those that
        fell in none of them (each capped, with its count).
        """

        named = list(
            dict.fromkeys(
                name
                for fact in facts
                if fact.kind in (CHANGED, CHANGED_ONLY)
                for name in fact.names
            )
        )
        if not named:
            return None
        by_path = self._changed()
        wanted = frozenset(named)
        matched = [path for path, groups in by_path.items() if groups & wanted]
        other = [path for path, groups in by_path.items() if not groups & wanted]
        return {
            "head": self._head,
            "base": self._merge_base,
            "groups": {name: list(self._path_groups.get(name, ())) for name in named},
            "paths": matched[:RECORDED_PATHS_CAP],
            "paths_total": len(matched),
            "other_paths": other[:RECORDED_PATHS_CAP],
            "other_paths_total": len(other),
        }


@dataclass(frozen=True, slots=True)
class RouteChoice:
    """The route taken, and the facts that chose it."""

    transition: WorkflowTransition
    #: Facts of the route taken that held (none for the default).
    held: tuple[str, ...]
    #: For the default: the facts of the routes before it that did not hold.
    not_held: tuple[str, ...]
    default: bool
    #: How many routes there were from the step on that trigger.
    routes: int
    #: What the change facts tried were read from (``TaskFacts.changes_read``),
    #: or None when no route tried asked what changed.
    changes: Mapping[str, Any] | None = None
    #: Each fact tried, with the value it was read as (``TaskFacts.value``).
    values: Mapping[str, Any] | None = None
    #: The step the default route (the one with no ``when``) goes to.
    default_step: str | None = None

    def record(self) -> RouteRecord:
        """What the transition this route makes records of it (``domain/transitions.py``)."""

        facts: dict[str, Any] = {
            "trigger": self.transition.trigger,
            "when": list(self.transition.when),
            "default": self.default,
            "held": list(self.held),
            "not_held": list(self.not_held),
            "values": dict(self.values or {}),
        }
        if self.changes is not None:
            facts["changes"] = dict(self.changes)
        return RouteRecord(facts=facts, default_step=self.default_step)


def route_record(choice: "RouteChoice | None") -> RouteRecord | None:
    """The record a move keeps of the route a condition chose, or None when none chose it."""

    return choice.record() if choice is not None else None


def choose_route(
    workflow: WorkflowDefinition, step: str, trigger: str, facts: TaskFacts
) -> RouteChoice | None:
    """The route taken from a step on a trigger, or None when there is none.

    Routes are tried in the file's order and the first whose facts all hold is
    taken; the default (no ``when``) is last, so it is taken when no other is.
    A route with no facts to choose among is returned without reading anything.
    """

    routes = workflow.routes_from(step, trigger)
    if not routes:
        return None
    not_held: list[str] = []
    tried: list[Fact] = []
    values: dict[str, Any] = {}
    default_step = next((route.to_step for route in routes if not route.when), None)
    for route in routes:
        parsed = [parse_fact(text) for text in route.when]
        results = [(fact, facts.holds(fact)) for fact in parsed]
        tried.extend(parsed)
        for fact in parsed:
            values[fact.text] = facts.value(fact)
        if all(holds for _, holds in results):
            return RouteChoice(
                transition=route,
                held=tuple(fact.text for fact, _ in results),
                not_held=tuple(dict.fromkeys(not_held)) if not route.when else (),
                default=not route.when,
                routes=len(routes),
                changes=facts.changes_read(tried),
                values=values,
                default_step=default_step,
            )
        not_held.extend(fact.text for fact, holds in results if not holds)
    # A workflow is validated to end in a default; if one did not, nothing is taken.
    return None


def resolve_route(
    workflow: WorkflowDefinition,
    project: Project,
    task: Task,
    step: str,
    trigger: str,
    *,
    store: Any,
    plan_applied: bool | None = None,
    frozen_touched: bool | None = None,
) -> tuple[WorkflowTransition | None, RouteChoice | None]:
    """The transition a task takes from a step on a trigger, and the choice when facts decided it.

    Where the routes name no facts, the one route is taken and there is no
    choice to record; where they do, the first whose facts all hold. ``store``
    is where facts that read the task's history (``planned``) look.
    ``plan_applied`` and ``frozen_touched`` answer those facts instead of
    reading them, for a caller that supposes them.
    """

    routes = workflow.routes_from(step, trigger)
    if not routes:
        return None, None
    if not any(route.when for route in routes):
        return routes[0], None
    choice = choose_route(
        workflow, step, trigger,
        TaskFacts(project, task, store=store, plan_applied=plan_applied, frozen_touched=frozen_touched),
    )
    return (choice.transition if choice is not None else None), choice


def record_route_taken(records: Any, task: Task, step: str, choice: RouteChoice) -> None:
    """Record on the task which route was taken and the facts that chose it.

    A line in the task's Activity, with the event it is made from: the
    route, the facts that held, and for the default the facts that did not.
    Where a route asked what changed, the event also holds what that was read
    from (``changes``), so the record does not depend on the project's path
    groups as they are later.
    """

    route = choice.transition
    line = route_line(to_step=route.to_step, default=choice.default, held=choice.held)
    recorded = records.create_system_run(task, workflow_step=step, outcome="success", detail=line)
    payload: dict[str, Any] = {
        "from_step": step,
        "to_step": route.to_step,
        "trigger": route.trigger,
        "default": choice.default,
        "routes": choice.routes,
        "when": list(route.when),
        "held": list(choice.held),
        "not_held": list(choice.not_held),
        "reason": line,
    }
    if choice.changes is not None:
        payload["changes"] = dict(choice.changes)
    records.emit_event(recorded, ROUTE_TAKEN_EVENT, payload)
