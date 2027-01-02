"""What CI said of the commits of each project's default branch, and the requests sent to a forge to learn it.

The record is ``foreman.domain.ci``'s. Everything here is a small write of its
own, so that the one who reads the forge holds no transaction while it waits
for an answer.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from ..domain.ci import FAILED, NO_RESULT, PASSED, WAITING, CiCommit, CiJob, CiReading, moment
from .base import StoreBase
from .rows import _json_dumps

#: The time a forge counts its requests over.
_HOUR = timedelta(hours=1)

#: What a commit's result may become. A pass is for good, and a failure ends only with one.
_MAY_BECOME: dict[str, frozenset[str]] = {
    WAITING: frozenset({PASSED, FAILED, NO_RESULT}),
    NO_RESULT: frozenset({PASSED, FAILED}),
    FAILED: frozenset({PASSED}),
    PASSED: frozenset(),
}

_WAITS = "state = 'failed' AND green_at IS NULL AND aside_at IS NULL"
_READING = "project_id, source, token_env, read_at, next_at, failing_since, failures, problem, told_at"


def _row_to_commit(row: Any) -> CiCommit:
    return CiCommit(
        project_id=row["project_id"],
        commit=row["commit_sha"],
        branch=row["branch"],
        source=row["source"],
        seen_at=row["seen_at"],
        state=row["state"],
        detail=row["detail"],
        jobs=tuple(CiJob(job["name"], job["url"]) for job in json.loads(row["jobs_json"])),
        task_ids=tuple(row["task_ids"] or ()),
        previous=row["previous_sha"],
        settled_at=row["settled_at"],
        green_at=row["green_at"],
        green_commit=row["green_sha"],
        aside_at=row["aside_at"],
        aside_by=row["aside_by"],
        aside_reason=row["aside_reason"],
        told_at=row["told_at"],
        seq=int(row["seq"]),
    )


class CiStore(StoreBase):
    """The commits CI is read for, how reading goes, and a forge's allowance of requests."""

    # ── the commits ──────────────────────────────────────────────────────

    def note_ci_commit(self, project_id: str, commit: str, *, branch: str, source: str, at: datetime) -> bool:
        """Record that the remote's default branch was seen at ``commit``; False when it is on record."""

        def write(connection: Any) -> bool:
            return bool(
                connection.execute(
                    """
                    INSERT INTO ci_commits (project_id, commit_sha, branch, source, previous_sha, seen_at)
                    SELECT %s, %s, %s, %s,
                           (SELECT commit_sha FROM ci_commits WHERE project_id = %s ORDER BY seq DESC LIMIT 1), %s
                    ON CONFLICT (project_id, commit_sha) DO NOTHING
                    """,
                    (project_id, commit, branch, source, project_id, at.isoformat()),
                ).rowcount
            )

        return self._write(write)

    def get_ci_commit(self, project_id: str, commit: str) -> CiCommit | None:
        row = self._connection.execute(
            "SELECT * FROM ci_commits WHERE project_id = %s AND commit_sha = %s", (project_id, commit)
        ).fetchone()
        return _row_to_commit(row) if row is not None else None

    def list_ci_commits(self, project_id: str, *, limit: int = 50) -> list[CiCommit]:
        """The commits CI is read for, the last one seen first."""

        rows = self._connection.execute(
            "SELECT * FROM ci_commits WHERE project_id = %s ORDER BY seq DESC LIMIT %s", (project_id, limit)
        ).fetchall()
        return [_row_to_commit(row) for row in rows]

    def ci_commits_waiting_for_a_result(self, project_id: str, *, branch: str, source: str) -> list[CiCommit]:
        """The commits with no final result, the first one seen first."""

        rows = self._connection.execute(
            "SELECT * FROM ci_commits WHERE project_id = %s AND branch = %s AND source = %s AND state = 'waiting' "
            "ORDER BY seq",
            (project_id, branch, source),
        ).fetchall()
        return [_row_to_commit(row) for row in rows]

    def settle_ci_commit(
        self,
        project_id: str,
        commit: str,
        *,
        state: str,
        detail: str = "",
        jobs: Sequence[CiJob] = (),
        task_ids: Sequence[str] = (),
        at: datetime,
    ) -> list[CiCommit]:
        """Record the final result of a commit. Returns the failures it ended: of it, and of those before it.

        A failed commit keeps its jobs when it passes after all (its failed
        jobs were run again). One that fails after a later commit has passed
        is recorded as ended already.
        """

        def write(connection: Any) -> list[Any]:
            row = connection.execute(
                "SELECT seq, state FROM ci_commits WHERE project_id = %s AND commit_sha = %s FOR UPDATE",
                (project_id, commit),
            ).fetchone()
            if row is None or state not in _MAY_BECOME[row["state"]]:
                return []
            ended: list[Any] = []
            if state == PASSED:
                ended = connection.execute(
                    f"UPDATE ci_commits SET green_at = %s, green_sha = %s "
                    f"WHERE project_id = %s AND seq <= %s AND state = '{FAILED}' AND green_at IS NULL RETURNING *",
                    (at.isoformat(), commit, project_id, row["seq"]),
                ).fetchall()
            connection.execute(
                """
                UPDATE ci_commits SET state = %s, detail = %s, settled_at = %s, task_ids = %s,
                    jobs_json = CASE WHEN %s THEN %s ELSE jobs_json END
                WHERE project_id = %s AND commit_sha = %s
                """,
                (
                    state, detail, at.isoformat(), list(task_ids), state == FAILED,
                    _json_dumps([job.as_dict() for job in jobs]), project_id, commit,
                ),
            )
            if state == FAILED:
                connection.execute(
                    f"""
                    UPDATE ci_commits c SET green_at = %s, green_sha = later.commit_sha
                    FROM (SELECT commit_sha FROM ci_commits WHERE project_id = %s AND seq > %s AND state = '{PASSED}'
                          ORDER BY seq LIMIT 1) later
                    WHERE c.project_id = %s AND c.commit_sha = %s
                    """,
                    (at.isoformat(), project_id, row["seq"], project_id, commit),
                )
            return ended

        return [_row_to_commit(row) for row in self._write_immediate(write)]

    def ci_failures_waiting(self, project_ids: Sequence[str]) -> dict[str, list[CiCommit]]:
        """Each project's failures that wait for a person, the last one first."""

        if not project_ids:
            return {}
        rows = self._connection.execute(
            f"SELECT * FROM ci_commits WHERE project_id = ANY(%s) AND {_WAITS} ORDER BY seq DESC", (list(project_ids),)
        ).fetchall()
        waiting: dict[str, list[CiCommit]] = {}
        for row in rows:
            waiting.setdefault(row["project_id"], []).append(_row_to_commit(row))
        return waiting

    def ci_failures_to_tell(self, project_id: str) -> list[CiCommit]:
        """The failures that wait for a person and that nobody was told of, the first one first."""

        rows = self._connection.execute(
            f"SELECT * FROM ci_commits WHERE project_id = %s AND {_WAITS} AND told_at IS NULL ORDER BY seq",
            (project_id,),
        ).fetchall()
        return [_row_to_commit(row) for row in rows]

    def claim_ci_notice(self, project_id: str, commit: str, *, at: datetime) -> bool:
        """Whether this failure is still to be told; it is told once."""

        return self._write(
            lambda connection: bool(
                connection.execute(
                    f"UPDATE ci_commits SET told_at = %s WHERE project_id = %s AND commit_sha = %s "
                    f"AND {_WAITS} AND told_at IS NULL",
                    (at.isoformat(), project_id, commit),
                ).rowcount
            )
        )

    def put_ci_aside(
        self, project_id: str, commit: str, *, by: str, reason: str | None, at: datetime
    ) -> list[CiCommit]:
        """Put the waiting failures aside, up to ``commit``: one that came after it was not seen, and waits."""

        rows = self._write(
            lambda connection: connection.execute(
                f"""
                UPDATE ci_commits SET aside_at = %s, aside_by = %s, aside_reason = %s
                WHERE project_id = %s AND {_WAITS}
                  AND seq <= (SELECT seq FROM ci_commits WHERE project_id = %s AND commit_sha = %s)
                RETURNING *
                """,
                (at.isoformat(), by, reason, project_id, project_id, commit),
            ).fetchall()
        )
        return sorted((_row_to_commit(row) for row in rows), key=lambda item: -item.seq)

    def tasks_merged_as(self, project_id: str, commits: Sequence[str]) -> list[str]:
        """The ids of the tasks whose merge is one of ``commits``, in the order of those."""

        if not commits:
            return []
        rows = self._connection.execute(
            """
            SELECT t.id, min(array_position(%s::text[], m.sha)) AS place
            FROM task_merges m JOIN tasks t ON t.project_id = m.project_id AND t.task_key = m.task_key
            WHERE m.project_id = %s AND m.sha = ANY(%s) AND m.superseded_by IS NULL
            GROUP BY t.id ORDER BY place
            """,
            (list(commits), project_id, list(commits)),
        ).fetchall()
        return [row["id"] for row in rows]

    # ── how reading goes ─────────────────────────────────────────────────

    def get_ci_reading(self, project_id: str) -> CiReading | None:
        row = self._connection.execute(
            f"SELECT {_READING} FROM ci_readings WHERE project_id = %s", (project_id,)
        ).fetchone()
        if row is None:
            return None
        return CiReading(**{name: row[name] for name in _READING.split(", ")})

    def save_ci_reading(self, reading: CiReading) -> CiReading:
        names = _READING.split(", ")
        changed = ", ".join(f"{name} = excluded.{name}" for name in names[1:])
        self._write(
            lambda connection: connection.execute(
                f"INSERT INTO ci_readings ({_READING}) VALUES ({', '.join('%s' for _ in names)}) "
                f"ON CONFLICT (project_id) DO UPDATE SET {changed}",
                tuple(getattr(reading, name) for name in names),
            )
        )
        return reading

    # ── a forge's allowance ──────────────────────────────────────────────

    def claim_forge_request(self, allowance: str, *, limit: int, at: datetime) -> datetime | None:
        """Count one request against an allowance, if it has one left: None when it may be sent.

        Otherwise the moment to come back. At most ``limit`` are counted in
        any hour, over every project and process of the server, whatever
        became of each.
        """

        def write(connection: Any) -> datetime | None:
            connection.execute("INSERT INTO forge_allowances (name) VALUES (%s) ON CONFLICT DO NOTHING", (allowance,))
            closed = connection.execute(
                "SELECT closed_until FROM forge_allowances WHERE name = %s FOR UPDATE", (allowance,)
            ).fetchone()["closed_until"]
            if closed is not None and moment(closed) > at:
                return moment(closed)
            connection.execute(
                "DELETE FROM forge_requests WHERE allowance = %s AND asked_at <= %s", (allowance, (at - _HOUR).isoformat())
            )
            asked = connection.execute(
                "SELECT asked_at FROM forge_requests WHERE allowance = %s ORDER BY asked_at DESC LIMIT %s",
                (allowance, limit),
            ).fetchall()
            if len(asked) >= limit:
                return moment(asked[-1]["asked_at"]) + _HOUR
            connection.execute(
                "INSERT INTO forge_requests (allowance, asked_at) VALUES (%s, %s)", (allowance, at.isoformat())
            )
            return None

        return self._write_immediate(write)

    def close_forge_allowance(self, allowance: str, until: datetime) -> None:
        """Send no request against an allowance before ``until``: the forge said so."""

        self._write(
            lambda connection: connection.execute(
                "INSERT INTO forge_allowances (name, closed_until) VALUES (%s, %s) "
                "ON CONFLICT (name) DO UPDATE SET closed_until = excluded.closed_until",
                (allowance, until.isoformat()),
            )
        )
