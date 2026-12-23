"""Findings (ADR-0045): the records, their keys, and the facts their state is worked out from.

The state itself is never stored. :meth:`FindingStore.finding_states` reads
the facts it needs for any number of findings in a fixed number of queries
(the originals duplicates name, the tasks findings were accepted into, and
every merge each had, from ``task_merges``) and hands them to ``foreman.domain.findings``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any

from . import fragments
from ..domain.escapes import EscapeFacts, collection_state
from ..domain.findings import (
    Finding,
    ReviewCollection,
    TaskFacts,
    TaskLink,
    TaskMerge,
    finding_state,
    task_link,
)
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
    "introduced_by",
    "missed_by",
    "missing_check",
    "introduced_built_by",
    "introduced_reviewed_by",
    "check_kind",
    "check_path",
    "check_task_key",
    "check_commit",
    "check_note",
    "check_added_by",
    "check_added_at",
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
    # The escape log (section 5): a person's later additions.
    "introduced_by",
    "missed_by",
    "missing_check",
    "introduced_built_by",
    "introduced_reviewed_by",
    "check_kind",
    "check_path",
    "check_task_key",
    "check_commit",
    "check_note",
    "check_added_by",
    "check_added_at",
)


def _row_to_finding(row: Any) -> Finding:
    return Finding(**{column: row[column] for column in _FINDING_COLUMNS})


def _ids_json(ids: Iterable[str]) -> str:
    return json.dumps(sorted({value for value in ids if value}))


def _links_json(links: Iterable[TaskLink | None]) -> str:
    return json.dumps(sorted({tuple(link) for link in links if link}))


#: The tasks a JSON list of ``[project_id, task_key]`` pairs names, by the
#: unique (project, key) index; a key is never reused, so a deleted task is
#: never stood in for by a later one with its id or title.
#: Merges come in the order they were recorded: their events' numbers in the
#: project (``events.seq``). A merge whose event retention has pruned has no
#: number, and is older than any that has one.
_MERGE_EVENT = "LEFT JOIN events mev ON mev.id = m.event_id"
_MERGE_ORDER = "mev.seq NULLS FIRST, m.merged_at, m.event_id"
#: When a merge was recorded: the row says so itself and is kept. Only a row
#: with no such time (one written by an engine from before migration 84, or
#: moved from SQLite) is asked of its event, or else is as old as its commit.
_MERGE_RECORDED = (
    "COALESCE(m.recorded_at, (mev.payload_json->>'recorded_at')::timestamptz, mev.timestamp, m.merged_at)"
)
#: A merge record that stands: one a person corrected is kept, and read only
#: as history (``merge_records``).
_STANDS = "m.superseded_by IS NULL"


def _linked_tasks(store: StoreBase) -> str:
    return f"""
    FROM {fragments.json_pairs("%s")} AS j
    JOIN tasks t ON t.project_id = j.first AND t.task_key = j.second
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

        def _write(connection: Any) -> str:
            exists = connection.execute(
                "SELECT finding_key FROM findings WHERE id = %s", (finding.id,)
            ).fetchone()
            if exists is not None:
                assignments = ", ".join(f"{column} = %s" for column in _MUTABLE_COLUMNS)
                connection.execute(
                    f"UPDATE findings SET {assignments} WHERE id = %s",
                    (*(getattr(finding, column) for column in _MUTABLE_COLUMNS), finding.id),
                )
                return str(exists["finding_key"])
            key = finding.finding_key or self._next_finding_key(finding.project_id)
            values = {column: getattr(finding, column) for column in _FINDING_COLUMNS}
            values["finding_key"] = key
            connection.execute(
                f"INSERT INTO findings ({', '.join(_FINDING_COLUMNS)}) "
                f"VALUES ({', '.join('%s' for _ in _FINDING_COLUMNS)})",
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
                "UPDATE projects SET finding_key_seq = finding_key_seq + 1 WHERE id = %s",
                (project_id,),
            )
            row = self._connection.execute(
                "SELECT finding_key_seq FROM projects WHERE id = %s", (project_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Project not found: {project_id}")
            candidate = f"{prefix}-F{int(row['finding_key_seq'])}"
            taken = self._connection.execute(
                "SELECT 1 FROM findings WHERE project_id = %s AND finding_key = %s LIMIT 1",
                (project_id, candidate),
            ).fetchone()
            if taken is None:
                return candidate

    def get_finding(self, finding_id: str) -> Finding | None:
        row = self._connection.execute(
            "SELECT * FROM findings WHERE id = %s", (finding_id,)
        ).fetchone()
        return _row_to_finding(row) if row is not None else None

    def find_findings_by_key(self, key: str, *, project_id: str | None = None) -> list[Finding]:
        """The findings carrying ``key`` (``FOR-F12``), one per project; case is ignored."""

        sql = "SELECT * FROM findings WHERE lower(finding_key) = lower(%s)"
        params: list[Any] = [key.strip()]
        if project_id is not None:
            sql += " AND project_id = %s"
            params.append(project_id)
        sql += " ORDER BY project_id, id"
        return [_row_to_finding(row) for row in self._connection.execute(sql, params).fetchall()]

    def list_findings(self, project_id: str) -> list[Finding]:
        """Every finding of a project, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE project_id = %s ORDER BY created_at DESC, length(finding_key) DESC, finding_key DESC",
            (project_id,),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def list_findings_for_projects(self, project_ids: Iterable[str]) -> list[Finding]:
        """Every finding across the named projects, newest first, in one query."""

        ids = sorted({pid for pid in project_ids if pid})
        if not ids:
            return []
        rows = self._connection.execute(
            f"SELECT * FROM findings WHERE project_id IN {fragments.json_values('%s')} "
            "ORDER BY created_at DESC, length(finding_key) DESC, finding_key DESC",
            (_ids_json(ids),),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def findings_by_ids(self, ids: Iterable[str]) -> dict[str, Finding]:
        rows = self._connection.execute(
            f"SELECT * FROM findings WHERE id IN {fragments.json_values('%s')}",
            (_ids_json(ids),),
        ).fetchall()
        return {row["id"]: _row_to_finding(row) for row in rows}

    def findings_matching(self, project_id: str, match_key: str) -> list[Finding]:
        """The project's findings an exact repeat of ``match_key`` matches, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE project_id = %s AND match_key = %s "
            "ORDER BY created_at DESC, length(finding_key) DESC, finding_key DESC",
            (project_id, match_key),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def duplicates_of(self, finding_id: str) -> list[Finding]:
        """The findings marked as duplicates of this one."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE duplicate_of = %s ORDER BY created_at, length(finding_key), finding_key",
            (finding_id,),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def findings_of_tasks(self, links: Iterable[TaskLink]) -> dict[TaskLink, list[Finding]]:
        """The findings accepted into each task, by ``(project_id, task_key)``, oldest first."""

        rows = self._connection.execute(
            f"SELECT f.* FROM findings f JOIN {fragments.json_pairs('%s')} AS j "
            "ON f.project_id = j.first AND f.task_key = j.second "
            "WHERE f.decision = 'accepted' "
            "ORDER BY f.created_at, length(f.finding_key), f.finding_key",
            (_links_json(links),),
        ).fetchall()
        found: dict[TaskLink, list[Finding]] = {}
        for row in rows:
            found.setdefault((row["project_id"], row["task_key"]), []).append(_row_to_finding(row))
        return found

    def findings_reported_on_tasks(
        self, links: Iterable[TaskLink]
    ) -> dict[TaskLink, list[Finding]]:
        """Findings reported while each task ran, by ``(project_id, found_task_key)``."""

        rows = self._connection.execute(
            f"SELECT f.* FROM findings f JOIN {fragments.json_pairs('%s')} AS j "
            "ON f.project_id = j.first AND f.found_task_key = j.second "
            "ORDER BY f.created_at DESC, length(f.finding_key) DESC, f.finding_key DESC",
            (_links_json(links),),
        ).fetchall()
        found: dict[TaskLink, list[Finding]] = {}
        for row in rows:
            found.setdefault((row["project_id"], row["found_task_key"]), []).append(
                _row_to_finding(row)
            )
        return found

    def finding_task_facts(self, links: Iterable[TaskLink | None]) -> dict[TaskLink, TaskFacts]:
        """Status and every recorded merge of each linked task that exists, in two queries."""

        pairs = _links_json(links)
        rows = self._connection.execute(
            f"SELECT t.project_id, t.task_key, t.status {_linked_tasks(self)}", (pairs,)
        ).fetchall()
        merged: dict[TaskLink, list[str]] = {}
        if rows:
            for merge in self._connection.execute(
                f"""
                SELECT m.project_id, m.task_key, m.merged_at
                FROM task_merges m JOIN {fragments.json_pairs('%s')} AS j
                  ON m.project_id = j.first AND m.task_key = j.second
                {_MERGE_EVENT}
                WHERE {_STANDS}
                ORDER BY {_MERGE_ORDER}
                """,
                (pairs,),
            ).fetchall():
                merged.setdefault((merge["project_id"], merge["task_key"]), []).append(
                    merge["merged_at"]
                )
        return {
            (row["project_id"], row["task_key"]): TaskFacts(
                status=row["status"],
                merges=tuple(merged.get((row["project_id"], row["task_key"]), ())),
            )
            for row in rows
        }

    def task_merges(self, project_id: str, task_key: str) -> list[TaskMerge]:
        """Every merge that stands for a task, by its key, in the order they were recorded.

        Kept for good (ADR-0045 section 3): retention and deleting the task
        or its sprint leave them, and a later task never has another's. A
        record a person corrected is not among them (``merge_records``).
        """

        return [
            merge
            for merge in self.merge_records(project_id, task_key)
            if merge.superseded_by is None
        ]

    def merge_records(self, project_id: str, task_key: str) -> list[TaskMerge]:
        """Every merge record of a task, those a correction replaced included, in the order they were recorded."""

        rows = self._connection.execute(
            f"SELECT m.*, {_MERGE_RECORDED} AS was_recorded_at FROM task_merges m "
            f"{_MERGE_EVENT} WHERE m.project_id = %s AND m.task_key = %s "
            f"ORDER BY {_MERGE_ORDER}",
            (project_id, task_key),
        ).fetchall()
        return [
            TaskMerge(
                event_id=row["event_id"],
                project_id=row["project_id"],
                task_key=row["task_key"],
                merged_at=row["merged_at"],
                sha=row["sha"],
                target_before=row["target_before"],
                superseded_by=row["superseded_by"],
                recorded_at=row["was_recorded_at"],
            )
            for row in rows
        ]

    def replace_task_merges(self, earlier: Sequence[TaskMerge], corrected: TaskMerge) -> bool:
        """Put ``corrected`` in the place of the ``earlier`` records, which are kept, marked as replaced by it.

        False when one of them no longer stands (another correction came
        first): the caller then undoes its transaction, which this runs
        inside, with the correction's event (``corrected.event_id``).
        """

        connection = self._connection
        if not connection._atomic:
            raise RuntimeError("replace_task_merges runs inside the correction's own transaction (atomic).")
        replaced = connection.execute(
            "UPDATE task_merges SET superseded_by = %s WHERE event_id = ANY(%s) AND superseded_by IS NULL",
            (corrected.event_id, [merge.event_id for merge in earlier]),
        )
        if replaced.rowcount != len(earlier):
            return False
        connection.execute(
            "INSERT INTO task_merges (event_id, project_id, task_key, merged_at, sha, target_before, recorded_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                corrected.event_id,
                corrected.project_id,
                corrected.task_key,
                corrected.merged_at,
                corrected.sha,
                corrected.target_before,
                corrected.recorded_at,
            ),
        )
        return True

    def merges_since(self, project_id: str, since: str | None = None) -> list[TaskMerge]:
        """The project's merges on record, in the order they were recorded; with ``since``, those after it."""

        where = f"WHERE m.project_id = %s AND {_STANDS}"
        params: list[Any] = [project_id]
        if since:
            where += " AND m.merged_at >= %s"
            params.append(since)
        rows = self._connection.execute(
            f"SELECT m.*, {_MERGE_RECORDED} AS was_recorded_at FROM task_merges m "
            f"{_MERGE_EVENT} {where} ORDER BY {_MERGE_ORDER}",
            tuple(params),
        ).fetchall()
        return [
            TaskMerge(
                event_id=row["event_id"],
                project_id=row["project_id"],
                task_key=row["task_key"],
                merged_at=(
                    row["merged_at"].isoformat()
                    if hasattr(row["merged_at"], "isoformat")
                    else str(row["merged_at"])
                ),
                sha=row["sha"],
                target_before=row["target_before"],
                recorded_at=row["was_recorded_at"],
            )
            for row in rows
        ]

    def task_keys_merged_as(self, project_id: str, sha: str) -> list[str]:
        """The keys of the project's tasks that have ``sha`` on record as their merge."""

        rows = self._connection.execute(
            "SELECT DISTINCT m.task_key FROM task_merges m WHERE m.project_id = %s AND m.sha = %s "
            f"AND {_STANDS} ORDER BY m.task_key",
            (project_id, sha),
        ).fetchall()
        return [row["task_key"] for row in rows]

    # ── the escape log (ADR-0045 section 5) ──────────────────────────────

    def list_escape_findings(self, project_id: str) -> list[Finding]:
        """The project's findings that name the task that let them in, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM findings WHERE project_id = %s AND introduced_by IS NOT NULL "
            "ORDER BY created_at DESC, length(finding_key) DESC, finding_key DESC",
            (project_id,),
        ).fetchall()
        return [_row_to_finding(row) for row in rows]

    def has_task_merges(self, project_id: str, task_key: str) -> bool:
        """Whether any merge is recorded for the key (a deleted task's merges are kept)."""

        return (
            self._connection.execute(
                "SELECT 1 FROM task_merges WHERE project_id = %s AND task_key = %s LIMIT 1",
                (project_id, task_key),
            ).fetchone()
            is not None
        )

    def escape_facts(self, findings: Sequence[Finding]) -> dict[str, EscapeFacts]:
        """What the escape rule needs, by finding id, in three queries however many findings.

        Everything is read by the introducing task's key: its merges from
        ``task_merges`` and its collecting from ``review_collections`` (both
        kept after the task is deleted), and the reviews that reported a
        sighting of each finding from its ``finding.sighted`` events.
        """

        named = [finding for finding in findings if finding.introduced_by]
        if not named:
            return {}
        links = _links_json((f.project_id, f.introduced_by) for f in named if f.introduced_by)
        merged: dict[TaskLink, list[str]] = {}
        for row in self._connection.execute(
            f"""
            SELECT m.project_id, m.task_key, m.merged_at
            FROM task_merges m JOIN {fragments.json_pairs('%s')} AS j
              ON m.project_id = j.first AND m.task_key = j.second
            {_MERGE_EVENT}
            WHERE {_STANDS}
            ORDER BY {_MERGE_ORDER}
            """,
            (links,),
        ).fetchall():
            merged.setdefault((row["project_id"], row["task_key"]), []).append(row["merged_at"])
        merges: dict[TaskLink, tuple[str, ...]] = {
            link: tuple(values) for link, values in merged.items()
        }
        collections: dict[TaskLink, str | None] = {
            (row["project_id"], row["task_key"]): collection_state(_row_to_collection(row))
            for row in self._connection.execute(
                f"""
                SELECT c.* FROM review_collections c JOIN {fragments.json_pairs('%s')} AS j
                  ON c.project_id = j.first AND c.task_key = j.second
                """,
                (links,),
            ).fetchall()
        }
        named_ids = {f.id for f in named}
        canon_ids = {f.duplicate_of for f in named if f.decision == "duplicate" and f.duplicate_of}
        review_hits: dict[str, set[str]] = {}
        canon_to_dups: dict[str, set[str]] = {}
        dup_ids: set[str] = set()
        for row in self._connection.execute(
            f"""
            SELECT id, duplicate_of, source, found_task_key
            FROM findings
            WHERE decision = 'duplicate'
              AND duplicate_of IN {fragments.json_values('%s')}
            """,
            (_ids_json(named_ids | canon_ids),),
        ).fetchall():
            dup_id = row["id"]
            canonical_id = row["duplicate_of"]
            dup_ids.add(dup_id)
            if canonical_id:
                canon_to_dups.setdefault(canonical_id, set()).add(dup_id)
            if row["source"] == "review" and row["found_task_key"]:
                review_hits.setdefault(dup_id, set()).add(row["found_task_key"])
        if canon_ids:
            for row in self._connection.execute(
                f"""
                SELECT id, source, found_task_key
                FROM findings
                WHERE id IN {fragments.json_values('%s')}
                """,
                (_ids_json(canon_ids),),
            ).fetchall():
                if row["source"] == "review" and row["found_task_key"]:
                    review_hits.setdefault(row["id"], set()).add(row["found_task_key"])
        all_ids = named_ids | canon_ids | dup_ids
        for row in self._connection.execute(
            f"""
            SELECT finding_id, {fragments.json_text('payload_json', 'found_task_key')} AS task_key
            FROM events
            WHERE event_type = 'finding.sighted'
              AND {fragments.json_text('payload_json', 'source')} = 'review'
              AND finding_id IN {fragments.json_values('%s')}
            """,
            (_ids_json(all_ids),),
        ).fetchall():
            if row["task_key"]:
                review_hits.setdefault(row["finding_id"], set()).add(row["task_key"])

        def _saw_for(finding: Finding) -> frozenset[str]:
            seen = set(review_hits.get(finding.id, ()))
            for dup_id in canon_to_dups.get(finding.id, ()):
                seen.update(review_hits.get(dup_id, ()))
            if finding.decision == "duplicate" and finding.duplicate_of:
                seen.update(review_hits.get(finding.duplicate_of, ()))
            return frozenset(seen)

        return {
            finding.id: EscapeFacts(
                merges=merges.get((finding.project_id, finding.introduced_by), ()),
                collection=collections.get((finding.project_id, finding.introduced_by)),
                reviews_that_saw=_saw_for(finding),
            )
            for finding in named
        }

    def count_merged_tasks(
        self,
        project_id: str,
        *,
        task_keys: Sequence[str] | None = None,
        deleted_only: bool = False,
    ) -> int:
        """Distinct merged task keys kept in ``task_merges`` for the project (or subset)."""

        deleted_clause = (
            " AND NOT EXISTS (SELECT 1 FROM tasks t "
            "WHERE t.project_id = m.project_id AND t.task_key = m.task_key)"
            if deleted_only
            else ""
        )
        if task_keys is not None:
            keys = sorted({k for k in task_keys if k})
            if not keys:
                return 0
            row = self._connection.execute(
                f"SELECT COUNT(DISTINCT m.task_key) AS n FROM task_merges m "
                f"WHERE m.project_id = %s{deleted_clause} "
                f"AND m.task_key IN {fragments.json_values('%s')}",
                (project_id, json.dumps(keys)),
            ).fetchone()
            return int(row["n"]) if row is not None else 0
        row = self._connection.execute(
            f"SELECT COUNT(DISTINCT m.task_key) AS n FROM task_merges m "
            f"WHERE m.project_id = %s{deleted_clause}",
            (project_id,),
        ).fetchone()
        return int(row["n"]) if row is not None else 0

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
            f"AND finding_id IN {fragments.json_values('%s')} GROUP BY finding_id",
            (_ids_json(finding_ids),),
        ).fetchall()
        return {row["finding_id"]: int(row["n"]) for row in rows}

    def list_finding_events(self, finding_id: str) -> list[Event]:
        """A finding's own events, oldest first."""

        rows = self._connection.execute(
            "SELECT * FROM events WHERE finding_id = %s ORDER BY timestamp, seq",
            (finding_id,),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def finding_task_names(self, links: Iterable[TaskLink | None]) -> dict[TaskLink, dict[str, str]]:
        """Id, key, title and status of each linked task that exists, in one query."""

        rows = self._connection.execute(
            f"SELECT t.id, t.project_id, t.task_key, t.title, t.status {_linked_tasks(self)}",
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
            "SELECT * FROM tasks WHERE project_id = %s AND task_key = %s AND task_key <> ''",
            (project_id, task_key),
        ).fetchone()
        return _row_to_task(row) if row is not None else None

    # ── a finding sent by an agent's signal ──────────────────────────────

    def finding_of_signal(self, project_id: str, signal_digest: str) -> Finding | None:
        """The finding an agent's signal with this digest was recorded on, if it was.

        The digest names the task, the step and the signal's own content, so
        a signal seen again (a resumed stream, a step retried) lands on
        nothing new.
        """

        row = self._connection.execute(
            f"""
            SELECT f.* FROM events e JOIN findings f ON f.id = e.finding_id
            WHERE e.finding_id IS NOT NULL AND e.project_id = %s
              AND e.event_type IN ('finding.reported', 'finding.sighted')
              AND {fragments.json_text('e.payload_json', 'signal')} = %s
            ORDER BY e.seq LIMIT 1
            """,
            (project_id, signal_digest),
        ).fetchone()
        return _row_to_finding(row) if row is not None else None

    # ── what a task's agents filed by signal (ADR-0045 section 4) ─────────

    def agent_filings_count(self, project_id: str, task_key: str) -> int:
        """How many findings, tasks and notes the agents of a task filed by signal.

        Counted from what is kept for good, by the task's key: the tasks from
        ``agent_task_filings`` (they survive pruning of events and the
        deletion of the filed task) and the findings from their
        ``finding.reported`` events with source ``agent`` that carry a
        signal's digest, by ``found_task_key``. A sighting is not a
        ``finding.reported`` event, a refused filing writes neither, and a
        finding collected from a review has another source. The notes are
        the rows an agent's signal wrote (ADR-0053 decision 7).
        """

        tasks = self._connection.execute(
            "SELECT COUNT(*) FROM agent_task_filings WHERE project_id = %s AND task_key = %s",
            (project_id, task_key),
        ).fetchone()[0]
        findings = self._connection.execute(
            f"""
            SELECT COUNT(*) FROM events
            WHERE project_id = %s AND event_type = 'finding.reported'
              AND {fragments.json_text('payload_json', 'source')} = 'agent'
              AND {fragments.json_text('payload_json', 'signal')} IS NOT NULL
              AND {fragments.json_text('payload_json', 'found_task_key')} = %s
            """,
            (project_id, task_key),
        ).fetchone()[0]
        notes = self.agent_notes_count(project_id, task_key)  # type: ignore[attr-defined]
        return int(tasks) + int(findings) + notes

    def signal_refusal_recorded(self, project_id: str, task_id: str, digest: str) -> bool:
        """Whether a ``signal.rejected`` event for the signal with this digest is recorded for the task.

        A refused filing writes no finding and no task, so this is what tells
        a replay of it (a resumed stream, a retried step) from a new one: it
        is refused and recorded once.
        """

        row = self._connection.execute(
            f"""
            SELECT 1 FROM events
            WHERE project_id = %s AND task_id = %s AND event_type = 'signal.rejected'
              AND {fragments.json_text('payload_json', 'digest')} = %s
            LIMIT 1
            """,
            (project_id, task_id, digest),
        ).fetchone()
        return row is not None

    def agent_task_filing(self, project_id: str, digest: str) -> str | None:
        """The key of the task an agent's signal with this digest filed, if it did."""

        row = self._connection.execute(
            "SELECT filed_task_key FROM agent_task_filings WHERE project_id = %s AND digest = %s",
            (project_id, digest),
        ).fetchone()
        return row["filed_task_key"] if row is not None else None

    def save_agent_task_filing(
        self, project_id: str, *, digest: str, task_key: str, filed_task_key: str, created_at: str
    ) -> None:
        self._write(
            lambda connection: connection.execute(
                """
                INSERT INTO agent_task_filings
                    (project_id, digest, task_key, filed_task_key, created_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (project_id, digest, task_key, filed_task_key, created_at),
            )
        )

    def task_titles_with_status(
        self, project_id: str, statuses: Sequence[str]
    ) -> list[tuple[str, str, str]]:
        """``(task_key, status, title)`` of the project's tasks in ``statuses``, oldest first."""

        marks = ",".join("%s" for _ in statuses)
        rows = self._connection.execute(
            f"""
            SELECT task_key, status, title FROM tasks
            WHERE project_id = %s AND task_key <> '' AND status IN ({marks})
            ORDER BY created_at, id
            """,
            (project_id, *statuses),
        ).fetchall()
        return [(row["task_key"], row["status"], row["title"]) for row in rows]

    # ── a review's findings, collected at the merge ──────────────────────

    def review_collection(self, project_id: str, task_key: str) -> ReviewCollection | None:
        """The collecting of a task's review findings, by the task's key, or None."""

        row = self._connection.execute(
            "SELECT * FROM review_collections WHERE project_id = %s AND task_key = %s",
            (project_id, task_key),
        ).fetchone()
        return _row_to_collection(row) if row is not None else None

    def review_collections_by_key(self, task_key: str) -> list[ReviewCollection]:
        """The collectings of every project for a task key (a deleted task's key has no task)."""

        rows = self._connection.execute(
            "SELECT * FROM review_collections WHERE task_key = %s ORDER BY project_id",
            (task_key,),
        ).fetchall()
        return [_row_to_collection(row) for row in rows]

    def waiting_review_collections(self, project_id: str) -> list[ReviewCollection]:
        """The merges of a project whose review findings are still to be collected, oldest first."""

        rows = self._connection.execute(
            "SELECT * FROM review_collections WHERE project_id = %s "
            "AND collected_at IS NULL AND failed_at IS NULL ORDER BY merged_at, task_key",
            (project_id,),
        ).fetchall()
        return [_row_to_collection(row) for row in rows]

    def mark_review_collected(
        self,
        project_id: str,
        task_key: str,
        *,
        at: str,
        reported: int,
        sighted: int,
        by: str | None = None,
        after_failure: bool = False,
    ) -> bool:
        """Record that a task's review findings were collected; False when it was not to be.

        Conditional, so two collectors cannot both claim it: run inside the
        transaction that makes the findings, the loser's findings roll back.
        Only a waiting row is claimed, or, with ``after_failure`` (a person's
        retry), a failed one too; a collected one never is. ``by`` is the
        person who retried it.
        """

        failed_clause = "" if after_failure else " AND failed_at IS NULL"

        def _mark(connection: Any) -> int:
            return connection.execute(
                "UPDATE review_collections SET collected_at = %s, collected_by = %s, "
                "reported = %s, sighted = %s "
                "WHERE project_id = %s AND task_key = %s AND collected_at IS NULL" + failed_clause,
                (at, by, reported, sighted, project_id, task_key),
            ).rowcount

        return self._write(_mark) == 1

    def mark_review_collection_failed(
        self, project_id: str, task_key: str, *, at: str, error: str
    ) -> bool:
        """Record why a task's review findings could not be collected; False when already settled."""

        def _mark(connection: Any) -> int:
            return connection.execute(
                "UPDATE review_collections SET failed_at = %s, error = %s "
                "WHERE project_id = %s AND task_key = %s "
                "AND collected_at IS NULL AND failed_at IS NULL",
                (at, error, project_id, task_key),
            ).rowcount

        return self._write(_mark) == 1


def _row_to_collection(row: Any) -> ReviewCollection:
    return ReviewCollection(
        project_id=row["project_id"],
        task_key=row["task_key"],
        merge_event_id=row["merge_event_id"],
        merged_at=row["merged_at"],
        collected_at=row["collected_at"],
        reported=row["reported"],
        sighted=row["sighted"],
        failed_at=row["failed_at"],
        error=row["error"],
        collected_by=row["collected_by"],
    )
