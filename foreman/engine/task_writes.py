"""How the engine writes a task without overwriting an operator.

The engine and a person can change the same task at the same time. The engine
writes only the columns it owns, never touches a cancelled task, and picks up
what a person changed between steps.
"""

from __future__ import annotations

from collections.abc import Callable

from ..domain.errors import FencedWriteError
from ..domain.models import Event, Task
from ..store import ForemanStore
from .errors import LeaseLostError, OrchestratorError, TaskCancelledError


#: What a person edits and the engine never writes.
EDITED_FIELDS = (
    "title",
    "description",
    "acceptance_criteria",
    "rests_on",
    "task_type",
    "labels",
    "priority",
    "order_index",
    "depends_on_task_ids",
    "executor_overrides",
    "sprint_id",
    # The workflow the task names: changed only before its instance exists.
    "named_workflow",
)
#: A person's acceptance of a change to frozen files is written to the store
#: alone; the engine's next save must not write it over.
STORED_ACCEPTANCE_FIELDS = ("frozen", "frozen_read")


class TaskWrites:
    """The engine's writes to tasks in one store.

    ``fencing_token_for`` gives the fencing number of the task lease this
    engine holds, if any. A write under a lease that a newer one replaced is
    refused and raises ``LeaseLostError``: the task belongs to the new holder.

    ``announce`` is told of each event a write carried (``Task.pending_events``)
    once the write has committed (``RunRecords.announce``: the process log and
    the notifier), never before and never for a write that was not made.
    """

    def __init__(
        self,
        store: ForemanStore,
        *,
        fencing_token_for: Callable[[str], int | None] | None = None,
        announce: Callable[[Event], object] | None = None,
    ) -> None:
        self.store = store
        self._fencing_token_for = fencing_token_for or (lambda _task_id: None)
        self._announce = announce

    def save(
        self,
        task: Task,
        *,
        include_definition: bool = False,
        also: Callable[[], object] | None = None,
    ) -> None:
        """Persist the engine's view of a task without overwriting an operator's.

        Only workflow state is written (see ``update_task_engine_state``). A
        task the store does not know yet is inserted whole. A task an operator
        cancelled is left exactly as it is and ``TaskCancelledError`` stops
        whatever the engine was doing with it.

        ``also`` writes, in the same transaction, what must not be on record
        without this write nor missing beside it.
        """

        events = list(task.pending_events)
        try:
            written = self.store.update_task_engine_state(
                task,
                include_definition=include_definition,
                fencing_token=self._fencing_token_for(task.id),
                also=also,
            )
        except FencedWriteError as exc:
            raise LeaseLostError(
                f"Lease on task {task.id!r} was taken over by another engine; "
                f"this engine's write was refused. {exc}"
            ) from exc
        if written is None:
            self.store.save_task(task)
            if also is not None:
                also()
        elif written is False:
            raise TaskCancelledError(task.id)
        if self._announce is not None:
            for event in events:
                self._announce(event)

    def adopt_operator_changes(self, task: Task) -> Task:
        """Refresh the fields an operator owns from the store, in place.

        The engine keeps one task object for a whole workflow. Between steps
        it picks up what a person changed (wording, criteria, priority,
        dependencies, overrides) so the next prompt and model choice use it,
        and it returns the stored row so the caller can see a status change.
        """

        fresh = self.store.get_task(task.id)
        if fresh is None:
            raise OrchestratorError(f"Task {task.id!r} disappeared during execution.")
        for name in (*EDITED_FIELDS, *STORED_ACCEPTANCE_FIELDS):
            setattr(task, name, getattr(fresh, name))
        return fresh

    def adopt_edits(self, task: Task) -> None:
        """Refresh only the fields a person edits (labels among them), in place.

        For the moment a route is chosen: the engine never writes these, so
        nothing it set is overwritten, and what it holds in memory (a freeze it
        has not saved yet) is left as it is.
        """

        fresh = self.store.get_task(task.id)
        if fresh is None:
            raise OrchestratorError(f"Task {task.id!r} disappeared during execution.")
        for name in EDITED_FIELDS:
            setattr(task, name, getattr(fresh, name))
