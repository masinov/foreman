"""A project's owners and members, as the API and the CLI show them (ADR-0050 section 2)."""

from __future__ import annotations

from typing import Any

from ..domain.people import PROJECT_ROLES, Person, ProjectMember
from ..mutations import MutationError
from .base import Service
from .errors import InvalidRequestError


def _member_payload(member: ProjectMember, person: Person) -> dict[str, Any]:
    return {
        "person_id": person.id,
        "login": person.login,
        "name": person.name,
        "role": member.role,
        "disabled": person.is_disabled,
        "added_at": member.added_at,
        "added_by": member.added_by,
    }


class MemberService(Service):
    """Reading a project's people, and an owner's changes to them."""

    def list_members(self, project_id: str) -> dict[str, Any]:
        """A project's people, owners first, and what the reader may do with them."""

        project = self._require_project(project_id)
        role = self._role_in(project.id)
        return {
            "members": [
                _member_payload(member, person)
                for member, person in self.store.list_project_members(project.id)
            ],
            "roles": list(PROJECT_ROLES),
            "your_role": role,
            "can_manage": self.person is None or role in ("owner", "administrator"),
        }

    def add_member(self, project_id: str, *, login: str, role: str) -> dict[str, Any]:
        project = self._require_project(project_id)
        try:
            self._mutations().add_member(project, login, role)
        except MutationError as exc:
            raise InvalidRequestError(str(exc), field="login") from exc
        return self.list_members(project.id)

    def _resolve_person_id(self, person_id: str) -> str:
        person = self.store.get_person(person_id) or self.store.get_person_by_login(person_id)
        if person is None:
            raise InvalidRequestError(f"There is no person with the login {person_id!r}.")
        return person.id

    def set_role(self, project_id: str, person_id: str, *, role: str) -> dict[str, Any]:
        project = self._require_project(project_id)
        resolved = self._resolve_person_id(person_id)
        try:
            self._mutations().set_member_role(project, resolved, role)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.list_members(project.id)

    def remove_member(self, project_id: str, person_id: str) -> dict[str, Any]:
        project = self._require_project(project_id)
        resolved = self._resolve_person_id(person_id)
        try:
            self._mutations().remove_member(project, resolved)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.list_members(project.id)
