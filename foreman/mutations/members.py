"""A project's people: its owners and members (ADR-0050 section 2).

An owner or an administrator adds a person, changes what they are and removes
them. A project keeps at least one owner who can sign in: the last one is
neither made a member nor removed.
"""

from __future__ import annotations

from ..domain.actors import person_actor
from ..domain.models import Project
from ..domain.people import PeopleError, Person, ProjectMember, clean_project_role
from .base import MutationBase, MutationError
from .mandates import end_mandates_without_right


class MemberMutations(MutationBase):
    """Adding a person to a project, changing their role, removing them."""

    def _added_by(self) -> str:
        return person_actor(self.person.id) if self.person is not None else (self.actor or "")

    def _person_by_login(self, login: str) -> Person:
        person = self.store.get_person_by_login((login or "").strip())
        if person is None:
            raise MutationError(f"There is no person with the login {login!r}.")
        return person

    def _refuse_last_owner(self, project: Project, member: ProjectMember, person: Person) -> None:
        if (
            member.is_owner
            and not person.is_disabled
            and self.store.count_project_owners(project.id) <= 1
        ):
            raise MutationError(
                f"{person.login} is the only owner of {project.name}. Make another person an owner first."
            )

    def add_member(self, project: Project, login: str, role: str = "member") -> ProjectMember:
        """Put a person in a project as its owner or its member."""

        try:
            cleaned_role = clean_project_role(role)
        except PeopleError as exc:
            raise MutationError(str(exc)) from exc
        with self._one_transaction():
            person = self._person_by_login(login)
            if person.is_disabled:
                raise MutationError(f"{person.login} is disabled.")
            if self.store.get_project_member(project.id, person.id) is not None:
                raise MutationError(f"{person.login} is already in {project.name}.")
            return self.store.set_project_member(
                ProjectMember(
                    project_id=project.id,
                    person_id=person.id,
                    role=cleaned_role,
                    added_by=self._added_by(),
                    added_at=self._now().isoformat(),
                )
            )

    def set_member_role(self, project: Project, person_id: str, role: str) -> ProjectMember:
        """Make a project's member an owner, or an owner a member."""

        try:
            cleaned_role = clean_project_role(role)
        except PeopleError as exc:
            raise MutationError(str(exc)) from exc
        with self._one_transaction():
            member = self.store.get_project_member(project.id, person_id)
            person = self.store.get_person(person_id)
            if member is None or person is None:
                raise MutationError(f"That person is not in {project.name}.")
            if member.role == cleaned_role:
                return member
            if cleaned_role != "owner":
                self._refuse_last_owner(project, member, person)
            member.role = cleaned_role
            changed = self.store.set_project_member(member)
            # The manager they put in charge has no more rights than they have.
            end_mandates_without_right(self.store, person_id, now=self._now())
            return changed

    def remove_member(self, project: Project, person_id: str) -> None:
        """Take a person out of a project."""

        with self._one_transaction():
            member = self.store.get_project_member(project.id, person_id)
            person = self.store.get_person(person_id)
            if member is None or person is None:
                raise MutationError(f"That person is not in {project.name}.")
            self._refuse_last_owner(project, member, person)
            self.store.remove_project_member(project.id, person_id)
            end_mandates_without_right(self.store, person_id, now=self._now())
            if not person.is_administrator:
                # Their tasks are left with nobody named: the owners
                # (ADR-0050 section 6).
                self.store.release_tasks_of(person_id, project.id)
                self.store.release_api_tokens_of(person_id, project.id)
