"""Tasks, their keys and their dependents."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Sequence

from . import fragments
from ..domain.blocks import Block, BlockError
from ..domain.facts import block_facts
from ..domain.frozen import Frozen
from ..domain.models import (
    TASK_STATUSES,
    Task,
)

from .base import (
    StoreBase,
    retried_on_lock,
)
from .transitions import TransitionStore
from .facts import FactStore
from .rows import (
    _json_dumps,
    _load_json_dict,
    _row_to_task,
    _serialize_evidence,
    derive_task_key_prefix,
)


def _dirty_json(snapshot: dict[str, str] | None) -> str | None:
    """A step's start snapshot as stored: ``None`` when there is none."""

    return None if snapshot is None else _json_dumps(snapshot)


def _written(task: Task, moves: list[Any], facts: list[Any] = (), events: list[Any] = ()) -> None:
    """Take the moves, facts and events a write carried (or dropped) off the task's queues."""

    task.pending_moves[:] = [move for move in task.pending_moves if move not in moves]
    task.pending_facts[:] = [fact for fact in task.pending_facts if fact not in facts]
    task.pending_events[:] = [event for event in task.pending_events if event not in events]
    task.read_from_store = True


def _stored_state(connection: Any, task_id: str) -> tuple[str | None, Block | None, str | None]:
    """The task's status, block and step as stored, locked for the write that follows."""

    row = connection.execute(
        "SELECT status, block_json, workflow_current_step FROM tasks WHERE id = %s FOR UPDATE",
        (task_id,),
    ).fetchone()
    if row is None:
        return None, None, None
    raw = row["block_json"]
    data = _load_json_dict(raw) if isinstance(raw, str) else (raw or {})
    try:
        block = Block.from_mapping(data) if data else None
    except BlockError:
        block = None
    return row["status"], block, row["workflow_current_step"]


def _frozen_to_write(connection: Any, task: Task) -> Frozen:
    """The frozen record a write of ``task`` stores.

    Compared with what the task object read: a person's acceptance stored
    since is merged with the object's own change, never written over
    (``Frozen.merged``).
    """

    if task.frozen_read is None:
        return task.frozen
    row = connection.execute("SELECT frozen_json FROM tasks WHERE id = %s", (task.id,)).fetchone()
    if row is None:
        return task.frozen
    stored = Frozen.from_mapping(_load_json_dict(row["frozen_json"] or ""))
    return task.frozen.merged(base=task.frozen_read, theirs=stored)


def _with_block_facts(
    connection: Any,
    task: Task,
    stored: tuple[str | None, Block | None, str | None],
    moves: list[Any],
    facts: list[Any],
) -> list[Any]:
    """``facts`` and the block's start or end this write makes."""

    status, block, step = stored
    return [
        *facts,
        *block_facts(
            task,
            stored_status=status,
            stored_block=block,
            stored_step=step,
            moves=moves,
            subject=TransitionStore.latest_subject(connection, task.id),
        ),
    ]


def _block_json(block: Block | None) -> str | None:
    """A block record as its column holds it (``domain/blocks.py``)."""

    return None if block is None else _json_dumps(block.as_dict())


#: The columns a person's edit writes (``write_task_edit``), by the field edited,
#: each with how its value is stored. The workflow a task names is not one:
#: ``set_task_named_workflow`` writes it, only before the task's first step.
_EDIT_COLUMNS: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "title": ("title", lambda value: value),
    "task_type": ("task_type", lambda value: value),
    "acceptance_criteria": ("acceptance_criteria", lambda value: value),
    "description": ("description", lambda value: value),
    "priority": ("priority", lambda value: value),
    "rests_on": ("rests_on_json", lambda value: _json_dumps([ref.as_dict() for ref in value])),
    "labels": ("labels_json", lambda value: _json_dumps(list(value))),
    "depends_on_task_ids": ("depends_on_task_ids", lambda value: _json_dumps(list(value))),
    "executor_overrides": ("executor_overrides_json", _json_dumps),
}


class TaskStore(StoreBase):
    """Tasks, their keys and their dependents.

    The step of a task read from the store is written only with the moves
    queued on it (``domain/transitions.py`` ``move_task``), in the same
    transaction: a task object that moved nothing leaves the stored step as
    it is, so an older copy of a task never puts it back where it was. A
    task made whole in memory (a new one) is written with the step it holds.
    """

    def update_task_engine_state(
        self,
        task: Task,
        *,
        include_definition: bool = False,
        fencing_token: int | None = None,
        also: Callable[[], object] | None = None,
    ) -> bool | None:
        """Write only the columns the engine owns for an existing task.

        ``save_task`` replaces the whole row, so an engine holding a task
        object for the length of a workflow overwrote whatever an operator
        changed in the meantime: an edited title or criteria, a changed
        priority or override, and a cancellation, after which the cancelled
        task was merged and marked done.

        This writes workflow state only (status, block reason, branch,
        worktree, role, step, carried output, visit counts, evidence, start
        and completion times) and never touches a row whose status is
        ``cancelled``: cancellation is an operator's terminal decision.
        ``include_definition`` adds title, type and acceptance criteria, for
        the autonomous flow in which the agent names the task it picked.

        ``fencing_token`` is the number of the task lease the writer holds.
        When given, the write is refused with ``FencedWriteError`` unless that
        lease is the task's active one and has not lapsed: another holder has
        taken it over, or its time has run out. The check and the write are
        one transaction.

        ``also`` writes what must be on record with this write or not at all
        (the notes that end as the task is done): it is called in the same
        transaction once the row is written, never for a write that is not
        made, and again if the transaction is tried again. An error it raises
        undoes the whole write and leaves the task's queues as they were.

        The step is written only with the moves queued on the task, and the
        moves with it (``TransitionStore.write_moves``); once written the
        queue is emptied.

        Returns True when written, False when the task is cancelled (the row
        is left alone), and None when no such task exists.
        """

        moves = list(task.pending_moves)
        facts = list(task.pending_facts)
        events = list(task.pending_events)
        assignments = [
            "status = %s",
            "blocked_reason = %s",
            "block_json = %s",
            "branch_name = %s",
            "worktree_path = %s",
            "assigned_role = %s",
            "workflow_carried_output = %s",
            "step_start_step = %s",
            "step_start_head = %s",
            "step_start_dirty = %s",
            "step_visit_counts = %s",
            "step_visit_numbers = %s",
            "step_failures = %s",
            "completion_evidence_json = %s",
            "started_at = %s",
            "completed_at = %s",
        ]
        values: list[Any] = [
            task.status,
            task.blocked_reason,
            _block_json(task.block),
            task.branch_name,
            getattr(task, "worktree_path", None),
            task.assigned_role,
            task.workflow_carried_output,
            task.step_start_step,
            task.step_start_head,
            _dirty_json(task.step_start_dirty),
            _json_dumps(task.step_visit_counts),
            _json_dumps(task.step_visit_numbers),
            _json_dumps(task.step_failures),
            _serialize_evidence(getattr(task, "completion_evidence", None)),
            task.started_at,
            task.completed_at,
        ]
        if include_definition:
            assignments += ["title = %s", "task_type = %s", "acceptance_criteria = %s"]
            values += [task.title, task.task_type, task.acceptance_criteria]
        if moves or not task.read_from_store:
            assignments.append("workflow_current_step = %s")
            values.append(task.workflow_current_step)

        written_frozen: list[Frozen] = []

        def _write(connection: Any) -> int:
            written_frozen.clear()
            if fencing_token is not None:
                self._hold_task_lease(connection, task.project_id, task.id, fencing_token)
            frozen = _frozen_to_write(connection, task)
            stored = _stored_state(connection, task.id)
            cursor = connection.execute(
                f"UPDATE tasks SET {', '.join(assignments)}, frozen_json = %s "
                "WHERE id = %s AND status != 'cancelled'",
                (*values, _json_dumps(frozen.as_dict()), task.id),
            )
            if cursor.rowcount:
                written_frozen.append(frozen)
                TransitionStore.write_moves(connection, moves)
                FactStore.write_facts(connection, _with_block_facts(connection, task, stored, moves, facts))
                for event in events:
                    self.save_event(event)
                if also is not None:
                    also()
            return cursor.rowcount

        if self._write_immediate(_write) > 0:
            task.frozen = task.frozen_read = written_frozen[0]
            _written(task, moves, facts, events)
            return True
        # Not written (cancelled, or no such task): the moves were not made,
        # the facts of a step whose task was cancelled are not kept, and what
        # would have announced the write is not said.
        _written(task, moves, facts, events)
        return False if self.get_task(task.id) is not None else None

    def release_gate_wait(
        self,
        task_id: str,
        *,
        step: str,
        blocked_reason: str | None,
        step_visit_counts: dict[str, int],
        released_by: str | None = None,
    ) -> bool:
        """Hand a task that waits at a gate back to the engine, if it still waits there.

        ``released_by`` names the setting that lets it go (``merge_approval=auto``):
        the block's end is written with it, as the engine's (``block.ended``).

        A compare-and-set on what was read: the task is still blocked, at
        ``step``, for ``blocked_reason``. A task a person decided, cancelled
        or deleted meanwhile, or that the engine moved, is left as it is, so
        a change of the project's settings never writes over it. Returns
        whether the task was let go.
        """

        def _write(connection: Any) -> int:
            stored = _stored_state(connection, task_id)
            cursor = connection.execute(
                "UPDATE tasks SET status = 'in_progress', blocked_reason = NULL, "
                "step_visit_counts = %s "
                "WHERE id = %s AND status = 'blocked' AND workflow_current_step = %s "
                "AND blocked_reason IS NOT DISTINCT FROM %s",
                (_json_dumps(step_visit_counts), task_id, step, blocked_reason),
            )
            task = self.get_task(task_id) if cursor.rowcount else None
            if task is not None:
                # The gate's wait ends by the setting that lets it go, not by a person.
                FactStore.write_facts(
                    connection,
                    block_facts(
                        task,
                        stored_status=stored[0],
                        stored_block=stored[1],
                        stored_step=stored[2],
                        moves=[],
                        ended_by=released_by,
                        ended_by_person=False,
                        how="released",
                        subject=TransitionStore.latest_subject(connection, task_id),
                    ),
                )
            return cursor.rowcount

        return self._write_immediate(_write) > 0

    def frozen_record(self, task_id: str) -> str | None:
        """The stored text of a task's frozen record, as it is now (``None``: no such task)."""

        row = self._connection.execute("SELECT frozen_json FROM tasks WHERE id = %s", (task_id,)).fetchone()
        return None if row is None else (row["frozen_json"] or "")

    def replace_frozen(self, task_id: str, *, expected: str | None, frozen: Frozen) -> bool:
        """Write the frozen record alone, if it is still the text ``expected`` (a compare-and-set).

        A person's acceptance changes nothing else of a task, so it cannot
        write over what the engine moved meanwhile. Returns False when the
        record changed since it was read, or the task is cancelled.
        """

        def _write(connection: Any) -> int:
            cursor = connection.execute(
                "UPDATE tasks SET frozen_json = %s WHERE id = %s AND status != 'cancelled' "
                "AND COALESCE(CAST(frozen_json AS TEXT), '') = %s",
                (_json_dumps(frozen.as_dict()), task_id, expected or ""),
            )
            return cursor.rowcount

        return self._write(_write) > 0

    def clear_task_worktree(self, task_id: str, worktree_path: str) -> bool:
        """Forget a task's worktree once it is removed, and nothing else of its row.

        Only if the row still names that one: the worktree is removed after
        the change that ended the task has committed. Returns whether it did.
        """

        return self._write(
            lambda connection: connection.execute(
                "UPDATE tasks SET worktree_path = NULL WHERE id = %s AND worktree_path = %s",
                (task_id, worktree_path),
            ).rowcount
        ) > 0

    def write_task_edit(self, task_id: str, values: Mapping[str, Any]) -> None:
        """Write a person's edit: the columns of the fields in ``values``, and no other.

        The counterpart of ``update_task_engine_state``: an edit is made while
        the engine may be running the task, so it never writes a column the
        engine owns.
        """

        if not values:
            return
        columns = [(_EDIT_COLUMNS[name], value) for name, value in values.items()]

        def _write(connection: Any) -> None:
            self.check_task_fence(connection, task_id)
            connection.execute(
                f"UPDATE tasks SET {', '.join(f'{column} = %s' for (column, _), _ in columns)} "
                "WHERE id = %s",
                (*(stored_as(value) for (_, stored_as), value in columns), task_id),
            )

        self._write_immediate(_write)

    def write_task_order(self, places: Sequence[tuple[str, int, int]]) -> None:
        """Give each task ``(id, priority, order_index)`` its place in its sprint, and write no other column."""

        def _write(connection: Any) -> None:
            for task_id, priority, order_index in places:
                connection.execute(
                    "UPDATE tasks SET priority = %s, order_index = %s WHERE id = %s",
                    (priority, order_index, task_id),
                )

        self._write_immediate(_write)

    def write_task_change(self, task: Task) -> None:
        """Write a person's change of a task's state (a block, a cancel, a move), and no other column.

        What such a change sets: the status, the block, the text carried, the
        step's start, the cap's counts, the models' failures and the end time;
        and the step, with the moves, facts and events queued on the task, in
        one transaction. An edit made since the task was read is not undone,
        nor is a worktree removed since named again. Unlike the engine's
        write it also brings back a cancelled task (a reopening): it is made
        under the task's hold (``hold_task_for_change``), which refuses a task
        whose status, step or moves are no longer as they were read.
        """

        moves = list(task.pending_moves)
        facts = list(task.pending_facts)
        events = list(task.pending_events)
        columns: dict[str, Any] = {
            "status": task.status,
            "blocked_reason": task.blocked_reason,
            "block_json": _block_json(task.block),
            "workflow_carried_output": task.workflow_carried_output,
            "step_start_step": task.step_start_step,
            "step_start_head": task.step_start_head,
            "step_start_dirty": _dirty_json(task.step_start_dirty),
            "step_visit_counts": _json_dumps(task.step_visit_counts),
            "step_failures": _json_dumps(task.step_failures),
            "completed_at": task.completed_at,
        }
        if moves:
            columns["workflow_current_step"] = task.workflow_current_step

        def _write(connection: Any) -> None:
            self.check_task_fence(connection, task.id)
            stored = _stored_state(connection, task.id)
            connection.execute(
                f"UPDATE tasks SET {', '.join(f'{column} = %s' for column in columns)} WHERE id = %s",
                (*columns.values(), task.id),
            )
            TransitionStore.write_moves(connection, moves)
            FactStore.write_facts(connection, _with_block_facts(connection, task, stored, moves, facts))
            for event in events:
                self.save_event(event)

        self._write_immediate(_write)
        _written(task, moves, facts, events)

    def write_step_start(self, task: Task) -> None:
        """Write what the checks of a cut-off step's range change: its start and the frozen files."""

        def _write(connection: Any) -> Frozen:
            self.check_task_fence(connection, task.id)
            frozen = _frozen_to_write(connection, task)
            connection.execute(
                "UPDATE tasks SET step_start_step = %s, step_start_head = %s, step_start_dirty = %s, "
                "frozen_json = %s WHERE id = %s",
                (
                    task.step_start_step,
                    task.step_start_head,
                    _dirty_json(task.step_start_dirty),
                    _json_dumps(frozen.as_dict()),
                    task.id,
                ),
            )
            return frozen

        task.frozen = task.frozen_read = self._write_immediate(_write)

    def save_task(self, task: Task) -> Task:
        """Insert a task, or write its whole row over.

        Every column but those named below is written from ``task``, so what
        another writer stored since it was read is undone (FOR-F260,
        FOR-F288). It is for a task being created, or one read again and held
        inside the writing transaction; ``tests/test_no_whole_task_row_saved.py``
        names the callers. Any other write has a method for its own columns:
        ``write_task_change``, ``write_task_edit``, ``write_step_start``,
        ``clear_task_worktree``, ``update_task_engine_state``.

        A user's pause (``paused_*``, ``pause_mode``, ``block_requested``) is
        written on insert only; see :meth:`pause_tasks`.

        Assigns a Jira-style ``task_key`` (e.g. ``FOR-102``) to brand-new tasks.
        The key is write-once: it is set on INSERT and never changed by updates.
        """

        is_new = not task.task_key and self.get_task(task.id) is None
        moves = list(task.pending_moves)
        facts = list(task.pending_facts)
        events = list(task.pending_events)
        # The step a stored task is at changes only with its moves.
        step_update = (
            "workflow_current_step = excluded.workflow_current_step,\n                    "
            if moves or not task.read_from_store
            else ""
        )

        def _write_task(connection: Any) -> str:
            self.check_task_fence(connection, task.id)
            stored = _stored_state(connection, task.id)
            # Allocate inside the transaction so the sequence bump and the
            # INSERT commit together; a rolled-back attempt leaves no gap.
            task_key = task.task_key or (self._next_task_key(task.project_id) if is_new else "")
            connection.execute(
                f"""
                INSERT INTO tasks (
                    id, sprint_id, project_id, title, task_key, description, status, task_type,
                    priority, order_index, branch_name, worktree_path, assigned_role,
                    acceptance_criteria, blocked_reason, block_json, created_by,
                    depends_on_task_ids, workflow_current_step,
                    workflow_carried_output, step_start_step, step_start_head, step_start_dirty,
                    step_visit_counts, step_visit_numbers, step_failures, completion_evidence_json,
                    executor_overrides_json, rests_on_json, labels_json, frozen_json,
                    source_system, source_ref, source_url, reporter,
                    created_at, started_at, completed_at,
                    paused_at, paused_by, pause_mode, block_requested, block_requested_json,
                    responsible_id, named_workflow_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                          %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(id) DO UPDATE SET
                    sprint_id = excluded.sprint_id,
                    project_id = excluded.project_id,
                    title = excluded.title,
                    description = excluded.description,
                    status = excluded.status,
                    task_type = excluded.task_type,
                    priority = excluded.priority,
                    order_index = excluded.order_index,
                    branch_name = excluded.branch_name,
                    worktree_path = excluded.worktree_path,
                    assigned_role = excluded.assigned_role,
                    acceptance_criteria = excluded.acceptance_criteria,
                    blocked_reason = excluded.blocked_reason,
                    block_json = excluded.block_json,
                    created_by = excluded.created_by,
                    depends_on_task_ids = excluded.depends_on_task_ids,
                    {step_update}workflow_carried_output = excluded.workflow_carried_output,
                    step_start_step = excluded.step_start_step,
                    step_start_head = excluded.step_start_head,
                    step_start_dirty = excluded.step_start_dirty,
                    step_visit_counts = excluded.step_visit_counts,
                    step_visit_numbers = excluded.step_visit_numbers,
                    step_failures = excluded.step_failures,
                    completion_evidence_json = excluded.completion_evidence_json,
                    executor_overrides_json = excluded.executor_overrides_json,
                    rests_on_json = excluded.rests_on_json,
                    labels_json = excluded.labels_json,
                    source_system = excluded.source_system,
                    source_ref = excluded.source_ref,
                    source_url = excluded.source_url,
                    reporter = excluded.reporter,
                    created_at = excluded.created_at,
                    started_at = excluded.started_at,
                    completed_at = excluded.completed_at
                """,
                (
                    task.id,
                    task.sprint_id,
                    task.project_id,
                    task.title,
                    task_key,
                    task.description,
                    task.status,
                    task.task_type,
                    task.priority,
                    task.order_index,
                    task.branch_name,
                    getattr(task, "worktree_path", None),
                    task.assigned_role,
                    task.acceptance_criteria,
                    task.blocked_reason,
                    _block_json(task.block),
                    task.created_by,
                    _json_dumps(task.depends_on_task_ids),
                    task.workflow_current_step,
                    task.workflow_carried_output,
                    task.step_start_step,
                    task.step_start_head,
                    _dirty_json(task.step_start_dirty),
                    _json_dumps(task.step_visit_counts),
                    _json_dumps(task.step_visit_numbers),
                    _json_dumps(task.step_failures),
                    _serialize_evidence(getattr(task, "completion_evidence", None)),
                    _json_dumps(getattr(task, "executor_overrides", {}) or {}),
                    _json_dumps([ref.as_dict() for ref in task.rests_on]),
                    _json_dumps(list(task.labels)),
                    _json_dumps(task.frozen.as_dict()),
                    getattr(task, "source_system", None),
                    getattr(task, "source_ref", None),
                    getattr(task, "source_url", None),
                    getattr(task, "reporter", None),
                    task.created_at,
                    task.started_at,
                    task.completed_at,
                    # A new row takes its pause from the object (a task that
                    # joins a paused sprint); an existing row's pause is
                    # changed only by the pause methods below, so a task
                    # object read before a user paused it cannot lift it.
                    task.paused_at,
                    task.paused_by,
                    task.pause_mode,
                    task.block_requested,
                    _block_json(task.requested_block),
                    # As a pause: written with a new row, and changed only
                    # by set_task_responsible.
                    task.responsible_id,
                    # Likewise: changed only by set_task_named_workflow.
                    task.named_workflow,
                ),
            )
            TransitionStore.write_moves(connection, moves)
            FactStore.write_facts(connection, _with_block_facts(connection, task, stored, moves, facts))
            for event in events:
                self.save_event(event)
            return task_key

        task.task_key = self._write_immediate(_write_task)
        _written(task, moves, facts, events)
        return task

    def _ensure_project_key_prefix(self, project_id: str) -> str:
        """Return the project's task-key prefix, deriving and persisting one if unset."""

        row = self._connection.execute(
            "SELECT name, task_key_prefix FROM projects WHERE id = %s",
            (project_id,),
        ).fetchone()
        if row is None:
            return "TASK"
        prefix = (row["task_key_prefix"] or "").strip()
        if prefix:
            return prefix
        prefix = derive_task_key_prefix(row["name"])
        self._connection.execute(
            "UPDATE projects SET task_key_prefix = %s WHERE id = %s",
            (prefix, project_id),
        )
        return prefix

    def _next_task_key(self, project_id: str) -> str:
        """Allocate the next ``PREFIX-N`` key from the project's sequence.

        Must be called inside the caller's write transaction. The ``UPDATE``
        takes the database write lock, so concurrent writers serialize on the
        sequence and can never mint the same key. Keys that already exist
        (explicitly assigned rows) are skipped.
        """

        prefix = self._ensure_project_key_prefix(project_id)
        while True:
            row = self._connection.execute(
                "UPDATE projects SET task_key_seq = task_key_seq + 1 WHERE id = %s "
                "RETURNING task_key_seq",
                (project_id,),
            ).fetchone()
            if row is None:
                return f"{prefix}-1"
            candidate = f"{prefix}-{int(row['task_key_seq'])}"
            taken = self._connection.execute(
                "SELECT 1 FROM tasks WHERE project_id = %s AND task_key = %s LIMIT 1",
                (project_id, candidate),
            ).fetchone()
            if taken is None:
                return candidate

    @retried_on_lock
    def _backfill_task_keys(self) -> None:
        """Assign keys to any pre-existing keyless tasks (one-time, idempotent)."""

        missing = self._connection.execute(
            "SELECT 1 FROM tasks WHERE task_key = '' LIMIT 1"
        ).fetchone()
        if missing is None:
            return
        with self._connection:
            project_ids = [
                row["id"] for row in self._connection.execute("SELECT id FROM projects")
            ]
            for project_id in project_ids:
                keyless = self._connection.execute(
                    "SELECT id FROM tasks WHERE project_id = %s AND task_key = '' "
                    "ORDER BY created_at, id",
                    (project_id,),
                ).fetchall()
                for row in keyless:
                    self._connection.execute(
                        "UPDATE tasks SET task_key = %s WHERE id = %s",
                        (self._next_task_key(project_id), row["id"]),
                    )
            self._record_merges_of_keyed_tasks()

    def _record_merges_of_keyed_tasks(self) -> None:
        """Record the merges of tasks that had no key when their merge was recorded.

        ``task_merges`` names a task by its key (ADR-0045 rule 5), so a merge
        of a keyless task gets no row from the trigger or from migration 41's
        fill-in; once the task has a key, its merges are recorded here, in the
        caller's transaction, once per event.
        """

        if "task_merges" not in self._table_names():
            return
        self._connection.execute(
            f"""
            INSERT INTO task_merges
                (event_id, project_id, task_key, merged_at, sha, target_before, recorded_at)
            SELECT e.id, t.project_id, t.task_key, e.timestamp,
                   {fragments.json_text("e.payload_json", "sha")},
                   {fragments.json_text("e.payload_json", "target_before")},
                   COALESCE(({fragments.json_text("e.payload_json", "recorded_at")})::timestamptz, e.timestamp)
            FROM events e JOIN tasks t ON t.id = e.task_id
            WHERE e.event_type = 'engine.merge' AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM task_merges m WHERE m.event_id = e.id)
            ORDER BY e.timestamp, e.id
            """
        )

    @retried_on_lock
    def claim_answered_question(self, task_id: str, *, by: str | None = None) -> bool:
        """Take a task off waiting for an answer, if it still waits; False when another answer got there first.

        One conditional write, so two answers sent at once (the dashboard and
        the CLI) cannot both be recorded: the second finds the task no longer
        waiting. Whether it waits for an answer is its block's record. The
        block's end is written with it, as ``by``'s (``block.ended``).
        """

        def _claim(connection: Any) -> int:
            stored = _stored_state(connection, task_id)
            claimed = connection.execute(
                "UPDATE tasks SET status = 'in_progress', blocked_reason = NULL "
                "WHERE id = %s AND status = 'blocked' AND block_json->>'kind' = 'question'",
                (task_id,),
            ).rowcount
            task = self.get_task(task_id) if claimed else None
            if task is not None:
                FactStore.write_facts(
                    connection,
                    block_facts(
                        task,
                        stored_status=stored[0],
                        stored_block=stored[1],
                        stored_step=stored[2],
                        moves=[],
                        ended_by=(by or "").strip() or None,
                        how="answered",
                        subject=TransitionStore.latest_subject(connection, task_id),
                    ),
                )
            return claimed

        return self._write(_claim) > 0

    def record_task_block(self, task_id: str, block: Block) -> bool:
        """Write the record of a block made before blocks were recorded, once.

        Only on a task still blocked without one: a record written meanwhile
        (by an engine, or by another first read) is kept. Returns whether it
        was written.
        """

        def _write(connection: Any) -> int:
            return connection.execute(
                "UPDATE tasks SET block_json = %s "
                "WHERE id = %s AND status = 'blocked' AND block_json IS NULL",
                (_block_json(block), task_id),
            ).rowcount

        return self._write(_write) > 0

    def set_task_block_scope(self, task_id: str, expected: Block, block: Block) -> bool:
        """Write a blocked task's block with its scope changed; True when written.

        Only while the task is still blocked with a block of ``expected``'s
        kind and scope: a block that ended, was replaced or was changed by
        another person since it was read is left alone.
        """

        def _write(connection: Any) -> int:
            return connection.execute(
                "UPDATE tasks SET block_json = %s "
                "WHERE id = %s AND status = 'blocked' AND block_json->>'kind' = %s "
                "AND COALESCE(block_json->>'scope', 'task') = %s",
                (_block_json(block), task_id, expected.kind, expected.scope),
            ).rowcount

        return self._write(_write) > 0

    def set_task_responsible(self, task_id: str, person_id: str | None) -> bool:
        """Name a task's responsible person, or nobody: its project's owners."""

        def _set(connection: Any) -> int:
            return connection.execute(
                "UPDATE tasks SET responsible_id = %s WHERE id = %s", (person_id, task_id)
            ).rowcount

        return self._write(_set) > 0

    def set_task_named_workflow(self, task_id: str, workflow_id: str | None) -> bool:
        """Name the workflow a task is to run through, or none; False once it has its instance.

        A task's workflow is chosen when its instance is created (ADR-0053
        decision 1), so its name may change only before. Held under the
        writers' lock, as the instance's start is: one or the other comes
        first.
        """

        def _set(connection: Any) -> bool:
            started = connection.execute(
                "SELECT 1 FROM workflow_instances WHERE owner_kind = 'task' AND owner_id = %s",
                (task_id,),
            ).fetchone()
            if started is not None:
                return False
            connection.execute(
                "UPDATE tasks SET named_workflow_id = %s WHERE id = %s", (workflow_id, task_id)
            )
            return True

        return self._write_immediate(_set)

    def workflows_named_by_waiting_tasks(
        self, project_id: str, *, queued_in: str | None = None
    ) -> dict[str, list[str]]:
        """The workflows a project's tasks name that have not started, each with those tasks' keys.

        A task that has its instance has its workflow already; one done or
        cancelled will not start. With ``queued_in``, only the To do tasks of
        that sprint: the ones an engine may start next.
        """

        queued = "AND t.sprint_id = %s AND t.status = 'todo'" if queued_in is not None else ""
        rows = self._connection.execute(
            f"""
            SELECT t.named_workflow_id, COALESCE(NULLIF(t.task_key, ''), t.id) AS name
            FROM tasks t
            WHERE t.project_id = %s AND t.named_workflow_id IS NOT NULL
              AND t.status NOT IN ('done', 'cancelled')
              {queued}
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_instances w
                  WHERE w.owner_kind = 'task' AND w.owner_id = t.id
              )
            ORDER BY name
            """,
            (project_id,) if queued_in is None else (project_id, queued_in),
        ).fetchall()
        named: dict[str, list[str]] = {}
        for row in rows:
            named.setdefault(row["named_workflow_id"], []).append(row["name"])
        return named

    def release_tasks_of(self, person_id: str, project_id: str | None = None) -> list[str]:
        """Leave a person's unfinished tasks with nobody named; returns their ids.

        Of one project, or of every project. A finished task keeps the name.
        """

        def _release(connection: Any) -> list[str]:
            rows = connection.execute(
                "UPDATE tasks SET responsible_id = NULL WHERE responsible_id = %s "
                "AND status NOT IN ('done', 'cancelled') "
                "AND (%s::text IS NULL OR project_id = %s) RETURNING id",
                (person_id, project_id, project_id),
            ).fetchall()
            return sorted(row[0] for row in rows)

        return self._write(_release)

    def get_task(self, task_id: str) -> Task | None:
        """Return one task by identifier."""

        row = self._connection.execute(
            "SELECT * FROM tasks WHERE id = %s",
            (task_id,),
        ).fetchone()
        return _row_to_task(row) if row else None

    def find_tasks_by_key(self, task_key: str, *, project_id: str | None = None) -> list[Task]:
        """Return the tasks carrying ``task_key`` (e.g. ``FOR-56``), one per project.

        A key is unique within a project, not across them. Matching ignores case.
        """

        sql = "SELECT * FROM tasks WHERE LOWER(task_key) = LOWER(%s) AND task_key <> ''"
        params: list[Any] = [task_key.strip()]
        if project_id is not None:
            sql += " AND project_id = %s"
            params.append(project_id)
        sql += " ORDER BY project_id, id"
        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [_row_to_task(row) for row in rows]

    def list_tasks(
        self,
        *,
        project_id: str | None = None,
        sprint_id: str | None = None,
        status: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[Task]:
        """List tasks filtered by project and or sprint."""

        filters: list[str] = []
        params: list[Any] = []
        if status is not None and statuses is not None:
            raise ValueError("Provide either status or statuses, not both.")
        if project_id is not None:
            filters.append("project_id = %s")
            params.append(project_id)
        if sprint_id is not None:
            filters.append("sprint_id = %s")
            params.append(sprint_id)
        if status is not None:
            statuses = (status,)
        if statuses is not None:
            placeholders = ", ".join("%s" for _ in statuses)
            filters.append(f"status IN ({placeholders})")
            params.extend(statuses)

        sql = "SELECT * FROM tasks"
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"
        sql = f"{sql} ORDER BY priority DESC, order_index ASC, created_at ASC, id ASC"

        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [_row_to_task(row) for row in rows]

    def next_task_order_index(self, sprint_id: str) -> int:
        """Return the next order_index for a task in a sprint (max + 1)."""
        row = self._connection.execute(
            """
            SELECT MAX(order_index) AS max_idx FROM tasks WHERE sprint_id = %s
            """,
            (sprint_id,),
        ).fetchone()
        max_idx = row["max_idx"] if row and row["max_idx"] is not None else -1
        return max_idx + 1

    def find_task_by_branch(
        self,
        *,
        project_id: str,
        branch_name: str,
    ) -> Task | None:
        """Return the best task match for one persisted branch name."""

        row = self._connection.execute(
            """
            SELECT * FROM tasks
            WHERE project_id = %s AND branch_name = %s
            ORDER BY
                CASE status
                    WHEN 'in_progress' THEN 0
                    WHEN 'blocked' THEN 1
                    WHEN 'todo' THEN 2
                    WHEN 'triage' THEN 3
                    WHEN 'done' THEN 4
                    WHEN 'cancelled' THEN 5
                    ELSE 6
                END,
                created_at DESC,
                id DESC
            LIMIT 1
            """,
            (project_id, branch_name),
        ).fetchone()
        return _row_to_task(row) if row else None

    @retried_on_lock
    def delete_task(self, task_id: str) -> dict[str, str]:
        """Delete a task and everything that hangs off it, in one transaction."""

        with self._connection:
            self._forget_as_dependency(self._connection, "SELECT %s AS id", (task_id,))
            self._delete_task_dependents(self._connection, "SELECT %s AS id", (task_id,))
            self._connection.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
        return {"ok": "deleted"}

    def tasks_waiting_for(self, task_id: str) -> list[Task]:
        """The tasks that name ``task_id`` among the tasks they wait for."""

        rows = self._connection.execute(
            "SELECT * FROM tasks WHERE EXISTS ("
            "SELECT 1 FROM json_array_elements_text(depends_on_task_ids) AS waited(id) "
            "WHERE waited.id = %s) ORDER BY priority DESC, order_index ASC, created_at ASC, id ASC",
            (task_id,),
        ).fetchall()
        return [_row_to_task(row) for row in rows]

    @staticmethod
    def _forget_as_dependency(
        connection: Any,
        task_ids_sql: str,
        params: tuple[Any, ...],
    ) -> None:
        """Take the tasks selected by ``task_ids_sql`` out of what the other tasks wait for.

        A task that waits for one that no longer exists can never start
        (selection reads a missing dependency as unmet), and nothing shows a
        person why (FOR-F24). The deleted task is no longer a condition.
        """

        connection.execute(
            "UPDATE tasks SET depends_on_task_ids = ("
            "SELECT COALESCE(json_agg(waited.id ORDER BY waited.position), '[]'::json) "
            "FROM json_array_elements_text(tasks.depends_on_task_ids) "
            "WITH ORDINALITY AS waited(id, position) "
            f"WHERE waited.id NOT IN ({task_ids_sql})) "
            f"WHERE tasks.id NOT IN ({task_ids_sql}) AND EXISTS ("
            "SELECT 1 FROM json_array_elements_text(tasks.depends_on_task_ids) AS waited(id) "
            f"WHERE waited.id IN ({task_ids_sql}))",
            (*params, *params, *params),
        )

    @staticmethod
    def _delete_task_dependents(
        connection: Any,
        task_ids_sql: str,
        params: tuple[Any, ...],
    ) -> None:
        """Delete rows that reference the tasks selected by ``task_ids_sql``.

        Covers events, runs, human gate decisions, and task
        leases. Ordered so every foreign key is satisfied even on databases
        whose gate tables predate the ON DELETE rules from migration 14.
        """

        connection.execute(
            f"DELETE FROM events WHERE task_id IN ({task_ids_sql})"
            f" OR run_id IN (SELECT id FROM runs WHERE task_id IN ({task_ids_sql}))",
            (*params, *params),
        )
        connection.execute(
            f"DELETE FROM human_gate_decisions WHERE task_id IN ({task_ids_sql})",
            params,
        )
        connection.execute(
            f"DELETE FROM leases WHERE resource_type = 'task'"
            f" AND resource_id IN ({task_ids_sql})",
            params,
        )
        connection.execute(
            f"DELETE FROM runs WHERE task_id IN ({task_ids_sql})",
            params,
        )

    def task_counts(
        self,
        project_id: str | None = None,
        sprint_id: str | None = None,
    ) -> dict[str, int]:
        """Return task counts keyed by task status."""

        sql = "SELECT status, COUNT(*) AS value FROM tasks"
        filters: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            filters.append("project_id = %s")
            params.append(project_id)
        if sprint_id is not None:
            filters.append("sprint_id = %s")
            params.append(sprint_id)
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"
        sql = f"{sql} GROUP BY status"

        counts = {status: 0 for status in TASK_STATUSES}
        for row in self._connection.execute(sql, tuple(params)).fetchall():
            counts[str(row["status"])] = int(row["value"])
        return counts

    def find_task_by_source(
        self, *, project_id: str, source_system: str, source_ref: str
    ) -> Task | None:
        """Return the task a system already filed under one external reference.

        This is the intake idempotency lookup: the same incident posted twice
        must resolve to the same task rather than a duplicate.
        """

        if not source_system or not source_ref:
            return None
        row = self._connection.execute(
            """
            SELECT * FROM tasks
            WHERE project_id = %s AND source_system = %s AND source_ref = %s
            ORDER BY created_at ASC, id ASC
            LIMIT 1
            """,
            (project_id, source_system, source_ref),
        ).fetchone()
        return _row_to_task(row) if row else None
