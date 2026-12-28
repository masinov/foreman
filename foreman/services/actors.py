"""Showing who acted by name (ADR-0050 section 4).

Records name a person or a token by id (``person:<id>``, ``token:<id>``), so
a login or a token's name can change without rewriting history. What a
surface shows is the login, or ``api:<token name>``: ``show_actors`` rewrites
them in a payload on its way out, in one place, for the API and the CLI. An
id nobody has (a person of another database, a removed token) stays as
written.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from ..domain.actors import NAMED_BY_ID
from ..mutations import THE_FILER
from ..store import ForemanStore
from .errors import InvalidRequestError


class ActorNames:
    """The names of the actors a payload mentions, read when the first one is met."""

    def __init__(self, store: ForemanStore) -> None:
        self._store = store
        self._people: dict[str, str] | None = None
        self._tokens: dict[str, str | None] = {}

    def show(self, actor: str) -> str:
        """``actor`` as a person reads it."""

        match = NAMED_BY_ID.match(actor)
        if match is None:
            return actor
        kind, ident = match.groups()
        if kind == "person":
            if self._people is None:
                self._people = {person.id: person.login for person in self._store.list_people()}
            return self._people.get(ident, actor)
        if ident not in self._tokens:
            token = self._store.get_api_token(ident)
            self._tokens[ident] = token.name if token is not None else None
        name = self._tokens[ident]
        return f"api:{name}" if name else actor


def _shown(value: Any, names: ActorNames) -> Any:
    if isinstance(value, str):
        # Cheap for every other string: an actor starts with one of two words.
        if value.startswith(("person:", "token:")):
            return names.show(value)
        return value
    if isinstance(value, BaseModel):
        return _shown(value.model_dump(), names)
    if isinstance(value, dict):
        return {key: _shown(item, names) for key, item in value.items()}
    if isinstance(value, list):
        return [_shown(item, names) for item in value]
    if isinstance(value, tuple):
        return tuple(_shown(item, names) for item in value)
    return value


def show_actors(store: ForemanStore, payload: Any) -> Any:
    """Return ``payload`` with every actor named by id shown by name."""

    return _shown(payload, ActorNames(store))


class PeopleShown:
    """A person as a payload names them, by id; the people are read once."""

    def __init__(self, store: ForemanStore) -> None:
        self._store = store
        self._people: dict[str, dict[str, Any]] | None = None

    def of(self, person_id: str | None) -> dict[str, Any] | None:
        """``{id, login, name}`` of a task's responsible person, or nothing: the owners."""

        if not person_id:
            return None
        if self._people is None:
            self._people = {
                person.id: {"id": person.id, "login": person.login, "name": person.name}
                for person in self._store.list_people()
            }
        return self._people.get(person_id)


def named_person(store: ForemanStore, named: object) -> object:
    """The id of the person a request names as responsible, by id or login.

    ``THE_FILER`` (nothing was said) and ``None`` (nobody) pass through.
    """

    if named is THE_FILER or named is None:
        return named
    text = str(named).strip()
    if not text:
        return None
    person = store.get_person(text) or store.get_person_by_login(text)
    if person is None:
        raise InvalidRequestError(f"There is no person {text!r}.", field="responsible")
    return person.id
