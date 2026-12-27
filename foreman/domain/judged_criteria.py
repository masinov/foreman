"""Which acceptance criteria a review judged, and whether the task still has them (ADR approval-of-criteria).

A review judges the criteria its step was given when it started. Its verdict
records them (``review.verdict``'s ``criteria``, :func:`judged_criteria`): a
digest, which the merge compares with the task's criteria as they are then
(:func:`criteria_changed`), and the text, so the next review can be shown what
changed (:func:`changes_text`). A verdict recorded before this names none, and
is taken as it was: its approval is of the commit alone.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any

from .given import digest


def _lines(text: str | None) -> list[str]:
    """The criteria's lines as they are compared: without blank lines and trailing white space."""

    return [line.rstrip() for line in (text or "").strip().splitlines() if line.strip()]


def criteria_digest(text: str | None) -> str:
    """The digest the criteria are compared by: a blank line or trailing white space changes nothing."""

    return digest("\n".join(_lines(text)))


def judged_criteria(text: str | None) -> dict[str, str]:
    """What a verdict records of the criteria its review was given: their digest and their text."""

    return {"digest": criteria_digest(text), "text": text or ""}


def _recorded(verdict: Any) -> Mapping[str, Any] | None:
    criteria = verdict.get("criteria") if isinstance(verdict, Mapping) else None
    return criteria if isinstance(criteria, Mapping) and criteria.get("digest") else None


def criteria_changed(verdict: Any, now: str | None) -> bool:
    """Whether a ``review.verdict``'s value names other criteria than ``now``; false when it names none."""

    recorded = _recorded(verdict)
    return recorded is not None and recorded["digest"] != criteria_digest(now)


def changes_text(verdict: Any, now: str | None) -> str:
    """The criteria line by line, those the verdict judged against ``now``: ``-`` before, ``+`` now."""

    recorded = _recorded(verdict)
    before, after = _lines(str((recorded or {}).get("text") or "")), _lines(now)
    shown: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag == "equal":
            shown += [f"  {line}" for line in before[i1:i2]]
        else:
            shown += [f"- {line}" for line in before[i1:i2]]
            shown += [f"+ {line}" for line in after[j1:j2]]
    return "\n".join(shown)


__all__ = ["changes_text", "criteria_changed", "criteria_digest", "judged_criteria"]
