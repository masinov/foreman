"""What happened in the projects, newest first, and who did it: the project's Activity.

One statement reads it from rows already written, and nothing is stored for the
feed itself: the milestones (``overview.py``: sprints, pauses and blocks, the
engine), the manager's proposals, what the manager in charge decided, what CI
said of the default branch, the runs of the tasks, what a person did to a task by hand, the tasks filed, and what was
decided of findings.
``foreman.domain.activity`` says which of these are listed, and how the one who
did it is written.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..domain.activity import FeedRule
from . import fragments
from .base import StoreBase
from .overview import _checkpoint_sql, _milestones_sql

#: The columns of a row, in the order every part of the union gives them.
_COLUMNS = (
    "source, id, kind, part, at, project_id, sprint_id, task_id, finding_id, step, role_id, backend, model, "
    "status, outcome, detail, duration_ms, cost_usd, actor, merged_count, subject"
)

#: The mandate a row of the manager's rests on: a decision names it, as does
#: the event of a finding; a sprint's start or end is the decision that did it,
#: and the task that fixes findings was filed by the one that accepted them.
_MANDATE_OF_ROW = f"""
    SELECT md.mandate_id, md.on_behalf_of, md.why FROM mandate_decisions md
    WHERE m.source = 'decision' AND md.id = m.id
    UNION ALL
    SELECT {fragments.json_text("e.payload_json", "mandate_id")},
           'person:' || {fragments.json_text("e.payload_json", "on_behalf_of")}, NULL
    FROM events e WHERE m.source = 'finding' AND e.id = m.id
    UNION ALL
    SELECT md.mandate_id, md.on_behalf_of, md.why FROM mandate_decisions md
    WHERE m.source = 'task' AND md.kind = 'accept_findings' AND md.task_ids @> ARRAY[m.task_id]
    UNION ALL
    (SELECT md.mandate_id, md.on_behalf_of, md.why FROM mandate_decisions md
     WHERE m.source = 'milestone' AND md.project_id = m.project_id AND md.sprint_id = m.sprint_id
       AND md.kind = CASE m.kind WHEN 'sprint_started' THEN 'activate_sprint'
                                 WHEN 'sprint_finished' THEN 'finish_sprint' END
     ORDER BY md.seq DESC LIMIT 1)
"""


def _marks(values: Sequence[str]) -> str:
    return ", ".join("%s" for _ in values) or "NULL"


class ActivityStore(StoreBase):
    """The activity of one project, or of several."""

    def _feed_sql(self, rule: FeedRule, projects: Sequence[str] | None) -> tuple[str, list[Any]]:
        """The union, and its parameters. ``projects`` are the ones read; ``None`` is every one."""

        text = fragments.json_text
        params: list[Any] = []

        def scope(column: str) -> str:
            if projects is None:
                return "TRUE"
            params.append(list(projects))
            return f"{column} = ANY(%s)"

        # Who started a sprint is on the move that did it; who finished it, on
        # the approval that closed it. Where no name was kept, the engine's own
        # event says that it was the engine, and otherwise a person did it.
        def sprint_actor(outcome: str, engine_event: str) -> str:
            return f"""COALESCE(
                (SELECT CASE WHEN t.made_by = 'policy' THEN 'foreman' ELSE t.actor END FROM transitions t
                  WHERE t.owner_kind = 'sprint' AND t.owner_id = m.sprint_id AND t.outcome = '{outcome}'
                    AND (t.actor IS NOT NULL OR t.made_by = 'policy') ORDER BY t.seq DESC LIMIT 1),
                CASE WHEN EXISTS (SELECT 1 FROM events e WHERE e.sprint_id = m.sprint_id
                                   AND e.event_type = '{engine_event}') THEN 'foreman' ELSE 'human' END)"""

        milestones = f"""
            SELECT 'milestone', m.kind || ':' || m.ref, m.kind,
                   CASE WHEN m.kind LIKE 'engine%%' THEN 'worker' WHEN m.kind LIKE 'work%%' THEN 'holds'
                        ELSE 'sprints' END,
                   m.at, m.project_id, m.sprint_id, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                   m.detail, NULL::bigint, NULL::double precision,
                   CASE WHEN m.kind = 'sprint_started' THEN {sprint_actor("start", "engine.sprint_started")}
                        WHEN m.kind = 'sprint_finished' THEN {sprint_actor("approve", "engine.sprint_completed")}
                        WHEN m.kind LIKE 'engine%%' THEN COALESCE(m.actor, 'foreman')
                        ELSE COALESCE(m.actor, 'human') END,
                   m.merged_count, m.subject
            FROM ({_milestones_sql()}) m WHERE {scope("m.project_id")}
        """
        proposals = f"""
            SELECT 'proposal', pr.id, 'plan_proposed', 'sprints', pr.created_at, pr.project_id, NULL, NULL, NULL,
                   NULL, NULL, NULL, NULL, NULL, NULL, pr.reason, NULL, NULL, 'manager', NULL, NULL
            FROM proposals pr WHERE pr.mandate_id IS NULL AND {scope("pr.project_id")}
        """
        # What the manager in charge decided is one row for each operation, with
        # why. The records the operation left are not listed beside it. A sprint
        # started or finished and a finding decided keep the row they have for
        # anybody, as the manager's.
        decisions = f"""
            SELECT 'decision', md.id, 'decided.' || md.kind, 'tasks', md.at, md.project_id,
                   COALESCE(md.sprint_id, t.sprint_id), t.id, NULL, NULL, NULL, NULL, NULL, NULL, NULL, md.why,
                   NULL, NULL, %s, NULL, NULL
            FROM mandate_decisions md LEFT JOIN tasks t ON t.id = md.task_ids[1]
            WHERE md.kind NOT IN ({_marks(rule.own_row_decisions)}) AND """
        params.extend([rule.manager_actor, *rule.own_row_decisions])
        decisions += scope("md.project_id")
        mandates = f"""
            SELECT 'mandate', e.id, e.event_type, 'sprints', e.timestamp, e.project_id, NULL, NULL, NULL,
                   NULL, NULL, NULL, NULL, NULL, NULL, {text("e.payload_json", "reason")}, NULL, NULL,
                   COALESCE({text("e.payload_json", "by")}, 'human'), NULL, NULL
            FROM events e WHERE e.event_type IN ({_marks(rule.mandate_events)}) AND """
        params.extend(rule.mandate_events)
        mandates += scope("e.project_id")
        # CI on the default branch: about a commit, and the first task merged with it.
        ci = f"""
            SELECT 'ci', e.id, e.event_type, 'tasks', e.timestamp, e.project_id, t.sprint_id, t.id, NULL,
                   NULL, NULL, NULL, NULL, NULL, NULL, {text("e.payload_json", "reason")}, NULL, NULL,
                   COALESCE({text("e.payload_json", "by")}, 'foreman'), NULL, {text("e.payload_json", "commit")}
            FROM events e LEFT JOIN tasks t ON t.id = {text("e.payload_json", "task_ids")}::jsonb->>0
            WHERE e.event_type IN ({_marks(rule.ci_events)}) AND """
        params.extend(rule.ci_events)
        ci += scope("e.project_id")
        # A person's decision at a gate, merge by hand or answer names who it was.
        fields = "r.record_json->'fields'"
        person = f"""COALESCE(
            (SELECT d.decided_by FROM human_gate_decisions d WHERE d.run_id = r.id LIMIT 1),
            {fields}->>'merged_by', {fields}->>'answered_by', 'human')"""
        run_params: list[Any] = [
            *rule.engine_backends, *rule.person_backends, rule.builtin_prefix + "%",
            *rule.task_outcomes, rule.gate_role, rule.answer_role, rule.merge_role,
            *rule.channel_backends, *rule.skip_roles, *rule.skip_outcomes, rule.gate_role, rule.record_role, *rule.record_outcomes,
            *rule.person_backends, rule.manager_actor,
        ]
        runs = f"""
            SELECT 'run', r.id, 'run', q.part, r.at, r.project_id, r.sprint_id, r.task_id, NULL,
                   r.workflow_step, r.role_id, r.agent_backend, r.model, r.status, r.outcome, r.outcome_detail,
                   r.duration_ms, r.cost_usd, q.actor, NULL, NULL
            FROM (SELECT r.*, t.sprint_id, COALESCE(r.completed_at, r.started_at, r.created_at) AS at
                    FROM runs r JOIN tasks t ON t.id = r.task_id) r
            CROSS JOIN LATERAL (SELECT
                CASE WHEN r.agent_backend IN ({_marks(rule.engine_backends)}) THEN 'foreman'
                     WHEN r.agent_backend IN ({_marks(rule.person_backends)}) THEN {person}
                     WHEN r.role_id LIKE %s THEN 'foreman'
                     ELSE 'agent:' || r.role_id END AS actor,
                CASE WHEN COALESCE(r.outcome, '') IN ({_marks(rule.task_outcomes)}) OR r.role_id IN (%s, %s)
                          OR (r.role_id = %s AND r.outcome = 'success') THEN 'tasks' ELSE 'steps' END AS part) q
            WHERE r.agent_backend NOT IN ({_marks(rule.channel_backends)})
              AND r.role_id NOT IN ({_marks(rule.skip_roles)})
              AND COALESCE(r.outcome, '') NOT IN ({_marks(rule.skip_outcomes)})
              AND NOT (r.role_id = %s AND r.agent_backend <> 'human')
              AND NOT (r.role_id = %s AND COALESCE(r.outcome, '') IN ({_marks(rule.record_outcomes)}))
              AND NOT (r.agent_backend IN ({_marks(rule.person_backends)}) AND q.actor = %s)
              AND """
        params.extend(run_params)
        runs += scope("r.project_id")
        by_hand = f"""
            SELECT 'event', e.id, e.event_type, 'tasks', e.timestamp, e.project_id, t.sprint_id, e.task_id, NULL,
                   NULL, NULL, NULL, NULL, NULL, NULL, {text("e.payload_json", "reason")}, NULL, NULL,
                   COALESCE({text("e.payload_json", "by")}, 'human'), NULL, NULL
            FROM events e JOIN tasks t ON t.id = e.task_id
            WHERE e.event_type IN ({_marks(rule.hand_events)})
              AND {text("e.payload_json", "mandate_id")} IS NULL AND """
        params.extend(rule.hand_events)
        by_hand += scope("e.project_id")
        filed = """
            SELECT 'task', 'filed:' || t.id, 'task_filed', 'tasks', t.created_at, t.project_id, t.sprint_id, t.id,
                   NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                   COALESCE(t.created_by, 'human'), NULL, NULL
            FROM tasks t
            WHERE NOT (COALESCE(t.created_by, '') = %s AND EXISTS (
                SELECT 1 FROM mandate_decisions md WHERE md.kind = 'file_task' AND md.task_ids @> ARRAY[t.id])) AND """
        params.append(rule.manager_actor)
        filed += scope("t.project_id")
        # What a review reported is on the review's own row; a finding is
        # listed when an agent, a person or the engine reported it.
        findings = f"""
            SELECT 'finding', e.id, e.event_type, 'findings', e.timestamp, e.project_id, NULL, NULL, e.finding_id,
                   NULL, NULL, NULL, NULL, NULL, NULL,
                   COALESCE({text("e.payload_json", "mandate_why")}, {text("e.payload_json", "reason")}), NULL, NULL,
                   CASE WHEN e.event_type = 'finding.reported' THEN f.reported_by
                        ELSE COALESCE({text("e.payload_json", "by")}, 'human') END, NULL, NULL
            FROM events e JOIN findings f ON f.id = e.finding_id
            WHERE e.event_type IN ({_marks(rule.finding_events)})
              AND NOT (e.event_type = 'finding.reported' AND f.source = 'review') AND """
        params.extend(rule.finding_events)
        findings += scope("e.project_id")
        # One spelling of the engine, of the manager, and of a person whose name was not kept.
        shown = _COLUMNS.replace(
            "actor",
            f"CASE WHEN a.actor IN ({_marks(rule.engine_names)}) THEN 'foreman' WHEN a.actor = %s THEN 'manager' "
            f"WHEN lower(a.actor) IN ({_marks(rule.unnamed)}) THEN 'human' ELSE a.actor END AS actor",
        )
        parts = " UNION ALL ".join((milestones, proposals, decisions, mandates, ci, runs, by_hand, filed, findings))
        names = [*rule.engine_names, rule.manager_actor, *rule.unnamed]
        return f"SELECT {shown} FROM ({parts}) AS a ({_COLUMNS})", [*names, *params]

    def page_activity(
        self,
        rule: FeedRule,
        *,
        projects: Sequence[str] | None = None,
        parts: Sequence[str] = (),
        actors: Sequence[str] = (),
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
        count: bool = True,
    ) -> tuple[list[dict[str, Any]], int | None]:
        """One page of the activity, newest first, and how many rows match (None without ``count``).

        The page and the count are one statement, so the feed is read once;
        only a page after the last row counts on its own.

        ``parts`` keeps the rows of those parts (``domain.activity.PARTS``),
        ``actors`` what one of those did, and ``query`` what is about a task, a
        finding or a sprint whose key or title holds it. What the manager
        decided under a mandate has the mandate (``mandate_id``), on whose
        behalf it was and, as its detail, why.
        """

        feed, params = self._feed_sql(rule, projects)
        where: list[str] = []
        if parts:
            where.append("a.part = ANY(%s)")
            params.append(list(parts))
        if actors:
            where.append("a.actor = ANY(%s)")
            params.append(list(actors))
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            columns = ("t.task_key", "t.title", "f.finding_key", "f.title", "a.subject")
            # A sprint's title is matched on the sprint's own rows, not on each of its tasks'.
            like = [fragments.like_nocase(column, "%s") for column in columns]
            like.append(f"(a.task_id IS NULL AND {fragments.like_nocase('s.title', '%s')})")
            where.append(f"({' OR '.join(like)})")
            params.extend([f"%{escaped}%"] * len(like))
        matched = f"""
            FROM feed a LEFT JOIN tasks t ON t.id = a.task_id LEFT JOIN sprints s ON s.id = a.sprint_id
            LEFT JOIN findings f ON f.id = a.finding_id
            {"WHERE " + " AND ".join(where) if where else ""}
        """
        rows = self._connection.execute(
            f"""
            WITH feed AS ({feed}), page AS (
                SELECT a.*, {"COUNT(*) OVER ()" if count else "NULL"} AS matches, t.task_key, t.title AS task_title, f.finding_key, f.title AS finding_title,
                       -- Of a deleted sprint, the title it had. CI's subject is a commit.
                       COALESCE(s.title, CASE WHEN a.source <> 'ci' THEN a.subject END) AS sprint_title
                {matched} ORDER BY a.at DESC, a.id DESC LIMIT %s OFFSET %s)
            SELECT m.*, p.name AS project_name, {_checkpoint_sql()} AS checkpoint_json,
                   d.mandate_id, d.on_behalf_of, COALESCE(d.why, m.detail) AS detail
            FROM page m JOIN projects p ON p.id = m.project_id LEFT JOIN sprints s ON s.id = m.sprint_id
            LEFT JOIN LATERAL ({_MANDATE_OF_ROW}) d ON m.actor = 'manager' AND m.source <> 'proposal'
            ORDER BY m.at DESC, m.id DESC
            """,
            (*params, max(0, int(limit)), max(0, int(offset))),
        ).fetchall()
        if not count:
            return [dict(row) for row in rows], None
        if rows or not offset:
            return [dict(row) for row in rows], int(rows[0]["matches"]) if rows else 0
        total = self._connection.execute(f"WITH feed AS ({feed}) SELECT COUNT(*) AS n {matched}", tuple(params)).fetchone()["n"]
        return [], int(total)

    def activity_actors(self, rule: FeedRule, *, projects: Sequence[str] | None = None) -> list[str]:
        """Everyone who did something in the projects, as the rows name them."""

        feed, params = self._feed_sql(rule, projects)
        rows = self._connection.execute(
            f"SELECT DISTINCT a.actor AS actor FROM ({feed}) a WHERE a.actor <> '' ORDER BY a.actor", tuple(params)
        ).fetchall()
        return [row["actor"] for row in rows]

    def merges_of_runs(self, run_ids: Sequence[str]) -> dict[str, str]:
        """The commit each of these merge runs landed as, by run id: from the ledger, else from its event."""

        if not run_ids:
            return {}
        rows = self._connection.execute(
            f"""
            SELECT r.id, COALESCE(
                (SELECT {fragments.json_text("f.value_json", "sha")} FROM facts f
                  WHERE f.owner_kind = 'task' AND f.owner_id = r.task_id AND f.run_id = r.id
                    AND f.name = 'merge.landed' ORDER BY f.seq DESC LIMIT 1),
                (SELECT {fragments.json_text("e.payload_json", "sha")} FROM events e
                  WHERE e.run_id = r.id AND e.event_type = 'engine.merge' ORDER BY e.seq DESC LIMIT 1)) AS sha
            FROM runs r WHERE r.id = ANY(%s)
            """,
            (list(run_ids),),
        ).fetchall()
        return {row["id"]: row["sha"] for row in rows if row["sha"]}

    def work_of_tasks(self, task_ids: Sequence[str]) -> dict[str, tuple[int, float]]:
        """How long the runs of each task took, in milliseconds, and what they cost."""

        if not task_ids:
            return {}
        rows = self._connection.execute(
            "SELECT task_id, COALESCE(SUM(duration_ms), 0) AS took, COALESCE(SUM(cost_usd), 0) AS cost "
            "FROM runs WHERE task_id = ANY(%s) GROUP BY task_id",
            (list(task_ids),),
        ).fetchall()
        return {row["task_id"]: (int(row["took"]), float(row["cost"])) for row in rows}

    def last_run_ends(self, project_ids: Sequence[str]) -> dict[str, str]:
        """When the latest run of each project ended, by project id."""

        if not project_ids:
            return {}
        rows = self._connection.execute(
            "SELECT project_id, MAX(completed_at) AS at FROM runs WHERE project_id = ANY(%s) GROUP BY project_id",
            (list(project_ids),),
        ).fetchall()
        return {row["project_id"]: row["at"] for row in rows if row["at"]}

    def spend_since(self, since: str, *, projects: Sequence[str] | None = None) -> float:
        """What the runs that ended since a moment cost, in dollars, in every project or in some."""

        where, params = f"{fragments.as_instant('COALESCE(completed_at, created_at)')} >= {fragments.as_instant('%s')}", [since]
        if projects is not None:
            where += " AND project_id = ANY(%s)"
            params.append(list(projects))  # type: ignore[arg-type]
        row = self._connection.execute(
            f"SELECT COALESCE(SUM(cost_usd), 0) AS cost FROM runs WHERE {where}", tuple(params)
        ).fetchone()
        return float(row["cost"])

    def latest_run_events(self, run_ids: Sequence[str], event_types: Sequence[str]) -> dict[str, dict[str, Any]]:
        """The last event of those types of each run, as ``{event_type, timestamp, payload_json}``."""

        if not run_ids:
            return {}
        rows = self._connection.execute(
            f"""
            SELECT r.id AS run_id, e.event_type, e.timestamp, e.payload_json
            FROM unnest(%s::text[]) AS r(id) CROSS JOIN LATERAL (
                SELECT event_type, timestamp, payload_json FROM events
                WHERE run_id = r.id AND event_type IN ({_marks(event_types)})
                ORDER BY timestamp DESC, seq DESC LIMIT 1) e
            """,
            (list(run_ids), *event_types),
        ).fetchall()
        return {row["run_id"]: dict(row) for row in rows}

    def last_runs_ended(self, task_ids: Sequence[str]) -> dict[str, str]:
        """When the latest run of each task ended, by task id: since when a task that runs nothing waits."""

        if not task_ids:
            return {}
        rows = self._connection.execute(
            "SELECT task_id, MAX(completed_at) AS at FROM runs WHERE task_id = ANY(%s) GROUP BY task_id",
            (list(task_ids),),
        ).fetchall()
        return {row["task_id"]: row["at"] for row in rows if row["at"]}
