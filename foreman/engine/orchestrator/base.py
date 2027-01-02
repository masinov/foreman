"""What the orchestrator is built from and what its parts share.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from ...definitions.current import EngineDefinitions
from ...domain.errors import ForemanError
from ...definitions.layers import (
    ProjectDefinitions,
    StoredTexts,
    project_definitions,
    readable_definitions,
    stored_texts,
)
from ...definitions.task_workflow import pin_task_workflow, task_workflow
from ...definitions.usable import (
    UnusableDefinition,
    queued_names,
    unusable_definitions,
    unusable_message,
)
from ...definitions.roles import RoleDefinition, RoleLoadError, branch_role_ids, write_scopes_of, ladder_room_of, default_roles_dir, load_roles
from ...definitions.workflows import (
    WorkflowDefinition,
    WorkflowLoadError,
    default_workflows_dir,
    load_workflows,
)
from ...domain.models import (
    CompletionEvidence,
    Event,
    Project,
    Task,
)
from ...history.logs import get_logger, log_event
from ...history.records import RunRecords
from ...notifications.delivery import NotificationDispatcher
from ...notifications.policy import resolve_notification_policy
from ...runner import AgyRunner, ClaudeCodeRunner, CodexRunner, process
from ...runner.base import AgentRunner as NativeAgentRunner
from ...store import ForemanStore
from ..agent_step import DEFAULT_NATIVE_STEP_HEARTBEAT_SECONDS, AgentStepRunner
from ..builtins import BuiltinExecutor
from ..day_limit import DayLimit
from ..errors import (
    DefinitionsUnusableError,
    OrchestratorError,
)
from ..evidence import EvidenceBuilder
from ..leasing import TASK_LEASE_HEARTBEAT_SECONDS, TaskLeases
from ..prompts import PromptBuilder
from ..recovery import Recovery
from ..results import (
    AgentExecutor,
)
from ..retention import Retention
from ..selection import TaskSelector
from ..signals import SignalHandler
from ...mutations.sprint_workflow import SprintSteps
from ..sprint_checks import SprintCheckRunner
from ..task_worktrees import TaskWorktrees
from ..task_writes import TaskWrites
from ..workflow_runner import WorkflowRunner

_LOGGER = get_logger("orchestrator")

#: On the project's record: stored definitions keep it from running, and no longer do.
DEFINITIONS_UNUSABLE = "engine.definitions_unusable"
DEFINITIONS_USABLE = "engine.definitions_usable"

#: How often, at most, a running step looks for approved merges to carry out.


_BRANCH_PREFIXES = {
    "feature": "feat",
    "fix": "fix",
    "refactor": "refactor",
    "docs": "docs",
    "spike": "spike",
    "chore": "chore",
}


def generate_branch_name(task: Task) -> str:
    """Generate a stable branch name for one task."""

    prefix = _BRANCH_PREFIXES.get(task.task_type, "feat")
    return f"{prefix}/{task.id}"


class OrchestratorBase:
    """The store, the definitions, the runners and the engine's parts."""

    # Minimum interval (seconds) between task-lease renewals while a native
    # runner step is streaming. The default 30s is well under the 5-minute lease
    # duration so a long Claude/Codex stream keeps the lease alive.
    _DEFAULT_NATIVE_STEP_HEARTBEAT_SECONDS = DEFAULT_NATIVE_STEP_HEARTBEAT_SECONDS

    # Maximum heartbeat age (seconds) below which a lease is still considered
    # alive for active-run recovery. If the lease's heartbeat is older than
    # this window, recovery treats the holder as gone even if the lease is
    # technically still within its ``expires_at`` window.
    _LEASE_LIVENESS_THRESHOLD_SECONDS = 60.0

    # Well inside both the 300-second lease and the 60-second liveness window
    # above; see foreman/task_lease.py.
    _TASK_LEASE_HEARTBEAT_SECONDS = TASK_LEASE_HEARTBEAT_SECONDS

    def __init__(
        self,
        store: ForemanStore,
        *,
        roles: Mapping[str, RoleDefinition] | None = None,
        workflows: Mapping[str, WorkflowDefinition] | None = None,
        agent_executor: AgentExecutor | None = None,
        agent_runners: Mapping[str, NativeAgentRunner] | None = None,
        builtin_executor: BuiltinExecutor | None = None,
        runner_sleep: Callable[[float], None] | None = None,
        utc_now: Callable[[], datetime] | None = None,
        holder_id: str | None = None,
        native_step_heartbeat_seconds: float | None = None,
        command_poll: Callable[[str], None] | None = None,
        notifier: NotificationDispatcher | None = None,
    ) -> None:
        loaded_roles = dict(roles) if roles is not None else load_roles(default_roles_dir())
        loaded_workflows = (
            dict(workflows)
            if workflows is not None
            else load_workflows(
                default_workflows_dir(),
                available_role_ids=set(loaded_roles),
                role_outcomes={
                    role_id: role.completion.outcomes
                    for role_id, role in loaded_roles.items()
                },
                branch_roles=branch_role_ids(loaded_roles), write_scopes=write_scopes_of(loaded_roles), ladder_room=ladder_room_of(loaded_roles),
                roles=loaded_roles,
            )
        )
        self.store = store
        #: Definitions handed in (tests, embedding) are used as they are;
        #: otherwise each project's own are loaded when its work starts.
        self._definitions_given = roles is not None or workflows is not None
        #: Read through views and replaced whole, never cleared and refilled,
        #: so a thread reading them during a reload sees them whole (FOR-F61).
        self.definitions = EngineDefinitions(loaded_roles, loaded_workflows)
        #: The project whose definitions are in force and the stored texts
        #: they were loaded from; None before a project's were loaded.
        self._definitions_in_force: tuple[str, StoredTexts] | None = None
        #: The same, of the definitions a pass last found its project can run
        #: with. A step may have loaded newer ones, which no check has seen.
        self._definitions_checked: tuple[str, StoredTexts] | None = None
        #: The active sprint and the workflows its queued tasks named when a
        #: pass last checked them.
        self._queued_checked: tuple[str | None, dict[str, list[str]]] | None = None
        #: By project, the unusable definitions a person was told of, by key;
        #: filled from the project's record when first asked for.
        self._told_unusable: dict[str, set[str]] = {}
        #: Why the stored definitions do not load, once said.
        self._definitions_refused: str | None = None
        self.roles = self.definitions.roles
        self.evidence = EvidenceBuilder(self.store, self.roles)
        self.workflows = self.definitions.workflows
        self.agent_executor = agent_executor
        self.agent_runners = (
            dict(agent_runners)
            if agent_runners is not None
            else {
                "claude_code": ClaudeCodeRunner(),
                "codex": CodexRunner(),
                "agy": AgyRunner(),
            }
        )
        self.builtin_executor = builtin_executor or BuiltinExecutor()
        #: Offered every persisted event; queues the announceable ones as
        #: deliveries. Injectable so a test can watch what the engine chose to
        #: announce without a transport, and so a caller that has no business
        #: notifying anyone can pass one that does nothing.
        self.notifier = notifier if notifier is not None else NotificationDispatcher(store)
        #: The notifier handed in, if any: a place (ADR-0051) shares it, and
        #: otherwise builds its own on its own store.
        self._given_notifier = notifier
        self.records = RunRecords(store, self.notifier)
        self.runner_sleep = runner_sleep
        self.utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        self.retention = Retention(store, self.records, self.utc_now)
        self.holder_id = holder_id or str(uuid4())
        if native_step_heartbeat_seconds is not None and native_step_heartbeat_seconds < 0:
            native_step_heartbeat_seconds = 0.0
        self._native_step_heartbeat_seconds = (
            native_step_heartbeat_seconds
            if native_step_heartbeat_seconds is not None
            else self._DEFAULT_NATIVE_STEP_HEARTBEAT_SECONDS
        )
        self.leases = TaskLeases(
            store, self.holder_id, heartbeat_seconds=self._TASK_LEASE_HEARTBEAT_SECONDS
        )
        #: What a project may spend in a day while the manager is in charge of it.
        self.day_limit = DayLimit(store, self.records, self.utc_now)
        #: A sprint's moves through its workflow, and its steps (ADR-0053 decision 1).
        self.sprints = SprintSteps(
            store,
            self.records,
            self.utc_now,
            definitions=self._definitions_now,
            # A sprint's check runs on the server or on a worker (``engine/sprint_checks.py``).
            checks=lambda project, sprint, place, step: SprintCheckRunner(
                self.store,
                self.records,
                executor=self.builtin_executor,
                interrupt_poll=self._poll_sprint_interrupt,
                leases=self.leases,
                day_limit=self.day_limit,
            ).run(project, sprint, place, step),
        )
        # Every task write carries the number of the lease it is made under.
        self.tasks = TaskWrites(
            store, fencing_token_for=self.leases.fencing_token_for, announce=self.records.announce
        )
        self.agent_steps = AgentStepRunner(
            agent_executor=self.agent_executor,
            agent_runners=self.agent_runners,
            leases=self.leases,
            records=self.records,
            runner_sleep=self.runner_sleep,
            utc_now=self.utc_now,
            heartbeat_seconds=self._native_step_heartbeat_seconds,
            poll_commands=self._poll_commands,
        )
        self.recovery = Recovery(
            store,
            records=self.records,
            leases=self.leases,
            tasks=self.tasks,
            utc_now=self.utc_now,
        )
        self.selector = TaskSelector(
            store,
            leases=self.leases,
            tasks=self.tasks,
            block_task_for_error=self.block_task_for_error,
        )
        self.signals = SignalHandler(
            store,
            roles=self.roles,
            records=self.records,
            leases=self.leases,
            tasks=self.tasks,
        )
        self.task_worktrees = TaskWorktrees(store, records=self.records, tasks=self.tasks)
        self.prompts = PromptBuilder(
            store,
            evidence=self.evidence,
            tasks=self.tasks,
            build_evidence=lambda task, project: self.build_completion_evidence(task, project),
        )
        self.runner = WorkflowRunner(
            store,
            roles=self.roles,
            workflows=self.workflows,
            refresh_definitions=self.refresh_definitions,
            day_limit=self.day_limit,
            records=self.records,
            leases=self.leases,
            tasks=self.tasks,
            task_worktrees=self.task_worktrees,
            prompts=self.prompts,
            agent_steps=self.agent_steps,
            signals=self.signals,
            evidence=self.evidence,
            builtin_executor=self.builtin_executor,
            poll_commands=self._poll_commands,
            build_evidence=lambda task, project: self.build_completion_evidence(task, project),
        )
        #: Called with the running task id before every workflow step and on
        #: every silent-agent tick. The resident engine supplies it so an
        #: `shutdown` or `steer_task` reaches an agent that may run for
        #: an hour. It returns normally to continue and raises
        #: ``EngineCommandInterrupt`` to stop the step. A one-shot ``foreman
        #: run`` leaves it None and behaves exactly as before.
        self.command_poll = command_poll
        #: Set by a resident engine. Asked between two tasks of one pass;
        #: True ends the pass there, so the engine can act on what is waiting
        #: for it (a task someone asked to run next, a command) before the
        #: pass picks another task off the queue. Without it a request to run
        #: a task waited until the whole queue had run.
        self.yield_between_tasks: Callable[[], bool] | None = None
        #: Set by a resident engine: True when newer code waits for the tasks
        #: that run to end. A pass with several places then starts no other,
        #: and records that as why the others wait (``new_code``);
        #: one with a single place is ended by ``yield_between_tasks``.
        self.new_code_waits: Callable[[], bool] | None = None

    @property
    def backend_available(self) -> Callable[[str], bool] | None:
        """Set by a resident engine: False for a backend whose usage window is spent.

        A pass then runs no step of that backend: it starts no task whose
        first step is that backend's, resumes none at such a step, and a
        task that reaches one waits there. Steps of other backends and
        built-in steps (tests, merge, done) go on (ADR-0051). None runs
        every step.
        """

        return self.runner.backend_available

    @backend_available.setter
    def backend_available(self, value: Callable[[str], bool] | None) -> None:
        self.runner.backend_available = value

    def close(self) -> None:
        """Stop the background work this orchestrator started."""

        self.leases.close()

    def _poll_sprint_interrupt(self) -> None:
        """Give a shutdown signal or resident engine shutdown command a chance to stop a sprint check."""

        process.raise_if_shutting_down()
        if self.command_poll is not None:
            self.command_poll("")

    def run_workflow_from_step(
        self,
        project: Project,
        workflow: WorkflowDefinition,
        task: Task,
        *,
        step: str,
        carried_output: str | None,
    ) -> Task:
        """Run a task from one workflow step (see ``engine.workflow_runner``)."""

        return self.runner.run_from_step(
            project, workflow, task, step=step, carried_output=carried_output
        )

    def select_next_task(self, project: Project) -> Task | None:
        """Pick and lease the next runnable task (see ``engine.selection``)."""

        return self.selector.select_next_task(project)

    def use_project_definitions(self, project_id: str) -> None:
        """Run with this project's roles and workflows (ADR-0024).

        The parts of the engine that were handed ``roles`` and ``workflows``
        hold views of the engine's definitions, so they see the project's
        without being rebuilt. The new definitions are built apart and put in
        with one assignment: a reader in another thread sees the old ones or
        the new ones, never an empty or half-filled dictionary (FOR-F61).
        A definition that does not load raises, like a broken shipped file.
        """

        if self._definitions_given:
            return
        definitions = project_definitions(self.store, project_id)
        self.definitions.replace(definitions.roles, definitions.workflows)
        self._definitions_in_force = (project_id, definitions.texts)
        self._definitions_refused = None

    def _definitions_changed(
        self, project_id: str, since: tuple[str, StoredTexts] | None
    ) -> bool:
        """Whether the project's stored definitions are others than ``since``."""

        if self._definitions_given:
            return False
        return since != (project_id, stored_texts(self.store, project_id))

    def refresh_definitions(self, project_id: str) -> bool:
        """Load the project's definitions again if a person changed one; whether it did (FOR-F263).

        Called between two steps, never during one: a step uses one reading.
        Stored definitions that do not load change nothing here, so a task
        under way goes on with those in force; the pass, which loads them
        before it chooses a task (``_project_now``), starts no other and
        ends as held by them.
        """

        if not self._definitions_changed(project_id, self._definitions_in_force):
            return False
        try:
            self.use_project_definitions(project_id)
        except (RoleLoadError, WorkflowLoadError) as exc:
            if str(exc) != self._definitions_refused:
                self._definitions_refused = str(exc)
                log_event(
                    _LOGGER,
                    "definitions.change_refused",
                    level=logging.WARNING,
                    project_id=project_id,
                    reason=str(exc),
                )
            return False
        return True

    def _definitions_now(
        self, project_id: str
    ) -> tuple[Mapping[str, RoleDefinition], Mapping[str, WorkflowDefinition]]:
        """The roles and workflows a sprint's step of now uses."""

        self.refresh_definitions(project_id)
        return self.roles, self.workflows

    def recover_orphaned_tasks(self, project_id: str) -> None:
        """Reset tasks an earlier engine left mid-work (see ``engine.recovery``)."""

        self.recovery.recover_orphaned_tasks(project_id)

    def build_completion_evidence(
        self, task: Task, project: Project
    ) -> CompletionEvidence | None:
        """Build completion evidence for one task (see ``engine.evidence``)."""

        return self.evidence.build(task, project)

    def record_engine_event(
        self,
        *,
        project_id: str,
        event_type: str,
        payload: dict[str, Any],
        task_id: str | None = None,
        detail: str = "",
        outcome: str = "success",
        workflow_step: str = "orchestrator",
    ) -> Event:
        """Record one engine-level event: on the task's run when it names a task.

        An event about a task is kept on a system run of that task, at its
        current step. One that names no task is the project's own (ADR-0037).
        """

        task = self.store.get_task(task_id) if task_id else None
        if task is None:
            return self.records.emit_project_event(project_id, event_type, payload)
        run = self.records.create_system_run(
            task,
            workflow_step=task.workflow_current_step or workflow_step,
            outcome=outcome,
            detail=detail,
        )
        return self.records.emit_event(run, event_type, payload)

    def task_workflow(self, task: Task) -> WorkflowDefinition | None:
        """The workflow ``task`` runs through, read with this engine's definitions.

        The definition its instance pinned when its first step started; the
        project's for a task no step has started for (ADR-0053 decision 1).
        None when it cannot be read: a reader that only describes the task
        (a block's record, what a step waits for) says less, never more.
        """

        try:
            return task_workflow(self.store, task, roles=self.roles, workflows=self.workflows)
        except Exception:  # noqa: BLE001 - a definition that does not load: nothing to read
            return None

    def _pin_task_workflow(self, project: Project, task: Task) -> WorkflowDefinition:
        """The workflow of a task whose step starts now; its first step pins it (ADR-0053).

        Read with the definitions the engine runs with: a pass loads the
        project's when it starts, and again when the project or a definition
        changed (``_project_now``, ``refresh_definitions``). Raises when the
        task has none to start with: the engine blocks it with the error, as
        for a workflow that does not load.
        """

        try:
            return pin_task_workflow(
                self.store, task, roles=self.roles, workflows=self.workflows, project=project
            )
        except ForemanError as exc:
            raise OrchestratorError(str(exc)) from exc

    def _project_now(self, project: Project) -> Project:
        """The project as it is stored now, for a pass that is about to choose tasks (FOR-F174).

        A pass fed with tasks does not end, so what a person changes while
        it runs is read here, not at the next pass. A project that changed,
        or whose roles or workflows did (an edit of one leaves the project's
        row as it was, FOR-F263), is checked as at the start of a pass, with
        its definitions loaded again: a task that starts now may get a
        workflow the pass had not loaded. So is one whose queued tasks name
        other workflows than when it was checked. Raises as :meth:`_load_workflow_for_project` does; the caller then
        still has the project it had.
        """

        stored = self.store.get_project(project.id)
        if stored is None:
            return project
        if (
            stored == project
            and self._definitions_checked == self._definitions_in_force
            and not self._definitions_changed(project.id, self._definitions_in_force)
            and self._queued_checked == queued_names(self.store, project.id)
        ):
            return project
        self._load_workflow_for_project(stored)
        return stored

    def _load_workflow_for_project(self, project: Project) -> WorkflowDefinition:
        """Load the project's definitions and return its workflow, once every one it needs can be used.

        Raises :class:`DefinitionsUnusableError` naming those that cannot be
        (``definitions/usable.py``), after telling a person once; the
        definitions in force stay as they were, for a task under way.
        """

        queued = queued_names(self.store, project.id)
        found, definitions = self._read_unusable(project)
        if found:
            self._tell_unusable(project, found)
            raise DefinitionsUnusableError(found)
        if definitions is not None:
            self.definitions.replace(definitions.roles, definitions.workflows)
            self._definitions_in_force = (project.id, definitions.texts)
            self._definitions_refused = None
        self._definitions_checked = self._definitions_in_force
        self._queued_checked = queued
        self._tell_usable_again(project)
        return self.workflows[project.workflow_id]

    def _read_unusable(
        self, project: Project
    ) -> tuple[tuple[UnusableDefinition, ...], ProjectDefinitions | None]:
        """What keeps the project from running, with the definitions read for it (None: they were given)."""

        if self._definitions_given:
            found = unusable_definitions(
                self.store, project, roles=self.roles, workflows=self.workflows, with_sprint=False
            )
            return found, None
        definitions = readable_definitions(self.store, project.id)
        found = unusable_definitions(
            self.store,
            project,
            roles=definitions.roles,
            workflows=definitions.workflows,
            broken=definitions.broken,
        )
        return found, definitions

    def _told_of(self, project_id: str) -> set[str]:
        """The unusable definitions a person was told of and that were not usable since.

        Read from the project's record the first time, so that an engine
        started again does not say the same again.
        """

        if project_id not in self._told_unusable:
            last = self.store.last_project_event(project_id, (DEFINITIONS_UNUSABLE, DEFINITIONS_USABLE))
            told = last.payload.get("told") if last and last.event_type == DEFINITIONS_UNUSABLE else None
            self._told_unusable[project_id] = {str(key) for key in told or ()}
        return self._told_unusable[project_id]

    def _tell_unusable(self, project: Project, found: Sequence[UnusableDefinition]) -> None:
        """Say once which definitions keep the project from running: in the log, on record, as a notice.

        One that is corrected while another still holds the project is no
        longer told of: when it breaks again a person is told again
        (FOR-F325). That is put on record, without a notice.
        """

        told = self._told_of(project.id)
        now = {item.key for item in found}
        if now == told:
            return
        new = now - told
        told.clear()
        told.update(now)
        reason = unusable_message(found)
        log_event(
            _LOGGER,
            "definitions.unusable",
            level=logging.WARNING,
            project_id=project.id,
            reason=reason,
        )
        self.records.emit_project_event(
            project.id,
            DEFINITIONS_UNUSABLE,
            {
                "reason": reason,
                "definitions": [item.as_dict() for item in found],
                "told": sorted(told),
            },
        )
        if not new:
            return
        self.records.emit_project_event(
            project.id,
            "engine.attention_needed",
            {
                "trigger": "definitions_unusable",
                "task_id": None,
                "reason": reason,
                "notify": resolve_notification_policy(project),
            },
        )

    def _tell_usable_again(self, project: Project) -> None:
        """Record that the project runs again, when it was held."""

        told = self._told_of(project.id)
        if not told:
            return
        log_event(_LOGGER, "definitions.usable_again", project_id=project.id)
        self.records.emit_project_event(project.id, DEFINITIONS_USABLE, {"definitions": sorted(told)})
        told.clear()
