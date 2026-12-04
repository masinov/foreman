"""The manager chat's sessions and turns."""

from __future__ import annotations

import json
import json as _json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from . import fragments
from ..domain.models import (
    utc_now_text,
)
from .base import (
    StoreBase,
    retried_on_lock,
)

#: In a reply's tool uses while the manager is still writing it. The turn's
#: end replaces it with the final tool uses; a dashboard that stopped first
#: has it replaced by ``interrupted`` when it starts again.
REPLY_IN_PROGRESS: dict[str, bool] = {"in_progress": True}
REPLY_INTERRUPTED: dict[str, bool] = {"interrupted": True}
_IN_PROGRESS_LIKE = '%"in_progress": true%'


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


class MetaSessionStore(StoreBase):
    """The manager chat's sessions and turns."""

    def get_meta_session(self, project_id: str) -> str | None:
        """Return the stored Claude Code resume session id for a project, if any."""
        row = self._connection.execute(
            "SELECT session_id FROM meta_sessions WHERE project_id = %s",
            (project_id,),
        ).fetchone()
        return row["session_id"] if row else None

    @retried_on_lock
    def save_meta_session(self, project_id: str, session_id: str | None) -> None:
        """Upsert the meta-agent resume session id for a project."""
        now = utc_now_text()
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO meta_sessions (project_id, session_id, updated_at)
                VALUES (%s, %s, %s)
                ON CONFLICT(project_id) DO UPDATE SET
                    session_id = excluded.session_id,
                    updated_at = excluded.updated_at
                """,
                (project_id, session_id, now),
            )

    @retried_on_lock
    def append_meta_turn(
        self,
        project_id: str,
        *,
        role: str,
        text: str,
        tool_uses: list[dict[str, Any]] | None = None,
        origin: str = "chat",
        created_at: str | None = None,
        actor: str | None = None,
    ) -> str:
        """Append one conversation turn and return its generated id.

        ``actor`` names who wrote a person's turn (ADR-0050 section 4).
        """
        turn_id = uuid4().hex
        now = created_at or utc_now_text()
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO meta_turns (
                    id, project_id, role, text, tool_uses_json, origin, created_at, actor
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    turn_id,
                    project_id,
                    role,
                    text,
                    _json.dumps(tool_uses or []),
                    origin,
                    now,
                    actor,
                ),
            )
        return turn_id

    def start_meta_reply(
        self,
        project_id: str,
        *,
        text: str,
        tool_uses: list[dict[str, Any]] | None = None,
        origin: str = "chat",
        actor: str | None = None,
    ) -> tuple[str, str] | None:
        """Store a person's message and an empty reply marked in progress.

        Returns the ids of both, or None, storing nothing, when a reply in this
        project is still in progress: a conversation answers one message at a
        time. The reply is stamped a microsecond after the message, so the two
        always read back in that order.
        """

        moment = datetime.now(timezone.utc)
        with self.atomic():
            if self.meta_reply_in_progress(project_id):
                return None
            message_id = self.append_meta_turn(
                project_id, role="user", text=text, tool_uses=tool_uses, origin=origin,
                created_at=_stamp(moment), actor=actor,
            )
            reply_id = self.append_meta_turn(
                project_id, role="assistant", text="", tool_uses=[REPLY_IN_PROGRESS], origin=origin,
                created_at=_stamp(moment + timedelta(microseconds=1)),
            )
        return message_id, reply_id

    def meta_turn_actor(self, turn_id: str) -> str | None:
        """Who wrote a turn of a conversation, when a signed-in person did."""

        row = self._connection.execute(
            "SELECT actor FROM meta_turns WHERE id = %s", (turn_id,)
        ).fetchone()
        return row["actor"] if row else None

    @retried_on_lock
    def update_meta_turn(
        self, turn_id: str, *, text: str, tool_uses: list[dict[str, Any]]
    ) -> None:
        """Replace a stored turn's text and tool uses (a reply as it is written)."""

        with self._connection:
            self._connection.execute(
                "UPDATE meta_turns SET text = %s, tool_uses_json = %s WHERE id = %s",
                (text, json.dumps(tool_uses), turn_id),
            )

    def meta_reply_in_progress(self, project_id: str) -> bool:
        """Whether the manager is still writing a reply in this project."""

        row = self._connection.execute(
            "SELECT 1 FROM meta_turns WHERE project_id = %s AND role = 'assistant' "
            f"AND {fragments.as_text('tool_uses_json')} LIKE %s LIMIT 1",
            (project_id, _IN_PROGRESS_LIKE),
        ).fetchone()
        return row is not None

    @retried_on_lock
    def close_unfinished_meta_replies(self) -> int:
        """Mark every reply still in progress as interrupted; return how many.

        Run when a dashboard starts: replies are written by the dashboard
        process, so one still in progress then is one a stopped dashboard
        never finished, and would otherwise keep its project's conversation
        waiting for good.
        """

        rows = self._connection.execute(
            "SELECT id, tool_uses_json FROM meta_turns WHERE role = 'assistant' "
            f"AND {fragments.as_text('tool_uses_json')} LIKE %s",
            (_IN_PROGRESS_LIKE,),
        ).fetchall()
        with self._connection:
            for row in rows:
                uses = [
                    use
                    for use in json.loads(row["tool_uses_json"] or "[]")
                    if use != REPLY_IN_PROGRESS
                ]
                uses.append(REPLY_INTERRUPTED)
                self._connection.execute(
                    "UPDATE meta_turns SET tool_uses_json = %s WHERE id = %s",
                    (json.dumps(uses), row["id"]),
                )
        return len(rows)

    def list_meta_turns(
        self,
        project_id: str,
        *,
        limit: int = 50,
        before_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return up to ``limit`` turns oldest-first plus a ``has_more`` flag.

        When ``before_id`` is given, returns turns created strictly before that
        turn (older history), supporting cursor-based "load older" paging that
        mirrors the sprint-event endpoint.
        """
        params: list[Any] = [project_id]
        cursor_clause = ""
        if before_id is not None:
            anchor = self._connection.execute(
                "SELECT created_at FROM meta_turns WHERE id = %s",
                (before_id,),
            ).fetchone()
            if anchor is not None:
                cursor_clause = " AND (created_at < %s OR (created_at = %s AND id < %s))"
                params.extend([anchor["created_at"], anchor["created_at"], before_id])

        # Fetch newest-first with one extra row to detect more history, then
        # reverse so callers receive turns in chronological order.
        params.append(limit + 1)
        rows = self._connection.execute(
            f"""
            SELECT id, role, text, tool_uses_json, origin, created_at, actor
            FROM meta_turns
            WHERE project_id = %s{cursor_clause}
            ORDER BY created_at DESC, id DESC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()

        has_more = len(rows) > limit
        rows = rows[:limit]
        turns = [
            {
                "id": row["id"],
                "role": row["role"],
                "text": row["text"],
                "tool_uses": _json.loads(row["tool_uses_json"] or "[]"),
                "origin": row["origin"],
                "created_at": row["created_at"],
                "by": row["actor"],
            }
            for row in reversed(rows)
        ]
        return turns, has_more

    def has_consumed_supervision_event(self, project_id: str, event_id: str) -> bool:
        """Return True if a supervision turn already consumed ``event_id``.

        Idempotency guard for the supervise endpoint: the consumed
        ``engine.attention_needed`` event id is stored in the user turn's
        ``tool_uses_json`` metadata.
        """
        like = f'%"consumed_event_id": "{event_id}"%'
        row = self._connection.execute(
            f"""
            SELECT 1 FROM meta_turns
            WHERE project_id = %s AND origin = 'supervision'
              AND {fragments.as_text('tool_uses_json')} LIKE %s
            LIMIT 1
            """,
            (project_id, like),
        ).fetchone()
        return row is not None

    @retried_on_lock
    def clear_meta_session(self, project_id: str) -> None:
        """Delete the stored session row and all turns for a project."""
        with self._connection:
            self._connection.execute(
                "DELETE FROM meta_turns WHERE project_id = %s", (project_id,)
            )
            self._connection.execute(
                "DELETE FROM meta_sessions WHERE project_id = %s", (project_id,)
            )
