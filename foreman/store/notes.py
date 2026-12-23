"""Notes for whoever works next (ADR-0053 decision 7): the records, their keys, and who they are kept for.

A note's state as stored is what an agent or a person made it; whether one
that stands has ended (its date passed, its finding closed) is worked out by
``foreman.domain.notes.note_state`` when it is read. Which notes a step may
be shown is answered by ``foreman.engine.step_notes.notes_for_step`` alone;
:meth:`NoteStore.note_candidates` is the query it reads.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import json
from typing import Any

from ..domain.notes import ABOUT_PROJECT, DISCARDED, ENDED, Note, NoteDecision
from .base import StoreBase

_NOTE_COLUMNS = (
    "id",
    "project_id",
    "note_key",
    "text",
    "about_kind",
    "about_id",
    "author_kind",
    "run_id",
    "role_id",
    "task_key",
    "person",
    "state",
    "finding_id",
    "ends_at",
    "kept_by",
    "kept_at",
    "kept_for_all",
    "discard_reason",
    "discarded_by",
    "discarded_at",
    "ended_at",
    "ended_reason",
    "wrong_reason",
    "wrong_run_id",
    "wrong_role_id",
    "wrong_at",
    "signal_digest",
    "created_at",
    "updated_at",
)

#: What may change once a note is recorded: its state, its finding link and
#: why it stands or ended. The text, what it is about and who wrote it are not
#: edited.
_MUTABLE_COLUMNS = (
    "state",
    "finding_id",
    "kept_by",
    "kept_at",
    "kept_for_all",
    "discard_reason",
    "discarded_by",
    "discarded_at",
    "ended_at",
    "ended_reason",
    "wrong_reason",
    "wrong_run_id",
    "wrong_role_id",
    "wrong_at",
    "updated_at",
)


def _row_to_note(row: Any, kept_for: Sequence[str] = ()) -> Note:
    values = {column: row[column] for column in _NOTE_COLUMNS}
    values["kept_for_all"] = bool(values["kept_for_all"])
    return Note(**values, kept_for=tuple(kept_for))


def _row_to_decision(row: Any) -> NoteDecision:
    detail = row["detail_json"]
    if isinstance(detail, str):
        detail = json.loads(detail)
    return NoteDecision(
        id=row["id"],
        note_id=row["note_id"],
        project_id=row["project_id"],
        kind=row["kind"],
        actor=row["actor"],
        via=row["via"],
        reason=row["reason"],
        detail=dict(detail) if isinstance(detail, dict) else {},
        at=row["at"],
        seq=int(row["seq"]) if row["seq"] is not None else None,
    )


class NoteStore(StoreBase):
    """Notes, their keys and the projects a person kept each for."""

    def save_note(self, note: Note) -> Note:
        """Insert a note, or write its state; inside the caller's transaction when there is one.

        A new note gets the next key of its project's own sequence
        (``FOR-N3``), allocated in the same transaction as the insert, and
        its ``kept_for`` rows. An existing one keeps what was written; only
        its state and the columns that say why change.
        """

        def _write(connection: Any) -> str:
            exists = connection.execute(
                "SELECT note_key FROM notes WHERE id = %s", (note.id,)
            ).fetchone()
            if exists is not None:
                assignments = ", ".join(f"{column} = %s" for column in _MUTABLE_COLUMNS)
                connection.execute(
                    f"UPDATE notes SET {assignments} WHERE id = %s",  # noqa: S608 - fixed columns
                    (*(getattr(note, column) for column in _MUTABLE_COLUMNS), note.id),
                )
                if note.kept_by:
                    for project_id in note.kept_for:
                        connection.execute(
                            "INSERT INTO note_projects (note_id, project_id, for_project_id, kept_by, kept_at) "
                            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (note_id, for_project_id) DO NOTHING",
                            (
                                note.id,
                                note.project_id,
                                project_id,
                                note.kept_by,
                                note.kept_at or note.updated_at or note.created_at,
                            ),
                        )
                return str(exists["note_key"])
            key = note.note_key or self._next_note_key(note.project_id)
            values = {column: getattr(note, column) for column in _NOTE_COLUMNS}
            values["note_key"] = key
            values["updated_at"] = note.updated_at or note.created_at
            connection.execute(
                f"INSERT INTO notes ({', '.join(_NOTE_COLUMNS)}) "  # noqa: S608 - fixed columns
                f"VALUES ({', '.join('%s' for _ in _NOTE_COLUMNS)})",
                tuple(values[column] for column in _NOTE_COLUMNS),
            )
            for project_id in note.kept_for:
                connection.execute(
                    "INSERT INTO note_projects (note_id, project_id, for_project_id, kept_by, kept_at) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (note.id, note.project_id, project_id, note.kept_by, note.kept_at or note.created_at),
                )
            return key

        note.note_key = self._write(_write)
        return note

    def _next_note_key(self, project_id: str) -> str:
        """Allocate the project's next ``PREFIX-N<n>``; inside the caller's transaction."""

        prefix = self._ensure_project_key_prefix(project_id)  # type: ignore[attr-defined]
        while True:
            row = self._connection.execute(
                "UPDATE projects SET note_key_seq = note_key_seq + 1 WHERE id = %s "
                "RETURNING note_key_seq",
                (project_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Project not found: {project_id}")
            candidate = f"{prefix}-N{int(row['note_key_seq'])}"
            taken = self._connection.execute(
                "SELECT 1 FROM notes WHERE project_id = %s AND note_key = %s LIMIT 1",
                (project_id, candidate),
            ).fetchone()
            if taken is None:
                return candidate

    def _with_kept_for(self, rows: Sequence[Any]) -> list[Note]:
        ids = [row["id"] for row in rows]
        kept: dict[str, list[str]] = {note_id: [] for note_id in ids}
        if ids:
            for found in self._connection.execute(
                "SELECT note_id, for_project_id FROM note_projects WHERE note_id = ANY(%s) "
                "ORDER BY kept_at, for_project_id",
                (ids,),
            ).fetchall():
                kept[found["note_id"]].append(found["for_project_id"])
        return [_row_to_note(row, kept[row["id"]]) for row in rows]

    def get_note(self, note_id: str) -> Note | None:
        row = self._connection.execute("SELECT * FROM notes WHERE id = %s", (note_id,)).fetchone()
        return self._with_kept_for([row])[0] if row is not None else None

    def find_notes_by_key(self, key: str, *, project_id: str | None = None) -> list[Note]:
        """The notes carrying ``key`` (``FOR-N3``), one per project; case is ignored."""

        sql = "SELECT * FROM notes WHERE lower(note_key) = lower(%s)"
        params: list[Any] = [key.strip()]
        if project_id is not None:
            sql += " AND project_id = %s"
            params.append(project_id)
        sql += " ORDER BY project_id, id"
        return self._with_kept_for(self._connection.execute(sql, params).fetchall())

    def list_notes(self, project_id: str) -> list[Note]:
        """A project's own notes, newest first."""

        rows = self._connection.execute(
            "SELECT * FROM notes WHERE project_id = %s ORDER BY created_at DESC, id DESC",
            (project_id,),
        ).fetchall()
        return self._with_kept_for(rows)

    def list_notes_for_projects(self, project_ids: Iterable[str], *, states: Iterable[str]) -> list[Note]:
        """The notes recorded in ``states`` across the named projects, newest first, in one query."""

        ids = sorted({pid for pid in project_ids if pid})
        if not ids:
            return []
        rows = self._connection.execute(
            "SELECT * FROM notes WHERE project_id = ANY(%s) AND state = ANY(%s) "
            "ORDER BY created_at DESC, id DESC",
            (ids, list(states)),
        ).fetchall()
        return self._with_kept_for(rows)

    def note_of_signal(self, project_id: str, signal_digest: str) -> Note | None:
        """The note an agent's signal with this digest wrote, if it did."""

        row = self._connection.execute(
            "SELECT * FROM notes WHERE project_id = %s AND signal_digest = %s",
            (project_id, signal_digest),
        ).fetchone()
        return self._with_kept_for([row])[0] if row is not None else None

    def agent_notes_count(self, project_id: str, task_key: str) -> int:
        """How many notes the agents of a task wrote by signal (they count against its filing limit)."""

        row = self._connection.execute(
            "SELECT COUNT(*) FROM notes WHERE project_id = %s AND task_key = %s "
            "AND author_kind = 'run' AND signal_digest IS NOT NULL",
            (project_id, task_key),
        ).fetchone()
        return int(row[0])

    def save_note_decision(self, decision: NoteDecision) -> NoteDecision:
        """Append one decision entry to a note's history; inside the caller's transaction when there is one."""

        def _write(connection: Any) -> int:
            row = connection.execute(
                "INSERT INTO note_decisions "
                "(id, note_id, project_id, kind, actor, via, reason, detail_json, at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) RETURNING seq",
                (
                    decision.id,
                    decision.note_id,
                    decision.project_id,
                    decision.kind,
                    decision.actor,
                    decision.via,
                    decision.reason,
                    json.dumps(decision.detail or {}),
                    decision.at,
                ),
            ).fetchone()
            return int(row["seq"])

        seq = self._write(_write)
        return NoteDecision(
            id=decision.id,
            note_id=decision.note_id,
            project_id=decision.project_id,
            kind=decision.kind,
            actor=decision.actor,
            via=decision.via,
            reason=decision.reason,
            detail=decision.detail,
            at=decision.at,
            seq=seq,
        )

    def list_note_decisions(self, note_id: str) -> list[NoteDecision]:
        """Every decision recorded on a note, oldest first."""

        rows = self._connection.execute(
            "SELECT * FROM note_decisions WHERE note_id = %s ORDER BY seq, at, id",
            (note_id,),
        ).fetchall()
        return [_row_to_decision(row) for row in rows]

    def notes_for_findings(self, finding_ids: Iterable[str]) -> list[Note]:
        """Notes tied to any of ``finding_ids`` that have not already been discarded or ended."""

        ids = sorted({fid for fid in finding_ids if fid})
        if not ids:
            return []
        rows = self._connection.execute(
            "SELECT * FROM notes WHERE finding_id = ANY(%s) AND state NOT IN (%s, %s) "
            "ORDER BY created_at, id",
            (ids, DISCARDED, ENDED),
        ).fetchall()
        return self._with_kept_for(rows)

    def note_candidates(
        self,
        project_id: str,
        *,
        subjects: Iterable[tuple[str, str]],
        states: Iterable[str],
    ) -> list[Note]:
        """The notes in ``states`` about the project or one of ``subjects``, of the project or kept for it.

        ``subjects`` are ``(about_kind, about_id)`` pairs. A note of another
        project is read only when a person kept it for this one (or for all);
        the rules on what a step is shown are applied by ``notes_for_step``,
        not here.
        """

        pairs = [(kind, about_id) for kind, about_id in subjects if kind != ABOUT_PROJECT]
        state_list = list(states)
        clauses = ["(n.project_id = %s AND n.about_kind = 'project')"]
        params: list[Any] = [project_id]
        for kind, about_id in pairs:
            clauses.append("(n.about_kind = %s AND n.about_id = %s)")
            params.extend((kind, about_id))
        rows = self._connection.execute(
            f"""
            SELECT n.* FROM notes n
            WHERE n.state = ANY(%s)
              AND ({' OR '.join(clauses)})
              AND (n.project_id = %s
                   OR n.kept_for_all = TRUE
                   OR EXISTS (
                     SELECT 1 FROM note_projects p
                     WHERE p.note_id = n.id AND p.for_project_id = %s))
            ORDER BY n.created_at DESC, n.id DESC
            """,  # noqa: S608 - fixed clauses
            (state_list, *params, project_id, project_id),
        ).fetchall()
        return self._with_kept_for(rows)

    def note_given_summary(self, note_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """For each note id, how many steps were given it and the last one, read from ``step.given`` facts.

        When a worker claims a step and machine notes are added on the server,
        a second ``step.given`` fact is written for the same run; taking the
        latest ``step.given`` per run counts what was actually handed to each
        step, once, and leaves out notes bumped by machine notes before claim.
        """

        ids = [note_id for note_id in note_ids if note_id]
        if not ids:
            return {}
        rows = self._connection.execute(
            """
            WITH latest_given AS (
                SELECT DISTINCT ON (COALESCE(run_id, id))
                    id, seq, project_id, owner_kind, owner_id, step, visit, run_id, value_json, at
                FROM facts
                WHERE name = 'step.given'
                ORDER BY COALESCE(run_id, id), seq DESC
            ),
            matched AS (
                SELECT
                    rec->>'id' AS note_id,
                    lg.seq,
                    lg.project_id,
                    lg.owner_kind,
                    lg.owner_id,
                    lg.step,
                    lg.visit,
                    lg.run_id,
                    lg.at,
                    t.task_key,
                    t.title AS task_title
                FROM latest_given lg
                LEFT JOIN tasks t ON lg.owner_kind = 'task' AND t.id = lg.owner_id
                CROSS JOIN LATERAL jsonb_array_elements(COALESCE(lg.value_json->'parts', '[]'::jsonb)) AS part
                CROSS JOIN LATERAL jsonb_array_elements(COALESCE(part->'records', '[]'::jsonb)) AS rec
                WHERE rec->>'kind' = 'note' AND rec->>'id' = ANY(%s)
            )
            SELECT
                note_id,
                COUNT(DISTINCT COALESCE(run_id, owner_id || ':' || COALESCE(step, '') || ':' || seq::text)) AS given_count,
                (ARRAY_AGG(project_id ORDER BY seq DESC))[1] AS last_project_id,
                (ARRAY_AGG(owner_kind ORDER BY seq DESC))[1] AS last_owner_kind,
                (ARRAY_AGG(owner_id ORDER BY seq DESC))[1] AS last_owner_id,
                (ARRAY_AGG(step ORDER BY seq DESC))[1] AS last_step,
                (ARRAY_AGG(visit ORDER BY seq DESC))[1] AS last_visit,
                (ARRAY_AGG(run_id ORDER BY seq DESC))[1] AS last_run_id,
                (ARRAY_AGG(at ORDER BY seq DESC))[1] AS last_at,
                (ARRAY_AGG(task_key ORDER BY seq DESC))[1] AS last_task_key,
                (ARRAY_AGG(task_title ORDER BY seq DESC))[1] AS last_task_title
            FROM matched
            GROUP BY note_id
            """,
            (ids,),
        ).fetchall()
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            last_at = row["last_at"]
            at_text = last_at if (last_at is None or isinstance(last_at, str)) else last_at.isoformat()
            found[row["note_id"]] = {
                "count": int(row["given_count"]),
                "last": {
                    "project_id": row["last_project_id"],
                    "owner_kind": row["last_owner_kind"],
                    "task_id": row["last_owner_id"] if row["last_owner_kind"] == "task" else None,
                    "owner_id": row["last_owner_id"],
                    "task_key": row["last_task_key"],
                    "task_title": row["last_task_title"],
                    "step": row["last_step"],
                    "visit": int(row["last_visit"]) if row["last_visit"] is not None else None,
                    "run_id": row["last_run_id"],
                    "at": at_text,
                },
            }
        return found
