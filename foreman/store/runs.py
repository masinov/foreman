"""Runs, their totals and their retention."""

from __future__ import annotations

import json
from typing import Any, Sequence

from . import fragments
from ..domain.activity import WhoRule

from ..domain.models import (
    Run,
)

from .base import (
    StoreBase,
    _PRUNE_PROTECTED_TASK_STATUSES,
    retried_on_lock,
)
from .rows import (
    _row_to_run,
    _token_usage_from_row,
)
from .workflow_instances import ROW_INSTANCE_SQL

#: The runs of a sprint's own workflow instance, by the sprint (its one parameter).
SPRINT_INSTANCE_IDS_SQL = (
    "SELECT id FROM workflow_instances WHERE owner_kind = 'sprint' AND owner_id = %s"
)


def _json_field(name: str) -> str:
    """A payload field's name, checked: it goes into SQL text, so it is never a caller's free text."""

    if not name.replace("_", "").isalnum():
        raise ValueError(f"Not a payload field name: {name!r}")
    return name


def _json_object(text: Any) -> dict[str, Any] | None:
    """The object a JSON field held, or None when it held no object."""

    if not isinstance(text, str) or not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class RunStore(StoreBase):
    """Runs, their totals and their retention."""

    def save_run(self, run: Run) -> Run:
        """Insert or update a run record.

        A task's run carries its task's instance, read from the task when the
        run does not name one; a sprint's run names its sprint's instance and
        no task (the database refuses any other mix). ``run.instance_id`` is
        set to the one written.
        """

        def _write_run(connection: Any) -> None:
            self.check_task_fence(connection, run.task_id)
            written = connection.execute(
                """
                INSERT INTO runs (
                    id, task_id, project_id, role_id, workflow_step, status, outcome,
                    outcome_detail, agent_backend, model, session_id, branch_name,
                    prompt_text, cost_usd, token_count, duration_ms, retry_count,
                    failure_type, started_at, completed_at, created_at,
                    input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,
                    commit_sha, session_cost_usd, record_json, verdict_refused, role_digest,
                    fallback_text, instance_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                          {instance})
                ON CONFLICT(id) DO UPDATE SET
                    task_id = excluded.task_id,
                    project_id = excluded.project_id,
                    role_id = excluded.role_id,
                    workflow_step = excluded.workflow_step,
                    status = excluded.status,
                    outcome = excluded.outcome,
                    outcome_detail = excluded.outcome_detail,
                    agent_backend = excluded.agent_backend,
                    model = excluded.model,
                    session_id = excluded.session_id,
                    branch_name = excluded.branch_name,
                    prompt_text = excluded.prompt_text,
                    cost_usd = excluded.cost_usd,
                    token_count = excluded.token_count,
                    duration_ms = excluded.duration_ms,
                    retry_count = excluded.retry_count,
                    failure_type = excluded.failure_type,
                    started_at = excluded.started_at,
                    completed_at = excluded.completed_at,
                    created_at = excluded.created_at,
                    input_tokens = excluded.input_tokens,
                    output_tokens = excluded.output_tokens,
                    cache_read_tokens = excluded.cache_read_tokens,
                    cache_creation_tokens = excluded.cache_creation_tokens,
                    commit_sha = excluded.commit_sha,
                    session_cost_usd = excluded.session_cost_usd,
                    record_json = excluded.record_json,
                    verdict_refused = excluded.verdict_refused,
                    role_digest = excluded.role_digest,
                    fallback_text = excluded.fallback_text,
                    instance_id = COALESCE(excluded.instance_id, runs.instance_id)
                RETURNING instance_id
                """.format(instance=ROW_INSTANCE_SQL),
                (
                    run.id,
                    run.task_id,
                    run.project_id,
                    run.role_id,
                    run.workflow_step,
                    run.status,
                    run.outcome,
                    run.outcome_detail,
                    run.agent_backend,
                    run.model,
                    run.session_id,
                    run.branch_name,
                    run.prompt_text,
                    run.cost_usd,
                    run.token_count,
                    run.duration_ms,
                    run.retry_count,
                    run.failure_type,
                    run.started_at,
                    run.completed_at,
                    run.created_at,
                    run.token_usage.input,
                    run.token_usage.output,
                    run.token_usage.cache_read,
                    run.token_usage.cache_creation,
                    run.commit_sha,
                    run.session_cost_usd,
                    json.dumps(run.record) if run.record is not None else None,
                    bool(run.verdict_refused),
                    run.role_digest,
                    run.fallback_text,
                    run.instance_id,
                    run.task_id,
                ),
            ).fetchone()
            run.instance_id = written["instance_id"]

        self._write_immediate(_write_run)
        return run

    def get_run(self, run_id: str) -> Run | None:
        """Return one run by identifier."""

        row = self._connection.execute(
            "SELECT * FROM runs WHERE id = %s",
            (run_id,),
        ).fetchone()
        return _row_to_run(row) if row else None

    def update_run_prompt(
        self, run_id: str, *, prompt_text: str, fallback_text: str | None = None
    ) -> None:
        """Update the prompt texts kept on ``run_id`` (when a worker claims a step and machine notes are added)."""

        def _update(connection: Any) -> None:
            connection.execute(
                "UPDATE runs SET prompt_text = %s, fallback_text = %s WHERE id = %s",
                (prompt_text, fallback_text, run_id),
            )

        self._write(_update)

    def list_runs(
        self,
        *,
        task_id: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
        statuses: Sequence[str] | None = None,
        instance_id: str | None = None,
    ) -> list[Run]:
        """List runs filtered by task, workflow instance and or project.

        By instance, a sprint's runs are read (they have no task), and a
        task's from when its instance started.
        """

        filters: list[str] = []
        params: list[Any] = []
        if status is not None and statuses is not None:
            raise ValueError("Provide either status or statuses, not both.")
        if task_id is not None:
            filters.append("task_id = %s")
            params.append(task_id)
        if instance_id is not None:
            filters.append("instance_id = %s")
            params.append(instance_id)
        if project_id is not None:
            filters.append("project_id = %s")
            params.append(project_id)
        if status is not None:
            statuses = (status,)
        if statuses is not None:
            placeholders = ", ".join("%s" for _ in statuses)
            filters.append(f"status IN ({placeholders})")
            params.extend(statuses)

        sql = "SELECT * FROM runs"
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"
        sql = f"{sql} ORDER BY created_at ASC, id ASC"

        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [_row_to_run(row) for row in rows]

    def list_task_runs_page(
        self,
        task_id: str,
        *,
        limit: int,
        offset: int,
        skip_roles: Sequence[str] = (),
        engine_role: str | None = None,
        commit_events: Sequence[tuple[str, str]] = (),
        report_event: tuple[str, str] | None = None,
    ) -> tuple[list[tuple[Run, int, str | None, dict[str, Any] | None]], int]:
        """One page of a task's runs, newest first, and the total count.

        Each run comes with its attempt at its step (1 for the first run
        of that step; records of ``engine_role`` are not attempts), the
        commit it was about (its own, else the one the first of
        ``commit_events`` (event type, field) names), and the object the
        latest ``report_event`` (event type, field) of the run holds, or
        None. Runs of ``skip_roles`` are left out. Every record the engine
        kept on the task is about it, and is listed (ADR-0037).
        """

        json_text = fragments.json_text
        commit_sql = "r.commit_sha"
        commit_params: list[Any] = []
        for event_type, field in commit_events:
            commit_sql += (
                f", (SELECT {json_text('e.payload_json', _json_field(field))} FROM events e"
                " WHERE e.run_id = r.id AND e.event_type = %s"
                " ORDER BY e.timestamp DESC, e.seq DESC LIMIT 1)"
            )
            commit_params.append(event_type)
        report_sql = "NULL"
        report_params: list[Any] = []
        if report_event is not None:
            report_sql = (
                f"(SELECT {json_text('e.payload_json', _json_field(report_event[1]))} FROM events e"
                " WHERE e.run_id = r.id AND e.event_type = %s"
                " ORDER BY e.timestamp DESC, e.seq DESC LIMIT 1)"
            )
            report_params = [report_event[0]]
        marks = ", ".join("%s" for _ in skip_roles) or "NULL"
        steps_sql = f"""
            WITH numbered AS (
                SELECT r.*,
                       ROW_NUMBER() OVER (
                           PARTITION BY r.workflow_step, r.role_id = CAST(COALESCE(%s, '') AS TEXT)
                           ORDER BY r.created_at, r.id
                       ) AS attempt,
                       COALESCE({commit_sql}, NULL) AS step_commit,
                       {report_sql} AS step_report
                FROM runs r WHERE r.task_id = %s
            )
            SELECT * FROM numbered
            WHERE role_id NOT IN ({marks})
        """
        params: list[Any] = [
            engine_role, *commit_params, *report_params, task_id, *skip_roles,
        ]
        total = self._connection.execute(
            f"SELECT COUNT(*) FROM ({steps_sql}) AS steps", params
        ).fetchone()[0]
        rows = self._connection.execute(
            f"{steps_sql} ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            [*params, limit, offset],
        ).fetchall()
        return [
            (_row_to_run(row), int(row["attempt"]), row["step_commit"], _json_object(row["step_report"]))
            for row in rows
        ], int(total)

    def list_sprint_activity_page(
        self,
        sprint_id: str,
        *,
        limit: int,
        offset: int,
        skip_roles: Sequence[str],
        skip_outcomes: Sequence[str],
        gate_role: str,
        hand_events: dict[str, str],
        channel_backends: Sequence[str],
        who: WhoRule,
        problem_outcomes: Sequence[str] | None = None,
        problem_statuses: Sequence[str] = (),
        by: str | None = None,
    ) -> tuple[list[dict[str, Any]], int, list[str]]:
        """One page of a sprint's activity, newest first, the total, and who appears in it.

        Runs of the sprint's tasks, less those of ``skip_roles``, with
        ``skip_outcomes``, gate runs no person decided, and runs of ``channel_backends``,
        which only hold the event of a change to a task that never ran; with the events ``hand_events`` names (event type to the
        outcome it is listed as), whose ``by`` is the actor and ``reason`` the
        detail. With ``problem_outcomes`` only those outcomes, or runs with
        one of ``problem_statuses``, are kept. Each row's ``who`` is
        ``who.user`` for what a person did, ``who.manager`` for what the
        manager in charge did in a person's place, ``who.foreman`` for the
        engine's own steps, else the run's role; with ``by`` only rows of that ``who``
        are kept. The last value lists every ``who`` in the sprint's activity,
        whatever the filters. ``foreman.domain.activity`` says what goes in each.
        """

        def marks(values: Sequence[str]) -> str:
            return ", ".join("%s" for _ in values) or "NULL"

        json_text = fragments.json_text
        hand_types = list(hand_events)
        rows_sql = f"""
            SELECT 'run' AS source, r.id AS id, r.task_id AS task_id,
                   COALESCE(r.started_at, r.created_at) AS at,
                   r.workflow_step AS step, r.role_id AS role_id,
                   r.agent_backend AS backend, r.model AS model, r.status AS status,
                   r.outcome AS outcome, r.outcome_detail AS outcome_detail,
                   r.commit_sha AS commit_sha, r.duration_ms AS duration_ms,
                   r.cost_usd AS cost_usd, NULL AS actor,
                   CASE WHEN r.agent_backend IN ({marks(who.user_backends)})
                             AND %s IN (r.record_json->'fields'->>'answered_by',
                                        (SELECT d.decided_by FROM human_gate_decisions d WHERE d.run_id = r.id LIMIT 1))
                             THEN %s
                        WHEN r.agent_backend IN ({marks(who.user_backends)})
                             OR r.role_id IN ({marks(who.user_roles)}) THEN %s
                        WHEN r.agent_backend IN ({marks(who.engine_backends)})
                             OR substr(r.role_id, 1, %s) = %s THEN %s
                        ELSE r.role_id END AS who
            FROM runs r JOIN tasks t ON t.id = r.task_id
            WHERE t.sprint_id = %s
              AND r.role_id NOT IN ({marks(skip_roles)})
              AND COALESCE(r.outcome, '') NOT IN ({marks(skip_outcomes)})
              AND NOT (r.role_id = %s AND r.agent_backend <> 'human')
              AND r.agent_backend NOT IN ({marks(channel_backends)})
            UNION ALL
            SELECT 'event', e.id, e.task_id, e.timestamp, NULL, 'human', 'human', NULL,
                   'completed',
                   CASE e.event_type {" ".join("WHEN %s THEN %s" for _ in hand_types)} END,
                   COALESCE({json_text("e.payload_json", "mandate_why")}, {json_text("e.payload_json", "reason")}),
                   NULL, NULL, 0, {json_text("e.payload_json", "by")},
                   CASE WHEN {json_text("e.payload_json", "by")} = %s THEN %s ELSE %s END
            FROM events e JOIN tasks t ON t.id = e.task_id
            WHERE t.sprint_id = %s AND e.event_type IN ({marks(hand_types)})
        """
        params: list[Any] = [
            *who.user_backends, who.manager_actor, who.manager,
            *who.user_backends, *who.user_roles, who.user,
            *who.engine_backends, len(who.builtin_prefix), who.builtin_prefix, who.foreman,
            sprint_id, *skip_roles, *skip_outcomes, gate_role, *channel_backends,
        ]
        for event_type in hand_types:
            params.extend([event_type, hand_events[event_type]])
        params.extend([who.manager_actor, who.manager, who.user, sprint_id, *hand_types])
        present = [
            row[0]
            for row in self._connection.execute(
                f"SELECT DISTINCT a.who FROM ({rows_sql}) a ORDER BY a.who", params
            ).fetchall()
            if row[0]
        ]
        conditions: list[str] = []
        all_params = list(params)
        if problem_outcomes is not None:
            conditions.append(
                f"(COALESCE(a.outcome, '') IN ({marks(problem_outcomes)})"
                f" OR a.status IN ({marks(problem_statuses)}))"
            )
            all_params.extend([*problem_outcomes, *problem_statuses])
        if by:
            conditions.append("a.who = %s")
            all_params.append(by)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params = all_params
        total = self._connection.execute(
            f"SELECT COUNT(*) FROM ({rows_sql}) a {where}", params
        ).fetchone()[0]
        rows = self._connection.execute(
            f"SELECT a.* FROM ({rows_sql}) a {where}"
            f" ORDER BY {fragments.as_instant('a.at')} DESC, a.id DESC LIMIT %s OFFSET %s",
            [*params, limit, offset],
        ).fetchall()
        return [dict(row) for row in rows], int(total), present

    def get_latest_run(self, task_id: str) -> Run | None:
        """Return the most recent run for one task, if it exists."""

        row = self._connection.execute(
            """
            SELECT * FROM runs
            WHERE task_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        return _row_to_run(row) if row else None

    def latest_session_cost(self, *, session_id: str, agent_backend: str) -> float:
        """Return the backend's last reported running total for a session.

        Zero when no finished run of that session recorded one.
        """

        row = self._connection.execute(
            """
            SELECT session_cost_usd FROM runs
            WHERE session_id = %s
              AND agent_backend = %s
              AND session_cost_usd IS NOT NULL
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (session_id, agent_backend),
        ).fetchone()
        return float(row["session_cost_usd"]) if row else 0.0

    def get_latest_session_id(
        self,
        *,
        task_id: str,
        role_id: str,
        agent_backend: str,
    ) -> str | None:
        """Return the latest persisted non-empty session id for one task role backend scope."""

        row = self._connection.execute(
            """
            SELECT session_id FROM runs
            WHERE task_id = %s
              AND role_id = %s
              AND agent_backend = %s
              AND session_id IS NOT NULL
              AND session_id != ''
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (task_id, role_id, agent_backend),
        ).fetchone()
        if row is None:
            return None
        session_id = row["session_id"]
        return str(session_id) if session_id else None

    @retried_on_lock
    def prune_old_runs(
        self,
        *,
        project_id: str,
        older_than: str,
    ) -> int:
        """Delete terminal runs older than one cutoff and their dependent events.

        Runs whose task is still blocked or in_progress are preserved regardless
        of age, and so are the runs of a sprint's workflow instance that has
        not ended, as a task's that goes on are (a run with no task is a
        sprint's: FOR-278), and so are a merged task's while its review findings wait to be
        collected or failed to be (``review_collections``, ADR-0045 section 2):
        the collecting reads their verdicts.  Events attached to the deleted runs are removed first to satisfy
        the foreign-key constraint on events.run_id.  Both deletes execute inside
        a single transaction.

        Returns the number of run rows deleted.
        """

        qualifying_sql = """
            SELECT id FROM runs
            WHERE project_id = %s
              AND completed_at < %s
              AND status IN ({statuses})
              AND NOT EXISTS (
                  SELECT 1 FROM tasks
                  WHERE tasks.id = runs.task_id
                    AND tasks.status IN ({protected})
              )
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_instances i
                  WHERE runs.task_id IS NULL AND i.id = runs.instance_id
                    AND i.ended_at IS NULL
              )
              AND NOT EXISTS (
                  SELECT 1 FROM tasks
                  JOIN review_collections c
                    ON c.project_id = tasks.project_id AND c.task_key = tasks.task_key
                  WHERE tasks.id = runs.task_id AND c.collected_at IS NULL
              )
        """.format(
            statuses=", ".join("%s" for _ in self._PRUNE_TERMINAL_RUN_STATUSES),
            protected=", ".join("%s" for _ in _PRUNE_PROTECTED_TASK_STATUSES),
        )
        qualifying_params = (
            project_id,
            older_than,
            *self._PRUNE_TERMINAL_RUN_STATUSES,
            *_PRUNE_PROTECTED_TASK_STATUSES,
        )

        with self._connection:
            self._connection.execute(
                f"""
                UPDATE tasks
                SET runs_pruned = TRUE
                WHERE id IN (
                    SELECT DISTINCT task_id FROM runs
                    WHERE id IN ({qualifying_sql})
                      AND task_id IS NOT NULL
                      AND {fragments.json_text("record_json", "kind")} = 'review_verdict'
                )
                """,
                qualifying_params,
            )
            self._connection.execute(
                f"DELETE FROM events WHERE run_id IN ({qualifying_sql})",
                qualifying_params,
            )
            # Gate decisions are audit records: keep them, drop the run link.
            self._connection.execute(
                f"UPDATE human_gate_decisions SET run_id = NULL"
                f" WHERE run_id IN ({qualifying_sql})",
                qualifying_params,
            )
            cursor = self._connection.execute(
                f"DELETE FROM runs WHERE id IN ({qualifying_sql})",
                qualifying_params,
            )
        return int(cursor.rowcount)

    def runs_on_record(self, task_id: str, run_ids: Sequence[str] = ()) -> list[dict[str, Any]]:
        """The runs of ``task_id`` still kept, and those of ``run_ids``, as a task's timeline reads them.

        For each: its id, role, step, status, backend, model, cost and when
        it started (its record's start, else when it was created); when its first
        ``workflow.step_started`` event was written, while its events are
        kept; and whether its prompt and its events are still kept. Only
        that, not what they hold (``domain/timeline.py``). A run pruning
        removed is not in the result. Oldest first.
        """

        ids = sorted({run_id for run_id in run_ids if run_id})
        rows = self._connection.execute(
            """
            SELECT r.id, r.role_id, r.workflow_step, r.status, r.agent_backend, r.model, r.cost_usd,
                   COALESCE(r.started_at, r.created_at) AS started_at,
                   (r.prompt_text IS NOT NULL) AS prompt_kept,
                   EXISTS (SELECT 1 FROM events AS e WHERE e.run_id = r.id) AS events_kept,
                   (SELECT MIN(e.timestamp) FROM events AS e
                    WHERE e.run_id = r.id AND e.event_type = 'workflow.step_started') AS step_started_at
            FROM runs AS r
            WHERE r.task_id = %s OR r.id = ANY(%s)
            ORDER BY COALESCE(r.started_at, r.created_at), r.id
            """,
            (task_id, ids),
        ).fetchall()
        return [
            {
                "id": row["id"],
                "role_id": row["role_id"],
                "step": row["workflow_step"],
                "status": row["status"],
                "backend": row["agent_backend"],
                "model": row["model"],
                "cost_usd": row["cost_usd"],
                "started_at": row["started_at"],
                "step_started_at": row["step_started_at"],
                "prompt": bool(row["prompt_kept"]),
                "events": bool(row["events_kept"]),
            }
            for row in rows
        ]

    def task_reviews_pruned(self, task_id: str) -> bool:
        """Whether retention has pruned completed ``review_verdict`` runs for ``task_id``."""

        row = self._connection.execute(
            "SELECT runs_pruned FROM tasks WHERE id = %s",
            (task_id,),
        ).fetchone()
        return bool(row["runs_pruned"]) if row is not None else False

    @retried_on_lock
    def strip_old_run_prompts(
        self,
        *,
        project_id: str,
        older_than: str,
    ) -> int:
        """Null out prompt_text and fallback_text on terminal runs older than one cutoff.

        The run record, telemetry, and status are preserved; only the stored
        prompt text is removed to reduce storage.  Active-work protection is not
        applied here because stripping text from a run record is non-destructive.

        Returns the number of run rows updated.
        """

        with self._connection:
            cursor = self._connection.execute(
                """
                UPDATE runs
                SET prompt_text = NULL, fallback_text = NULL
                WHERE project_id = %s
                  AND completed_at < %s
                  AND (prompt_text IS NOT NULL OR fallback_text IS NOT NULL)
                  AND status IN ({statuses})
                """.format(
                    statuses=", ".join("%s" for _ in self._PRUNE_TERMINAL_RUN_STATUSES)
                ),
                (
                    project_id,
                    older_than,
                    *self._PRUNE_TERMINAL_RUN_STATUSES,
                ),
            )
        return int(cursor.rowcount)

    def run_totals(
        self,
        *,
        project_id: str | None = None,
        sprint_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, int | float]:
        """Return aggregate run metrics for a project, sprint, or task scope.

        A sprint's are its tasks' runs and its own: those of the workflow
        instance it owns, which have no task (FOR-278).
        """

        filters: list[str] = []
        params: list[Any] = []
        join_clause = ""

        if sprint_id is not None:
            join_clause = " LEFT JOIN tasks ON tasks.id = runs.task_id"
            filters.append(f"(tasks.sprint_id = %s OR runs.instance_id IN ({SPRINT_INSTANCE_IDS_SQL}))")
            params.extend([sprint_id, sprint_id])
        if project_id is not None:
            filters.append("runs.project_id = %s")
            params.append(project_id)
        if task_id is not None:
            filters.append("runs.task_id = %s")
            params.append(task_id)

        sql = """
            SELECT
                COUNT(runs.id) AS run_count,
                COALESCE(SUM(runs.cost_usd), 0.0) AS total_cost_usd,
                COALESCE(SUM(runs.token_count), 0) AS total_token_count,
                COALESCE(SUM(runs.input_tokens), 0) AS input_tokens,
                COALESCE(SUM(runs.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(runs.cache_read_tokens), 0) AS cache_read_tokens,
                COALESCE(SUM(runs.cache_creation_tokens), 0) AS cache_creation_tokens,
                COALESCE(SUM(runs.duration_ms), 0) AS total_duration_ms,
                COALESCE(
                    SUM(
                        CASE
                            WHEN runs.token_count > 0 AND runs.cost_usd = 0 THEN 1
                            ELSE 0
                        END
                    ),
                    0
                ) AS zero_cost_token_runs
            FROM runs
        """
        sql = f"{sql}{join_clause}"
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"

        row = self._connection.execute(sql, tuple(params)).fetchone()
        assert row is not None
        return {
            "run_count": int(row["run_count"]),
            "total_cost_usd": float(row["total_cost_usd"]),
            "total_token_count": int(row["total_token_count"]),
            "token_usage": _token_usage_from_row(row),
            "total_duration_ms": int(row["total_duration_ms"]),
            "zero_cost_token_runs": int(row["zero_cost_token_runs"]),
        }

    def task_run_totals(
        self,
        *,
        project_id: str | None = None,
        sprint_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return per-task aggregate run metrics for one project or sprint."""

        filters: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            filters.append("tasks.project_id = %s")
            params.append(project_id)
        if sprint_id is not None:
            filters.append("tasks.sprint_id = %s")
            params.append(sprint_id)

        sql = """
            SELECT
                tasks.id AS task_id,
                tasks.title AS task_title,
                tasks.status AS task_status,
                tasks.task_type AS task_type,
                tasks.branch_name AS branch_name,
                tasks.assigned_role AS assigned_role,
                COUNT(runs.id) AS run_count,
                COALESCE(SUM(runs.cost_usd), 0.0) AS total_cost_usd,
                COALESCE(SUM(runs.token_count), 0) AS total_token_count,
                COALESCE(SUM(runs.input_tokens), 0) AS input_tokens,
                COALESCE(SUM(runs.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(runs.cache_read_tokens), 0) AS cache_read_tokens,
                COALESCE(SUM(runs.cache_creation_tokens), 0) AS cache_creation_tokens,
                COALESCE(SUM(runs.duration_ms), 0) AS total_duration_ms
            FROM tasks
            LEFT JOIN runs ON runs.task_id = tasks.id
        """
        if filters:
            sql = f"{sql} WHERE {' AND '.join(filters)}"
        sql = f"""
            {sql}
            GROUP BY
                tasks.id,
                tasks.title,
                tasks.status,
                tasks.task_type,
                tasks.branch_name,
                tasks.assigned_role
            ORDER BY tasks.priority DESC, tasks.order_index ASC, tasks.created_at ASC, tasks.id ASC
        """

        rows = self._connection.execute(sql, tuple(params)).fetchall()
        return [
            {
                "task_id": str(row["task_id"]),
                "task_title": str(row["task_title"]),
                "task_status": str(row["task_status"]),
                "task_type": str(row["task_type"]),
                "branch_name": row["branch_name"],
                "assigned_role": row["assigned_role"],
                "run_count": int(row["run_count"]),
                "total_cost_usd": float(row["total_cost_usd"]),
                "total_token_count": int(row["total_token_count"]),
                "token_usage": _token_usage_from_row(row),
                "total_duration_ms": int(row["total_duration_ms"]),
            }
            for row in rows
        ]
