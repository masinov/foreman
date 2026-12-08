"""Decision gates and human gate decisions."""

from __future__ import annotations

import json as _json

from ..domain.models import (
    DecisionGate,
    HumanGateDecision,
)
from .base import (
    StoreBase,
    retried_on_lock,
)
from .rows import (
    _row_to_gate,
    _row_to_human_gate_decision,
)


class GateStore(StoreBase):
    """Decision gates and human gate decisions."""

    @retried_on_lock
    def save_decision_gate(self, gate: DecisionGate) -> DecisionGate:
        """Insert or update a decision gate record."""
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO decision_gates (
                    id, project_id, sprint_id, raised_at,
                    conflict_description, suggested_order, suggested_reason,
                    status, resolved_at, resolved_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    resolved_at = excluded.resolved_at,
                    resolved_by = excluded.resolved_by
                """,
                (
                    gate.id,
                    gate.project_id,
                    gate.sprint_id,
                    gate.raised_at,
                    gate.conflict_description,
                    _json.dumps(gate.suggested_order),
                    gate.suggested_reason,
                    gate.status,
                    gate.resolved_at,
                    gate.resolved_by,
                ),
            )
        return gate

    def get_decision_gate(self, gate_id: str) -> DecisionGate | None:
        """Return one decision gate by id."""
        row = self._connection.execute(
            "SELECT * FROM decision_gates WHERE id = %s", (gate_id,)
        ).fetchone()
        return _row_to_gate(row) if row else None

    def list_decision_gates(
        self,
        project_id: str,
        *,
        status: str | None = None,
    ) -> list[DecisionGate]:
        """List decision gates for a project, optionally filtered by status."""
        if status is not None:
            rows = self._connection.execute(
                "SELECT * FROM decision_gates WHERE project_id = %s AND status = %s ORDER BY raised_at DESC",
                (project_id, status),
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT * FROM decision_gates WHERE project_id = %s ORDER BY raised_at DESC",
                (project_id,),
            ).fetchall()
        return [_row_to_gate(row) for row in rows]

    def save_human_gate_decision(self, decision: HumanGateDecision) -> HumanGateDecision:
        """Insert a human gate decision record.

        A decision the engine records (an auto-approval) is refused with
        ``FencedWriteError`` once the lease it holds on the task has lapsed or
        been taken over.
        """

        def _write(connection) -> None:
            self.check_task_fence(connection, decision.task_id)
            connection.execute(
                """
                INSERT INTO human_gate_decisions (
                    id, task_id, project_id, workflow_step,
                    decision, note, decided_by, decided_at, run_id,
                    branch_sha, base_sha, plan_fingerprint, plan_run_id,
                    version_named
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    decision.id,
                    decision.task_id,
                    decision.project_id,
                    decision.workflow_step,
                    decision.decision,
                    decision.note,
                    decision.decided_by,
                    decision.decided_at,
                    decision.run_id,
                    decision.branch_sha,
                    decision.base_sha,
                    decision.plan_fingerprint,
                    decision.plan_run_id,
                    bool(decision.version_named),
                ),
            )

        self._write_immediate(_write)
        return decision

    def get_human_gate_decision(
        self,
        task_id: str,
        workflow_step: str,
    ) -> HumanGateDecision | None:
        """Return the most recent human gate decision for a task/step."""
        row = self._connection.execute(
            """
            SELECT * FROM human_gate_decisions
            WHERE task_id = %s AND workflow_step = %s
            ORDER BY decided_at DESC
            LIMIT 1
            """,
            (task_id, workflow_step),
        ).fetchone()
        return _row_to_human_gate_decision(row) if row else None

    def human_gate_decisions_by_run(self, run_ids: list[str]) -> dict[str, HumanGateDecision]:
        """The gate decisions the given runs recorded, by run id."""

        if not run_ids:
            return {}
        marks = ", ".join("%s" for _ in run_ids)
        rows = self._connection.execute(
            f"SELECT * FROM human_gate_decisions WHERE run_id IN ({marks})",
            list(run_ids),
        ).fetchall()
        return {row["run_id"]: _row_to_human_gate_decision(row) for row in rows}

