"""The handover of an agent step's prompt, and the fact it writes (ADR-0053 decision 3).

The engine writes ``step.given`` (``domain/given.py``) when it hands the
prompt over: to the backend on the server, or into the queue for a worker
(``AgentStepRunner._execute_in``). Not when the step ends: a step that is lost
(the engine stopped, the lease or the worker gone) still has it.

A :class:`Handover` carries the prompt's parts from where the step's run is
opened to where the prompt is handed over; a note added on the way (a
database the step was not given, a Postgres its backend cannot reach) is
added to it as a part, as it is added to the text.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from ..domain.facts import ENGINE_ACTOR, ENGINE_RAN, Subject, make_fact
from ..domain.given import STEP_GIVEN, AssembledPrompt, GivenFile, digest, given_value
from ..domain.models import Run, Task
from ..store import ForemanStore


@dataclass(frozen=True, slots=True)
class Handover:
    """What a step's prompt was assembled from, and how its fact is written when it is handed over."""

    prompt: AssembledPrompt
    fallback: AssembledPrompt | None
    write: Callable[["Handover"], None]

    def noted(self, name: str, prompt_text: str, fallback_text: str | None) -> "Handover":
        """This handover once a section named ``name`` is added to the prompt (and its fallback)."""

        fallback = self.fallback
        if fallback is not None and fallback_text is not None:
            fallback = fallback.then(name, fallback_text)
        return replace(self, prompt=self.prompt.then(name, prompt_text), fallback=fallback)

    def hand_over(self, prompt_text: str, fallback_text: str | None) -> None:
        """Write the fact for the texts handed over: the digests are of those, whatever was built."""

        prompt = replace(self.prompt, text=prompt_text)
        fallback = (
            replace(self.fallback, text=fallback_text)
            if self.fallback is not None and fallback_text is not None
            else None
        )
        self.write(replace(self, prompt=prompt, fallback=fallback))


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
) -> Callable[[Handover], None]:
    """The writer of a run's ``step.given`` fact, in a transaction of its own.

    Its subject is the commit the step starts from and the prompt's digest.
    """

    def write(handover: Handover) -> None:
        fact = make_fact(
            project_id=task.project_id,
            owner_id=task.id,
            name=STEP_GIVEN,
            value=given_value(
                handover.prompt,
                files=files,
                resumes_session=resumes_session,
                fallback=handover.fallback,
            ),
            level=ENGINE_RAN,
            actor=ENGINE_ACTOR,
            step=step,
            visit=visit,
            run_id=run.id,
            subject=Subject(commit=commit or None, artefact=digest(handover.prompt.text)),
        )
        store.record_facts([fact])

    return write


__all__ = ["Handover", "step_given_writer"]
