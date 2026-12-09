"""What a step was given: the named parts of its prompt, each with its digest (ADR-0053 decision 3).

The engine assembles an agent step's prompt from named parts: the role's
template, the task, its criteria, the sprint, the project's status, the
repository's instructions, the feedback carried from the step before, the
developer's report, the evidence, the notes and answers a person gave, and
so on. :class:`AssembledPrompt` is those parts in the order the prompt reads
them, and its text is what they make by one function, :func:`compose`
(FOR-296): each part has a place (:data:`PLACES`), and the separators are
the function's, so a part's text is its own words and has the same digest
wherever it is placed. A text the parts do not make is refused
(:class:`UnaccountedText`), never recorded.

When the prompt is handed to the backend, or queued for a worker, the
engine writes one fact of the step, ``step.given`` (:func:`given_value`):
for each part its name, place, the SHA-256 of its text and its size in
bytes, and the records it came from where there are any (a document the
task rests on, at its commit; the run whose words it carries; a person's
note or answer); and the files the engine wrote for the step to read, with
theirs. What is sent after the hand-over (the runner's message to go on, the
fallback) is ``step.sent``, and a worker's note is the worker's word,
``step.added`` (``engine/step_given.py``).
:func:`rebuild` makes a recorded prompt's text again from its parts' texts.
"""

from __future__ import annotations

import hashlib
import string
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The name of the fact (``domain/facts.py``).
STEP_GIVEN = "step.given"
#: The name of the fact of what a run's attempts were sent, when it is not the prompt handed over.
STEP_SENT = "step.sent"
#: The name of the fact of what a worker says it added to an attempt's text (FOR-298).
STEP_ADDED = "step.added"

#: The event by which a worker reports a part it added after the hand-over (FOR-298).
REPORTED_PART_EVENT = "agent.given_part"
#: Who a reported part may name as its author: the worker that ran the step.
REPORTED_BY = "worker"
#: What a reported part's payload holds, and nothing else.
_REPORTED_KEYS = frozenset({"name", "text", "place", "by"})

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


#: Where a part goes in the text, and so what separates it from what comes before.
#: ``template``: the role's template, the first part, its placeholders filled by
#: the ``field`` parts of the same names. ``field``: a placeholder's value.
#: ``section``: a section closed by a newline, after the text before it with its
#: trailing white space off and a blank line (the notes, the documents, the
#: frozen files' changes). ``message``: text after the text before it and a
#: blank line, or alone at the start (an answer, a note, a correction).
TEMPLATE = "template"
FIELD = "field"
SECTION = "section"
MESSAGE = "message"
PLACES: tuple[str, ...] = (TEMPLATE, FIELD, SECTION, MESSAGE)


class UnaccountedText(ValueError):
    """A text the parts do not produce: it is refused, never handed over (FOR-296)."""


@dataclass(frozen=True, slots=True)
class PromptPart:
    """One named part of a prompt, with its text, the records it came from, and where it goes.

    ``text`` is the part's own words: no separator before or after them,
    which :func:`compose` adds by ``place``. The same words have the same
    digest wherever they are placed.
    """

    name: str
    text: str
    sources: tuple[Source, ...] = ()
    place: str = MESSAGE

    def __post_init__(self) -> None:
        if self.place not in PLACES:
            raise UnaccountedText(f"A part's place is one of {', '.join(PLACES)}, not {self.place!r}.")

    def entry(self) -> dict[str, Any]:
        """The part as the fact names it: its name, place, digest and size, and its records."""

        entry: dict[str, Any] = {
            "name": self.name,
            "place": self.place,
            "digest": digest(self.text),
            "size": size(self.text),
        }
        if self.sources:
            entry["records"] = [source.as_dict() for source in self.sources]
        return entry


def section_after(text: str, section: str) -> str:
    """``text`` with ``section`` after it, as a ``section`` part is placed."""

    return f"{text.rstrip()}\n\n{section}\n"


def message_after(text: str, message: str) -> str:
    """``text`` with ``message`` after it, as a ``message`` part is placed."""

    return f"{text}\n\n{message}" if text else message


def compose(parts: Sequence[PromptPart]) -> str:
    """The text ``parts`` make, in order: the one function every prompt's text is built by.

    The template, when there is one, is the first part, and its placeholders
    are filled with the ``field`` parts (a placeholder is a name alone in
    braces: :func:`placeholders`, the one check); each ``section`` or ``message`` part
    is then placed after the text before it (:func:`section_after`,
    :func:`message_after`). Parts that cannot make a text (a field with no
    template, a template that is not first, a placeholder with no field) are
    refused with :class:`UnaccountedText`.
    """

    text = ""
    fields: dict[str, str] = {}
    template: str | None = None
    for number, part in enumerate(parts):
        if part.place == TEMPLATE:
            if number != 0:
                raise UnaccountedText(f"The template {part.name!r} is not the first part.")
            template = part.text
        elif part.place == FIELD:
            if template is None or text:
                raise UnaccountedText(f"The field {part.name!r} has no template before it to fill.")
            fields[part.name] = part.text
    for part in parts:
        if part.place == TEMPLATE:
            placeholders(part.text)
            try:
                text = part.text.format_map(_Fields(fields))
            except (KeyError, IndexError, ValueError, AttributeError) as exc:
                raise UnaccountedText(f"The template cannot be filled from its fields: {exc}") from exc
        elif part.place == SECTION:
            text = section_after(text, part.text)
        elif part.place == MESSAGE:
            text = message_after(text, part.text)
    return text


_FORMATTER = string.Formatter()


def placeholders(template: str) -> tuple[str, ...]:
    """The placeholders of ``template`` a ``field`` part fills, in the order it first names them.

    A placeholder :func:`compose` can fill is a name alone in braces,
    ``{task_title}``: its field's text is placed as it is. One with an index
    (``{task_title[0]}``), an attribute (``{task_title.upper}``), a
    conversion (``{task_title!r}``), a format spec (``{task_title:>9}``, a
    nested one ``{a:{b}}``) or no name (``{}``, ``{0}``) is refused with
    :class:`UnaccountedText`, naming it, as is a brace that opens or closes
    nothing. The one check: :func:`compose` makes it before it fills a
    template, and a role's template is refused by it when the role is loaded
    or saved (``definitions/roles.py``), so the two cannot disagree.
    """

    names: list[str] = []
    try:
        parsed = list(_FORMATTER.parse(template))
    except ValueError as exc:
        raise UnaccountedText(f"The template is not one a prompt can be made from: {exc}.") from exc
    for _, name, spec, conversion in parsed:
        if name is None:
            continue
        if not name.isidentifier() or spec or conversion:
            written = "{" + name + (f"!{conversion}" if conversion else "") + (f":{spec}" if spec else "") + "}"
            raise UnaccountedText(
                f"The placeholder {written} cannot be filled: a placeholder is a name alone in "
                "braces, such as {task_title}, with no index, attribute, conversion or format spec. "
                "Write a literal brace as {{ or }}."
            )
        if name not in names:
            names.append(name)
    return tuple(names)


class _Fields(dict):
    def __missing__(self, key: str) -> str:
        raise KeyError(f"no field named {key!r}")


def reported_part(payload: Mapping[str, Any]) -> PromptPart:
    """The part a worker reports it added (``agent.given_part``), or :class:`UnaccountedText` saying why not.

    A worker may report one thing about what a step was given: a message it
    added after the text handed over (``place`` ``message``), with a name and
    a text, by itself (``by`` ``worker``, or not said). Any other place, an
    author other than the worker, or another field is refused: the worker's
    word is its own, and is never a part of the engine's (FOR-298). The
    route a worker posts to refuses with this, and the engine reads a part
    by it.
    """

    unknown = sorted(set(payload) - _REPORTED_KEYS)
    if unknown:
        raise UnaccountedText(
            f"A reported part holds a name, a text, a place and who added it; not {', '.join(unknown)}."
        )
    name, text = payload.get("name"), payload.get("text")
    place, by = payload.get("place", MESSAGE), payload.get("by", REPORTED_BY)
    if not isinstance(name, str) or not name.strip() or not isinstance(text, str) or not text:
        raise UnaccountedText("A reported part has a name and a text.")
    if place != MESSAGE:
        raise UnaccountedText(
            f"A worker may add a message after the text it was handed, and nothing else: "
            f"not a part placed as {place!r}."
        )
    if by != REPORTED_BY:
        raise UnaccountedText(
            f"A worker reports what it added itself: a part said to be added by {by!r} is not its to report."
        )
    return PromptPart(name, text, place=MESSAGE)


@dataclass(frozen=True, slots=True)
class AssembledPrompt:
    """A prompt's named parts, in order, and the text they make (:func:`compose`).

    The text is never given: it is what the parts make, so it is the text the
    parts account for.
    """

    parts: tuple[PromptPart, ...] = ()
    text: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parts", tuple(self.parts))
        object.__setattr__(self, "text", compose(self.parts))

    @classmethod
    def of(cls, parts: Iterable[PromptPart]) -> "AssembledPrompt":
        return cls(tuple(parts))

    def with_part(self, part: PromptPart) -> "AssembledPrompt":
        """This prompt with ``part`` after its own."""

        return AssembledPrompt((*self.parts, part))

    def section(self, name: str, text: str, sources: Iterable[Source] = ()) -> "AssembledPrompt":
        """This prompt with a section named ``name``; a section with no text adds nothing."""

        return self.with_part(PromptPart(name, text, tuple(sources), SECTION)) if text else self

    def message(self, name: str, text: str, sources: Iterable[Source] = ()) -> "AssembledPrompt":
        """This prompt with a message named ``name`` after it; one with no text adds nothing."""

        return self.with_part(PromptPart(name, text, tuple(sources), MESSAGE)) if text else self

    def accounts_for(self, text: str) -> None:
        """Refuse ``text`` unless it is the text these parts make (:class:`UnaccountedText`)."""

        if text != self.text:
            raise UnaccountedText(
                "The text handed over is not the text its recorded parts make "
                f"(its digest {digest(text)[:12]}, theirs {digest(self.text)[:12]}): "
                "something was added to it without a part. It is not handed over."
            )

    def entries(self) -> list[dict[str, Any]]:
        return [part.entry() for part in self.parts]

    def describe(self) -> dict[str, Any]:
        """The whole prompt's digest and size, and its parts."""

        return {"digest": digest(self.text), "size": size(self.text), "parts": self.entries()}


def rebuild(described: Mapping[str, Any], texts: Mapping[str, str]) -> str:
    """The text a recorded prompt (``AssembledPrompt.describe``) is of, from its parts' texts by digest.

    ``texts`` gives the text of each part by its digest. The parts are
    composed in their recorded order and places, by :func:`compose`; a part
    whose text is not given, or a text that is not of the recorded whole
    digest, is refused (:class:`UnaccountedText`).
    """

    parts: list[PromptPart] = []
    for entry in described.get("parts") or []:
        text = texts.get(str(entry.get("digest")))
        if text is None or digest(text) != entry.get("digest"):
            raise UnaccountedText(f"The text of the part {entry.get('name')!r} is not known.")
        parts.append(PromptPart(str(entry["name"]), text, place=str(entry.get("place") or MESSAGE)))
    text = compose(parts)
    if digest(text) != described.get("digest"):
        raise UnaccountedText("The recorded parts do not make the text the record's digest is of.")
    return text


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


def given_by_run(facts: Iterable[Any], *, name: str = STEP_GIVEN) -> dict[str, Mapping[str, Any]]:
    """The ``step.given`` value of each run (or of the fact ``name``), by its id, from a task's facts."""

    return {
        fact.run_id: fact.value
        for fact in facts
        if fact.name == name and fact.run_id
    }


__all__ = [
    "AssembledPrompt",
    "FIELD",
    "GivenFile",
    "MESSAGE",
    "PLACES",
    "PromptPart",
    "SECTION",
    "TEMPLATE",
    "UnaccountedText",
    "compose",
    "message_after",
    "placeholders",
    "rebuild",
    "section_after",
    "RECORD_KINDS",
    "REPORTED_BY",
    "REPORTED_PART_EVENT",
    "reported_part",
    "STEP_ADDED",
    "STEP_GIVEN",
    "STEP_SENT",
    "Source",
    "digest",
    "files_written",
    "given_by_run",
    "given_value",
    "size",
]
