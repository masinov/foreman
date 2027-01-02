"""A question an agent asks a person, and the answer that goes back (ADR-0041 section 4).

An agent role that declares the ``ask`` outcome may end its step with a
question instead of a result. The question is a record in the step's final
message, in the same ``foreman-record`` block the other records use, marked by
``"outcome": "ask"``::

    {"outcome": "ask", "question": "...", "options": ["...", "..."],
     "recommendation": {"option": 1, "why": "..."}}

A question whose answer concerns every task of the project may add
``"scope": "project"``: its block then holds the project's queue, and no new
task starts until it is answered (ADR-0053 decision 6). Without it, the
question holds its own task and the tasks that depend on it or conflict with
it, and every other task goes on.

This module owns the record's shape (what the agent is told, and checking what
it returned) and the words an answer goes back in. It knows nothing about runs
or storage.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .records import RECORD_FENCE, record_blocks
from ..domain.outcomes import ASK

#: The kind a question's record carries in ``Run.record``.
QUESTION_KIND = "question"
#: The kind of the record a person's answer leaves on its run.
ANSWER_KIND = "answer"

#: The role and backend of the run that records a person's answer.
ANSWER_ROLE = "_builtin:answer"
ANSWER_BACKEND = "human"

#: The sentence a task waiting for an answer is blocked with, for a person to
#: read; that it waits for one is its block's record (``domain/blocks.py``).
QUESTION_BLOCKED_REASON = "Waiting for an answer to a question"

#: Events: the question is on the run's record; these say who answered and
#: when, and that the step went on.
ANSWERED_EVENT = "human.question_answered"
ASKED_EVENT = "workflow.question_asked"

#: What an error detail starts with when a question broke the shape.
QUESTION_PROBLEM_PREFIX = "The step's question is not usable"

#: The fewest options a question has.
MIN_OPTIONS = 2

#: The scopes a question may ask for (``domain/blocks.py``'s ``BLOCK_SCOPES``).
QUESTION_SCOPES: tuple[str, ...] = ("task", "project")


def question_instructions(marker: str = "") -> str:
    """What an agent whose role may ask is told about asking."""

    example = {
        "outcome": ASK,
        "question": "...",
        "options": ["...", "..."],
        "recommendation": {"option": 1, "why": "..."},
    }
    return "\n".join(
        [
            "### Asking a person",
            "If you cannot go on without a person's answer (the task cannot be done as",
            "specified, the specification contradicts itself or the code, a decision only",
            "the owner can take), ask instead of guessing or blocking. Asking is not",
            "failing: your step waits, and goes on with the answer. To ask, end your final",
            f"message with one block whose info string is `{RECORD_FENCE}`, holding only",
            "this JSON, and no" + (f" `{marker}` line and no" if marker else "") + " other record:",
            "- `outcome`: the word `ask`.",
            "- `question` (text, required): the question, so that it can be answered alone.",
            f"- `options` (list of text, at least {MIN_OPTIONS}, required): the answers you can go on with.",
            "- `recommendation` (required): `option`, the number (from 1) of the option you",
            "  recommend, and `why`, the reason.",
            "- `scope` (optional): `project` when the answer concerns every task of the project",
            "  (a gate that fails for any branch, say), so that no new task starts until it is answered.",
            "",
            f"```{RECORD_FENCE}",
            json.dumps(example, indent=2),
            "```",
        ]
    )


def read_question(text: str) -> tuple[dict[str, Any] | None, str | None] | None:
    """The question a final message asks: None when it asks none.

    ``(fields, None)`` is a well-formed question; ``(None, problem)`` one that
    broke the shape, in words. A message asks when its last record block that
    is a JSON object says ``"outcome": "ask"``.
    """

    value: Any = None
    for block in reversed(record_blocks(text)):
        try:
            candidate = json.loads(block)
        except (ValueError, RecursionError):
            continue
        if isinstance(candidate, dict):
            value = candidate
            break
    if value is None or str(value.get("outcome", "")).strip().lower() != ASK:
        return None
    problems = check_question(value)
    if problems:
        return None, "; ".join(problems)
    options = [str(option).strip() for option in value["options"]]
    recommendation = value["recommendation"]
    fields: dict[str, Any] = {
        "question": value["question"].strip(),
        "options": options,
        "recommendation": {
            "option": recommendation["option"],
            "why": recommendation["why"].strip(),
        },
    }
    if str(value.get("scope") or "").strip().lower() == "project":
        fields["scope"] = "project"
    return fields, None


def check_question(value: Mapping[str, Any]) -> list[str]:
    """Every way a question record breaks the shape, in words; empty when it keeps it."""

    problems: list[str] = []
    question = value.get("question")
    if not isinstance(question, str) or not question.strip():
        problems.append("`question` is required text")
    options = value.get("options")
    option_count = 0
    if not isinstance(options, list) or any(
        not isinstance(option, str) or not option.strip() for option in options
    ):
        problems.append("`options` must be a list of text, none blank")
    else:
        option_count = len(options)
        if option_count < MIN_OPTIONS:
            problems.append(f"`options` needs at least {MIN_OPTIONS} options, got {option_count}")
        elif len({option.strip().lower() for option in options}) != option_count:
            problems.append("`options` lists an option twice")
    recommendation = value.get("recommendation")
    if not isinstance(recommendation, dict):
        problems.append("`recommendation` is required: an object with `option` and `why`")
    else:
        number = recommendation.get("option")
        if isinstance(number, bool) or not isinstance(number, int):
            problems.append("`recommendation.option` must be the number of one of the options")
        elif option_count and not 1 <= number <= option_count:
            problems.append(
                f"`recommendation.option` is {number}, and there are {option_count} options: "
                "it must be one of them"
            )
        why = recommendation.get("why")
        if not isinstance(why, str) or not why.strip():
            problems.append("`recommendation.why` is required text")
        unknown = sorted(set(recommendation) - {"option", "why"})
        if unknown:
            problems.append(f"`recommendation` has undeclared field(s) {', '.join(unknown)}")
    scope = value.get("scope")
    if scope is not None and (
        not isinstance(scope, str) or scope.strip().lower() not in QUESTION_SCOPES
    ):
        problems.append(f"`scope` must be one of: {', '.join(QUESTION_SCOPES)}")
    unknown = sorted(set(value) - {"outcome", "question", "options", "recommendation", "scope"})
    if unknown:
        problems.append(f"the record has undeclared field(s) {', '.join(unknown)}")
    return problems


def question_of(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The fields of a run's question record, or None when the run asked none."""

    if not isinstance(record, Mapping) or record.get("kind") != QUESTION_KIND:
        return None
    fields = record.get("fields")
    return dict(fields) if isinstance(fields, Mapping) else None


class AnswerError(ValueError):
    """An answer that names no option of the question, or says nothing."""


def resolve_answer(
    question: Mapping[str, Any], *, option: int | None, text: str | None
) -> dict[str, Any]:
    """The answer as recorded: the option chosen (its number and words) and a person's own words.

    A person answers with an option, with their own words, or both.
    """

    words = (text or "").strip()
    options = list(question.get("options") or [])
    if option is None and not words:
        raise AnswerError("Answer with an option or with your own words.")
    chosen: dict[str, Any] = {}
    if option is not None:
        if isinstance(option, bool) or not isinstance(option, int) or not 1 <= option <= len(options):
            raise AnswerError(
                f"The question has {len(options)} options: answer with a number from 1 to {len(options)}."
            )
        chosen = {"option": option, "option_text": options[option - 1]}
    return {**chosen, "text": words}


def answer_words(answer: Mapping[str, Any]) -> str:
    """An answer in a sentence: ``option 2 ("...")`` and/or the person's own words."""

    parts: list[str] = []
    if answer.get("option"):
        parts.append(f'option {answer["option"]} ("{answer.get("option_text", "")}")')
    if answer.get("text"):
        parts.append(f'in their words: {answer["text"]}' if parts else str(answer["text"]))
    return ", ".join(parts)


def short_question(text: object) -> str:
    """A question on one line, shortened, to name it in a sentence."""

    return _clipped(str(text or ""), SHORT_QUESTION_CHARS)


def answer_message(question: Mapping[str, Any], answer: Mapping[str, Any]) -> str:
    """What goes back to the agent: its question and the answer.

    A step that resumes its session receives it as the next message (the
    session holds the work); a step that does not receives it as a section of
    its prompt.
    """

    who = str(answer.get("answered_by") or "").strip()
    return "\n".join(
        [
            "### Your question, and the answer",
            f"You asked: {question.get('question', '')}",
            f"{(who[:1].upper() + who[1:]) if who else 'A person'} answered: {answer_words(answer)}",
            "Go on with your step using this answer. Do not ask it again.",
        ]
    )


#: The room the earlier answers have in a prompt, as a section: a task asked
#: many long questions must not grow every later prompt without bound. An
#: answer still needed is never cut (see ``earlier_answers_section``).
MAX_EARLIER_SECTION_CHARS = 8000
#: What an older question, then an older answer, is shortened to when the
#: section is over its room.
SHORT_QUESTION_CHARS = 200
SHORT_ANSWER_CHARS = 400

#: Where the whole text of a shortened question or answer is.
WHOLE_TEXT_WHERE = "the task's Activity has each in full"


def _clipped(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _whole(text: str) -> str:
    """A text kept whole, its lines kept, under a list item."""

    lines = str(text).strip().splitlines() or [""]
    return "\n".join([lines[0], *(f"    {line}" if line.strip() else "" for line in lines[1:])])


def _entry_lines(answer: Mapping[str, Any], question: str, words: str) -> list[str]:
    who = str(answer.get("answered_by") or "").strip() or "a person"
    step = f" (step {answer['step']})" if answer.get("step") else ""
    return [f"- Asked{step}: {question}", f"  {who} answered: {words}"]


def earlier_answers_section(answers: list[Mapping[str, Any]]) -> str:
    """The questions already put to a person on a task, and their answers, as context.

    Empty when there are none. A later round of a step, or another step (the
    reviewer), is given them so that it does not deny work that follows an
    answer, or ask it again.

    Bounded as a section (``MAX_EARLIER_SECTION_CHARS``), never answer by
    answer. An answer still needed is never cut: one given since its step
    last did work (marked ``pending``) and the latest (or only) one are always
    whole, keeping their lines, with their questions. When the rest is over
    the room, the older questions are shortened first, oldest first, then the
    older answers, then the oldest are left out; the section says how many,
    and where the whole text is.
    """

    if not answers:
        return ""
    last = len(answers) - 1
    keep = [index == last or bool(answer.get("pending")) for index, answer in enumerate(answers)]
    questions = [str(answer.get("question", "")) for answer in answers]
    words = [answer_words(answer) for answer in answers]
    shown_q = [_whole(q) if keep[i] else " ".join(q.split()) for i, q in enumerate(questions)]
    shown_a = [_whole(w) if keep[i] else " ".join(w.split()) for i, w in enumerate(words)]
    shown = [True] * len(answers)

    def size() -> int:
        return sum(
            len(shown_q[i]) + len(shown_a[i]) + 40 for i in range(len(answers)) if shown[i]
        )

    older = [i for i in range(len(answers)) if not keep[i]]
    shortened_q = shortened_a = 0
    for i in older:
        if size() <= MAX_EARLIER_SECTION_CHARS:
            break
        clipped = _clipped(questions[i], SHORT_QUESTION_CHARS)
        if clipped != shown_q[i]:
            shown_q[i] = clipped
            shortened_q += 1
    for i in older:
        if size() <= MAX_EARLIER_SECTION_CHARS:
            break
        clipped = _clipped(words[i], SHORT_ANSWER_CHARS)
        if clipped != shown_a[i]:
            shown_a[i] = clipped
            shortened_a += 1
    left_out = 0
    for i in older:
        if size() <= MAX_EARLIER_SECTION_CHARS:
            break
        shown[i] = False
        left_out += 1

    lines = ["### Questions already asked of a person on this task, and their answers"]
    notes = []
    if shortened_q:
        notes.append(f"{shortened_q} older question{'s' if shortened_q != 1 else ''} shortened")
    if shortened_a:
        notes.append(f"{shortened_a} older answer{'s' if shortened_a != 1 else ''} shortened")
    if left_out:
        notes.append(f"{left_out} older left out")
    if notes:
        lines.append(f"({', '.join(notes)} to keep this section short; {WHOLE_TEXT_WHERE}.)")
    for i, answer in enumerate(answers):
        if shown[i]:
            lines.extend(_entry_lines(answer, shown_q[i], shown_a[i]))
    lines.append("Treat these as decided: do not ask them again, and do not fault work that follows them.")
    return "\n".join(lines)


#: How many questions in a row one step may ask without doing work in between.
MAX_ASKS_IN_A_ROW = 3

#: The event of a step blocked for asking too often.
ASKS_EXCEEDED_EVENT = "workflow.questions_exceeded"


def asks_exceeded_reason(step: str, asked: int, question: Mapping[str, Any]) -> str:
    """The reason a step that asked too often is blocked with, naming its last question.

    The question that tripped the bound is in the reason, with its options and
    the recommendation, so a person can answer it in guidance before
    unblocking (sprint 70 final review: it was named nowhere).
    """

    lines = [
        f"Step {step!r} asked {asked} questions in a row without doing any work "
        f"(at most {MAX_ASKS_IN_A_ROW} are allowed). Answer in guidance and unblock "
        "the task, or take it over; unblocking starts a new row."
    ]
    text = str(question.get("question") or "").strip()
    if text:
        lines.append(f"Its last question: {text}")
        options = [str(option) for option in question.get("options") or []]
        for number, option in enumerate(options, start=1):
            lines.append(f"  {number}. {option}")
        recommendation = question.get("recommendation")
        if isinstance(recommendation, Mapping) and recommendation.get("option"):
            why = str(recommendation.get("why") or "").strip()
            lines.append(
                f"  Recommended: {recommendation.get('option')}" + (f" ({why})" if why else "")
            )
    return "\n".join(lines)
