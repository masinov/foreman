"""Reading a blocked task's block record, and the kind a person is shown.

A ``blocked`` task's block is on record (``domain/blocks.py``), written by
whoever blocked it. ``block_of`` reads it; a task blocked before blocks were
recorded has none and is given one here, once, by the rules of that time
(``legacy_blocks.py``). ``blocked_kind`` maps the record to the three kinds a
person is shown (``definitions/gate_steps.BLOCKED_KINDS``).

It is here, above the definitions, because giving an old block its record
reads the task's events and the project's workflow (ADR-0032's layers).
"""

from __future__ import annotations

from collections.abc import Iterable

from ..definitions.gate_steps import BLOCKED_KINDS
from ..domain.blocks import Block
from ..domain.models import Task
from ..store import ForemanStore
from .legacy_blocks import classify_unrecorded_block


def block_of(store: ForemanStore | None, task: Task) -> Block | None:
    """A blocked task's block record (``domain/blocks.py``), or None when it is not blocked.

    A task blocked before blocks were recorded (or by an engine of the
    version before) has none: it is given one here, once, by the rules of
    that time (``legacy_blocks.py``), and the record is written so
    that it is read from then on. ``task`` carries it after the call.
    """

    if task.status != "blocked":
        return None
    if task.block is not None:
        return task.block
    if store is None:
        return None
    block = classify_unrecorded_block(store, task)
    if not store.record_task_block(task.id, block):
        # Written meanwhile: the stored record stands.
        fresh = store.get_task(task.id)
        if fresh is not None and fresh.status == "blocked" and fresh.block is not None:
            block = fresh.block
    task.block = block
    return block


def blocked_kind(task: Task, store: ForemanStore | None) -> str | None:
    """``gate``, ``question`` or ``engine`` for a blocked task, or None when it is not blocked.

    A mapping of the task's block record: a gate and a question are shown as
    themselves, every other kind as the engine's (``BLOCKED_KINDS``).
    """

    block = block_of(store, task)
    if block is None:
        return None if task.status != "blocked" else "engine"
    return block.shown_kind


def blocked_kind_counts(tasks: Iterable[Task], store: ForemanStore | None) -> dict[str, int]:
    """Count blocked tasks by kind. Keys are always present, even at zero."""

    counts = {kind: 0 for kind in BLOCKED_KINDS}
    for task in tasks:
        kind = blocked_kind(task, store)
        if kind is not None:
            counts[kind] += 1
    return counts
