"""A user's holds on work (ADR-0043): a task's pause, and blocks on a sprint
or the workspace.

A pause is four columns of ``tasks`` that only these methods write, so the
engine's writes (``update_task_engine_state``) and a task object read
before a user paused it can never lift a pause. A block on a sprint or the
workspace is a row of ``holds``.
"""

from __future__ import annotations

from typing import Any

from collections.abc import Iterable

from ..domain.blocks import Block
from ..domain.facts import block_facts
from ..domain.holds import PAUSABLE_TASK_STATUSES, WORKSPACE_SCOPE_ID, LevelBlock
from ..domain.transitions import OVERRIDE, move_task
from .base import StoreBase
from .rows import _json_dumps
from .transitions import TransitionStore
from .facts import FactStore

#: Who asked for a Block whose request does not say (an engine of the
#: version before made it).
UNRECORDED_ACTOR = "unrecorded"


def _block_from_row(row: Any) -> LevelBlock:
    return LevelBlock(
        scope=row["scope"],
        scope_id=row["scope_id"],
        project_id=row["project_id"],
        reason=row["reason"],
        set_by=row["set_by"],
        set_at=row["set_at"],
    )


def _placeholders(values: list[str]) -> str:
    return ", ".join("%s" for _ in values)


class HoldStore(StoreBase):
    """Pauses on tasks and blocks on sprints and the workspace."""

    # ── Task pauses ──────────────────────────────────────────────────────

    def pause_tasks(
        self,
        task_ids: Iterable[str],
        *,
        by: str,
        at: str,
        mode: str,
    ) -> list[str]:
        """Pause the given tasks that may be paused. Returns the ids paused.

        A task already paused keeps who paused it and when; a Stop (``now``)
        still turns its pause into a cut, so the step it runs is ended. A
        finished, filed or cancelled task is left alone.
        """

        ids = list(dict.fromkeys(task_ids))
        if not ids:
            return []
        statuses = sorted(PAUSABLE_TASK_STATUSES)

        def _write(connection: Any) -> list[str]:
            rows = connection.execute(
                f"SELECT id FROM tasks WHERE id IN ({_placeholders(ids)}) "
                f"AND status IN ({_placeholders(statuses)})",
                (*ids, *statuses),
            ).fetchall()
            changed = [row["id"] for row in rows]
            if not changed:
                return []
            connection.execute(
                f"""
                UPDATE tasks
                SET paused_at = COALESCE(paused_at, %s),
                    paused_by = COALESCE(paused_by, %s),
                    pause_mode = CASE
                        WHEN %s = 'now' THEN 'now'
                        ELSE COALESCE(pause_mode, %s)
                    END
                WHERE id IN ({_placeholders(changed)})
                """,
                (at, by, mode, mode, *changed),
            )
            return changed

        return self._write(_write)

    def resume_tasks(self, task_ids: Iterable[str]) -> list[str]:
        """Lift the pause of the given tasks. Returns the ids resumed.

        A task whose Block waits for its step to end is not resumed: only
        Unblock lifts a block.
        """

        ids = list(dict.fromkeys(task_ids))
        if not ids:
            return []

        def _write(connection: Any) -> list[str]:
            rows = connection.execute(
                f"SELECT id FROM tasks WHERE id IN ({_placeholders(ids)}) "
                "AND paused_at IS NOT NULL AND block_requested IS NULL",
                ids,
            ).fetchall()
            changed = [row["id"] for row in rows]
            if changed:
                connection.execute(
                    "UPDATE tasks SET paused_at = NULL, paused_by = NULL, "
                    f"pause_mode = NULL WHERE id IN ({_placeholders(changed)})",
                    changed,
                )
            return changed

        return self._write(_write)

    def clear_task_hold(self, task_id: str) -> None:
        """Forget a task's pause and any Block waiting for its step.

        For a task that moved to another sprint or the backlog, was closed
        or reopened: a hold does not outlive what it was set on.
        """

        self._write(
            lambda connection: connection.execute(
                "UPDATE tasks SET paused_at = NULL, paused_by = NULL, "
                "pause_mode = NULL, block_requested = NULL WHERE id = %s",
                (task_id,),
            )
        )

    def request_task_block(
        self, task_id: str, *, reason: str, block: Block | None = None, by: str | None = None
    ) -> None:
        """Hold a task the engine is on, and block it with ``reason`` once its step ends.

        The request is a hold of its own; a user's pause, if any, is left as
        it is, and stays after the block is applied or withdrawn. ``block`` is
        the record it is applied with: a person's block, and what the checks
        of a cut-off step found. ``by`` is the person who asked: the move the
        Block makes when it is applied names them (kept when not given).
        """

        record = block or Block(kind="person")
        self._write(
            lambda connection: connection.execute(
                "UPDATE tasks SET block_requested = %s, block_requested_json = %s, "
                "block_requested_by = COALESCE(%s, block_requested_by) WHERE id = %s",
                (reason, _json_dumps(record.as_dict()), by, task_id),
            )
        )

    def withdraw_task_block_request(self, task_id: str) -> bool:
        """Forget a Block that was still waiting for the task's step to end."""

        def _write(connection: Any) -> bool:
            cursor = connection.execute(
                "UPDATE tasks SET block_requested = NULL, block_requested_by = NULL "
                "WHERE id = %s AND block_requested IS NOT NULL",
                (task_id,),
            )
            return cursor.rowcount > 0

        return self._write(_write)

    def apply_requested_block(self, task_id: str, *, subject: str | None = None) -> str | None:
        """Block a task whose requested Block was waiting for its step to end.

        The engine calls it when the step has ended, or when it finds the
        request on a task no step of which runs (the step was cut, or the
        engine stopped). Returns the reason, or None when there was no Block
        waiting (a user unblocked it meanwhile). A user's pause stays.

        A task the engine has blocked meanwhile for a check that failed (its
        commits reached the default branch, say) keeps that block, and its
        reason with the person's added: theirs in its place would hide the
        check from whoever unblocks the task.

        ``subject`` is the commit the person's move is about, read by the
        caller (``history/subjects.py`` ``move_subject``: the store reads no
        git).
        """

        def _write(connection: Any) -> str | None:
            self.check_task_fence(connection, task_id)
            row = connection.execute(
                "SELECT block_requested, block_requested_by FROM tasks WHERE id = %s "
                "AND block_requested IS NOT NULL AND status != 'cancelled' FOR UPDATE",
                (task_id,),
            ).fetchone()
            if row is None:
                return None
            # The person's Block is their move: from the step the task is
            # at to none, in the transaction that clears the step.
            task = self.get_task(task_id)
            assert task is not None  # read above, under the writers' lock
            stored_step = task.workflow_current_step
            move_task(
                task,
                None,
                made_by=OVERRIDE,
                outcome="block",
                actor=row["block_requested_by"] or UNRECORDED_ACTOR,
                reason=str(row["block_requested"]),
                subject=subject,
            )
            TransitionStore.write_moves(connection, task.pending_moves)
            # The block's start, the person's, in the same transaction.
            stored_status, stored_block = task.status, task.block if task.status == "blocked" else None
            stored_reason = task.blocked_reason or ""
            task.status = "blocked"
            task.blocked_reason = str(row["block_requested"])
            # A request an engine of the version before made has no record: it is
            # a person's block all the same.
            task.block = task.requested_block or Block(kind="person")
            if stored_block is not None and stored_block.stands_for_a_failed_check:
                task.blocked_reason = f"{stored_reason} {task.blocked_reason}".strip()
                task.block = stored_block.with_account(
                    unchecked=task.block.range_unchecked, violation=task.block.write_scope
                )
            FactStore.write_facts(
                connection,
                block_facts(
                    task,
                    stored_status=stored_status,
                    stored_block=stored_block,
                    stored_step=stored_step,
                    moves=task.pending_moves,
                    requested_by=row["block_requested_by"] or UNRECORDED_ACTOR,
                    subject=TransitionStore.latest_subject(connection, task.id),
                ),
            )
            connection.execute(
                """
                UPDATE tasks
                SET status = 'blocked', blocked_reason = %s, block_json = %s,
                    block_requested = NULL, block_requested_by = NULL,
                    -- Unblock starts the workflow over; a step left here could
                    -- read as a gate waiting for a decision.
                    workflow_current_step = NULL, workflow_carried_output = NULL
                WHERE id = %s
                """,
                (task.blocked_reason, _json_dumps(task.block.as_dict()), task_id),
            )
            return task.blocked_reason

        return self._write_immediate(_write)

    # ── Blocks on a sprint or the workspace ──────────────────────────────

    def get_level_block(self, scope: str, scope_id: str) -> LevelBlock | None:
        row = self._connection.execute(
            "SELECT * FROM holds WHERE scope = %s AND scope_id = %s",
            (scope, scope_id),
        ).fetchone()
        return _block_from_row(row) if row is not None else None

    def get_sprint_block(self, sprint_id: str | None) -> LevelBlock | None:
        if not sprint_id:
            return None
        return self.get_level_block("sprint", sprint_id)

    def get_workspace_block(self) -> LevelBlock | None:
        return self.get_level_block("workspace", WORKSPACE_SCOPE_ID)

    def list_level_blocks(self) -> list[LevelBlock]:
        rows = self._connection.execute(
            "SELECT * FROM holds ORDER BY set_at"
        ).fetchall()
        return [_block_from_row(row) for row in rows]

    def set_level_block(self, block: LevelBlock) -> LevelBlock:
        """Set a block. A level already blocked keeps its first block."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO holds (scope, scope_id, project_id, reason, set_by, set_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT(scope, scope_id) DO NOTHING
                """,
                (
                    block.scope,
                    block.scope_id,
                    block.project_id,
                    block.reason,
                    block.set_by,
                    block.set_at,
                ),
            )

        self._write(_write)
        stored = self.get_level_block(block.scope, block.scope_id)
        assert stored is not None
        return stored

    def delete_level_block(self, scope: str, scope_id: str) -> bool:
        """Lift a block. False when there was none."""

        def _write(connection: Any) -> bool:
            cursor = connection.execute(
                "DELETE FROM holds WHERE scope = %s AND scope_id = %s",
                (scope, scope_id),
            )
            return cursor.rowcount > 0

        return self._write(_write)
