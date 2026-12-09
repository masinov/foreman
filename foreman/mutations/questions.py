"""A person's answer to the question an agent asked (ADR-0041 section 4).

The question is on the record of the run that asked it, and the task waits,
blocked, at the step that asked. The answer is recorded here with who gave it
and when: a run of its own, so the Activity lists it, an event, and the task
left ``in_progress`` at the same step for the project's engine to run again
with the answer (ADR-0011). Nothing runs here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..history.blocks import block_of
from ..domain.models import Run, Task
from ..store import ForemanStore
from ..domain.outcomes import ASK
from ..definitions.question import (
    ANSWER_BACKEND,
    ANSWER_KIND,
    ANSWER_ROLE,
    ANSWERED_EVENT,
    AnswerError,
    answer_words,
    question_of,
    resolve_answer,
)
from ..history.records import RunRecords
from ..notifications.delivery import NotificationDispatcher
from ..domain.transitions import STEP, move_task
from .base import MutationBase, MutationError


@dataclass(frozen=True)
class QuestionAnswer:
    """An answer recorded, and where the task goes on."""

    task: Task
    step: str
    answer: dict[str, Any]


def pending_question(store: ForemanStore, task: Task) -> tuple[Run, dict[str, Any]] | None:
    """The run that asked the question a task waits on, and the question; None when it waits on none.

    Whether it waits on one is its block's record (``domain/blocks.py``).
    """

    block = block_of(store, task)
    if block is None or block.kind != "question":
        return None
    for run in reversed(store.list_runs(task_id=task.id)):
        if run.outcome == ASK and (question := question_of(run.record)) is not None:
            return run, question
        if run.role_id == ANSWER_ROLE:
            return None
    return None


class QuestionMutations(MutationBase):
    """Answering an agent's question."""

    def answer_question(
        self, task: Task, *, option: int | None = None, text: str | None = None
    ) -> QuestionAnswer:
        """Answer the question a task waits on with an option, with words, or both.

        The task is left at the step that asked, for the project's engine to
        run again with the answer.
        """

        found = pending_question(self.store, task)
        if found is None:
            raise MutationError(f"Task {task.id} waits for no answer to a question.")
        asked, question = found
        try:
            answer = resolve_answer(question, option=option, text=text)
        except AnswerError as exc:
            raise MutationError(str(exc)) from exc
        who = (self.actor or "").strip() or self.via
        # What the answer is about, read before anything is written (git).
        subject = self._subject(task)
        if not self.store.claim_answered_question(task.id, by=who):
            raise MutationError(
                f"Task {task.id}'s question was answered meanwhile, or the task no longer waits."
            )
        now = self._now().isoformat()
        answer = {**answer, "answered_by": who, "answered_via": self.via, "answered_at": now}
        step = asked.workflow_step or task.workflow_current_step or ""
        records = RunRecords(self.store, NotificationDispatcher(self.store))
        run = records.create_system_run(
            task,
            workflow_step=step,
            outcome="answered",
            detail=answer_words(answer),
            role_id=ANSWER_ROLE,
            agent_backend=ANSWER_BACKEND,
        )
        run.record = {
            "kind": ANSWER_KIND,
            "fields": {**answer, "question": question["question"], "question_run_id": asked.id},
        }
        self.store.save_run(run)
        records.emit_event(
            run,
            ANSWERED_EVENT,
            {"step": step, "question_run_id": asked.id, "question": question["question"], **answer},
        )
        task.status = "in_progress"
        task.blocked_reason = None
        task.block = None
        # The task stays at the step that asked. The answer is the question's
        # outcome, the person's, as a gate's answer is: a move from the visit
        # that asked to the step again, naming them and the commit it is about.
        move_task(
            task,
            step or None,
            made_by=STEP,
            outcome="answered",
            actor=who,
            run_id=run.id,
            subject=subject,
            again=True,
        )
        self.store.save_task(task)
        decided = self.store.get_task(task.id) or task
        return QuestionAnswer(task=decided, step=step, answer=answer)
