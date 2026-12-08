"""What a step was given: the named parts of its prompt, each with its digest (ADR-0053 decision 3).

The engine assembles an agent step's prompt from named parts: the role's
template, the task, its criteria, the sprint, the project's status, the
repository's instructions, the feedback carried from the step before, the
developer's report, the evidence, the notes and answers a person gave, and
so on. :class:`AssembledPrompt` is that text with its parts in the order the
prompt reads them. When the prompt is handed to the backend, or queued for a
worker, the engine writes one fact of the step, ``step.given``
(:func:`given_value`): for each part its name, the SHA-256 of its text and
its size in bytes, and the records it came from where there are any (a
document the task rests on, at its commit; the run whose words it carries;
a person's note or answer); and the files the engine wrote for the step to
read, with theirs. The run keeps the text, as before; the fact is kept when
the run is pruned. Two steps given the same part have the same digest for it.

A part's text is what the prompt carries for it: a placeholder's value as
the template puts it, or a section added after the template (its text
without the blank lines that separate it). The template itself is a part
(``template``), so a role whose words changed can be told from the fact.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The name of the fact (``domain/facts.py``).
STEP_GIVEN = "step.given"

#: What a record a part came from can be.
RECORD_KINDS: tuple[str, ...] = ("role", "document", "run", "note")


def digest(text: str) -> str:
    """The SHA-256 of ``text`` as UTF-8, in hex: the digest every part and file is named by."""

    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def size(text: str) -> int:
    """The size of ``text`` in bytes, as UTF-8."""

    return len(text.encode("utf-8", "surrogatepass"))


@dataclass(frozen=True, slots=True)
class Source:
    """A record a part came from: its kind (:data:`RECORD_KINDS`) and its id."""

    kind: str
    id: str

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True, slots=True)
class PromptPart:
    """One named part of a prompt, with its text and the records it came from."""

    name: str
    text: str
    sources: tuple[Source, ...] = ()

    def entry(self) -> dict[str, Any]:
        """The part as the fact names it: its name, digest and size, and its records."""

        entry: dict[str, Any] = {"name": self.name, "digest": digest(self.text), "size": size(self.text)}
        if self.sources:
            entry["records"] = [source.as_dict() for source in self.sources]
        return entry


@dataclass(frozen=True, slots=True)
class AssembledPrompt:
    """A prompt's text and the named parts it was assembled from, in order."""

    text: str
    parts: tuple[PromptPart, ...] = ()

    def then(self, name: str, text: str, sources: Iterable[Source] = ()) -> "AssembledPrompt":
        """This prompt as ``text``, which adds one section to it, named ``name``.

        ``text`` is what the function that added the section returned. The
        part is what it added: the text after this prompt's own (its trailing
        blank lines aside), without the blank lines that lead it. A ``text``
        that does not start with this prompt replaces it, and the part is the
        whole of it; one that adds nothing adds no part.
        """

        if text == self.text:
            return self
        kept = self.text.rstrip()
        if kept and text.startswith(kept):
            added = text[len(kept):].lstrip("\n")
            return AssembledPrompt(text, (*self.parts, PromptPart(name, added, tuple(sources))))
        return AssembledPrompt(text, (PromptPart(name, text, tuple(sources)),))

    @classmethod
    def of(cls, parts: Sequence[PromptPart], text: str) -> "AssembledPrompt":
        return cls(text, tuple(parts))

    def entries(self) -> list[dict[str, Any]]:
        return [part.entry() for part in self.parts]

    def describe(self) -> dict[str, Any]:
        """The whole prompt's digest and size, and its parts."""

        return {"digest": digest(self.text), "size": size(self.text), "parts": self.entries()}


@dataclass(frozen=True, slots=True)
class GivenFile:
    """A file the engine wrote for a step to read: its path (from the project's root), digest and size."""

    path: str
    digest: str
    size: int

    @classmethod
    def of(cls, path: str, text: str) -> "GivenFile":
        return cls(path=path, digest=digest(text), size=size(text))

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "digest": self.digest, "size": self.size}


def given_value(
    prompt: AssembledPrompt,
    *,
    files: Sequence[GivenFile] = (),
    resumes_session: bool = False,
    fallback: AssembledPrompt | None = None,
) -> dict[str, Any]:
    """The value of a ``step.given`` fact.

    ``prompt`` is what was handed over; ``resumes_session`` says it went to
    the agent's session as its next message (the session holds what it was
    given before). ``fallback`` is the whole prompt the step starts with
    instead if the backend refuses the session.
    """

    value: dict[str, Any] = {
        **prompt.describe(),
        "files": [given.as_dict() for given in _unique(files)],
        "resumes_session": resumes_session,
    }
    if fallback is not None:
        value["fallback"] = fallback.describe()
    return value


def _unique(files: Sequence[GivenFile]) -> list[GivenFile]:
    seen: dict[str, GivenFile] = {}
    for given in files:
        seen.setdefault(given.path, given)
    return list(seen.values())


def files_written(paths: Iterable[Path], *, name_of: Any) -> list[GivenFile]:
    """The files at ``paths`` as they are now, each named by ``name_of(path)``; one that cannot be read is left out."""

    found: list[GivenFile] = []
    for path in paths:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found.append(GivenFile.of(str(name_of(path)), text))
    return found


def given_by_run(facts: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    """The ``step.given`` value of each run, by its id, from a task's facts."""

    return {
        fact.run_id: fact.value
        for fact in facts
        if fact.name == STEP_GIVEN and fact.run_id
    }


__all__ = [
    "AssembledPrompt",
    "GivenFile",
    "PromptPart",
    "RECORD_KINDS",
    "STEP_GIVEN",
    "Source",
    "digest",
    "files_written",
    "given_by_run",
    "given_value",
    "size",
]
