"""What a task has frozen, and what has changed of it since (ADR-0041 section 3).

A step that sets ``freeze = true`` freezes the files its own commits added or
changed. Whether a frozen file was touched is judged by its content, whenever
it is asked (``history/frozen.py``): the record keeps, for each file, the
version it was frozen at and the commit of the default branch it was frozen
beside. ``touched`` is the answer last read, with the step it was noticed at,
kept to name that step in messages.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


#: The event a person's acceptance of a change to frozen files is recorded with.
FROZEN_ACCEPTED_EVENT = "human.frozen_accepted"
#: The same, when the freezing step's own record accepted it (a planner's `accept`).
FROZEN_ACCEPTED_BY_STEP_EVENT = "engine.frozen_accepted"


def normal_path(path: str) -> str:
    """A repository path for comparing: ``./a`` and ``a`` and ``a//b`` are the same file."""

    text = str(path).strip().replace("\\", "/")
    return posixpath.normpath(text) if text else ""


@dataclass(frozen=True, slots=True)
class FrozenTouch:
    """One frozen file found changed after the freeze, and the step it was noticed after."""

    path: str
    step: str
    commit: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "step": self.step, "commit": self.commit}


@dataclass(frozen=True, slots=True)
class FrozenPin:
    """One frozen file as it was frozen."""

    #: The object name of the file's content; empty when the file did not exist (a deletion).
    blob: str
    #: The commit where the branch left the default branch when the file was frozen.
    base: str = ""
    #: The file's git mode (100644, 100755, 120000); empty in a record made before modes were kept.
    mode: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"blob": self.blob, "base": self.base, "mode": self.mode}


@dataclass(frozen=True, slots=True)
class Frozen:
    """The frozen files of a task; empty until a freezing step completes."""

    files: tuple[str, ...] = ()
    #: The branch head the files were frozen at (the latest freeze).
    commit: str = ""
    #: The step that froze them last.
    step: str = ""
    #: Frozen files whose content differs from what was frozen, as last read;
    #: ``frozen_touched`` is judged afresh from the content when a route asks.
    touched: tuple[FrozenTouch, ...] = ()
    #: Each frozen file as it was frozen (a record without one is read from ``commit``).
    pins: Mapping[str, FrozenPin] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.files)

    def frozen_again(
        self, files: Mapping[str, FrozenPin], *, commit: str, step: str
    ) -> "Frozen":
        """A freeze by ``step`` at ``commit``: ``files`` join the set at their new content.

        Only the files the step froze are let go of what was touched; a file
        another step changed that the step did not commit again stays touched.
        """

        joined = dict.fromkeys([*self.files, *files])
        pins = {**self.pins, **files}
        touched = tuple(touch for touch in self.touched if touch.path not in files)
        return Frozen(tuple(joined), commit, step, touched, pins)

    def accepted(self, files: Mapping[str, FrozenPin], *, commit: str) -> "Frozen":
        """A person accepted the current content of ``files``: it is what is frozen now."""

        pins = {**self.pins, **files}
        touched = tuple(touch for touch in self.touched if touch.path not in files)
        return Frozen(self.files, commit, self.step, touched, pins)

    def with_touched(self, touches: Iterable[FrozenTouch]) -> "Frozen":
        """The same freeze with the files now touched replacing what was listed."""

        return Frozen(self.files, self.commit, self.step, tuple(touches), self.pins)

    def merged(self, *, base: "Frozen", theirs: "Frozen") -> "Frozen":
        """This record (the engine's) joined with ``theirs`` (stored since), both changed from ``base``.

        The engine read ``base``, changed it to this one (a freeze, a judgment
        of what is touched) while a person changed the stored record to
        ``theirs`` (an acceptance, which pins files anew). Neither is written
        over: the files a person pinned anew keep the person's pin and are not
        touched, every other pin is the engine's, the files are both sets, and
        a file either side found touched stays touched (it is judged by its
        content again whenever a route or the merge asks).
        """

        if theirs.as_dict() == base.as_dict():
            return self
        if self.as_dict() == base.as_dict():
            return theirs
        accepted = {
            path
            for path in {*theirs.pins, *base.pins}
            if theirs.pins.get(path) != base.pins.get(path)
        }
        pins = {
            **theirs.pins,
            **{path: pin for path, pin in self.pins.items() if path not in accepted},
        }
        touched: dict[str, FrozenTouch] = {}
        for touch in (*self.touched, *theirs.touched):
            if touch.path not in accepted:
                touched.setdefault(touch.path, touch)
        return Frozen(
            files=tuple(dict.fromkeys([*self.files, *theirs.files])),
            commit=self.commit if self.commit != base.commit else theirs.commit,
            step=self.step if self.step != base.step else theirs.step,
            touched=tuple(touched.values()),
            pins=pins,
        )

    def pin_of(self, path: str) -> FrozenPin | None:
        return self.pins.get(path)

    def as_dict(self) -> dict[str, Any]:
        return {
            "files": list(self.files),
            "commit": self.commit,
            "step": self.step,
            "touched": [touch.as_dict() for touch in self.touched],
            "pins": {path: pin.as_dict() for path, pin in self.pins.items()},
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
        raw_pins = data.get("pins")
        pins = {
            str(path): FrozenPin(str(pin.get("blob") or ""), str(pin.get("base") or ""), str(pin.get("mode") or ""))
            for path, pin in (raw_pins.items() if isinstance(raw_pins, Mapping) else ())
            if isinstance(pin, Mapping)
        }
        return cls(
            files=tuple(str(path) for path in files if isinstance(path, str)),
            commit=str(data.get("commit") or ""),
            step=str(data.get("step") or ""),
            touched=touched,
            pins=pins,
        )


def touched_text(touched: Iterable[FrozenTouch]) -> str:
    """The files and the steps that changed them, as a refusal says them."""

    by_step: dict[str, list[str]] = {}
    for touch in touched:
        by_step.setdefault(touch.step, []).append(touch.path)
    return "; ".join(
        f"{', '.join(paths)} (noticed after step {step!r})" if step else f"{', '.join(paths)} (changed after the freeze)"
        for step, paths in by_step.items()
    )
