"""People, their sessions and one-time password links (ADR-0050)."""

from __future__ import annotations

from typing import Any

from ..domain.people import (
    DeviceCode,
    PasswordLink,
    Person,
    PersonalToken,
    ProjectMember,
    Session,
)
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


def _row_to_member(row: Row) -> ProjectMember:
    return ProjectMember(
        project_id=row["project_id"],
        person_id=row["person_id"],
        role=row["role"],
        added_by=row["added_by"],
        added_at=row["added_at"],
    )


def _row_to_token(row: Row) -> PersonalToken:
    return PersonalToken(
        id=row["id"],
        person_id=row["person_id"],
        name=row["name"],
        kind=row["kind"],
        token_hash=row["token_hash"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


def _row_to_device_code(row: Row) -> DeviceCode:
    return DeviceCode(
        id=row["id"],
        device_code_hash=row["device_code_hash"],
        user_code=row["user_code"],
        client_name=row["client_name"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        approved_by=row["approved_by"],
        decided_at=row["decided_at"],
        denied=bool(row["denied"]),
        consumed_at=row["consumed_at"],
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

    # A project's owners and members ---------------------------------------

    def set_project_member(self, member: ProjectMember) -> ProjectMember:
        """Put a person in a project, or change the role they have in it."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO project_members (project_id, person_id, role, added_by, added_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (project_id, person_id) DO UPDATE SET role = EXCLUDED.role
                """,
                (member.project_id, member.person_id, member.role, member.added_by, member.added_at),
            )

        self._write(_write)
        return member

    def remove_project_member(self, project_id: str, person_id: str) -> bool:
        """Take a person out of a project. False when they were not in it."""

        def _write(connection: Any) -> bool:
            cursor = connection.execute(
                "DELETE FROM project_members WHERE project_id = %s AND person_id = %s",
                (project_id, person_id),
            )
            return cursor.rowcount == 1

        return self._write(_write)

    def get_project_member(self, project_id: str, person_id: str) -> ProjectMember | None:
        row = self._connection.execute(
            "SELECT * FROM project_members WHERE project_id = %s AND person_id = %s",
            (project_id, person_id),
        ).fetchone()
        return _row_to_member(row) if row else None

    def list_project_members(self, project_id: str) -> list[tuple[ProjectMember, Person]]:
        """A project's people: owners first, then by login."""

        rows = self._connection.execute(
            """
            SELECT m.* FROM project_members m JOIN people p ON p.id = m.person_id
            WHERE m.project_id = %s
            ORDER BY (m.role <> 'owner'), lower(p.login)
            """,
            (project_id,),
        ).fetchall()
        members = [_row_to_member(row) for row in rows]
        people = {person.id: person for person in self.list_people()}
        return [(member, people[member.person_id]) for member in members]

    def project_roles_of(self, person_id: str) -> dict[str, str]:
        """The role a person has in each project they are in, by project id."""

        rows = self._connection.execute(
            "SELECT project_id, role FROM project_members WHERE person_id = %s", (person_id,)
        ).fetchall()
        return {row["project_id"]: row["role"] for row in rows}

    def count_project_owners(self, project_id: str) -> int:
        """How many owners of a project can sign in: a project always has one."""

        row = self._connection.execute(
            """
            SELECT COUNT(*) AS n FROM project_members m JOIN people p ON p.id = m.person_id
            WHERE m.project_id = %s AND m.role = 'owner' AND p.disabled_at IS NULL
            """,
            (project_id,),
        ).fetchone()
        return int(row["n"])

    def list_projects_without_owner(self) -> list[str]:
        """The ids of the projects nobody owns."""

        rows = self._connection.execute(
            """
            SELECT id FROM projects
            WHERE NOT EXISTS (
                SELECT 1 FROM project_members m
                WHERE m.project_id = projects.id AND m.role = 'owner'
            )
            ORDER BY id
            """
        ).fetchall()
        return [row["id"] for row in rows]

    def first_active_administrator(self) -> Person | None:
        """The administrator who can sign in and was added first."""

        row = self._connection.execute(
            """
            SELECT * FROM people WHERE is_administrator AND disabled_at IS NULL
            ORDER BY created_at, id LIMIT 1
            """
        ).fetchone()
        return _row_to_person(row) if row else None

    def projects_only_owned_by(self, person_id: str) -> list[str]:
        """The names of the projects whose one owner who can sign in is this person."""

        rows = self._connection.execute(
            """
            SELECT pr.name FROM project_members m JOIN projects pr ON pr.id = m.project_id
            WHERE m.person_id = %s AND m.role = 'owner'
              AND NOT EXISTS (
                SELECT 1 FROM project_members o JOIN people p ON p.id = o.person_id
                WHERE o.project_id = m.project_id AND o.role = 'owner'
                  AND o.person_id <> m.person_id AND p.disabled_at IS NULL
              )
            ORDER BY pr.name
            """,
            (person_id,),
        ).fetchall()
        return [row["name"] for row in rows]

    # A person's tokens --------------------------------------------------------

    def save_personal_token(self, token: PersonalToken) -> PersonalToken:
        def _write(connection: Any) -> None:
            connection.execute(
                """
                INSERT INTO personal_tokens (
                    id, person_id, name, kind, token_hash, created_at, expires_at,
                    last_used_at, revoked_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    token.id,
                    token.person_id,
                    token.name,
                    token.kind,
                    token.token_hash,
                    token.created_at,
                    token.expires_at,
                    token.last_used_at,
                    token.revoked_at,
                ),
            )

        self._write(_write)
        return token

    def get_personal_token(self, token_id: str) -> PersonalToken | None:
        row = self._connection.execute(
            "SELECT * FROM personal_tokens WHERE id = %s", (token_id,)
        ).fetchone()
        return _row_to_token(row) if row else None

    def list_personal_tokens(self, person_id: str) -> list[PersonalToken]:
        """A person's tokens, newest first, revoked and expired ones included."""

        rows = self._connection.execute(
            "SELECT * FROM personal_tokens WHERE person_id = %s ORDER BY created_at DESC, id",
            (person_id,),
        ).fetchall()
        return [_row_to_token(row) for row in rows]

    def find_live_personal_token(
        self, token_hash: str, now: str
    ) -> tuple[PersonalToken, Person] | None:
        """The token a secret's hash names and its person, while both are good."""

        row = self._connection.execute(
            """
            SELECT t.* FROM personal_tokens t JOIN people p ON p.id = t.person_id
            WHERE t.token_hash = %s AND t.revoked_at IS NULL AND t.expires_at > %s
              AND p.disabled_at IS NULL
            """,
            (token_hash, now),
        ).fetchone()
        if row is None:
            return None
        token = _row_to_token(row)
        person = self.get_person(token.person_id)
        return (token, person) if person is not None else None

    def touch_personal_token(
        self, token_id: str, *, last_used_at: str, expires_at: str | None = None
    ) -> None:
        """Record a token's use; ``expires_at`` moves a sliding one forward."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                UPDATE personal_tokens SET last_used_at = %s,
                    expires_at = COALESCE(%s, expires_at)
                WHERE id = %s
                """,
                (last_used_at, expires_at, token_id),
            )

        self._write(_write)

    def revoke_personal_token(self, token_id: str, revoked_at: str) -> None:
        def _write(connection: Any) -> None:
            connection.execute(
                "UPDATE personal_tokens SET revoked_at = %s WHERE id = %s AND revoked_at IS NULL",
                (revoked_at, token_id),
            )

        self._write(_write)

    def revoke_personal_tokens_of(
        self, person_id: str, revoked_at: str, *, kind: str | None = None
    ) -> None:
        """Revoke a person's tokens: all of them, or those of one kind."""

        def _write(connection: Any) -> None:
            connection.execute(
                """
                UPDATE personal_tokens SET revoked_at = %s
                WHERE person_id = %s AND revoked_at IS NULL
                  AND (%s::text IS NULL OR kind = %s)
                """,
                (revoked_at, person_id, kind, kind),
            )

        self._write(_write)

    # Device codes -------------------------------------------------------------

    def save_device_code(self, code: DeviceCode) -> DeviceCode:
        """Insert a device code, and drop the ones that expired."""

        def _write(connection: Any) -> None:
            connection.execute("DELETE FROM device_codes WHERE expires_at <= %s", (code.created_at,))
            connection.execute(
                """
                INSERT INTO device_codes (
                    id, device_code_hash, user_code, client_name, created_at, expires_at,
                    approved_by, decided_at, denied, consumed_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    code.id,
                    code.device_code_hash,
                    code.user_code,
                    code.client_name,
                    code.created_at,
                    code.expires_at,
                    code.approved_by,
                    code.decided_at,
                    code.denied,
                    code.consumed_at,
                ),
            )

        self._write(_write)
        return code

    def count_pending_device_codes(self, now: str) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) AS n FROM device_codes WHERE expires_at > %s AND decided_at IS NULL",
            (now,),
        ).fetchone()
        return int(row["n"])

    def find_device_code(
        self, *, user_code: str | None = None, device_code_hash: str | None = None
    ) -> DeviceCode | None:
        """A device code by what the person types or by what the command line holds."""

        if user_code is not None:
            row = self._connection.execute(
                "SELECT * FROM device_codes WHERE user_code = %s", (user_code,)
            ).fetchone()
        else:
            row = self._connection.execute(
                "SELECT * FROM device_codes WHERE device_code_hash = %s", (device_code_hash,)
            ).fetchone()
        return _row_to_device_code(row) if row else None

    def decide_device_code(
        self, code_id: str, *, approved_by: str | None, denied: bool, decided_at: str
    ) -> bool:
        """Record a person's answer. False when the code was already answered."""

        def _write(connection: Any) -> bool:
            cursor = connection.execute(
                """
                UPDATE device_codes SET approved_by = %s, denied = %s, decided_at = %s
                WHERE id = %s AND decided_at IS NULL
                """,
                (approved_by, denied, decided_at, code_id),
            )
            return cursor.rowcount == 1

        return self._write(_write)

    def consume_device_code(self, code_id: str, consumed_at: str) -> bool:
        """Mark an approved code exchanged. False when it already was: it gives one token."""

        def _write(connection: Any) -> bool:
            cursor = connection.execute(
                "UPDATE device_codes SET consumed_at = %s WHERE id = %s AND consumed_at IS NULL",
                (consumed_at, code_id),
            )
            return cursor.rowcount == 1

        return self._write(_write)
