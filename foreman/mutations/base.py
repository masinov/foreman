"""What every change shares: its error, who made it and from where, and its
audit event.

``MutationBase`` holds the surface (``via``), the actor, the role recorded
on events, the proposal being applied, and the helpers every part uses: the
audit event, the attention turn, the refusal while an engine runs the task,
and removing a finished task's worktree.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..domain.actors import person_actor
from ..domain.errors import FencedWriteError, ForemanError
from ..domain.labels import LabelError, clean_labels, unknown_labels
from ..domain.mandates import Mandate
from ..domain.models import (
    Event,
    Project,
    Run,
    Task,
)
from ..domain.outcome_numbers import STEP_STARTED
from ..domain.people import Person
from ..domain.policy import PolicyMatrix
from ..domain.rests_on import DocumentRef, RestsOnError
from ..domain.settings import SettingsError, settings_of
from ..domain.transitions import OVERRIDE, move_task
from ..history.subjects import move_subject
from ..history.worktree_kept import record_kept
from ..notifications.delivery import NotificationDispatcher
from ..repo.frozen import forget_frozen
from ..repo.git import GitError, run_git
from ..repo.rests_on import name_documents
from ..repo.worktrees import WorktreeError, WorktreeManager, keep_advice
from ..store import ForemanStore
from ..store.leases import TaskAsRead
from . import authority


def _join_warnings(*warnings: str | None) -> str | None:
    """Combine non-empty cleanup warnings with newlines, or return ``None``."""

    parts = [warning for warning in warnings if warning]
    return "\n".join(parts) if parts else None

_RESOLVED_TASK_STATUSES = frozenset({"done", "cancelled"})


#: Task statuses that mean "not started": the only ones that may go back to
#: the backlog from a sprint.
_NOT_STARTED_STATUSES: tuple[str, ...] = ("triage", "todo")


def slug_id(prefix: str, title: str, exists: Callable[[str], object | None]) -> str:
    """Return ``<prefix>-<slug of title>``, numbered when already taken."""

    normalized = unicodedata.normalize("NFKD", title.strip().lower())
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")[:48] or "untitled"
    candidate = f"{prefix}-{slug}"
    suffix = 2
    while exists(candidate) is not None:
        candidate = f"{prefix}-{slug}-{suffix}"
        suffix += 1
    return candidate


class _TheFiler:
    """Stands for "whoever files this" where a task's responsible person is named."""

    def __repr__(self) -> str:
        return "THE_FILER"


#: The default for a new task's responsible person: the person filing it
#: (ADR-0050 section 3). ``None`` names nobody, which is the project's owners.
THE_FILER = _TheFiler()


class MutationError(ForemanError):
    """A requested change is not allowed. The message says why."""


class FilingRefused(MutationError):
    """An agent's filing is refused: it repeats a task, or its task is at its limit (ADR-0045 section 4)."""


class MutationBase:
    """Who is changing what, and the record every change leaves."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        via: str,
        actor: str | None = None,
        role: str = "human",
        now: Callable[[], datetime] | None = None,
        proposal_id: str | None = None,
        defer_side_effects: bool = False,
        dry_run: bool = False,
        person: Person | None = None,
        on_behalf_of: str | None = None,
        decides_gates: bool = True,
        mandate: Mandate | None = None,
    ) -> None:
        self.store = store
        self.via = via
        self.actor = actor
        self.person = person
        #: The id of the person an agent or the manager acts for, or nothing
        #: (ADR-0050 section 4). A person acts for themselves.
        self.on_behalf_of = on_behalf_of
        #: False for a script's token: a gate is decided by a person, signed
        #: in, themselves (ADR-0050 section 4).
        self.decides_gates = decides_gates
        #: The mandate the manager decides this under, itself (ADR
        #: manager-in-charge). ``person`` is then who gave it, whose rights it
        #: is held to, and never who a record names: that is ``actor``.
        self.mandate = mandate
        self._project_roles: dict[str, str | None] = {}
        self.role = role
        self.proposal_id = proposal_id
        self.defer_side_effects = defer_side_effects
        #: True when the caller rolls back whatever is written (a proposal being
        #: checked): a task's hold is then looked at, never taken.
        self.dry_run = dry_run
        self.deferred: list[Callable[[], str | None]] = []
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _project_role(self, project_id: str) -> str | None:
        """What the acting person is in a project, read once per project."""

        if self.person is None:
            return None
        if project_id not in self._project_roles:
            self._project_roles[project_id] = authority.role_in(
                self.store, self.person, project_id
            )
        return self._project_roles[project_id]

    def _require(self, project_id: str, need: str, *, to: str = "do this") -> None:
        """Refuse unless the acting person is at least ``need`` in the project.

        Nothing is checked when no person acts: the change is the server's
        own (ADR-0050 section 5).
        """

        if self.person is None:
            return
        role = self._project_role(project_id)
        if authority.allows(role, need):
            return
        self._project_roles.pop(project_id, None)
        authority.require(self.store, self.person, project_id, need, to=to)

    def _of_project(self, person_id: str | None, project_id: str) -> Person | None:
        """The person, if they can sign in and are in the project; else nothing."""

        return authority.person_of_project(self.store, person_id, project_id)

    def _responsible_for_new(self, project_id: str, named: object) -> str | None:
        """The responsible person of a task being made (ADR-0050 section 3).

        ``THE_FILER`` is the person filing it, or the person an agent or the
        manager acts for; work nobody signed in files names nobody. A person
        named outright must be in the project. ``None`` names nobody.
        """

        if named is THE_FILER:
            filer = self.person.id if self.person is not None else self.on_behalf_of
            person = self._of_project(filer, project_id)
            return person.id if person is not None else None
        if named is None:
            return None
        person = self._of_project(str(named), project_id)
        if person is None:
            raise MutationError(
                "The responsible person must be an owner or a member of the project "
                "who can sign in."
            )
        return person.id

    def _inherited_responsible(self, source: Task | None) -> str | None:
        """The responsible person derived work takes from the task it came from.

        Nobody in a dry run: its task is rolled back, and the manager's
        session login does not read the people.
        """

        if source is None or self.dry_run:
            return None
        person = self._of_project(source.responsible_id, source.project_id)
        return person.id if person is not None else None

    def _require_signed_in_person(self) -> None:
        """Refuse a gate's decision made through a script's token."""

        if not self.decides_gates:
            raise authority.NotAllowed(
                "A gate is decided by a person who is signed in, not through a token."
            )

    def _name_documents(
        self, project: Project | None, wanted: object, already: list[DocumentRef] | None = None
    ) -> list[DocumentRef]:
        """The documents a task rests on, checked on the default branch and
        stamped with its commit (a document already named keeps its own)."""

        try:
            if project is None:
                raise RestsOnError("The task's project does not exist.")
            return name_documents(
                project.repo_path, project.default_branch, wanted, already or ()
            )
        except RestsOnError as exc:
            raise MutationError(str(exc)) from exc

    def _check_labels(
        self, project: Project | None, wanted: object, already: Sequence[str] = ()
    ) -> list[str]:
        """The labels a task is to carry, each one the project names.

        A label the task already carries stays even if the project no longer
        names it (removing a label from the setting edits no task); one that
        is new must be named by the project, or the refusal lists the names it
        does.
        """

        try:
            labels = clean_labels(wanted)
            if not labels:
                # Nothing to check: a task without labels never reads the
                # project's settings, so a setting that does not validate
                # cannot stop a task being added (sprint 69 review).
                return labels
            if project is None:
                raise LabelError("The task's project does not exist.")
            known = settings_of(project).labels
        except (LabelError, SettingsError) as exc:
            raise MutationError(str(exc)) from exc
        refused = [name for name in unknown_labels(labels, known) if name not in already]
        if refused:
            named = ", ".join(sorted(known)) if known else "none"
            raise MutationError(
                f"Project {project.id} does not name the label "
                f"{', '.join(repr(name) for name in refused)}. It names: {named}. "
                "Name a label in the project's `labels` setting first."
            )
        return labels

    def _check_named_workflow(self, project: Project | None, wanted: object) -> str | None:
        """The workflow a task is to name, or None for none: one the project can use (ADR-0053).

        It must be among the project's definitions (which load only when
        sound) and its routes and steps must name only what the project has.
        """

        if wanted is None or (isinstance(wanted, str) and not wanted.strip()):
            return None
        if not isinstance(wanted, str):
            raise MutationError(f"A workflow is named by its id, got {wanted!r}.")
        if project is None:
            raise MutationError("The task's project does not exist.")
        from ..definitions.layers import project_definitions
        from ..definitions.roles import RoleLoadError
        from ..definitions.workflow_choice import named_workflow_error
        from ..definitions.workflows import WorkflowLoadError

        workflow_id = wanted.strip()
        try:
            workflows = project_definitions(self.store, project.id).workflows
            settings = settings_of(project)
        except (RoleLoadError, WorkflowLoadError, SettingsError) as exc:
            raise MutationError(f"The project's workflows could not be read: {exc}") from exc
        refused = named_workflow_error(self.store, project, workflow_id, workflows, settings)
        if refused is not None:
            raise MutationError(refused)
        return workflow_id

    def _attention(self, task: Task, project: Project, *, trigger: str, run_id: str) -> Event:
        """Raise one attention turn for a task that waits for a person."""

        now = self._now()
        notify = (
            PolicyMatrix.for_project(project)
            .resolve("notification", task_type=task.task_type, overrides=task.executor_overrides)
            .value
        )
        event = self.store.save_event(
            Event(
                id=f"evt-attention-{now.strftime('%Y%m%d%H%M%S%f')}-{uuid4().hex[:8]}",
                run_id=run_id,
                task_id=task.id,
                project_id=project.id,
                event_type="engine.attention_needed",
                role_id=self.role,
                timestamp=now.isoformat(),
                payload={"trigger": trigger, "task_id": task.id, "notify": notify},
            )
        )
        # Queue only; the delivery worker sends. The dispatcher never raises.
        NotificationDispatcher(self.store).consider(event)
        return event

    def _why_never_deleted(self, task: Task) -> str | None:
        """Why the task's record is kept for good, or None when it may be deleted (ADR-0053 decision 5).

        A step has started for it, or its merge is recorded. The one rule
        for deleting a task and for deleting its sprint.
        """

        if self._has_started(task):
            return "a step has started for it"
        if self._recorded_merge_sha(task) is not None:
            return "its merge is recorded"
        return None

    def _recorded_merge_sha(self, task: Task) -> str | None:
        """The commit of the task's last recorded merge ("" when it has none), or None when it has no merge.

        Read from ``task_merges``, kept for good, and not from the
        ``engine.merge`` events that retention prunes (FOR-F123); the event
        is read only for a task without a key, which ``task_merges`` cannot
        name.
        """

        if task.task_key:
            merges = self.store.task_merges(task.project_id, task.task_key)
            if merges:
                return str(merges[-1].sha or "")
        merged = self.store.last_recorded_merge(task.id)
        return None if merged is None else str(merged.payload.get("sha") or "")

    def _has_started(self, task: Task) -> bool:
        """Whether a step has started for the task.

        Its workflow instance, written when its first step starts and kept
        for good, says so; retention prunes the ``workflow.step_started``
        events and the runs (FOR-F123). The event is still read for a task
        whose steps started before instances were recorded.
        """

        return (
            self.store.workflow_instance("task", task.id) is not None
            or self.store.latest_task_event(task.id, STEP_STARTED) is not None
        )

    def _refuse_if_running(self, task: Task, verb: str) -> None:
        """Refuse a change to a task an engine is executing right now.

        The engine would overwrite the row with its next save, or keep
        working on a task that no longer exists. It has to stop first. An
        early answer that says how to stop it: what the write rests on is
        the hold, taken in its own transaction (:meth:`_hold_for_change`).
        """

        running = self.store.list_runs(task_id=task.id, status="running")
        if running and self.store.get_engine_lock(task.project_id) is not None:
            raise MutationError(
                f"Task {task.id} has a running agent step ({running[0].id}). Stop it "
                f"first with `foreman pause {task.project_id} --task {task.id} --now` "
                f"(or Stop in the dashboard), then {verb} it."
            )

    def _read_for_change(self, task: Task) -> TaskAsRead:
        """Read ``task`` again for a person's change, and what the change is made from.

        ``task`` is what the caller read: a task whose status, step or step
        start is another by now is refused, since the person asked for the
        change of the one they saw. Anything else that changed since (a title
        edited meanwhile) is taken into ``task``, so that saving its row does
        not undo it. What is returned is compared again where the change is
        written (:meth:`_hold_for_change`).
        """

        # Before the row: a move made between the two reads is then refused
        # by the hold, never missed.
        last_move = self.store.last_task_move(task.id)
        stored = self.store.get_task(task.id)
        if stored is None:
            raise MutationError(f"Task {task.task_key or task.id} is gone.")
        for now, seen, what in (
            (stored.status, task.status, "is"),
            (stored.workflow_current_step, task.workflow_current_step, "is at step"),
            (
                (stored.step_start_step, stored.step_start_head),
                (task.step_start_step, task.step_start_head),
                "has the step start",
            ),
        ):
            if now != seen:
                raise MutationError(
                    f"Task {task.task_key or task.id} was taken or changed since it was read "
                    f"(it {what} {now} now, not {seen}); nothing was changed. Look at it again."
                )
        for field in dataclasses.fields(task):
            setattr(task, field.name, getattr(stored, field.name))
        return TaskAsRead(
            status=task.status,
            step=task.workflow_current_step,
            step_start_step=task.step_start_step,
            step_start_head=task.step_start_head,
            last_move=last_move,
        )

    def _hold_for_change(
        self,
        task: Task,
        read: TaskAsRead,
        verb: str,
        *,
        nothing: str = "nothing was changed",
        holder: str | None = None,
        ignore_left_runs: bool = True,
    ) -> None:
        """Take the task's hold, first in the transaction that writes a person's change.

        The task's lease, as an engine takes it, and the task as it was read:
        its status, its step, its step start and its last move, with no step
        of it running here or on a worker (``LeaseStore.hold_task_for_change``).
        """

        try:
            self.store.hold_task_for_change(
                project_id=task.project_id,
                task_id=task.id,
                holder_id=holder or self._who(),
                read=read,
                ignore_left_runs=ignore_left_runs,
                dry_run=self.dry_run,
            )
        except FencedWriteError as exc:
            raise MutationError(
                f"Task {task.task_key or task.id} was taken or changed since it was read "
                f"({exc}); {nothing}. Stop its step first, then {verb} it."
            ) from exc

    def _write_change(self, task: Task) -> None:
        """Write a person's change of a task's state, after its hold, in its transaction.

        Only the columns such a change sets (``TaskStore.write_task_change``):
        the hold compares the task's status, step and last move with what was
        read, and what else changed since (an edit, a removed worktree) stays
        as it is stored. ``task`` becomes the task as it is stored now.
        """

        self.store.write_task_change(task)
        self._take_stored(task)

    def _take_stored(self, task: Task) -> None:
        """Make ``task`` the task as it is stored now, after its hold, in the change's transaction.

        Nobody else can write it until that transaction ends, so what is set
        on it next is written over nothing but what was just read.
        """

        stored = self.store.get_task(task.id)
        assert stored is not None  # its hold found it, in this transaction
        for field in dataclasses.fields(task):
            setattr(task, field.name, getattr(stored, field.name))

    def _discard_worktree(self, task: Task) -> tuple[str | None, str | None]:
        """Remove a finished task's worktree. Returns (removed path, warning).

        Failing to remove it must not fail the change: the row is what
        matters, and `foreman worktree prune` can clean up later. A person
        who cancels or deletes a task gives up its uncommitted files, not its
        commits: a tree that holds one on no branch is kept, and said.
        """

        recorded = task.worktree_path
        if not recorded:
            return None, None
        project = self.store.get_project(task.project_id)
        if project is None:
            return None, None
        kept = self._kept_for_its_commits(project, task, recorded)
        if kept is not None:
            return None, kept
        if self.defer_side_effects:
            self.deferred.append(lambda: self._remove_worktree(project, recorded))
            task.worktree_path = None
            return recorded, None
        warning = self._remove_worktree(project, recorded)
        if warning is not None:
            return None, warning
        task.worktree_path = None
        return recorded, None

    def _kept_for_its_commits(self, project: Project, task: Task, recorded: str) -> str | None:
        """The warning that a tree is kept for a commit on no branch, once recorded; else None."""

        try:
            holds = WorktreeManager(project).commits_held(Path(recorded))
        except (WorktreeError, GitError, OSError) as exc:
            return f"Warning: kept worktree {recorded}: could not tell which commits it holds: {exc}."
        if not holds:
            return None
        record_kept(self.store, project.id, task.id, recorded, holds)
        return (
            f"Warning: kept worktree {recorded}: it holds {holds}. {keep_advice(recorded)}. "
            f"Then run `foreman worktree prune {project.id}`."
        )

    @staticmethod
    def _remove_worktree(project: Project, recorded: str) -> str | None:
        """Remove one worktree; return a warning when that failed."""

        try:
            WorktreeManager(project).remove_path(Path(recorded))
        except (WorktreeError, OSError) as exc:
            return (
                f"Warning: could not remove worktree {recorded}: {exc}. "
                f"Run `foreman worktree prune {project.id}` to clean it up."
            )
        return None

    def _forget_frozen(self, task: Task) -> str | None:
        """Drop a task's frozen keep-refs; return a warning when removal failed."""

        project = self.store.get_project(task.project_id)
        if project is None:
            return None
        if not task.frozen:
            repo_path = Path(project.repo_path)
            if not repo_path.is_dir() or run_git(repo_path, "rev-parse", "--git-dir", check=False).returncode != 0:
                return None
        if self.defer_side_effects:
            self.deferred.append(lambda: forget_frozen(project.repo_path, task))
            return None
        return forget_frozen(project.repo_path, task)

    def _acting(self) -> str:
        """Who a record names: the signed-in person, or the manager when it decides itself."""

        if self.person is not None and self.mandate is None:
            return person_actor(self.person.id)
        return self._who()

    def _who(self) -> str:
        """The person a move names: who acts, or the surface they act through."""

        return (self.actor or "").strip() or self.via

    def _subject(self, task: Task) -> str:
        """The commit a move of ``task`` made now is about (``history/subjects.py``).

        The one rule the engine's moves follow too: the branch head, else the
        recorded merge, else ``NO_COMMIT``. It reads git: call it before a
        transaction, never inside one.
        """

        return move_subject(self.store, self.store.get_project(task.project_id), task)

    def _move_by_person(
        self,
        task: Task,
        to_step: str | None,
        *,
        action: str,
        reason: str | None = None,
        subject: str | None = None,
    ) -> None:
        """A person's move of ``task`` (``override``), naming them and why (``domain/transitions.py``).

        ``action`` is the outcome recorded (``block``, ``unblock``, ``cancel``,
        ``complete``, ``reopen``); the reason is the one the person gave, or
        else the action's name. Its subject is the commit the task is at
        (``_subject``), or ``subject`` when the caller has read it already.
        """

        move_task(
            task,
            to_step,
            made_by=OVERRIDE,
            outcome=action,
            actor=self._who(),
            reason=(reason or "").strip() or action,
            subject=subject or self._subject(task),
        )

    @contextmanager
    def _one_transaction(self) -> Iterator[None]:
        """One transaction for the whole change, or the one a caller already holds.

        Inside a caller's transaction the change is a savepoint: an error
        undoes what the change wrote, and only that, before it propagates, so
        a caller that goes on (and records the failure) does not keep half.
        """

        connection = self.store._connection
        if getattr(connection, "_atomic", False):
            savepoint = f"change_{uuid4().hex[:12]}"
            connection.execute(f"SAVEPOINT {savepoint}")
            try:
                yield
            except BaseException:
                # The database may have rolled the whole transaction back already;
                # there is then no savepoint to undo, and the real error must
                # not be hidden by "no such savepoint".
                if connection.in_transaction:
                    connection.execute(f"ROLLBACK TO {savepoint}")
                    connection.execute(f"RELEASE {savepoint}")
                raise
            connection.execute(f"RELEASE {savepoint}")
            return
        with self.store.atomic():
            yield

    def _audit(
        self,
        task: Task,
        event_type: str,
        *,
        step: str,
        extra: Mapping[str, object] | None = None,
        **payload: object,
    ) -> Event:
        """Record who changed a task, on a run that names the surface."""

        now = self._now()
        # Several tasks change in one operation (planning), so the stamp alone
        # does not make the ids unique, and neither does a prefix of task ids
        # that share their first words.
        stamp = f"{now.strftime('%Y%m%d%H%M%S%f')}-{uuid4().hex[:8]}"
        runs = self.store.list_runs(task_id=task.id)
        if runs:
            run_id = runs[-1].id
        else:
            timestamp_text = now.isoformat()
            run = Run(
                id=f"run-{step}-{stamp}-{task.id[:8]}",
                task_id=task.id,
                project_id=task.project_id,
                role_id=self.role,
                workflow_step=step,
                agent_backend=self.via,
                status="completed",
                outcome=step,
                started_at=timestamp_text,
                completed_at=timestamp_text,
                created_at=timestamp_text,
            )
            self.store.save_run(run)
            run_id = run.id
        event = Event(
            id=f"evt-{step}-{stamp}-{task.id[:8]}",
            run_id=run_id,
            task_id=task.id,
            project_id=task.project_id,
            event_type=event_type,
            role_id=self.role,
            timestamp=now.isoformat(),
            payload={
                "task_key": task.task_key,
                "via": self.via,
                "by": self.actor,
                **({"on_behalf_of": self.on_behalf_of} if self.on_behalf_of else {}),
                **({"proposal_id": self.proposal_id} if self.proposal_id else {}),
                **{key: value for key, value in payload.items() if value is not None},
                **(extra or {}),
            },
        )
        self.store.save_event(event)
        return event
