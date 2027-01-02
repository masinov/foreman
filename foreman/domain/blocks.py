"""A task's block, on record: its kind, its step, and what carrying on needs (ADR-0053 decision 6).

Whoever blocks a task, the engine or a person, writes the block on the task
(``tasks.block_json``) at the moment it blocks it. Every reader takes the
kind from here: the three kinds a person is shown (``gate``, ``question``,
``engine``) are a mapping of it, and Unblock does what the kind says. Nothing
reads the reason's words or the task's events to learn it: ``blocked_reason``
is the sentence a person reads, and events are pruned with old runs.

A task blocked before blocks were recorded (or by an engine of an older
version still running on the migrated database) has no record: it is given
one once, by the rules of that time, on its first read
(``history/legacy_blocks.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

#: Every way a task is blocked, and what each one is.
BLOCK_KINDS: dict[str, str] = {
    "gate": "Waits at a human gate for a person's decision (approve or deny).",
    "question": "Waits for a person's answer to its agent's question.",
    "step_cap": "A step reached its own cap (max_visits); Unblock runs it once more.",
    "step_lost": "A step ended for a reason that was not its work (a lost worker, tests that could "
    "not run, a merge its trees refused); Unblock runs it again.",
    "step_timed_out": "The time limit stopped a step that changed nothing; Unblock runs it again.",
    "project_limit": "A project limit (visits, cost, time) was reached; Unblock carries on at the step.",
    "models_exhausted": "No model of the step's role is left; Unblock carries on at the step.",
    "write_scope": "A step wrote outside its role's scope; Unblock accepts what it wrote and starts over.",
    "route_unreadable": "The route after a finished step could not be chosen; Unblock chooses it again.",
    "step_start": "The checks of a cut-off step's range found something, or could not run.",
    "person": "A person blocked the task.",
    "engine_error": "The engine hit an error while working on the task.",
    "branch": "The task's branch or worktree is wrong, or its commits reached the default branch early.",
    "plan_refused": "The planner's plan was refused.",
    "asks_exceeded": "A step asked too many questions in a row.",
    "resource_refused": "A resource the step needs could not be given.",
    "no_route": "A step ended with an outcome its workflow has no route for (a built-in's refusal included).",
    "agent_blocker": "The step's agent reported a blocker.",
    "unrecorded": "Blocked before blocks were recorded, for none of the reasons above that the rules "
    "of the time could tell; Unblock starts the workflow over.",
}

#: What a block holds (ADR-0053 decision 6): ``task``, the default, holds the
#: task, the tasks that depend on it and those that conflict with it; ``project``
#: holds the project's queue, so that nothing new starts until it ends.
BLOCK_SCOPES: tuple[str, ...] = ("task", "project")

#: The kinds whose cause the engine can tell is not the task's own, which it
#: blocks with the project's scope: a resource a workflow step needs that the
#: project can no longer have stops every task that reaches the step.
PROJECT_SCOPED_KINDS: frozenset[str] = frozenset({"resource_refused"})

#: Who set a scope the engine chose (``Block.scope_set_by``).
ENGINE_SCOPE_SETTER = "foreman"

#: The kinds a person is shown, as the API and the counts name them.
SHOWN_KINDS: tuple[str, ...] = ("gate", "question", "engine")

#: Kinds after which Unblock carries on at the step the record names.
RESUMING_KINDS: frozenset[str] = frozenset(
    {"step_cap", "step_lost", "step_timed_out", "project_limit", "models_exhausted"}
)

#: Kinds that stand for a check that failed. Lifting one passes the check over:
#: it accepts what was found, or the next step takes it for where it starts from.
FAILED_CHECK_KINDS: frozenset[str] = frozenset({"write_scope", "branch", "step_start"})


class BlockError(ValueError):
    """A block record that does not hold."""


@dataclass(frozen=True, slots=True)
class Block:
    """Why a task is blocked and what carrying on needs.

    ``step`` is the step the block concerns (where the task is parked, or the
    step that was running); ``resume_at`` the step Unblock carries on at, or
    ``None`` when it starts the workflow over (and for a gate or a question,
    which Unblock does not lift). ``route`` is, for a route that could not be
    read, the trigger it is chosen again on and the text the finished step
    carried. ``write_scope`` is a write outside the role's scope the block
    found (its own, or one the checks of a cut-off step found), which Unblock
    accepts. ``range_unchecked`` says the checks of a cut-off step's range
    could not run: an Unblock that still cannot run them accepts the range
    unchecked.

    ``scope`` is what the block holds (``BLOCK_SCOPES``); ``scope_set_by``
    and ``scope_set_at`` say who set a scope other than the default, and
    when: an agent's question (``agent:<role>``), the engine
    (``ENGINE_SCOPE_SETTER``) or a person (their name). A block of the
    default scope that nobody set has neither.
    """

    kind: str
    step: str | None = None
    resume_at: str | None = None
    route: Mapping[str, Any] | None = None
    write_scope: Mapping[str, Any] | None = None
    range_unchecked: bool = False
    scope: str = "task"
    scope_set_by: str | None = None
    scope_set_at: str | None = None
    #: Why the old rules gave it this kind, for a block classified on its first read.
    classified_from: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.kind not in BLOCK_KINDS:
            raise BlockError(f"Unknown block kind {self.kind!r}; one of: {', '.join(BLOCK_KINDS)}.")
        if self.route is not None and not self.route.get("trigger"):
            raise BlockError("A route block names the trigger its route is chosen on.")
        if self.scope not in BLOCK_SCOPES:
            raise BlockError(f"Unknown block scope {self.scope!r}; one of: {', '.join(BLOCK_SCOPES)}.")

    @property
    def holds_the_project(self) -> bool:
        """True when the block holds the project's queue: nothing new starts."""

        return self.scope == "project"

    def with_scope(self, scope: str, *, by: str, at: str) -> "Block":
        """This block with ``scope``, set by ``by`` at ``at``."""

        return replace(self, scope=scope, scope_set_by=by, scope_set_at=at)

    @property
    def shown_kind(self) -> str:
        """``gate``, ``question`` or ``engine``: the kind a person is shown."""

        return self.kind if self.kind in ("gate", "question") else "engine"

    @property
    def stands_for_a_failed_check(self) -> bool:
        """True when lifting this block passes over a check: its own kind's, or one added to it."""

        return self.kind in FAILED_CHECK_KINDS or self.write_scope is not None or self.range_unchecked

    def with_account(self, *, unchecked: bool, violation: Mapping[str, Any] | None) -> "Block":
        """This block with what the checks of a cut-off step's range found added to it."""

        return replace(
            self,
            range_unchecked=self.range_unchecked or unchecked,
            write_scope=self.write_scope if violation is None else write_scope_of(violation),
        )

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "step": self.step, "resume_at": self.resume_at}
        if self.route is not None:
            data["route"] = dict(self.route)
        if self.write_scope is not None:
            data["write_scope"] = dict(self.write_scope)
        if self.range_unchecked:
            data["range_unchecked"] = True
        data["scope"] = self.scope
        if self.scope_set_by is not None:
            data["scope_set_by"] = self.scope_set_by
        if self.scope_set_at is not None:
            data["scope_set_at"] = self.scope_set_at
        if self.classified_from is not None:
            data["classified_from"] = self.classified_from
        return data

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "Block":
        route = data.get("route")
        scope = data.get("write_scope")
        return cls(
            kind=str(data.get("kind") or ""),
            step=_text(data.get("step")),
            resume_at=_text(data.get("resume_at")),
            route=dict(route) if isinstance(route, Mapping) else None,
            write_scope=dict(scope) if isinstance(scope, Mapping) else None,
            range_unchecked=bool(data.get("range_unchecked")),
            # A block recorded before scopes were (FOR-268) holds its task.
            scope=_text(data.get("scope")) or "task",
            scope_set_by=_text(data.get("scope_set_by")),
            scope_set_at=_text(data.get("scope_set_at")),
            classified_from=_text(data.get("classified_from")),
        )


#: What a write outside a role's scope keeps on record, for Unblock to accept.
WRITE_SCOPE_KEYS: tuple[str, ...] = ("step", "role", "kind", "from_sha", "to_sha", "paths", "path_count")


def write_scope_of(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a write-scope violation's payload its block keeps."""

    return {key: payload.get(key) for key in WRITE_SCOPE_KEYS}


def _text(value: object) -> str | None:
    return str(value) if value not in (None, "") else None


def resuming(kind: str, step: str | None) -> Block:
    """A block after which Unblock carries on at ``step``."""

    return Block(kind=kind, step=step, resume_at=step)


__all__ = [
    "BLOCK_KINDS",
    "BLOCK_SCOPES",
    "ENGINE_SCOPE_SETTER",
    "FAILED_CHECK_KINDS",
    "PROJECT_SCOPED_KINDS",
    "Block",
    "BlockError",
    "RESUMING_KINDS",
    "SHOWN_KINDS",
    "WRITE_SCOPE_KEYS",
    "resuming",
    "write_scope_of",
]
