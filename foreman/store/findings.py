"""Findings (ADR-0045): the records, their keys, and the facts their state is worked out from.

The state itself is never stored. :meth:`FindingStore.finding_states` reads
the facts it needs for any number of findings in a fixed number of queries
(the originals duplicates name, the tasks findings were accepted into, and
whether each merged) and hands them to ``foreman.domain.findings``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from typing import Any

from ..domain.findings import Finding, TaskFacts, TaskLink, finding_state, task_link
from ..domain.models import Event, Task
from .base import StoreBase
from .rows import _row_to_event, _row_to_task

_FINDING_COLUMNS = (
    "id",
    "project_id",
    "finding_key",
    "title",
    "detail",
    "severity",
    "evidence",
    "path",
    "match_key",
    "source",
    "reported_by",
    "found_task_key",
    "found_run_id",
    "found_commit",
    "recurrence_of",
    "decision",
    "task_key",
    "duplicate_of",
    "decline_reason",
    "decided_by",
    "decided_at",
    "created_at",
)

#: What may change once a finding is recorded: its severity (a person's
#: correction) and its decision. What was reported is not edited.
_MUTABLE_COLUMNS = (
    "severity",
    "decision",
    "task_key",
    "duplicate_of",
    "decline_reason",
    "decided_by",
    "decided_at",
)


def _row_to_finding(row: sqlite3.Row) -> Finding:
    return Finding(**{column: row[column] for column in _FINDING_COLUMNS})


def _ids_json(ids: Iterable[str]) -> str:
    return json.dumps(sorted({value for value in ids if value}))


def _links_json(links: Iterable[TaskLink | None]) -> str:
    return json.dumps(sorted({tuple(link) for link in links if link}))


#: The tasks a JSON list of ``[project_id, task_key]`` pairs names, by the
#: unique (project, key) index; a key is never reused, so a deleted task is
#: never stood in for by a later one with its id or title.
_LINKED_TASKS = """
    FROM json_each(?) AS j
    JOIN tasks t ON t.project_id = json_extract(j.value, '$[0]')
                AND t.task_key = json_extract(j.value, '$[1]')
"""


class FindingStore(StoreBase):
    """Findings, their keys, their events and the facts their state rests on."""

    def save_finding(self, finding: Finding) -> Finding:
        """Insert a finding, or write its severity and decision.

        A new finding gets the next key of its project's own sequence
        (``FOR-F12``), allocated in the same transaction as the insert. An
        existing one keeps everything that was reported; only the columns a
        person's decision or correction changes are written.
        """

        def _write(connection: sqlite3.Connection) -> str:
            exists = connection.execute(
                "SELECT finding_key FROM findings WHERE id = ?", (finding.id,)
            ).fetchone()
            if exists is not None:
                assignments = ", ".join(f"{column} = ?" for column in _MUTABLE_COLUMNS)
                connection.execute(
                    f"UPDATE findings SET {assignments} WHERE id = ?",
                    (*(getattr(finding, column) for column in _MUTABLE_COLUMNS), finding.id),
                )
                return str(exists["finding_key"])
            key = finding.finding_key or self._next_finding_key(finding.project_id)
            values = {column: getattr(finding, column) for column in _FINDING_COLUMNS}
            values["finding_key"] = key
            connection.execute(
                f"INSERT INTO findings ({', '.join(_FINDING_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in _FINDING_COLUMNS)})",
                tuple(values[column] for column in _FINDING_COLUMNS),
            )
            return key

        finding.finding_key = self._write(_write)
        return finding

    def _next_finding_key(self, project_id: str) -> str:
        """Allocate the project's next ``PREFIX-F<n>``; inside the caller's transaction.

        The sequence only goes up, so a key is never given twice, whatever
        happens to the finding that had it.
        """

        prefix = self._ensure_project_key_prefix(project_id)  # type: ignore[attr-defined]
        while True:
            self._connection.execute(
                "UPDATE projects SET finding_key_seq = finding_key_seq + 1 WHERE id = ?",
                (project_id,),
            )
            row = self._connection.execute(
                "SELECT finding_key_seq FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Project not found: {project_id}")
            candidate = f"{prefix}-F{int(row['finding_key_seq'])}"
            taken = self._connection.execute(
                "SELECT 1 FROM findings WHERE project_id = ? AND finding_key = ? LIMIT 1",
                (project_id, candidate),
            ).fetchone()
            if taken is None:
                return candidate

    def get_finding(self, finding_id: str) -> Finding | None:
        row = self._connection.execute(
            "SELECT * FROM findings WHERE id = ?", (finding_id,)
        ).fetchone()
        return _row_to_finding(row) if row is not None else None

    def find_findings_by_key(self, key: str, *, project_id: str | None = None) -> list[Finding]:
        """The findings carrying ``key`` (``FOR-F12``), one per project; case is ignored."""

        sql = "SELECT * FROM findings WHERE finding_key = ? COLLATE NOCASE"
        params: list[Any] = [key.strip()]
        if project_id is not None:
            sql += " AND project_id = ?"
            params.append(project_id)
        sql += " ORDER BY project_id, id"
        return [_row_to_finding(row) for row in self._connection.execute(sql, params).fetchall()]

    def list_findings(self, project_id: str) -> list[Finding]:
        """Every finding of a project, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE project_id = ? ORDER BY created_at DESC, rowid DESC",
            (project_id,),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def findings_by_ids(self, ids: Iterable[str]) -> dict[str, Finding]:
        rows = self._connection.execute(
            "SELECT * FROM findings WHERE id IN (SELECT value FROM json_each(?))",
            (_ids_json(ids),),
        ).fetchall()
        return {row["id"]: _row_to_finding(row) for row in rows}

    def findings_matching(self, project_id: str, match_key: str) -> list[Finding]:
        """The project's findings an exact repeat of ``match_key`` matches, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE project_id = ? AND match_key = ? "
            "ORDER BY created_at DESC, rowid DESC",
            (project_id, match_key),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def duplicates_of(self, finding_id: str) -> list[Finding]:
        """The findings marked as duplicates of this one."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE duplicate_of = ? ORDER BY created_at, rowid",
            (finding_id,),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def findings_of_tasks(self, links: Iterable[TaskLink]) -> dict[TaskLink, list[Finding]]:
        """The findings accepted into each task, by ``(project_id, task_key)``, oldest first."""

        rows = self._connection.execute(
            "SELECT f.* FROM findings f JOIN json_each(?) AS j "
            "ON f.project_id = json_extract(j.value, '$[0]') "
            "AND f.task_key = json_extract(j.value, '$[1]') "
            "WHERE f.decision = 'accepted' ORDER BY f.created_at, f.rowid",
            (_links_json(links),),
        ).fetchall()
        found: dict[TaskLink, list[Finding]] = {}
        for row in rows:
            found.setdefault((row["project_id"], row["task_key"]), []).append(_row_to_finding(row))
        return found

    def finding_task_facts(self, links: Iterable[TaskLink | None]) -> dict[TaskLink, TaskFacts]:
        """Status and last merge of each linked task that exists, in one query."""

        rows = self._connection.execute(
            f"SELECT t.project_id, t.task_key, t.status, t.merged_at {_LINKED_TASKS}",
            (_links_json(links),),
        ).fetchall()
        return {
            (row["project_id"], row["task_key"]): TaskFacts(
                status=row["status"], merged_at=row["merged_at"]
            )
            for row in rows
        }

    def finding_states(self, findings: Sequence[Finding]) -> dict[str, str]:
        """The worked-out state of each finding, by id, in at most two more queries."""

        known = {finding.id: finding for finding in findings}
        missing = {
            finding.duplicate_of
            for finding in findings
            if finding.decision == "duplicate" and finding.duplicate_of not in known
        }
        if missing:
            known.update(self.findings_by_ids(value for value in missing if value))
        tasks = self.finding_task_facts(
            task_link(finding.project_id, finding.task_key)
            for finding in known.values()
            if finding.decision == "accepted"
        )
        return {finding.id: finding_state(finding, tasks, known) for finding in findings}

    def sighting_counts(self, finding_ids: Iterable[str]) -> dict[str, int]:
        """How many times each finding was reported again, by id, in one query."""

        rows = self._connection.execute(
            "SELECT finding_id, COUNT(*) AS n FROM events WHERE event_type = 'finding.sighted' "
            "AND finding_id IN (SELECT value FROM json_each(?)) GROUP BY finding_id",
            (_ids_json(finding_ids),),
        ).fetchall()
        return {row["finding_id"]: int(row["n"]) for row in rows}

    def list_finding_events(self, finding_id: str) -> list[Event]:
        """A finding's own events, oldest first."""

        rows = self._connection.execute(
            "SELECT * FROM events WHERE finding_id = ? ORDER BY timestamp, rowid",
            (finding_id,),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def finding_task_names(self, links: Iterable[TaskLink | None]) -> dict[TaskLink, dict[str, str]]:
        """Id, key, title and status of each linked task that exists, in one query."""

        rows = self._connection.execute(
            f"SELECT t.id, t.project_id, t.task_key, t.title, t.status {_LINKED_TASKS}",
            (_links_json(links),),
        ).fetchall()
        return {
            (row["project_id"], row["task_key"]): {
                "id": row["id"],
                "task_key": row["task_key"],
                "title": row["title"],
                "status": row["status"],
            }
            for row in rows
        }

    def task_by_key(self, project_id: str, task_key: str) -> Task | None:
        """The task of a project carrying ``task_key``, exactly; never another one."""

        row = self._connection.execute(
            "SELECT * FROM tasks WHERE project_id = ? AND task_key = ? AND task_key <> ''",
            (project_id, task_key),
        ).fetchone()
        return _row_to_task(row) if row is not None else None

    def task_has_started(self, task_id: str) -> bool:
        """True when the task ever ran a step, merged or was reopened, or an engine holds it now.

        ``started_at`` and ``merged_at`` stay on the task when retention
        prunes its events; a reopened task has run before (ADR-0045 rule B).
        """

        row = self._connection.execute(
            """
            SELECT
              EXISTS (SELECT 1 FROM tasks WHERE id = ?
                      AND (started_at IS NOT NULL OR merged_at IS NOT NULL))
              OR EXISTS (SELECT 1 FROM events WHERE task_id = ?
                         AND event_type IN ('workflow.step_started', 'human.task_reopened'))
              OR EXISTS (SELECT 1 FROM leases WHERE resource_type = 'task'
                         AND resource_id = ? AND status = 'active') AS started
            """,
            (task_id, task_id, task_id),
        ).fetchone()
        return bool(row["started"])

    def set_task_findings_text(self, task_id: str, description: str | None, criteria: str | None) -> None:
        """Write a task's description and criteria alone (findings attached to it)."""

        def _write(connection: sqlite3.Connection) -> None:
            connection.execute(
                "UPDATE tasks SET description = ?, acceptance_criteria = ? WHERE id = ?",
                (description, criteria, task_id),
            )

        self._write(_write)
