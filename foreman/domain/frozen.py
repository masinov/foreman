"""What a task has frozen, and what has changed of it since (ADR-0041 section 3).

A step that sets ``freeze = true`` freezes the files its own commits added or
changed. Later steps may not change them without ``frozen_touched`` becoming
true. The record is kept on the task: the files, the commit they were frozen
at and the step that froze them, and each frozen file a later step changed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class FrozenTouch:
    """One frozen file a step's own commits changed after the freeze."""

    path: str
    step: str
    commit: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "step": self.step, "commit": self.commit}


@dataclass(frozen=True, slots=True)
class Frozen:
    """The frozen files of a task; empty until a freezing step completes."""

    files: tuple[str, ...] = ()
    #: The branch head the files were frozen at (the latest freeze).
    commit: str = ""
    #: The step that froze them last.
    step: str = ""
    #: Frozen files changed since the latest freeze; ``frozen_touched`` holds when any.
    touched: tuple[FrozenTouch, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.files)

    def frozen_again(self, files: Iterable[str], *, commit: str, step: str) -> "Frozen":
        """A freeze by ``step`` at ``commit``: its files join the set, what was touched is let go.

        The step that froze is the one that may change them, so the earlier
        changes to the frozen files are before this freeze.
        """

        joined = dict.fromkeys([*self.files, *files])
        return Frozen(files=tuple(joined), commit=commit, step=step)

    def touched_by(self, touches: Iterable[FrozenTouch]) -> "Frozen":
        """The same freeze with ``touches`` added (a file each step changed is listed once per step)."""

        have = {(touch.path, touch.step) for touch in self.touched}
        added = [t for t in touches if (t.path, t.step) not in have]
        return Frozen(self.files, self.commit, self.step, (*self.touched, *added))

    def as_dict(self) -> dict[str, Any]:
        return {
            "files": list(self.files),
            "commit": self.commit,
            "step": self.step,
            "touched": [touch.as_dict() for touch in self.touched],
        }

    @classmethod
    def from_mapping(cls, data: object) -> "Frozen":
        """Read a stored record; anything unreadable is an empty freeze."""

        if not isinstance(data, Mapping):
            return cls()
        files = data.get("files")
        if not isinstance(files, list):
            return cls()
        touched = tuple(
            FrozenTouch(str(item.get("path", "")), str(item.get("step", "")), str(item.get("commit", "")))
            for item in data.get("touched") or []
            if isinstance(item, Mapping) and item.get("path")
        )
        return cls(
            files=tuple(str(path) for path in files if isinstance(path, str)),
            commit=str(data.get("commit") or ""),
            step=str(data.get("step") or ""),
            touched=touched,
        )


def touched_text(touched: Iterable[FrozenTouch]) -> str:
    """The files and the steps that changed them, as a refusal says them."""

    by_step: dict[str, list[str]] = {}
    for touch in touched:
        by_step.setdefault(touch.step, []).append(touch.path)
    return "; ".join(f"{', '.join(paths)} (changed by step {step!r})" for step, paths in by_step.items())
