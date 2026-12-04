"""People, their sessions and one-time password links (ADR-0050)."""

from __future__ import annotations

from typing import Any

from ..domain.people import PasswordLink, Person, Session
from .base import StoreBase
from .rows import Row


def _row_to_person(row: Row) -> Person:
    return Person(
        id=row["id"],
        login=row["login"],
        name=row["name"],
        password_hash=row["password_hash"],
        is_administrator=bool(row["is_administrator"]),
        disabled_at=row["disabled_at"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        failed_sign_ins=int(row["failed_sign_ins"]),
        last_failed_sign_in_at=row["last_failed_sign_in_at"],
    )


def _row_to_session(row: Row) -> Session:
    return Session(
        id=row["id"],
        person_id=row["person_id"],
        token_hash=row["token_hash"],
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        expires_at=row["expires_at"],
        ended_at=row["ended_at"],
    )


def _row_to_password_link(row: Row) -> PasswordLink:
    return PasswordLink(
        id=row["id"],
        person_id=row["person_id"],
        token_hash=row["token_hash"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        used_at=row["used_at"],
    )


class PeopleStore(StoreBase):
    """People, their sessions and one-time password links (ADR-0050)."""

    # People ---------------------------------------------------------------

    def save_person(self, person: Person) -> Person:
        """Insert a person. A login already taken raises the store's integrity error."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO people (
                    id, login, name, password_hash, is_administrator, disabled_at,
                    created_by, created_at, failed_sign_ins, last_failed_sign_in_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    person.id,
                    person.login,
                    person.name,
                    person.password_hash,
                    person.is_administrator,
                    person.disabled_at,
                    person.created_by,
                    person.created_at,
                    person.failed_sign_ins,
                    person.last_failed_sign_in_at,
                ),
            )

        self._write(_write)
        return person

    def get_person(self, person_id: str) -> Person | None:
        row = self._connection.execute(
            "SELECT * FROM people WHERE id = %s", (person_id,)
        ).fetchone()
        return _row_to_person(row) if row else None

    def get_person_by_login(self, login: str) -> Person | None:
        """The person with this login, whatever its case."""

        row = self._connection.execute(
            "SELECT * FROM people WHERE lower(login) = lower(%s)", (login,)
        ).fetchone()
        return _row_to_person(row) if row else None

    def list_people(self) -> list[Person]:
        """Everyone, by login."""

        rows = self._connection.execute("SELECT * FROM people ORDER BY lower(login)").fetchall()
        return [_row_to_person(row) for row in rows]

    def count_active_administrators(self) -> int:
        """How many administrators can sign in: the server always has one."""

        row = self._connection.execute(
            "SELECT COUNT(*) AS n FROM people WHERE is_administrator AND disabled_at IS NULL"
        ).fetchone()
        return int(row["n"])

    def set_person_password(self, person_id: str, password_hash: str) -> None:
        """Set a person's password hash, and forget their wrong attempts."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                UPDATE people SET password_hash = %s, failed_sign_ins = 0,
                    last_failed_sign_in_at = NULL
                WHERE id = %s
                """,
                (password_hash, person_id),
            )

        self._write(_write)

    def set_person_disabled(self, person_id: str, disabled_at: str | None) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                "UPDATE people SET disabled_at = %s WHERE id = %s", (disabled_at, person_id)
            )

        self._write(_write)

    def set_person_administrator(self, person_id: str, is_administrator: bool) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                "UPDATE people SET is_administrator = %s WHERE id = %s",
                (is_administrator, person_id),
            )

        self._write(_write)

    def record_failed_sign_in(self, person_id: str, at: str) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                """
                UPDATE people SET failed_sign_ins = failed_sign_ins + 1,
                    last_failed_sign_in_at = %s
                WHERE id = %s
                """,
                (at, person_id),
            )

        self._write(_write)

    def clear_failed_sign_ins(self, person_id: str) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                """
                UPDATE people SET failed_sign_ins = 0, last_failed_sign_in_at = NULL
                WHERE id = %s AND failed_sign_ins <> 0
                """,
                (person_id,),
            )

        self._write(_write)

    # Sessions -------------------------------------------------------------

    def save_session(self, session: Session) -> Session:
        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO sessions (
                    id, person_id, token_hash, created_at, last_seen_at, expires_at, ended_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    session.id,
                    session.person_id,
                    session.token_hash,
                    session.created_at,
                    session.last_seen_at,
                    session.expires_at,
                    session.ended_at,
                ),
            )

        self._write(_write)
        return session

    def find_live_session(self, token_hash: str, now: str) -> tuple[Session, Person] | None:
        """The session a secret's hash names and its person, while both are good.

        Nothing is returned for a session that ended or expired, or whose
        person is disabled: a session has one way to be accepted.
        """

        row = self._connection.execute(
            """
            SELECT s.* FROM sessions s JOIN people p ON p.id = s.person_id
            WHERE s.token_hash = %s AND s.ended_at IS NULL AND s.expires_at > %s
              AND p.disabled_at IS NULL
            """,
            (token_hash, now),
        ).fetchone()
        if row is None:
            return None
        session = _row_to_session(row)
        person = self.get_person(session.person_id)
        return (session, person) if person is not None else None

    def touch_session(self, session_id: str, *, last_seen_at: str, expires_at: str) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                "UPDATE sessions SET last_seen_at = %s, expires_at = %s WHERE id = %s",
                (last_seen_at, expires_at, session_id),
            )

        self._write(_write)

    def end_session(self, token_hash: str, ended_at: str) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                "UPDATE sessions SET ended_at = %s WHERE token_hash = %s AND ended_at IS NULL",
                (ended_at, token_hash),
            )

        self._write(_write)

    def end_sessions_of(self, person_id: str, ended_at: str) -> int:
        """End every session of a person. Returns how many were open."""

        def _write(connection: Any) -> int:
            cursor = connection.execute(
                "UPDATE sessions SET ended_at = %s WHERE person_id = %s AND ended_at IS NULL",
                (ended_at, person_id),
            )
            return int(cursor.rowcount)

        return self._write(_write)

    # One-time password links ------------------------------------------------

    def save_password_link(self, link: PasswordLink) -> PasswordLink:
        """Insert a link, and end the person's earlier unused ones: one link works at a time."""

        def _write(connection: Any) -> None:
            connection.execute(
                "UPDATE password_links SET used_at = %s WHERE person_id = %s AND used_at IS NULL",
                (link.created_at, link.person_id),
            )
            connection.execute(
                """
                INSERT INTO password_links (
                    id, person_id, token_hash, created_by, created_at, expires_at, used_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    link.id,
                    link.person_id,
                    link.token_hash,
                    link.created_by,
                    link.created_at,
                    link.expires_at,
                    link.used_at,
                ),
            )

        self._write(_write)
        return link

    def find_usable_password_link(self, token_hash: str, now: str) -> PasswordLink | None:
        """The link a secret's hash names, while it is unused and not expired."""

        row = self._connection.execute(
            """
            SELECT * FROM password_links
            WHERE token_hash = %s AND used_at IS NULL AND expires_at > %s
            """,
            (token_hash, now),
        ).fetchone()
        return _row_to_password_link(row) if row else None

    def use_password_link(self, link_id: str, used_at: str) -> bool:
        """Mark a link used. False when it already was: a link works once."""

        def _write(connection: Any) -> bool:
            cursor = connection.execute(
                "UPDATE password_links SET used_at = %s WHERE id = %s AND used_at IS NULL",
                (used_at, link_id),
            )
            return cursor.rowcount == 1

        return self._write(_write)
