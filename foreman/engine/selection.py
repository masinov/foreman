"""Choosing the task an engine works on next (spec §6.2, ADR-0028)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from ..domain.models import Project, Sprint, Task
from ..domain.start_waits import StartWait
from ..mutations import MutationError, Mutations
from ..history.subjects import move_subject
from ..store import ForemanStore
from .errors import OrchestratorError
from ..domain.holds import task_hold
from ..domain.labels import ALONE_LABEL
from .holds import sprint_block_over
from .leasing import TaskLeases
from .limits import resolve_project_settings
from .plan import expected_paths, latest_plan, shared_paths
from .task_writes import TaskWrites

#: The event that records Foreman taking a backlog task into a sprint itself.
PULLED_EVENT = "engine.task_pulled"


#: Why a task that could be chosen is not started (ADR-0051, proposal section 2;
#: ADR-0053 decision 6): every place is taken, it depends on a task not done or
#: is in a chain of dependencies with a task under way or waiting for a person,
#: its plan's expected files meet those of such a task, it or such a task runs
#: alone, a block of the project's scope (or, with one place, a task at a
#: gate) holds the project's queue, or the engine waits for the running tasks
#: to end and then restarts onto newer code (ADR-0058).
SkipReason = Literal["places_taken", "depends_on", "overlaps", "alone", "queue_held", "new_code"]


@dataclass(frozen=True, slots=True)
class SkippedTask:
    """A task the choice passed over, and why."""

    task: Task
    reason: SkipReason
    #: The ids of the tasks it waits for: the dependencies not done, the
    #: tasks under way or waiting it conflicts with, or the tasks holding the
    #: queue; empty for ``places_taken``.
    waits_for: tuple[str, ...] = ()
    #: For ``overlaps``: the expected paths the two plans meet on.
    paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TaskChoice:
    """The tasks to start, in the order given, and every other one with its reason."""

    start: tuple[Task, ...] = ()
    skipped: tuple[SkippedTask, ...] = ()

    def reason_for(self, task_id: str) -> SkippedTask | None:
        return next((skip for skip in self.skipped if skip.task.id == task_id), None)


@dataclass(frozen=True, slots=True)
class PlaceChoice:
    """What a pass with several places starts now (ADR-0051 decisions 2 and 3).

    ``start`` are leased, in the order to start them: part-way tasks first
    (they hold their place already), then new ones. ``holding`` are the
    tasks that hold a place without running: at a gate, waiting for their
    step's resources or for a backend, or marked under way with no step.
    ``skipped`` are the tasks that could start and may not, with why. A task
    blocked or waiting for an answer holds no place and is in none of them:
    it counts in what conflicts (ADR-0053 decision 6).
    """

    start: tuple[Task, ...] = ()
    holding: tuple[Task, ...] = ()
    skipped: tuple[SkippedTask, ...] = ()


def _dependency_closure(task: Task, known: Mapping[str, Task]) -> set[str]:
    """Every task ``task`` depends on, directly or through a chain of ``known`` tasks."""

    seen: set[str] = set()
    stack = list(task.depends_on_task_ids or [])
    while stack:
        dependency_id = stack.pop()
        if dependency_id in seen or dependency_id == task.id:
            continue
        seen.add(dependency_id)
        dependency = known.get(dependency_id)
        if dependency is not None:
            stack.extend(dependency.depends_on_task_ids or [])
    return seen


def waiting_tasks(sprint_tasks: Iterable[Task], holding: Iterable[str] = ()) -> list[Task]:
    """The blocked tasks that hold no place: they still count in what conflicts.

    A task that asked a question, or is blocked for a person (by a failure,
    a person's Block, a limit), gives its place back and holds the tasks
    that depend on it or conflict with it (ADR-0053 decision 6, amending
    ADR-0051 decisions 2 and 3). ``holding`` are the ids of the tasks that
    keep their place: at a gate.
    """

    kept = set(holding)
    return [task for task in sprint_tasks if task.status == "blocked" and task.id not in kept]


def queue_holders(sprint_tasks: Iterable[Task]) -> list[Task]:
    """The blocked tasks whose block has the project's scope: nothing new starts beside them.

    A paused one lets the queue go, as a paused gate does (ADR-0043).
    """

    return [
        task
        for task in sprint_tasks
        if task.status == "blocked"
        and task.block is not None
        and task.block.holds_the_project
        and task_hold(task) is None
    ]


def choose_tasks(
    candidates: Sequence[Task],
    *,
    under_way: Sequence[Task] = (),
    waiting: Sequence[Task] = (),
    places: int,
    known: Mapping[str, Task] | None = None,
    expected_files: Mapping[str, Sequence[str]] | None = None,
) -> TaskChoice:
    """The tasks to start among ``candidates``, and for each other one why not (ADR-0051).

    ``candidates`` are in the order they would be started (part-way tasks
    first, then the sprint's in its order): sprint order is only a start
    order. ``under_way`` are the tasks that hold a place now, and ``places``
    the number of places free. ``waiting`` are the tasks that hold no place
    and still count in what conflicts (``waiting_tasks``: a question, a
    block). ``known`` maps a task id to the task, for the
    dependencies and their chains (the candidates and the tasks under way
    are known already); a dependency it does not hold is taken as not done.
    ``expected_files`` maps a task id to its plan's expected files; a task
    with no plan has no entry, and runs beside any other.

    A candidate is skipped, with the first of these that holds:

    - ``depends_on``: it was not started yet and a task it depends on is not
      done; or it depends on a task under way or waiting, or a task under
      way depends on it, directly or through a chain. A waiting task that
      depends on it does not hold it: what a waiting task waits for goes on;
    - ``alone``: it carries the ``alone`` label and a task is under way, or
      such a task carries it. ``alone`` means nothing else moves while the
      task runs, and a waiting task does not move: it neither holds a task
      labelled ``alone`` nor, labelled so, holds another. Once it goes on it
      is a candidate again, and waits for the tasks under way;
    - ``overlaps``: its expected files meet those of a task under way or
      waiting, on the same path or on a directory and a path below it;
    - ``places_taken``: no place is free.

    A task chosen counts as under way for the candidates after it. A task
    already part-way (``in_progress``) is not held by its own dependencies:
    it was started once they were met. Nothing is read or written.
    """

    tasks: dict[str, Task] = dict(known or {})
    for task in (*under_way, *waiting, *candidates):
        tasks.setdefault(task.id, task)
    files = expected_files or {}
    # A waiting task conflicts as one under way does; it takes no place.
    running: list[Task] = list(under_way)
    placed = {task.id for task in running}
    waits = {task.id for task in waiting if task.id not in placed}
    running += [task for task in waiting if task.id in waits]
    free = max(0, places)
    start: list[Task] = []
    skipped: list[SkippedTask] = []
    closures: dict[str, set[str]] = {}

    def closure(task: Task) -> set[str]:
        if task.id not in closures:
            closures[task.id] = _dependency_closure(task, tasks)
        return closures[task.id]

    for task in candidates:
        skip = _conflict(task, running, waits, tasks, files, closure)
        if skip is None and len(start) >= free:
            skip = SkippedTask(task, "places_taken")
        if skip is not None:
            skipped.append(skip)
            continue
        start.append(task)
        running.append(task)
    return TaskChoice(start=tuple(start), skipped=tuple(skipped))


def _conflict(
    task: Task,
    running: Sequence[Task],
    waits: set[str],
    tasks: Mapping[str, Task],
    files: Mapping[str, Sequence[str]],
    closure: Callable[[Task], set[str]],
) -> SkippedTask | None:
    """Why ``task`` may not start beside ``running``, or None when it may.

    ``waits`` are the ids of the tasks in ``running`` that hold no place
    (blocked, or waiting for an answer): they hold what depends on them and
    what their plans overlap, not what they wait for, and not on ``alone``.
    """

    if task.status != "in_progress":
        unmet = [
            dependency_id
            for dependency_id in task.depends_on_task_ids or []
            if (tasks.get(dependency_id) is None or tasks[dependency_id].status != "done")
        ]
        if unmet:
            return SkippedTask(task, "depends_on", tuple(unmet))
    chained = tuple(
        other.id
        for other in running
        if other.id in closure(task) or (other.id not in waits and task.id in closure(other))
    )
    if chained:
        return SkippedTask(task, "depends_on", chained)
    moving = [other for other in running if other.id not in waits]
    if moving and ALONE_LABEL in (task.labels or []):
        return SkippedTask(task, "alone", tuple(other.id for other in moving))
    alone = tuple(other.id for other in moving if ALONE_LABEL in (other.labels or []))
    if alone:
        return SkippedTask(task, "alone", alone)
    own = files.get(task.id)
    if own:
        waits_for: list[str] = []
        met: set[str] = set()
        for other in running:
            shared = shared_paths(own, files.get(other.id) or ())
            if shared:
                waits_for.append(other.id)
                met.update(shared)
        if waits_for:
            return SkippedTask(task, "overlaps", tuple(waits_for), tuple(sorted(met)))
    return None


def planned_files(store: ForemanStore, task: Task) -> tuple[str, ...] | None:
    """The expected files of the task's applied plan, or None when it has none."""

    found = latest_plan(store.list_runs(task_id=task.id), store.list_events(task_id=task.id))
    return expected_paths(found[1]) if found else None


def known_tasks(store: ForemanStore, tasks: Iterable[Task]) -> dict[str, Task]:
    """``tasks`` by id, with every task they depend on through a chain, read from the store."""

    known = {task.id: task for task in tasks}
    pending = [d for task in known.values() for d in task.depends_on_task_ids or []]
    while pending:
        dependency_id = pending.pop()
        if dependency_id in known:
            continue
        dependency = store.get_task(dependency_id)
        if dependency is not None:
            known[dependency_id] = dependency
            pending.extend(dependency.depends_on_task_ids or [])
    return known


def pulled_task_ids(store: ForemanStore, sprint: Sprint) -> list[str]:
    """The tasks Foreman took from the backlog into this sprint on its own, oldest first."""

    return store.event_task_ids(sprint.project_id, PULLED_EVENT, sprint_id=sprint.id)


def backlog_ready_for_foreman(store: ForemanStore, project: Project) -> list[Task]:
    """Accepted backlog work Foreman may start, in the order it would take it.

    Higher priority first, then the order it was filed in. A task that waits
    for another is ready only once that one is done.
    """

    backlog = store.get_backlog(project.id)
    if backlog is None:
        return []
    ready = []
    for task in store.list_tasks(sprint_id=backlog.id):
        if task.status != "todo":
            continue
        if unmet_dependencies(store, task):
            continue
        ready.append(task)
    return sorted(ready, key=lambda task: (-task.priority, task.order_index))


def unmet_dependencies(
    store: ForemanStore,
    task: Task,
    tasks_by_id: Mapping[str, Task] | None = None,
) -> list[str]:
    """The ids of the tasks ``task`` waits for that are not done, in its order.

    Only a done task lets the one waiting for it start. A dependency that no
    longer exists is listed too: it can never be done, so the task waits.
    """

    unmet: list[str] = []
    for dependency_id in task.depends_on_task_ids or []:
        dependency = (tasks_by_id or {}).get(dependency_id) or store.get_task(dependency_id)
        if dependency is None or dependency.status != "done":
            unmet.append(dependency_id)
    return unmet


def describe_unmet_dependencies(store: ForemanStore, task: Task) -> str | None:
    """"FOR-3 waits for FOR-1 (todo), FOR-2 (in_progress)", or None when it waits for nothing."""

    unmet = unmet_dependencies(store, task)
    if not unmet:
        return None
    named = []
    for dependency_id in unmet:
        dependency = store.get_task(dependency_id)
        named.append(
            f"{dependency.task_key or dependency.id} ({dependency.status})"
            if dependency is not None
            else f"{dependency_id} (deleted)"
        )
    return f"{task.task_key or task.id} waits for {', '.join(named)}"


class TaskSelector:
    """Picks, and leases, the next runnable task of a project."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        leases: TaskLeases,
        tasks: TaskWrites,
        block_task_for_error: Callable[..., None],
    ) -> None:
        self.store = store
        self.leases = leases
        self.tasks = tasks
        self.block_task_for_error = block_task_for_error

    def select_next_task(
        self,
        project: Project,
        *,
        waits_for_backend: Callable[[Task], bool] | None = None,
        waits_for_resources: Callable[[Task], bool] | None = None,
    ) -> Task | None:
        """Return the next runnable task for one project.

        What a person planned into the active sprint comes first. A project
        whose ``task_selection_mode`` is ``autonomous`` lets Foreman start
        backlog work on its own: when nothing planned can run, the next
        accepted backlog task is taken into the active sprint, up to
        ``max_autonomous_tasks`` per sprint (ADR-0028).

        ``waits_for_backend`` says whether a task's next step (a task not
        started: its workflow's first step) needs a backend whose usage
        window is spent. Such a task is passed over, part-way or not, and the
        others go on (ADR-0051).

        ``waits_for_resources`` says whether a task part-way still waits for
        the resources of its step (ADR-0051 decision 9). Such a task keeps
        its place: it is passed over, and no task starts in its place.
        """

        selection_mode = resolve_project_settings(project).task_selection_mode
        if selection_mode not in ("directed", "autonomous"):
            raise OrchestratorError(
                f"Task selection mode {selection_mode!r} is not implemented."
            )

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None:
            return None
        # A block on the sprint or the workspace holds all of it (ADR-0043).
        if sprint_block_over(self.store, sprint) is not None:
            return None
        self._apply_left_block_requests(sprint)
        sprint_tasks = self.store.list_tasks(sprint_id=sprint.id)
        tasks_by_id = {task.id: task for task in sprint_tasks}
        # A paused task, or one being blocked, is skipped: the sprint goes on
        # with what does not wait for it (ADR-0043 amends ADR-0039).
        held = {task.id for task in sprint_tasks if task_hold(task) is not None}
        # A task part-way holds its place: it is resumed before anything starts.
        part_way = [
            task
            for task in sprint_tasks
            if task.status == "in_progress"
            and task.workflow_current_step
            and task.id not in held
            and not (waits_for_backend is not None and waits_for_backend(task))
        ]
        # One whose step waits for its resources keeps its place, and is
        # taken again when it may take them, in its turn.
        waiting_for_resources = [
            task
            for task in part_way
            if waits_for_resources is not None and waits_for_resources(task)
        ]
        part_way = [task for task in part_way if task not in waiting_for_resources]
        if part_way:
            task = choose_tasks(part_way, places=1).start[0]
            # For resumption, try to acquire the lease. If the old holder is
            # still alive (lease not expired), skip this task to avoid stealing
            # work. If the lease has expired, we take it over.
            if self.leases.acquire(task, project) is None:
                return None  # Another orchestrator holds an active lease.
            return task
        # A task marked under way that has no step yet takes the one place.
        under_way = [
            task
            for task in sprint_tasks
            if task.status == "in_progress"
            and not task.workflow_current_step
            and task.id not in held
        ] + waiting_for_resources
        places = max(0, 1 - len(under_way))
        todo = [task for task in sprint_tasks if task.status == "todo" and task.id not in held]
        if not places:
            self._explain_waits(project, sprint_tasks, todo, under_way=under_way)
            return None
        holders = queue_holders(sprint_tasks)
        if holders:
            # A block of the project's scope holds the queue: nothing new
            # starts until it ends (ADR-0053 decision 6).
            self._explain_waits(project, sprint_tasks, todo, under_way=under_way, held_by=holders)
            return None
        candidates: list[Task] = []
        for task in todo:
            if waits_for_backend is not None and waits_for_backend(task):
                # Its next step needs a backend whose usage window is spent:
                # it starts when the window resets, and tasks whose next step
                # is another backend's, or a built-in (a merge to make again,
                # say), go on.
                continue
            cancelled = self.cancelled_dependencies(task, tasks_by_id)
            if cancelled:
                # The prerequisite will never be delivered. Running the task
                # anyway would build on work that does not exist; park it for
                # a person to re-plan instead.
                self.block_task_for_error(
                    task.id,
                    "Dependency cancelled: "
                    + ", ".join(cancelled)
                    + ". Re-plan the task, then `foreman task unblock` it or cancel it.",
                    attention_trigger="dependency_cancelled",
                )
                continue
            candidates.append(task)
        skipped: tuple[SkippedTask, ...] = ()
        if candidates:
            # With one place nothing is under way here. A task blocked or
            # waiting for an answer holds no place and still counts in what
            # conflicts (ADR-0053 decision 6): its expected files are read,
            # and the candidates', when there is one.
            known = known_tasks(self.store, sprint_tasks)
            waiting = waiting_tasks(sprint_tasks)
            files = (
                {
                    task.id: planned
                    for task in (*waiting, *candidates)
                    if (planned := planned_files(self.store, task))
                }
                if waiting
                else {}
            )
            refused: set[str] = set()
            while True:
                choice = choose_tasks(
                    [task for task in candidates if task.id not in refused],
                    under_way=under_way,
                    waiting=waiting,
                    places=places,
                    known=known,
                    expected_files=files,
                )
                skipped = choice.skipped
                if not choice.start:
                    break
                task = choice.start[0]
                # Lease the task before returning it. If denied, another
                # orchestrator holds it — skip to the next candidate.
                if self.leases.acquire(task, project) is not None:
                    self._record_waits(project, skipped, holding=[task.id])
                    return task
                refused.add(task.id)
        self._record_waits(project, skipped)
        if selection_mode == "autonomous":
            return self.pull_from_backlog(
                project, sprint, waits_for_backend=waits_for_backend
            )
        return None

    def select_for_places(
        self,
        project: Project,
        *,
        places: int,
        running_ids: Iterable[str] = (),
        at_gate: Iterable[str] = (),
        requested: Sequence[str] = (),
        waits_for_backend: Callable[[Task], bool] | None = None,
        waits_for_resources: Callable[[Task], bool] | None = None,
    ) -> PlaceChoice:
        """The tasks to start in the free places of ``places``, leased (ADR-0051).

        ``running_ids`` are the tasks running in a place now, and ``at_gate``
        those stopped at a gate for a person's decision: each holds its
        place. A task part-way whose step waits for its resources or for a
        spent backend holds its place too, and so does one marked under way
        with no step yet. A paused task gives its place back, and so does
        one that asked a question or is blocked: those still count in what
        conflicts (``waiting_tasks``), and a block of the project's scope
        lets nothing new start (ADR-0053 decision 6). A part-way task, an
        answered or unblocked one among them, is started again first,
        while a place is free for it; then the sprint's ``todo`` tasks in
        their order (``requested`` first: "Run next" takes the next free
        place and waits for one), each only when it conflicts with no task
        under way (``choose_tasks``). In autonomous mode a place left free
        takes the next backlog task, under the same rules.
        """

        selection_mode = resolve_project_settings(project).task_selection_mode
        if selection_mode not in ("directed", "autonomous"):
            raise OrchestratorError(
                f"Task selection mode {selection_mode!r} is not implemented."
            )
        sprint = self.store.get_active_sprint(project.id)
        if sprint is None or sprint_block_over(self.store, sprint) is not None:
            return PlaceChoice()
        running_set = set(running_ids)
        self._apply_left_block_requests(sprint, in_places=running_set)
        sprint_tasks = self.store.list_tasks(sprint_id=sprint.id)
        gate_set = set(at_gate)
        asked = {task_id: index for index, task_id in enumerate(requested)}

        def in_turn(tasks: list[Task]) -> list[Task]:
            # Asked for first, in the order asked; the rest as they are.
            return sorted(tasks, key=lambda task: asked.get(task.id, len(asked)))

        held = {task.id for task in sprint_tasks if task_hold(task) is not None}
        running = [task for task in sprint_tasks if task.id in running_set]
        holding: list[Task] = [
            task
            for task in sprint_tasks
            if task.id in gate_set and task.id not in running_set and task.id not in held
        ]
        resumable: list[Task] = []
        for task in sprint_tasks:
            if task.id in running_set or task.id in held or task.status != "in_progress":
                continue
            if (
                not task.workflow_current_step
                or (waits_for_backend is not None and waits_for_backend(task))
                or (waits_for_resources is not None and waits_for_resources(task))
            ):
                holding.append(task)
                continue
            resumable.append(task)

        todo = [task for task in sprint_tasks if task.status == "todo" and task.id not in held]
        start: list[Task] = []
        for task in in_turn(resumable):
            # A part-way task holds its place already; it is not checked for
            # conflicts again. Above the number of places (lowered since it
            # started), it waits, holding its place.
            if len(running) + len(start) >= places:
                holding.append(task)
                continue
            if self.leases.acquire(task, project) is not None:
                start.append(task)
        holders = queue_holders(sprint_tasks)
        if holders:
            # A block of the project's scope holds the queue: what is under
            # way goes on, and nothing new starts (ADR-0053 decision 6).
            self._explain_waits(
                project, sprint_tasks, todo, under_way=[*running, *holding, *start], held_by=holders
            )
            return PlaceChoice(start=tuple(start), holding=tuple(holding))
        free = places - len(running) - len(holding) - len(start)
        if free <= 0:
            self._explain_waits(project, sprint_tasks, todo, under_way=[*running, *holding, *start])
            return PlaceChoice(start=tuple(start), holding=tuple(holding))

        tasks_by_id = {task.id: task for task in sprint_tasks}
        candidates: list[Task] = []
        for task in todo:
            if waits_for_backend is not None and waits_for_backend(task):
                continue
            cancelled = self.cancelled_dependencies(task, tasks_by_id)
            if cancelled:
                self.block_task_for_error(
                    task.id,
                    "Dependency cancelled: "
                    + ", ".join(cancelled)
                    + ". Re-plan the task, then `foreman task unblock` it or cancel it.",
                    attention_trigger="dependency_cancelled",
                )
                continue
            candidates.append(task)
        candidates = in_turn(candidates)
        under_way = [*running, *holding, *start]
        # A task blocked or waiting for an answer holds no place, and still
        # counts in what conflicts (ADR-0053 decision 6).
        waiting = waiting_tasks(sprint_tasks, holding=[task.id for task in under_way])
        known = known_tasks(self.store, sprint_tasks)
        files = {
            task.id: planned
            for task in (*under_way, *waiting, *candidates)
            if (planned := planned_files(self.store, task))
        } if candidates else {}
        choice = choose_tasks(
            candidates,
            under_way=under_way,
            waiting=waiting,
            places=free,
            known=known,
            expected_files=files,
        )
        started_new = 0
        for task in choice.start:
            if self.leases.acquire(task, project) is not None:
                start.append(task)
                started_new += 1
        free -= started_new
        self._record_waits(
            project, choice.skipped, holding=[task.id for task in (*running, *holding, *start)]
        )
        if (
            free > 0
            and selection_mode == "autonomous"
            and not any(skip.reason == "places_taken" for skip in choice.skipped)
        ):
            pulled = self.pull_from_backlog(project, sprint, waits_for_backend=waits_for_backend)
            if pulled is not None:
                if choose_tasks(
                    [pulled], under_way=[*under_way, *start], waiting=waiting, places=1, known=known
                ).start:
                    start.append(pulled)
                else:
                    # In the sprint now, it starts in its turn.
                    self.leases.release(pulled, project)
        return PlaceChoice(start=tuple(start), holding=tuple(holding), skipped=choice.skipped)

    def explain_waits(self, project: Project, holding: Sequence[Task]) -> None:
        """Record why each task not started waits while ``holding`` take every place.

        With one place, a task at a gate holds the queue: the pass starts
        nothing, and says so for each task, naming a conflict first.
        """

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None:
            return
        sprint_tasks = self.store.list_tasks(sprint_id=sprint.id)
        todo = [task for task in sprint_tasks if task.status == "todo" and task_hold(task) is None]
        self._explain_waits(project, sprint_tasks, todo, under_way=holding)

    def explain_new_code_wait(
        self, project: Project, *, running_ids: Sequence[str], at_gate: Collection[str] = ()
    ) -> None:
        """Record why each task not started waits while newer code waits for ``running_ids`` to end.

        No place is given out then, free or not. A task's own reason (a
        dependency, a conflict) and a block that holds the queue are named
        first: they hold it after the restart too.
        """

        sprint = self.store.get_active_sprint(project.id)
        if sprint is None or sprint_block_over(self.store, sprint) is not None:
            return
        sprint_tasks = self.store.list_tasks(sprint_id=sprint.id)
        held = {task.id for task in sprint_tasks if task_hold(task) is not None}
        under_way = [
            task
            for task in sprint_tasks
            if task.id in running_ids
            or (task.id not in held and (task.status == "in_progress" or task.id in at_gate))
        ]
        self._explain_waits(
            project,
            sprint_tasks,
            [task for task in sprint_tasks if task.status == "todo" and task.id not in held],
            under_way=under_way,
            held_by=queue_holders(sprint_tasks),
            restarts_after=running_ids,
        )

    def _explain_waits(
        self,
        project: Project,
        sprint_tasks: Sequence[Task],
        todo: Sequence[Task],
        *,
        under_way: Sequence[Task],
        held_by: Sequence[Task] = (),
        restarts_after: Sequence[str] = (),
    ) -> None:
        """Record why each of ``todo`` waits when none may start.

        A conflict with a task under way or waiting is named first (the
        task's own reason); otherwise ``held_by`` hold the project's queue,
        or the engine restarts onto newer code once the tasks
        ``restarts_after`` end, or every place is taken by ``under_way``.
        """

        waiting = waiting_tasks(sprint_tasks, holding=[task.id for task in under_way])
        # Only a waiting task's plan is read here: this runs on every fill
        # while the places are full, and a running task's plan would cost a
        # read of all its runs and events each time. A task that overlaps
        # one under way says the places are taken, which is as true.
        files = (
            {
                task.id: planned
                for task in (*waiting, *todo)
                if (planned := planned_files(self.store, task))
            }
            if todo and waiting
            else {}
        )
        choice = choose_tasks(
            todo,
            under_way=under_way,
            waiting=waiting,
            places=0,
            known=known_tasks(self.store, sprint_tasks),
            expected_files=files,
        )
        instead: tuple[SkipReason, tuple[str, ...]] | None = None
        if held_by:
            instead = "queue_held", tuple(task.id for task in held_by)
        elif restarts_after:
            instead = "new_code", tuple(restarts_after)
        skipped = [
            SkippedTask(skip.task, *instead)
            if instead is not None and skip.reason == "places_taken"
            else skip
            for skip in choice.skipped
        ]
        self._record_waits(project, skipped, holding=[task.id for task in under_way])

    def _record_waits(
        self,
        project: Project,
        skipped: Iterable[SkippedTask],
        *,
        holding: Sequence[str] = (),
    ) -> None:
        """Record why each task passed over waits (``domain/start_waits.py``).

        ``holding`` names the tasks that take the places, for a task that
        waits for a free one. The record is written only where it changed.
        """

        waits: dict[str, StartWait] = {}
        for skip in skipped:
            waits_for = skip.waits_for
            if skip.reason == "places_taken" and not waits_for:
                waits_for = tuple(holding)
            waits[skip.task.id] = StartWait(
                task_id=skip.task.id,
                project_id=project.id,
                reason=skip.reason,
                waits_for=tuple(waits_for),
                paths=tuple(skip.paths),
            )
        self.store.record_start_waits(project.id, waits)

    def _apply_left_block_requests(
        self, sprint: Sprint, *, in_places: Collection[str] = ()
    ) -> None:
        """Block the tasks whose requested Block outlived the step it waited for.

        A Block waits for the running step to end (``block_requested``). A
        step that was cut (a Stop, a shutdown, a crash) never reaches the
        point where the engine applies it, so the next choice of a task does.

        ``in_places`` are the tasks running in a place now. Each is its
        place's to block, before its next step, also between two of its runs:
        the place holds the task in memory, and its next save would undo a
        Block applied here (FOR-F64). One whose place ends without applying
        it is blocked by the next choice after that.
        """

        running = {
            run.task_id
            for run in self.store.list_runs(project_id=sprint.project_id, status="running")
        }
        for task in self.store.list_tasks(sprint_id=sprint.id):
            if task.block_requested and task.id not in running and task.id not in in_places:
                # The cut step's range is checked before the Block is applied.
                Mutations(self.store, via="engine").settle_requested_block(task)
                self.store.apply_requested_block(
                    task.id,
                    subject=move_subject(self.store, self.store.get_project(task.project_id), task),
                )

    def pull_from_backlog(
        self,
        project: Project,
        sprint: Sprint,
        *,
        waits_for_backend: Callable[[Task], bool] | None = None,
    ) -> Task | None:
        """Take the next accepted backlog task into the active sprint, if Foreman may.

        The limit per sprint is what bounds an agent filing work that Foreman
        then starts, which files more: each turn of that loop uses one. A
        task whose first step needs a backend whose usage window is spent
        (``waits_for_backend``) stays in the backlog until it resets.
        """

        limit = resolve_project_settings(project).max_autonomous_tasks
        if len(pulled_task_ids(self.store, sprint)) >= limit:
            return None
        for candidate in backlog_ready_for_foreman(self.store, project):
            if waits_for_backend is not None and waits_for_backend(candidate):
                continue
            try:
                planned = Mutations(self.store, via="policy", actor="foreman").plan_tasks(
                    [candidate], sprint=sprint, pulled=True
                )
            except MutationError:
                # Someone planned, declined or changed it since it was read.
                continue
            task = planned.tasks[0]
            if self.leases.acquire(task, project) is None:
                return None
            return task
        return None

    def cancelled_dependencies(
        self,
        task: Task,
        tasks_by_id: Mapping[str, Task],
    ) -> list[str]:
        cancelled: list[str] = []
        for dependency_id in task.depends_on_task_ids:
            dependency = tasks_by_id.get(dependency_id) or self.store.get_task(dependency_id)
            if dependency is not None and dependency.status == "cancelled":
                cancelled.append(dependency.id)
        return cancelled
