"""Decision gates, human gate decisions and merge waivers."""

from __future__ import annotations

import json as _json

from ..domain.models import (
    DecisionGate,
    HumanGateDecision,
    MergeWaiver,
    utc_now_text,
)
from .base import (
    StoreBase,
    retried_on_lock,
)
from .rows import (
    _row_to_gate,
    _row_to_human_gate_decision,
    _row_to_merge_waiver,
)


class GateStore(StoreBase):
    """Decision gates, human gate decisions and merge waivers."""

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

    @retried_on_lock
    def save_merge_waiver(self, waiver: MergeWaiver) -> MergeWaiver:
        """Insert a merge waiver record."""
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO merge_waivers (
                    id, task_id, project_id, waiver_type, reason,
                    approved_by, approved_at, branch_name, head_sha, base_sha,
                    expires_at, revoked_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    waiver.id,
                    waiver.task_id,
                    waiver.project_id,
                    waiver.waiver_type,
                    waiver.reason,
                    waiver.approved_by,
                    waiver.approved_at,
                    waiver.branch_name,
                    waiver.head_sha,
                    waiver.base_sha,
                    waiver.expires_at,
                    waiver.revoked_at,
                ),
            )
        return waiver

    def get_merge_waiver(self, waiver_id: str) -> MergeWaiver | None:
        """Return a merge waiver by ID."""
        row = self._connection.execute(
            "SELECT * FROM merge_waivers WHERE id = %s",
            (waiver_id,),
        ).fetchone()
        return _row_to_merge_waiver(row) if row else None

    def get_active_merge_waiver(
        self,
        task_id: str,
        branch_name: str,
        head_sha: str,
        waiver_type: str | None = None,
    ) -> MergeWaiver | None:
        """Return an active (non-revoked, non-expired) waiver for a task and branch head.

        A waiver is active if:
        - revoked_at is NULL
        - expires_at is NULL or in the future
        - branch_name matches
        - head_sha matches (waiver is tied to specific branch state)
        - waiver_type matches if specified
        """
        now = utc_now_text()
        # The type is a condition only when given: a bare parameter in
        # ``? IS NULL`` has no type on Postgres.
        type_clause = "" if waiver_type is None else " AND waiver_type = %s"
        row = self._connection.execute(
            f"""
            SELECT * FROM merge_waivers
            WHERE task_id = %s
              AND branch_name = %s
              AND head_sha = %s
              AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > %s){type_clause}
            ORDER BY approved_at DESC
            LIMIT 1
            """,
            (task_id, branch_name, head_sha, now, *(() if waiver_type is None else (waiver_type,))),
        ).fetchone()
        return _row_to_merge_waiver(row) if row else None

    def list_active_merge_waivers(
        self,
        task_id: str,
        branch_name: str,
        waiver_type: str | None = None,
    ) -> list[MergeWaiver]:
        """Return active (non-revoked, non-expired) waivers for a task and branch."""
        now = utc_now_text()
        type_clause = "" if waiver_type is None else " AND waiver_type = %s"
        rows = self._connection.execute(
            f"""
            SELECT * FROM merge_waivers
            WHERE task_id = %s
              AND branch_name = %s
              AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > %s){type_clause}
            ORDER BY approved_at DESC
            """,
            (task_id, branch_name, now, *(() if waiver_type is None else (waiver_type,))),
        ).fetchall()
        return [_row_to_merge_waiver(row) for row in rows]

    @retried_on_lock
    def revoke_merge_waiver(self, waiver_id: str) -> bool:
        """Revoke a merge waiver by setting revoked_at. Returns True if found and revoked."""
        now = utc_now_text()
        with self._connection:
            cursor = self._connection.execute(
                "UPDATE merge_waivers SET revoked_at = %s WHERE id = %s AND revoked_at IS NULL",
                (now, waiver_id),
            )
            return cursor.rowcount > 0
