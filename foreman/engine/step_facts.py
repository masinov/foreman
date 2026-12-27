"""The facts a step established, each written with the record of what it records (ADR-0053 decision 3, ADR-0038).

The engine records what a step did on the step's runs: the tests' run
(``engine.test_run``) and a merge (``engine.merge``) on a built-in step's
run, what an agent's step changed (``engine.step_changes``), a review's
decision and the commit it was of (``engine.review_recorded``) with its
verdict record, a developer's report. The functions here turn one such
record into the facts of the ledger (``domain/facts.py``), each with the
level the registry gives it, and the engine writes them in the transaction
that writes the record (``RunRecords.emit_event`` and ``complete_run`` with
``facts``): a fact of something that happened is never only in memory,
waiting for the step's closing write (FOR-F114, FOR-F119).

Who established a fact comes from who wrote the record: a fact the engine
ran (``tests.result``, ``merge.landed``) is read only from an event on a run
the engine itself made, a built-in step's (:func:`is_engine_run`), never
from an agent's run, whatever its events say (FOR-F121).

Nothing here reads git or a model: only the step's own records.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from ..domain.facts import AGENT_SAID, ENGINE_RAN, ENGINE_SAW, Fact, make_fact
from ..domain.hand_merge import MERGE_EVENT, is_hand_merge_payload
from ..domain.merge_requirements import MERGE_GUARD_FACT, GuardEvaluation
from ..domain.models import Event, Run, Task
from ..domain.passed_later import PASSED_LATER, TESTS_RESULT, passed_later
from ..domain.plan_checks import PLAN_CHECKS
from ..domain.plan_checks_before import PLAN_CHECKS_BEFORE
from ..domain.workflow_instances import SprintPlace
from .report_words import DEVELOPER_REPORT
from .verdict import (
    REVIEW_VERDICT,
    RanCommand,
    command_was_run,
    exit_of_test,
    listed_tests,
    ran_commands,
    session_runs,
)

TEST_RUN_EVENT = "engine.test_run"
#: What a command step records when it ends, as the test step's ``engine.test_run``.
COMMAND_RUN_EVENT = "engine.command_run"
#: What the run of a plan's checks before the work records, or why there was none.
PLAN_CHECKS_RUN_EVENT = "engine.plan_checks_run"
#: The events that say which commit a command ran on, and the fact each is the record of.
COMMAND_RESULT_FACTS: dict[str, str] = {
    TEST_RUN_EVENT: "tests.result",
    COMMAND_RUN_EVENT: "command.result",
}
STEP_CHANGES_EVENT = "engine.step_changes"
REVIEW_RECORDED_EVENT = "engine.review_recorded"
#: The backend of a run the engine itself made: a built-in step's.
ENGINE_BACKEND = "builtin"
#: The role prefix of a built-in step.
BUILTIN_PREFIX = "_builtin:"

#: The fields of a merge's event that its fact keeps.
_MERGE_FIELDS = (
    "sha",
    "target",
    "target_before",
    "branch",
    "branch_head",
    "commits",
    "commits_total",
    "changes",
    "carried_by",
)
#: The fields of a step's changes that its fact keeps.
_CHANGES_FIELDS = ("from_sha", "to_sha", "from_default_branch", "files", "files_total", "added", "removed")


def is_engine_run(run: Run) -> bool:
    """Whether the engine itself made ``run``: a built-in step's run, not an agent's or a person's."""

    return run.agent_backend == ENGINE_BACKEND and (run.role_id or "").startswith(BUILTIN_PREFIX)


def _fields(payload: Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    return {name: payload[name] for name in names if name in payload}


def _record_fields(run: Run, kind: str) -> Mapping[str, Any] | None:
    record = run.record
    if not isinstance(record, Mapping) or record.get("kind") != kind:
        return None
    fields = record.get("fields")
    return fields if isinstance(fields, Mapping) else None


class _StepFacts:
    """The facts of one record of a step's visit."""

    def __init__(self, task: Task, *, step: str, visit: int | None) -> None:
        self.task = task
        self.step = step
        self.visit = visit
        self.facts: list[Fact] = []

    def add(
        self,
        run: Run,
        name: str,
        value: Any,
        *,
        level: str,
        actor: str | None = None,
        subject: str | None = None,
        at: str | None = None,
    ) -> None:
        self.facts.append(
            make_fact(
                project_id=self.task.project_id,
                owner_id=self.task.owner_id,
                owner_kind=self.task.owner_kind,
                name=name,
                value=value,
                level=level,
                actor=actor or run.role_id,
                step=self.step,
                visit=self.visit,
                run_id=run.id,
                subject=subject,
                at=at,
            )
        )


def facts_of_engine_event(
    task: "Task | SprintPlace",
    run: Run,
    event: Event,
    *,
    step: str,
    visit: int | None,
    earlier_tests: Callable[[], Sequence[Fact]] = tuple,
) -> list[Fact]:
    """What an event a built-in step recorded on its own run establishes: the tests' result, a merge.

    ``earlier_tests`` reads the owner's ``tests.result`` facts so far
    (:func:`earlier_tests_of`); a pass on a commit where the same command had
    failed is also a ``tests.passed_later``. What the reports say of the checks
    of the task's plan is a ``tests.plan_checks``, and what a run of them before
    the work says is a ``tests.plan_checks_before``.

    ``task`` is the owner: a task, or a sprint's place for a check its
    workflow ran on the default branch (FOR-280).

    None for an event on any other run (an agent's, a person's hand merge),
    or of another type.
    """

    if not is_engine_run(run) or event.run_id != run.id:
        return []
    found = _StepFacts(task, step=step, visit=visit)
    payload = event.payload or {}
    if event.event_type in COMMAND_RESULT_FACTS and str(payload.get("command") or ""):
        _command_result(found, run, event.event_type, payload, event.timestamp)
        result = found.facts[-1]
        checks = payload.get("plan_checks")
        if result.name == TESTS_RESULT and isinstance(checks, Mapping):
            found.add(
                run,
                PLAN_CHECKS,
                {**checks, **({"uncommitted": True} if payload.get("uncommitted") else {})},
                level=ENGINE_RAN,
                subject=result.subject.commit,
                at=event.timestamp,
            )
        if result.name == TESTS_RESULT and result.value["exit_code"] == 0:
            later = passed_later(result, earlier_tests())
            if later is not None:
                found.add(
                    run,
                    PASSED_LATER,
                    later,
                    level=ENGINE_RAN,
                    subject=result.subject.commit,
                    at=event.timestamp,
                )
    elif event.event_type == PLAN_CHECKS_RUN_EVENT and isinstance(payload.get("checks_before"), Mapping):
        ran = bool(payload.get("command"))
        found.add(
            run,
            PLAN_CHECKS_BEFORE,
            {**payload["checks_before"], **(_command_value(payload) if ran else {})},
            level=ENGINE_RAN if ran else ENGINE_SAW,
            subject=str(payload.get("head_sha") or "") or None,
            at=event.timestamp,
        )
    elif event.event_type == MERGE_EVENT and not is_hand_merge_payload(payload) and payload.get("sha"):
        found.add(
            run,
            "merge.landed",
            _fields(payload, _MERGE_FIELDS),
            level=ENGINE_RAN,
            subject=str(payload.get("sha")),
            at=event.timestamp,
        )
    return found.facts


def earlier_tests_of(store: Any, owner: "Task | SprintPlace") -> Callable[[], Sequence[Fact]]:
    """How :func:`facts_of_engine_event` reads the owner's test results on record, when it needs them."""

    return lambda: store.facts(owner.owner_id, owner_kind=owner.owner_kind, names=[TESTS_RESULT])


def facts_of_changes(task: Task, run: Run, event: Event, *, step: str, visit: int | None) -> list[Fact]:
    """What an agent's step changed, from the ``engine.step_changes`` the engine read from git."""

    if event.event_type != STEP_CHANGES_EVENT:
        return []
    payload = event.payload or {}
    found = _StepFacts(task, step=step, visit=visit)
    found.add(
        run,
        "step.changes",
        _fields(payload, _CHANGES_FIELDS),
        level=ENGINE_SAW,
        subject=str(payload.get("to_sha") or "") or None,
        at=event.timestamp,
    )
    return found.facts


def facts_of_guard(
    task: Task,
    run: Run,
    evaluation: GuardEvaluation | None,
    *,
    step: str,
    visit: int | None,
) -> list[Fact]:
    """The ``merge.guard`` fact recording the merge guard's evaluation of declared requirements."""

    if evaluation is None or not is_engine_run(run):
        return []
    found = _StepFacts(task, step=step, visit=visit)
    found.add(
        run,
        MERGE_GUARD_FACT,
        evaluation.fact_value(),
        level=ENGINE_RAN,
        subject=evaluation.commit,
    )
    return found.facts


def facts_of_report(task: Task, run: Run, *, step: str, visit: int | None) -> list[Fact]:
    """What a developer's report on the completed ``run`` claims; none for a run without one."""

    report = _record_fields(run, DEVELOPER_REPORT)
    claims = report_claims(report) if report is not None else None
    if claims is None:
        return []
    found = _StepFacts(task, step=step, visit=visit)
    found.add(run, "report.claims", claims, level=AGENT_SAID, subject=run.commit_sha)
    return found.facts


def facts_of_review(
    store: Any,
    task: Task,
    run: Run,
    event: Event,
    *,
    step: str,
    visit: int | None,
    test_command: str = "",
) -> list[Fact]:
    """A review's verdict, what its record says, and the commands the engine saw it run.

    ``event`` is the ``engine.review_recorded`` the engine writes on the
    completed review's run; ``test_command`` is the project's, which tells a
    test run among the review's commands.
    """

    if event.event_type != REVIEW_RECORDED_EVENT:
        return []
    found = _StepFacts(task, step=step, visit=visit)
    events = store.list_events(run_id=run.id)
    _review(store, found, run, event.payload or {}, events, test_command=test_command, at=event.timestamp)
    return found.facts


#: How much of a command's output its fact keeps: the last lines, and no more characters than this.
FACT_TAIL_LINES = 20
FACT_TAIL_CHARS = 2000


def _bounded_tail(text: str) -> str:
    return "\n".join(text.splitlines()[-FACT_TAIL_LINES:])[-FACT_TAIL_CHARS:]


def _command_value(payload: Mapping[str, Any]) -> dict[str, Any]:
    """What a command's event says of its run: the command, how it ended and where."""

    exit_code = payload.get("exit_code")
    duration = payload.get("duration_seconds")
    value: dict[str, Any] = {
        "command": str(payload.get("command") or ""),
        "exit_code": exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None,
        "timed_out": bool(payload.get("timed_out")),
        "duration_seconds": float(duration) if isinstance(duration, (int, float)) else None,
    }
    for name in ("on", "worker", "output_digest", "task_base"):
        if payload.get(name):
            value[name] = str(payload[name])
    tail = _bounded_tail(str(payload.get("output_tail") or ""))
    if tail:
        value["output_tail"] = tail
    if payload.get("uncommitted"):
        # It ran in a tree with changes that were not committed: a result of
        # that tree, not of the commit it names.
        value["uncommitted"] = True
    return value


def _command_result(
    found: _StepFacts, run: Run, event_type: str, payload: Mapping[str, Any], at: str | None
) -> None:
    """A command's result as a fact: the test step's with its counts, a command step's without."""

    value = _command_value(payload)
    if event_type == TEST_RUN_EVENT:
        report = payload.get("report")
        value["counts"] = dict(report) if isinstance(report, Mapping) else None
    found.add(
        run,
        COMMAND_RESULT_FACTS[event_type],
        value,
        level=ENGINE_RAN,
        subject=str(payload.get("head_sha") or "") or None,
        at=at,
    )


def _review(
    store: Any,
    found: _StepFacts,
    run: Run,
    payload: Mapping[str, Any],
    events: Sequence[Any],
    *,
    test_command: str,
    at: str | None,
) -> None:
    """A review's verdict, what its record says, and the commands the engine saw it run."""

    reviewed = str(payload.get("head_sha") or "") or None
    found.add(
        run,
        "review.verdict",
        {
            # The run's outcome, as the guard's evidence reads it; the
            # decision as the engine read it from the reviewer's answer.
            "outcome": run.outcome or "",
            "decision": str(payload.get("outcome") or "") or None,
            "review_kind": str(payload.get("review_kind") or "") or None,
            # The criteria the step was given when it started, not the task's now.
            "criteria": payload.get("criteria"),
        },
        level=AGENT_SAID,
        subject=reviewed,
        at=at,
    )
    verdict = _record_fields(run, REVIEW_VERDICT)
    if verdict is None:
        return
    criteria = verdict.get("criteria")
    listed = [
        {"criterion": str(entry.get("criterion") or "").strip(), "status": _text(entry.get("status"))}
        for entry in (criteria if isinstance(criteria, list) else [])
        if isinstance(entry, Mapping)
    ]
    if listed:
        found.add(run, "review.criteria", listed, level=AGENT_SAID, subject=reviewed, at=at)
    tests = [
        {
            "command": str(entry.get("command") or "").strip(),
            "result": _text(entry.get("result")),
            "detail": _text(entry.get("detail")),
        }
        for entry in listed_tests(verdict)
    ]
    if tests:
        found.add(run, "review.tests", tests, level=AGENT_SAID, subject=reviewed, at=at)
    commands = review_commands(store, found.task, run, events, step=found.step)
    for confirmed in confirmed_commands(verdict, commands, test_command=test_command):
        found.add(run, "review.command", confirmed, level=ENGINE_SAW, subject=reviewed, at=at)


def review_commands(
    store: Any, task: Task, run: Run, events: Sequence[Any], *, step: str
) -> list[RanCommand]:
    """The commands the review ran, with their exits: those of its session in this step, as the check reads them."""

    if run.session_id:
        commands = session_runs(store, task.id, step, run.session_id)
        if commands:
            return commands
    return ran_commands((event.event_type, event.payload or {}) for event in events)


def confirmed_commands(
    verdict: Mapping[str, Any], commands: Sequence[RanCommand], *, test_command: str = ""
) -> list[dict[str, Any]]:
    """The commands a verdict cites that the review ran, each with the exit the runner recorded.

    A criterion's ``ran`` and an entry of ``tests`` are confirmed as the
    review check confirms them (``verdict.command_was_run``). A test's exit
    is the one that gives its result (``verdict.exit_of_test``); another
    command's is that of its last run.
    """

    confirmed: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    criteria = verdict.get("criteria")
    for entry in criteria if isinstance(criteria, list) else []:
        if not isinstance(entry, Mapping):
            continue
        ran = entry.get("ran")
        for command in ran if isinstance(ran, list) else []:
            if not isinstance(command, str) or not command.strip() or ("ran", command) in seen:
                continue
            if not command_was_run(command, commands):
                continue
            seen.add(("ran", command))
            last = next(
                (item for item in reversed(commands) if command_was_run(command, [item])), None
            )
            confirmed.append(_confirmed(command, "ran", last))
    for entry in listed_tests(verdict):
        command = str(entry.get("command") or "").strip()
        if ("tests", command) in seen or not command_was_run(command, commands):
            continue
        seen.add(("tests", command))
        last, _ = exit_of_test(command, commands, test_command)
        confirmed.append(_confirmed(command, "tests", last))
    return confirmed


def _confirmed(command: str, cited_as: str, ran: RanCommand | None) -> dict[str, Any]:
    value: dict[str, Any] = {
        "command": command,
        "cited_as": cited_as,
        "exit_code": ran.exit_code if ran is not None else None,
        "failed": ran.failed if ran is not None else None,
    }
    if ran is not None and ran.command != command:
        value["ran"] = ran.command
    return value


def report_claims(fields: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a developer's report says that the engine reads (``report_words``), or None for another shape."""

    criteria = fields.get("criteria")
    if criteria is not None and not isinstance(criteria, list):
        return None
    listed = [
        {
            "criterion": str(entry.get("criterion") or "").strip(),
            "verified": bool(entry.get("verified")),
            "verification": str(entry.get("verification") or "").strip(),
        }
        for entry in criteria or []
        if isinstance(entry, Mapping)
    ]
    not_verified = fields.get("not_verified")
    return {
        "kind": DEVELOPER_REPORT,
        "summary": _text(fields.get("summary")),
        "criteria": listed,
        "not_verified": [str(item) for item in not_verified] if isinstance(not_verified, list) else [],
    }


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


__all__ = [
    "confirmed_commands",
    "earlier_tests_of",
    "facts_of_changes",
    "facts_of_engine_event",
    "facts_of_guard",
    "facts_of_report",
    "facts_of_review",
    "is_engine_run",
    "report_claims",
    "review_commands",
]
