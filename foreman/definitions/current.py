"""The roles and workflows an engine runs with, replaced whole (FOR-F61).

An engine loads each project's definitions when that project's work starts
(ADR-0024), and the parts of the engine built once (the workflow runner, the
signal handler, the evidence builder) must see them without being rebuilt.
They hold a view (:class:`DefinitionsView`) that reads the engine's current
definitions; a reload builds the new dictionaries apart and puts them in with
one assignment. A dictionary once put in is never changed, so a reader in
another thread (ADR-0051: several tasks at once) sees the old definitions or
the new ones, never an empty or half-filled one.

A place that runs one task beside others takes a
:meth:`EngineDefinitions.snapshot`, the roles and the workflows of one moment,
into an engine of its own, and reloads there between its task's steps.
"""

from __future__ import annotations

import threading
from collections.abc import ItemsView, Iterator, KeysView, Mapping, ValuesView
from typing import Generic, TypeVar

from .roles import RoleDefinition
from .workflows import WorkflowDefinition

V = TypeVar("V")

_Pair = tuple[dict[str, RoleDefinition], dict[str, WorkflowDefinition]]


class EngineDefinitions:
    """The roles and workflows of one engine, swapped as a pair."""

    def __init__(
        self,
        roles: Mapping[str, RoleDefinition],
        workflows: Mapping[str, WorkflowDefinition],
    ) -> None:
        self._pair: _Pair = (dict(roles), dict(workflows))
        #: Writers only: a reader takes ``_pair`` in one read and needs no lock.
        self._lock = threading.Lock()
        self.roles: DefinitionsView[RoleDefinition] = DefinitionsView(self, 0)
        self.workflows: DefinitionsView[WorkflowDefinition] = DefinitionsView(self, 1)

    def replace(
        self,
        roles: Mapping[str, RoleDefinition],
        workflows: Mapping[str, WorkflowDefinition],
    ) -> None:
        """Run with these definitions from now on: built apart, put in at once."""

        pair: _Pair = (dict(roles), dict(workflows))
        with self._lock:
            self._pair = pair

    def snapshot(self) -> tuple[dict[str, RoleDefinition], dict[str, WorkflowDefinition]]:
        """The roles and the workflows of this moment, copies a reload does not reach."""

        roles, workflows = self._pair
        return dict(roles), dict(workflows)

    def _current(self, index: int) -> dict:
        return self._pair[index]

    def _set(self, index: int, key: str, value: object) -> None:
        # Copy, change, put in: the dictionary a reader may hold stays as it was.
        with self._lock:
            pair = list(self._pair)
            changed = dict(pair[index])
            changed[key] = value
            pair[index] = changed
            self._pair = (pair[0], pair[1])


class DefinitionsView(Mapping[str, V], Generic[V]):
    """The engine's current roles (or workflows): each read takes them in one read.

    Iterating, ``items()``, ``keys()`` and ``values()`` go over the dictionary
    in force when they were called, which a reload never changes.
    """

    __slots__ = ("_owner", "_index")

    def __init__(self, owner: EngineDefinitions, index: int) -> None:
        self._owner = owner
        self._index = index

    def current(self) -> dict[str, V]:
        """The dictionary in force now. Never change it: it is shared."""

        return self._owner._current(self._index)

    def __getitem__(self, key: str) -> V:
        return self.current()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.current())

    def __len__(self) -> int:
        return len(self.current())

    def __contains__(self, key: object) -> bool:
        return key in self.current()

    def get(self, key: str, default=None):  # type: ignore[override]
        return self.current().get(key, default)

    def keys(self) -> KeysView[str]:
        return self.current().keys()

    def items(self) -> ItemsView[str, V]:
        return self.current().items()

    def values(self) -> ValuesView[V]:
        return self.current().values()

    def __setitem__(self, key: str, value: V) -> None:
        """Put one definition in (an embedding's or a test's change), copy on write."""

        self._owner._set(self._index, key, value)

    def __repr__(self) -> str:
        return f"DefinitionsView({self.current()!r})"
