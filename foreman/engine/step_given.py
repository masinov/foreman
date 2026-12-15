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

What is sent after the hand-over is not the prompt's: the runner's retry
loop, on the server, on a failure of its own sends the session a message to
go on, or starts afresh with the fallback (``agent.infra_error``'s
``next_sends``); a worker adds a note about conflict markers in its checkout
(``agent.given_part``). :class:`SentLog` reads both from the run's stream and
keeps them apart, by who said them (FOR-298). The retry's choice is the
engine's own: a worker's stream may not carry ``agent.infra_error``
(``domain/workers.refused_worker_event``), so every one read here is the
server's, and ``step.sent`` is ``engine_ran``. A part a worker added is the
worker's word: it is read only on a step a worker took (after the server's
``agent.worker_acquired``, which names the worker), only as a message after
the text (``domain/given.reported_part``), and is written as ``step.added``,
``worker_said`` by ``worker:<name>``. Neither changes the run's kept text:
``runs.prompt_text`` is the text the server handed over, the one
``step.given``'s digest is of (:func:`step_given_writer`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..domain.facts import ENGINE_ACTOR, ENGINE_RAN, WORKER_SAID, Subject, make_fact, worker_actor
from ..domain.given import (
    MESSAGE,
    STEP_ADDED,
    STEP_GIVEN,
    STEP_SENT,
    AssembledPrompt,
    GivenFile,
    PromptPart,
    UnaccountedText,
    digest,
    given_value,
    reported_part,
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
#: The server's own event naming the worker that took a step (``runner/worker_steps.py``).
WORKER_ACQUIRED_EVENT = "agent.worker_acquired"


@dataclass(slots=True)
class SentAttempt:
    """One attempt of a run: which text the engine sent it, and what a worker says it added to that text.

    ``base`` is the engine's: the text its retry chose (``sends``). ``added``
    and ``worker`` are the worker's word, kept apart from it.
    """

    number: int
    sends: str
    base: AssembledPrompt
    added: list[PromptPart] = field(default_factory=list)
    #: The worker that took this attempt, as the server named it.
    worker: str | None = None
    on_worker: bool = False

    @property
    def prompt(self) -> AssembledPrompt:
        """The text the attempt's agent was sent: the engine's, with what the worker says it added."""

        prompt = self.base
        for part in self.added:
            prompt = prompt.with_part(part)
        return prompt

    def entry(self) -> dict[str, Any]:
        """The attempt as ``step.sent`` names it: the engine's text, by digest and size."""

        text = self.base.text
        return {"attempt": self.number, "sends": self.sends, "digest": digest(text), "size": size(text)}

    def added_value(self) -> dict[str, Any]:
        """The value of the worker's ``step.added`` fact for this attempt."""

        text = self.prompt.text
        return {
            "attempt": self.number,
            "added": [part.entry() for part in self.added],
            "digest": digest(text),
            "size": size(text),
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
        """Read one event of the run's stream: a new attempt, the worker that took it, or a part it added."""

        if not self.attempts:
            return
        current = self.attempts[-1]
        if event_type == "agent.infra_error" and payload.get("next_sends"):
            self._next(str(payload["next_sends"]))
        elif event_type == WORKER_ACQUIRED_EVENT:
            current.on_worker = True
            current.worker = str(payload.get("worker") or "") or None
        elif event_type == GIVEN_PART_EVENT and current.on_worker:
            # Only a worker adds to the text after the hand-over, and only a
            # message after it; anything else was refused where it came in.
            try:
                current.added.append(reported_part(payload))
            except UnaccountedText:
                pass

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

    def engine_sent_otherwise(self) -> bool:
        """Whether the engine's retry sent an attempt anything but the prompt as it was handed over."""

        return any(attempt.sends != SENDS_PROMPT for attempt in self.attempts)

    def worker_added(self) -> list[SentAttempt]:
        """The attempts a worker says it added to."""

        return [attempt for attempt in self.attempts if attempt.added]

    def to_record(self) -> bool:
        """Whether there is anything to record: the engine's retry's texts, or a worker's word."""

        return self.engine_sent_otherwise() or bool(self.worker_added())

    def value(self) -> dict[str, Any]:
        return {"attempts": [attempt.entry() for attempt in self.attempts]}

    def first_digest(self) -> str:
        return self.attempts[0].entry()["digest"] if self.attempts else digest("")


@dataclass(frozen=True, slots=True)
class GivenMeta:
    """The run and step identity of a ``Handover``, for recording an updated ``step.given`` on worker claim."""

    run_id: str
    step: str
    visit: int | None
    files: tuple[GivenFile, ...] = ()
    resumes_session: bool = False
    commit: str | None = None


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
    #: Why the step's prompt could not be made (a role's template the
    #: composer cannot fill): nothing is handed over, and the step ends with it.
    refused: str | None = None
    #: Run and step context for server-side updates when a worker claims the step.
    meta: GivenMeta | None = None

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

        if self.refused is not None:
            raise UnaccountedText(self.refused)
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
    fallback's. ``step.sent``'s subject is the first attempt's digest, and
    each ``step.added``'s the digest of the text the worker says it sent; no
    write after the hand-over changes the run's kept texts.
    """

    def fact(
        name: str, value: dict[str, Any], artefact: str, *, level: str = ENGINE_RAN, actor: str = ENGINE_ACTOR
    ) -> Any:
        return make_fact(
            project_id=task.project_id,
            owner_id=task.id,
            name=name,
            value=value,
            level=level,
            actor=actor,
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
        facts = []
        if sent.engine_sent_otherwise():
            facts.append(fact(STEP_SENT, sent.value(), sent.first_digest()))
        for attempt in sent.worker_added():
            value = attempt.added_value()
            facts.append(
                fact(STEP_ADDED, value, value["digest"], level=WORKER_SAID, actor=worker_actor(attempt.worker))
            )
        if facts:
            with store.atomic():
                store.record_facts(facts)

    return write, write_sent


def record_claimed_step_given(
    store: ForemanStore,
    *,
    project_id: str,
    task_id: str,
    run_id: str,
    step: str | None,
    visit: int | None,
    commit: str | None,
    prompt_text: str,
    parts: Sequence[Mapping[str, Any]],
    files: Sequence[Mapping[str, Any]],
    resumes_session: bool,
    fallback_text: str | None = None,
    fallback_parts: Sequence[Mapping[str, Any]] | None = None,
) -> bool:
    """Record ``step.given`` and update the run's kept prompt text when a worker claim changed it.

    Returns ``True`` if a new fact was written, or ``False`` if the run's
    latest ``step.given`` already has the same prompt and fallback digests.
    """

    prompt_digest = digest(prompt_text)
    fallback_digest = digest(fallback_text) if fallback_text is not None else None
    prev_prompt_digest, prev_fallback_digest = store.latest_step_given_digests(run_id)
    if (prompt_digest, fallback_digest) == (prev_prompt_digest, prev_fallback_digest):
        return False
    value: dict[str, Any] = {
        "digest": prompt_digest,
        "size": size(prompt_text),
        "parts": [dict(part) for part in parts],
        "files": [dict(given) for given in files],
        "resumes_session": resumes_session,
    }
    if fallback_text is not None and fallback_parts is not None:
        value["fallback"] = {
            "digest": fallback_digest,
            "size": size(fallback_text),
            "parts": [dict(part) for part in fallback_parts],
        }
    fact = make_fact(
        project_id=project_id,
        owner_id=task_id,
        name=STEP_GIVEN,
        value=value,
        level=ENGINE_RAN,
        actor=ENGINE_ACTOR,
        step=step,
        visit=visit,
        run_id=run_id,
        subject=Subject(commit=commit or None, artefact=prompt_digest),
    )
    with store.atomic():
        store.update_run_prompt(run_id, prompt_text=prompt_text, fallback_text=fallback_text)
        store.record_facts([fact])
    return True


__all__ = [
    "GivenMeta",
    "Handover",
    "RESUME_PART",
    "STEP_ADDED",
    "SentAttempt",
    "SentLog",
    "record_claimed_step_given",
    "step_given_writer",
]
