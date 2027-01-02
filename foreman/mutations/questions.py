"""A person's answer to the question an agent asked (ADR-0041 section 4).

The question is on the record of the run that asked it, and the task waits,
blocked, at the step that asked. The answer is recorded here with who gave it
and when: a run of its own, so the Activity lists it, an event, and the task
left ``in_progress`` at the same step for the project's engine to run again
with the answer (ADR-0011). Nothing runs here.

The person may also keep the answer as a note (ADR-0053 decision 7), written
by the person and kept from the start, in the same transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..definitions.question import (
    ANSWER_BACKEND,
    ANSWER_KIND,
    ANSWER_ROLE,
    ANSWERED_EVENT,
    AnswerError,
    answer_words,
    question_of,
    resolve_answer,
    short_question,
)
from ..domain.models import Run, Task
from ..domain.notes import Note
from ..domain.outcomes import ASK
from ..domain.transitions import STEP, move_task
from ..history.blocks import block_of
from ..history.records import RunRecords
from ..notifications.delivery import NotificationDispatcher
from ..store import ForemanStore
from .base import MutationBase, MutationError


@dataclass(frozen=True)
class QuestionAnswer:
    """An answer recorded, where the task goes on, and the note kept from it if any."""

    task: Task
    step: str
    answer: dict[str, Any]
    note: Note | None = None


def _default_note_text_from_answer(answer: dict[str, Any]) -> str:
    """The answer's own words as a note's text when the person gave no separate note text."""

    option_text = (answer.get("option_text") or "").strip()
    words = (answer.get("text") or "").strip()
    if option_text and words:
        return f"{option_text}: {words}"
    return words or option_text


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


def _why_not_the_question_meant(
    store: ForemanStore, task: Task, question_run_id: str, waiting: tuple[Run, dict[str, Any]] | None
) -> str:
    """Why an answer to the question of run ``question_run_id`` is refused: it was answered, or another was asked."""

    name = task.task_key or task.id
    runs = store.list_runs(task_id=task.id)
    meant = next((question_of(run.record) for run in runs if run.id == question_run_id), None)
    which = f' ("{short_question(meant["question"])}")' if meant else ""
    if waiting is not None:
        return (
            f'{name} asks another question now ("{short_question(waiting[1]["question"])}"), '
            f"not the one this answers{which}."
        )
    for run in reversed(runs):
        fields = (run.record or {}).get("fields") if run.role_id == ANSWER_ROLE else None
        if isinstance(fields, dict) and fields.get("question_run_id") == question_run_id:
            return f"{name}'s question{which} was answered meanwhile: {answer_words(fields).rstrip('.')}."
    return f"{name} no longer waits for an answer to the question this answers{which}."


class QuestionMutations(MutationBase):
    """Answering an agent's question."""

    def answer_question(
        self,
        task: Task,
        *,
        option: int | None = None,
        text: str | None = None,
        question_run_id: str | None = None,
        keep_note_about: tuple[str, str | None] | None = None,
        note_text: str | None = None,
        note_until: str | None = None,
        note_for: Iterable[str] = (),
        note_for_all: bool = False,
    ) -> QuestionAnswer:
        """Answer the question a task waits on with an option, with words, or both.

        The task is left at the step that asked, for the project's engine to
        run again with the answer. ``question_run_id`` names the question the
        answer is meant for, by the run that asked it: one answered since, or
        replaced by another, is refused, saying so. When ``keep_note_about`` is given
        (``(about_kind, about_id)``), the answer is also written as a note
        kept from the start by the person, in the same transaction, which
        starts with the task's hold: a task that changed since it was read is
        refused, and nothing is written.
        """

        read = self._read_for_change(task)
        found = pending_question(self.store, task)
        if question_run_id is not None and (found is None or found[0].id != question_run_id):
            raise MutationError(_why_not_the_question_meant(self.store, task, question_run_id, found))
        if found is None:
            raise MutationError(f"Task {task.id} waits for no answer to a question.")
        asked, question = found
        try:
            answer = resolve_answer(question, option=option, text=text)
        except AnswerError as exc:
            raise MutationError(str(exc)) from exc

        project = None
        final_note_text: str | None = None
        if keep_note_about is not None:
            project = self.store.get_project(task.project_id)
            if project is None:
                raise MutationError(f"Project not found: {task.project_id}")
            final_note_text = (
                note_text if note_text is not None else _default_note_text_from_answer(answer)
            )
            # Validate before claiming the question so an invalid note leaves
            # the question waiting untouched.
            self._require_person_for_note("write")  # type: ignore[attr-defined]
            self._note_text(final_note_text)  # type: ignore[attr-defined]
            kind, subject = self._about(keep_note_about[0], keep_note_about[1])  # type: ignore[attr-defined]
            self._ends_at(note_until)  # type: ignore[attr-defined]
            self._validate_kept_for(project.id, kind, note_for, note_for_all)  # type: ignore[attr-defined]

        who = (self.actor or "").strip() or self.via
        # What the answer is about, read before anything is written (git).
        subject_commit = self._subject(task)
        kept_note: Note | None = None
        with self._one_transaction():
            self._hold_for_change(task, read, "answer")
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
            if keep_note_about is not None and project is not None and final_note_text is not None:
                kept_note = self.add_note(  # type: ignore[attr-defined]
                    project,
                    text=final_note_text,
                    about_kind=keep_note_about[0],
                    about_id=keep_note_about[1],
                    until=note_until,
                    kept_for=note_for,
                    kept_for_all=note_for_all,
                    task_key=task.task_key or None,
                    from_answer=True,
                )
                run.record["fields"]["note_key"] = kept_note.note_key
                run.record["fields"]["note_id"] = kept_note.id
                self.store.save_run(run)
            records.emit_event(
                run,
                ANSWERED_EVENT,
                {
                    "step": step,
                    "question_run_id": asked.id,
                    "question": question["question"],
                    **answer,
                    **({"note_key": kept_note.note_key, "note_id": kept_note.id} if kept_note else {}),
                    **({"proposal_id": self.proposal_id} if self.proposal_id else {}),
                },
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
                subject=subject_commit,
                again=True,
            )
            self._write_change(task)
            decided = self.store.get_task(task.id) or task
        return QuestionAnswer(task=decided, step=step, answer=answer, note=kept_note)
