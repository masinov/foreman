"""The handover of an agent step's prompt, and the facts it writes (ADR-0053 decision 3).

The engine writes ``step.given`` (``domain/given.py``) when it hands the
prompt over: to the backend on the server, or into the queue for a worker
(``AgentStepRunner._execute_in``). Not when the step ends: a step that is lost
(the engine stopped, the lease or the worker gone) still has it. With it, in
the same transaction, the run keeps the text handed over and the fallback's.

A :class:`Handover` carries the prompt's parts from where the step's run is
opened to where the prompt is handed over; a note added on the way (a
database the step was not given, a Postgres its backend cannot reach) is
added to it as a part, and the text is what the parts make. A text that is
not is refused (``AssembledPrompt.accounts_for``).

What is sent after the hand-over is not the engine's to build: the runner, on
a failure of its own, sends the session a message to go on, or starts afresh
with the fallback; a worker adds a note about conflict markers in its
checkout. Each says so in the run's stream (``agent.infra_error``'s
``next_sends``, ``agent.given_part``), and :class:`SentLog` keeps, for each
attempt, which text it was sent and the parts added to it. When the agent
ends, a run whose attempts were sent anything but the prompt as it was handed
over gets the fact ``step.sent``, and its kept text is the first attempt's as
it was sent (:func:`step_given_writer`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..domain.facts import ENGINE_ACTOR, ENGINE_RAN, Subject, make_fact
from ..domain.given import (
    MESSAGE,
    PLACES,
    STEP_GIVEN,
    STEP_SENT,
    AssembledPrompt,
    GivenFile,
    PromptPart,
    UnaccountedText,
    digest,
    given_value,
    size,
)
from ..domain.models import Run, Task
from ..runner.base import (
    GIVEN_PART_EVENT,
    RESUME_AFTER_INFRA_ERROR_PROMPT,
    SENDS_FALLBACK,
    SENDS_PROMPT,
    SENDS_RESUME,
    SENDS_SAME,
)
from ..store import ForemanStore

#: The name of the part an attempt that resumes its session after a failure is sent.
RESUME_PART = "resume_after_infra_error"


@dataclass(slots=True)
class SentAttempt:
    """One attempt of a run: which text it was sent, and what was added to that text after the hand-over."""

    number: int
    sends: str
    base: AssembledPrompt
    added: list[tuple[PromptPart, str]] = field(default_factory=list)

    @property
    def prompt(self) -> AssembledPrompt:
        prompt = self.base
        for part, _ in self.added:
            prompt = prompt.with_part(part)
        return prompt

    def entry(self) -> dict[str, Any]:
        text = self.prompt.text
        return {
            "attempt": self.number,
            "sends": self.sends,
            "digest": digest(text),
            "size": size(text),
            "added": [{**part.entry(), "by": by} for part, by in self.added],
        }


class SentLog:
    """What each attempt of a run was sent, as the run's stream tells it."""

    def __init__(self) -> None:
        self.prompt: AssembledPrompt | None = None
        self.fallback: AssembledPrompt | None = None
        self.attempts: list[SentAttempt] = []
        self.written = False

    def handed_over(self, prompt: AssembledPrompt, fallback: AssembledPrompt | None) -> None:
        """The first attempt is sent ``prompt``."""

        self.prompt, self.fallback = prompt, fallback
        self.attempts = [SentAttempt(1, SENDS_PROMPT, prompt)]

    def take(self, event_type: str, payload: Mapping[str, Any]) -> None:
        """Read one event of the run's stream: a new attempt, or a part added to this one."""

        if not self.attempts:
            return
        if event_type == "agent.infra_error" and payload.get("next_sends"):
            self._next(str(payload["next_sends"]))
        elif event_type == GIVEN_PART_EVENT:
            part = _part_of(payload)
            if part is not None:
                self.attempts[-1].added.append((part, str(payload.get("by") or "worker")))

    def _next(self, sends: str) -> None:
        current = self.attempts[-1]
        if sends == SENDS_SAME:
            sends, base = current.sends, current.base
        elif sends == SENDS_RESUME:
            base = AssembledPrompt.of([PromptPart(RESUME_PART, RESUME_AFTER_INFRA_ERROR_PROMPT, place=MESSAGE)])
        elif sends == SENDS_FALLBACK and self.fallback is not None:
            base = self.fallback
        else:
            sends, base = SENDS_PROMPT, self.prompt or current.base
        self.attempts.append(SentAttempt(len(self.attempts) + 1, sends, base))

    def to_record(self) -> bool:
        """Whether an attempt was sent anything but the prompt as it was handed over."""

        return any(attempt.sends != SENDS_PROMPT or attempt.added for attempt in self.attempts)

    def value(self) -> dict[str, Any]:
        return {"attempts": [attempt.entry() for attempt in self.attempts]}

    def first_text(self) -> str | None:
        return self.attempts[0].prompt.text if self.attempts else None


def _part_of(payload: Mapping[str, Any]) -> PromptPart | None:
    name, text, place = payload.get("name"), payload.get("text"), payload.get("place") or MESSAGE
    if not isinstance(name, str) or not name or not isinstance(text, str) or place not in PLACES:
        return None
    return PromptPart(name, text, place=place)


@dataclass(frozen=True, slots=True)
class Handover:
    """What a step's prompt was assembled from, and how its facts are written.

    ``write`` writes ``step.given`` when the prompt is handed over;
    ``write_sent`` writes ``step.sent`` when the agent ends, from ``sent``.
    """

    prompt: AssembledPrompt
    fallback: AssembledPrompt | None
    write: Callable[["Handover"], None]
    write_sent: Callable[["SentLog"], None] | None = None
    sent: SentLog = field(default_factory=SentLog)

    @classmethod
    def unrecorded(cls, prompt: str, fallback: str | None) -> "Handover":
        """A handover with no record to write: a step run outside a workflow (a test's)."""

        def whole(text: str) -> AssembledPrompt:
            return AssembledPrompt.of([PromptPart("prompt", text, place=MESSAGE)])

        return cls(
            prompt=whole(prompt),
            fallback=whole(fallback) if fallback is not None else None,
            write=lambda _: None,
        )

    def accounts_for(self, prompt: str, fallback: str | None) -> None:
        """Refuse texts that are not the ones these parts make (:class:`UnaccountedText`)."""

        self.prompt.accounts_for(prompt)
        if self.fallback is not None:
            self.fallback.accounts_for(fallback if fallback is not None else "")
        elif fallback is not None:
            raise UnaccountedText("A fallback was handed over that has no parts.")

    def noted(self, name: str, text: str) -> "Handover":
        """This handover with a note named ``name`` after the prompt and its fallback."""

        return replace(
            self,
            prompt=self.prompt.message(name, text),
            fallback=self.fallback.message(name, text) if self.fallback is not None else None,
        )

    @property
    def prompt_text(self) -> str:
        return self.prompt.text

    @property
    def fallback_text(self) -> str | None:
        return self.fallback.text if self.fallback is not None else None

    def hand_over(self) -> None:
        """Write the fact of what is handed over; the run's attempts start from it."""

        self.sent.handed_over(self.prompt, self.fallback)
        self.write(self)

    def record_sent(self) -> None:
        """Write what the run's attempts were sent, once, when that differs from the hand-over."""

        if self.write_sent is None or self.sent.written or not self.sent.to_record():
            return
        self.sent.written = True
        self.write_sent(self.sent)


def step_given_writer(
    store: ForemanStore,
    task: Task,
    run: Run,
    *,
    step: str,
    visit: int | None,
    files: Sequence[GivenFile],
    resumes_session: bool,
    commit: str | None,
) -> tuple[Callable[[Handover], None], Callable[[SentLog], None]]:
    """The writers of a run's ``step.given`` and ``step.sent`` facts, each in a transaction of its own.

    ``step.given``'s subject is the commit the step starts from and the
    prompt's digest; with it the run keeps the text handed over and the
    fallback's. ``step.sent``'s subject is the first attempt's text, which
    the run then keeps.
    """

    def fact(name: str, value: dict[str, Any], artefact: str) -> Any:
        return make_fact(
            project_id=task.project_id,
            owner_id=task.id,
            name=name,
            value=value,
            level=ENGINE_RAN,
            actor=ENGINE_ACTOR,
            step=step,
            visit=visit,
            run_id=run.id,
            subject=Subject(commit=commit or None, artefact=artefact),
        )

    def write(handover: Handover) -> None:
        given = fact(
            STEP_GIVEN,
            given_value(
                handover.prompt,
                files=files,
                resumes_session=resumes_session,
                fallback=handover.fallback,
            ),
            digest(handover.prompt_text),
        )
        run.prompt_text = handover.prompt_text
        run.fallback_text = handover.fallback_text
        with store.atomic():
            store.save_run(run)
            store.record_facts([given])

    def write_sent(sent: SentLog) -> None:
        first = sent.first_text()
        with store.atomic():
            if first is not None and first != run.prompt_text:
                run.prompt_text = first
                store.save_run(run)
            store.record_facts([fact(STEP_SENT, sent.value(), digest(first or ""))])

    return write, write_sent


__all__ = ["Handover", "RESUME_PART", "SentAttempt", "SentLog", "step_given_writer"]
