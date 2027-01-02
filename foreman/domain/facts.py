"""The facts of a task's steps, on record with who established them (ADR-0053 decision 3).

A **fact** is one thing a step established: the tests' result, what an
agent's step changed, a review's verdict and the commands confirmed for it,
a person's decision at a gate, a merge, a block and its end. Each says:

- the instance, the step, the visit and the run it belongs to;
- its **name**, from :data:`REGISTRY` (a closed list: a name that is not in
  it is refused);
- its **value**, of the shape its entry gives;
- its **level**, who established it: ``engine_ran`` (the engine ran it and
  read the result), ``engine_saw`` (the engine saw it in an agent's
  session), ``worker_said`` (a worker's statement of what it did on its
  machine), ``agent_said`` (an agent's statement or judgement) or
  ``person_said`` (a named person's decision or statement). An entry names
  the levels it may have, and a fact with another is refused: the tests'
  result is ``engine_ran`` and is never written as said by an agent;
- its **actor**: the role, the person, the worker (``worker:<name>``), or
  ``foreman`` for the engine itself;
- its **subject**, what it is about: a commit by default, or an artefact's
  digest, a dataset's snapshot, a job, or several of them together;
- when.

Facts are written when their step ends (ADR-0038), queued on the task by
:func:`record_fact` and written by the store with the task, in the same
transaction as the step's move where there is one (``store/tasks.py``).
A block's start and its end are written by the store itself, from the task's
record before and after the write (:func:`block_facts`). The rows are a
ledger: nothing deletes or changes one, and pruning old runs and events
leaves them.

The guide's topic ``docs/guide/the-ledger-of-facts.md`` lists every name,
its levels and when it is written; ``tests/test_facts.py`` holds the two to
the same list.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .models import utc_now_text
from .transitions import commit_of

if TYPE_CHECKING:  # pragma: no cover
    from .blocks import Block
    from .models import Task
    from .transitions import Transition
    from .workflow_instances import SprintPlace

#: The engine ran it and read the result: a test command's exit code, a merge.
ENGINE_RAN = "engine_ran"
#: The engine saw it in an agent's session: the commits it made, a command it
#: ran and its exit code.
ENGINE_SAW = "engine_saw"
#: A worker's statement of what it did on its machine, which the server did not
#: see: a message it added to the text a step was handed (FOR-298).
WORKER_SAID = "worker_said"
#: An agent's statement or judgement: a review's verdict, a criterion marked
#: covered, a report's claims.
AGENT_SAID = "agent_said"
#: A named person's decision or statement.
PERSON_SAID = "person_said"

#: Every level, from the strongest to the weakest; the table's check holds the same list.
LEVELS: tuple[str, ...] = (ENGINE_RAN, ENGINE_SAW, WORKER_SAID, AGENT_SAID, PERSON_SAID)

#: The actor of a fact the engine established on its own account.
ENGINE_ACTOR = "foreman"


def worker_actor(name: str | None) -> str:
    """The actor of a fact a worker established: ``worker:<name>``, or ``worker`` when its name is not known."""

    return f"worker:{name}" if name else "worker"

#: What a fact can be about.
SUBJECT_KINDS: tuple[str, ...] = ("commit", "artefact", "dataset", "job")


class FactError(ValueError):
    """A fact that cannot be recorded as asked."""


@dataclass(frozen=True, slots=True)
class Subject:
    """What a fact is about: a commit, an artefact's digest, a dataset's snapshot, a job, or several."""

    commit: str | None = None
    artefact: str | None = None
    dataset: str | None = None
    job: str | None = None

    def as_dict(self) -> dict[str, str]:
        return {
            kind: value
            for kind in SUBJECT_KINDS
            if (value := getattr(self, kind))
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> "Subject":
        data = data or {}
        return cls(**{kind: str(data[kind]) for kind in SUBJECT_KINDS if data.get(kind)})

    @property
    def empty(self) -> bool:
        return not self.as_dict()


def subject_of(subject: "Subject | str | None") -> Subject:
    """A subject from what a caller gives: a :class:`Subject`, a commit's sha, or nothing."""

    if isinstance(subject, Subject):
        return subject
    return Subject(commit=subject or None)


_NONE = type(None)
_TEXT = (str,)
_OPT_TEXT = (str, _NONE)
_INT = (int,)
_OPT_INT = (int, _NONE)
_NUMBER = (int, float, _NONE)
_BOOL = (bool,)
_OPT_BOOL = (bool, _NONE)
_LIST = (list, tuple)
_MAP = (dict,)
_OPT_MAP = (dict, _NONE)


@dataclass(frozen=True, slots=True)
class Shape:
    """The shape of a fact's value: an object with named fields, or a list of such objects.

    ``fields`` must be present, each of one of its types; ``optional`` may
    be. A field of another name is refused: the registry says what a value
    holds, and nothing is added to it unseen.
    """

    fields: Mapping[str, tuple[type, ...]] = field(default_factory=dict)
    optional: Mapping[str, tuple[type, ...]] = field(default_factory=dict)
    #: A list of objects of this shape, rather than one.
    many: bool = False

    def problem(self, value: Any) -> str | None:
        """Why ``value`` does not have this shape, or None when it does."""

        if self.many:
            if not isinstance(value, _LIST):
                return "a list was expected"
            for number, item in enumerate(value, start=1):
                problem = self._object_problem(item)
                if problem is not None:
                    return f"item {number}: {problem}"
            return None
        return self._object_problem(value)

    def _object_problem(self, value: Any) -> str | None:
        if not isinstance(value, Mapping):
            return "an object was expected"
        for name, types in self.fields.items():
            if name not in value:
                return f"{name!r} is missing"
        for name, item in value.items():
            types = self.fields.get(name) or self.optional.get(name)
            if types is None:
                return f"{name!r} is not a field of this fact"
            # A bool is an int to Python: an integer field takes no bool.
            if isinstance(item, bool) and bool not in types:
                return f"{name!r} is {type(item).__name__}, not one of {_names(types)}"
            if not isinstance(item, types):
                return f"{name!r} is {type(item).__name__}, not one of {_names(types)}"
        return None

    def describe(self) -> dict[str, Any]:
        """The shape as the guide and the API name it."""

        return {
            "many": self.many,
            "fields": {name: _names(types) for name, types in self.fields.items()},
            "optional": {name: _names(types) for name, types in self.optional.items()},
        }


def _names(types: tuple[type, ...]) -> str:
    words = {
        str: "text", int: "integer", float: "number", bool: "true or false",
        list: "list", tuple: "list", dict: "object", _NONE: "null",
    }
    return " or ".join(dict.fromkeys(words.get(t, t.__name__) for t in types))


@dataclass(frozen=True, slots=True)
class FactEntry:
    """One name of the registry: what it means, its value's shape, its levels, and when it is written."""

    name: str
    meaning: str
    shape: Shape
    levels: tuple[str, ...]
    written: str


#: What a command's result may also say, on the test step's fact and a
#: command step's alike: where it ran, the digest of its whole output
#: (sha256), the output's last lines, ``task_base`` (the task's merge base
#: given to the command as ``FOREMAN_TASK_BASE``, absent when none was given),
#: and ``uncommitted`` when the tree it ran in had changes that were not
#: committed, or the command itself changed the files git tracks: a result of
#: that tree, not of the commit named.
_COMMAND_OPTIONAL = {
    "duration_seconds": _NUMBER,
    "on": _OPT_TEXT,
    "worker": _OPT_TEXT,
    "output_digest": _OPT_TEXT,
    "output_tail": _OPT_TEXT,
    "task_base": _OPT_TEXT,
    "uncommitted": _BOOL,
}

_CHANGES = {
    "files": _LIST,
    "files_total": _INT,
    "added": _INT,
    "removed": _INT,
}

#: Every name a fact can have (ADR-0053 decision 3). Closed: a fact of a name
#: not here is refused. The guide lists the same.
REGISTRY: dict[str, FactEntry] = {
    entry.name: entry
    for entry in (
        FactEntry(
            "tests.result",
            "What the test step ran and what came of it: the command, its exit code "
            "(null when it timed out or could not be run), whether it timed out, how "
            "long it took, where it ran and the counts read from its JUnit reports "
            "(ADR-0035; null when it wrote none Foreman could read); with the digest "
            "and last lines of its output, the task's base commit given as "
            "`FOREMAN_TASK_BASE` (`task_base`, absent when none was given), and "
            "whether the tree it ran in was not the commit alone (`uncommitted`).",
            Shape(
                fields={"command": _TEXT, "exit_code": _OPT_INT, "timed_out": _BOOL},
                optional={**_COMMAND_OPTIONAL, "counts": _OPT_MAP},
            ),
            (ENGINE_RAN,),
            "when the test step ends; its subject is the commit tested",
        ),
        FactEntry(
            "tests.passed_later",
            "The tests passed on a commit where the same command had failed "
            "(`domain/passed_later.py`): the command, which run of it on the commit passed "
            "(`run_number`), each earlier run that did not pass with how it ended "
            "(`tests_failed`, `no_test_named`, `timed_out` or `not_run`), and the tests that "
            "changed their answer: named as failed then, and shown to pass now. Runs in a tree "
            "that was not the commit alone are not compared.",
            Shape(
                fields={"command": _TEXT, "run_number": _INT, "failures": _LIST, "changed_tests": _LIST}
            ),
            (ENGINE_RAN,),
            "with the passing `tests.result` it is about; its subject is the commit tested",
        ),
        FactEntry(
            "tests.plan_checks",
            "Whether the test checks of the task's applied plan ran and passed "
            "(`domain/plan_checks.py`): the plan's run, and each check with its criterion, the "
            "test it names (`how`), its outcome as the reports give it (`passed`, `failed`, "
            "`skipped`, `absent`, or `not_matched` when Foreman could not tell) and why. "
            "`outcome` is `failed` when a check failed, was skipped or is absent, which fails the "
            "step; else `not_matched` when one could not be told; else `passed`. "
            "`uncommitted` as for the result it is written with.",
            Shape(
                fields={"plan_run_id": _TEXT, "outcome": _TEXT, "checks": _LIST},
                optional={"uncommitted": _BOOL},
            ),
            (ENGINE_RAN,),
            "with the `tests.result` of a run that ended by itself, for a task whose applied plan has "
            "a `test` check; its subject is the commit tested",
        ),
        FactEntry(
            "tests.plan_checks_before",
            "Whether the test checks of a plan were shown to fail before the work "
            "(`domain/plan_checks_before.py`): the plan's run, and each check with its criterion, "
            "the test it names (`how`), its outcome (`failed`, as it must; `passed`, `skipped`, "
            "`absent`; `not_matched` when Foreman could not tell; `not_run`), why, and the text of "
            "its failure (`failure`). `outcome` is `shown` when each failed; `sent_back` when one "
            "passed, was skipped or did not run, and the plan went back to the planner; else "
            "`not_shown`. `why` says why they were not run; a check shown at an earlier commit, its "
            "file unchanged, then names it (`shown_at`). `uncommitted` as for `tests.result`.",
            Shape(
                fields={"plan_run_id": _TEXT, "outcome": _TEXT, "checks": _LIST},
                optional={
                    **_COMMAND_OPTIONAL,
                    "command": _TEXT,
                    "exit_code": _OPT_INT,
                    "timed_out": _BOOL,
                    "why": _TEXT,
                },
            ),
            (ENGINE_RAN, ENGINE_SAW),
            "after a planner's step whose plan has a `test` check, before the plan is applied: "
            "`engine_ran` when the checks were run, `engine_saw` when they were not; its subject is "
            "the planner's commit",
        ),
        FactEntry(
            "command.result",
            "What a command step ran and what came of it (ADR-0053 decision 4): the "
            "command, its exit code (null when it timed out or could not be run), "
            "whether it timed out, how long it took, where it ran, the digest of its "
            "whole output (sha256) and the output's last lines, the task's base commit "
            "given as `FOREMAN_TASK_BASE` (`task_base`, absent when none was given); "
            "and whether the tree it ran in was not the commit alone (`uncommitted`).",
            Shape(
                fields={"command": _TEXT, "exit_code": _OPT_INT, "timed_out": _BOOL},
                optional=dict(_COMMAND_OPTIONAL),
            ),
            (ENGINE_RAN,),
            "when a command step ends; its subject is the commit it ran on",
        ),
        FactEntry(
            "step.changes",
            "What an agent's step changed on the task branch: the commit it started "
            "from and the one it ended on, whether it started from the default branch, "
            "and the files (at most 200) with the lines added and removed (ADR-0038).",
            Shape(
                fields={"from_sha": _TEXT, "to_sha": _TEXT, **_CHANGES},
                optional={"from_default_branch": _OPT_BOOL},
            ),
            (ENGINE_SAW,),
            "when an agent's step that moved the branch ends; its subject is the commit it ended on",
        ),
        FactEntry(
            "step.given",
            "What an agent's step was given (`domain/given.py`): the whole prompt's digest "
            "(SHA-256) and size in bytes; each named part it was assembled from, in order, "
            "with its digest, its size and the records it came from (the role, a document "
            "the task rests on at its commit, the run whose words it carries, a person's "
            "note or answer, or each operational note by id); the files the engine wrote "
            "for it to read under the context directory, with theirs; whether it went to "
            "a session the step resumes; and, for a step that resumes one, the whole prompt "
            "it starts with if the backend refuses the session. The run keeps both texts "
            "(`runs.prompt_text`, `runs.fallback_text`), each the one its digest is of.",
            Shape(
                fields={"digest": _TEXT, "size": _INT, "parts": _LIST, "files": _LIST},
                optional={"resumes_session": _BOOL, "fallback": _OPT_MAP},
            ),
            (ENGINE_RAN,),
            "when the step's prompt is handed to the backend or queued for a worker, before "
            "the agent starts, so a step that is lost has it too (and again on claim if a "
            "worker's machine notes change what is handed to that worker); its subject is "
            "the commit the step starts from and the prompt's digest",
        ),
        FactEntry(
            "step.sent",
            "What the attempts of an agent's run were sent, when the engine's own retry "
            "sent anything but the prompt `step.given` describes (`engine/step_given.py`): "
            "for each attempt, which text it was sent (`prompt`, `fallback` when the backend "
            "refused the session, `resume_message` when the runner asked the session to go "
            "on after a failure of its own) and that text's digest and size. The engine "
            "chose each; what a worker added on its machine is `step.added`.",
            Shape(fields={"attempts": _LIST}),
            (ENGINE_RAN,),
            "when the run's agent ends, if an attempt was sent anything but the prompt as it "
            "was handed over; its subject is the commit the step started from and the first "
            "attempt's digest",
        ),
        FactEntry(
            "step.added",
            "What a worker says it added, on its machine, to the text an attempt of an "
            "agent's run was handed (FOR-298): the attempt, each message added after the "
            "text (its name, place, digest and size; a note about conflict markers in its "
            "checkout), and the digest and size of the text the worker says the agent was "
            "sent. The worker's word, by the worker (`worker:<name>`): the server did not "
            "see the text, and the run keeps the text it handed over (`step.given`'s).",
            Shape(fields={"attempt": _INT, "added": _LIST, "digest": _TEXT, "size": _INT}),
            (WORKER_SAID,),
            "when the run's agent ends, one for each attempt a worker reported a part for "
            "(`agent.given_part`); its subject is the commit the step started from and the "
            "digest of the text the worker says it sent",
        ),
        FactEntry(
            "review.verdict",
            "A review's decision (approve, deny, steer, escalate) and the kind of "
            "review its role declares (code, security, or none), and the acceptance "
            "criteria it judged: the ones its step was given when it started, by digest "
            "and text (`domain/judged_criteria.py`; none in a verdict recorded before that).",
            Shape(
                fields={"outcome": _TEXT},
                optional={"review_kind": _OPT_TEXT, "decision": _OPT_TEXT, "criteria": _OPT_MAP},
            ),
            (AGENT_SAID,),
            "when a decision role's step ends with a decision; its subject is the branch head it decided on",
        ),
        FactEntry(
            "review.criteria",
            "The acceptance criteria as the review's verdict lists them, each with "
            "the status the reviewer gave it (verified, judgement, or another).",
            Shape(fields={"criterion": _TEXT, "status": _OPT_TEXT}, many=True),
            (AGENT_SAID,),
            "when a review whose verdict record lists criteria ends",
        ),
        FactEntry(
            "review.tests",
            "The test commands the review's verdict says it ran, each with the "
            "result the reviewer gives it (passed, failed, could_not_run).",
            Shape(fields={"command": _TEXT, "result": _OPT_TEXT}, optional={"detail": _OPT_TEXT}, many=True),
            (AGENT_SAID,),
            "when a review whose verdict record lists tests ends",
        ),
        FactEntry(
            "review.command",
            "A command the review's verdict cites (under a criterion's `ran`, or "
            "under `tests`) that the engine saw the review run, with the exit code "
            "the runner recorded for it (null when none was recorded).",
            Shape(
                fields={"command": _TEXT, "cited_as": _TEXT, "exit_code": _OPT_INT},
                optional={"failed": _OPT_BOOL, "ran": _OPT_TEXT},
            ),
            (ENGINE_SAW,),
            "when a review ends: one fact per cited command the review check confirms "
            "(`foreman/engine/verdict.py`)",
        ),
        FactEntry(
            "report.claims",
            "What an agent's report says that the engine reads: for a developer's "
            "report, each criterion with whether the developer says it is verified "
            "and how, and what was not verified.",
            Shape(
                fields={"kind": _TEXT},
                optional={"criteria": _LIST, "not_verified": _LIST, "summary": _OPT_TEXT},
            ),
            (AGENT_SAID,),
            "when an agent's step that returns a developer's report ends",
        ),
        FactEntry(
            "gate.decision",
            "A person's decision at a human gate (approve or deny), with their note, or the "
            "manager's own while a person has put it in charge: it sends back and never approves "
            "a task. A gate a setting answered (`merge_approval=auto`) has none: its move "
            "says `policy`.",
            Shape(fields={"decision": _TEXT}, optional={"note": _OPT_TEXT, "policy": _OPT_TEXT}),
            (AGENT_SAID, PERSON_SAID),
            "when a person decides at a gate (`person_said`), or the manager in charge "
            "(`agent_said`); its subject is the commit decided on",
        ),
        FactEntry(
            "merge.guard",
            "The merge guard's evaluation of the merge step's declared requirements "
            "against the ledger for the commit to be merged (ADR-0053 decision 3): "
            "whether the guard allowed the merge (`passed`), each declared requirement "
            "with its status (`met`, `passed_over`, `unmet`, or `not_applicable`), "
            "the level required, and the fact or policy that met it, the person who "
            "passed it over, or why it was unmet; and any other check that refused.",
            Shape(
                fields={"passed": _BOOL, "requirements": _LIST},
                optional={"other_refusals": _LIST},
            ),
            (ENGINE_RAN,),
            "when the merge guard evaluates a commit before merging (whether it allows "
            "or refuses); its subject is the commit evaluated",
        ),
        FactEntry(
            "merge.landed",
            "A merge onto the default branch: its commit, the target, the target's "
            "commit before it, and what it brought (the commits, at most 50, and the "
            "files with lines added and removed); for work another merge carried, "
            "the carrying commit. A merge a person made outside the engine and "
            "recorded with `foreman task done` is theirs.",
            Shape(
                fields={"sha": _TEXT, "target": _TEXT},
                optional={
                    "target_before": _OPT_TEXT,
                    "branch": _OPT_TEXT,
                    "branch_head": _OPT_TEXT,
                    "commits": _LIST,
                    "commits_total": _INT,
                    "changes": _OPT_MAP,
                    "carried_by": _OPT_TEXT,
                },
            ),
            (ENGINE_RAN, PERSON_SAID),
            "when the merge step lands the branch (`engine_ran`), or a person records "
            "a hand merge (`person_said`); its subject is the merge commit",
        ),
        FactEntry(
            "merge.corrected",
            "A person's correction of which commit is recorded as the task's merge: the "
            "commit it is now, with what `merge.landed` says of one, the reason, and the "
            "earlier record it replaces (its commit, time and event), which is kept.",
            Shape(
                fields={"sha": _TEXT, "target": _TEXT, "reason": _TEXT, "earlier": _MAP},
                optional={
                    "merged_at": _OPT_TEXT,
                    "target_before": _OPT_TEXT,
                    "branch": _OPT_TEXT,
                    "branch_head": _OPT_TEXT,
                    "commits": _LIST,
                    "commits_total": _INT,
                    "changes": _OPT_MAP,
                },
            ),
            (PERSON_SAID,),
            "when a person corrects a merged task's recorded merge (`foreman task "
            "correct-merge`); its subject is the merge commit it names",
        ),
        FactEntry(
            "sprint.tag",
            "The close of a sprint tagged the default branch (spec 6.4, ADR-0036): the "
            "tag and the commit it points at, and the remote it was pushed to, if any.",
            Shape(fields={"tag": _TEXT, "sha": _TEXT}, optional={"remote": _OPT_TEXT}),
            (ENGINE_RAN,),
            "when a sprint's close step makes its checkpoint; its subject is the tagged commit",
        ),
        FactEntry(
            "sprint.commit",
            "The close of a sprint committed onto the default branch: its checkpoint "
            "note, the changelog folded from the change files, and the generated copies "
            "(ADR-0040), as one commit; the paths it wrote.",
            Shape(
                fields={"sha": _TEXT, "paths": _LIST},
                optional={"note_path": _OPT_TEXT, "changelog_path": _OPT_TEXT},
            ),
            (ENGINE_RAN,),
            "when a sprint's close step commits its note, changelog or copies; its subject "
            "is the commit",
        ),
        FactEntry(
            "tasks.created",
            "A step of a sprint's workflow created tasks in the sprint (ADR-0053 decision 5), "
            "accepted by the step: each task's id, key and title; whether they were made from "
            "the step's declaration (`template`) or from a check's recorded failure "
            "(`failure`, with the check's step, its fact's id and the merges since it last "
            "passed); and the step's cap with how many it had created before.",
            Shape(
                fields={"tasks": _LIST, "made_from": _TEXT, "cap": _INT, "created_before": _INT},
                optional={"failed_step": _OPT_TEXT, "failure_fact": _OPT_TEXT, "merges": _LIST},
            ),
            (ENGINE_RAN,),
            "when a creating step of a sprint's workflow ends `created`; its subject is the "
            "default branch's head",
        ),
        FactEntry(
            "block.started",
            "The task was blocked: the block's kind (`domain/blocks.py`), its scope, "
            "the step Unblock resumes at, and the reason a person reads.",
            Shape(
                fields={"kind": _TEXT},
                optional={"scope": _OPT_TEXT, "resume_at": _OPT_TEXT, "reason": _OPT_TEXT, "replaced": _OPT_TEXT},
            ),
            (ENGINE_RAN, AGENT_SAID, PERSON_SAID),
            "when the task's record says blocked, in the write that says it: "
            "`engine_ran` for a block the engine made, `agent_said` for an agent's "
            "blocker or question and the manager's Block, `person_said` for a person's",
        ),
        FactEntry(
            "block.ended",
            "The task's block ended: the block's kind and how it ended (the task's "
            "status after it, and the move that ended it).",
            Shape(fields={"kind": _TEXT, "status": _TEXT}, optional={"how": _OPT_TEXT}),
            (ENGINE_RAN, AGENT_SAID, PERSON_SAID),
            "when the task's record leaves blocked, in the write that says it: "
            "`person_said` when a person ended it (Unblock, a gate's answer, a "
            "question answered, a cancel), `agent_said` when the manager in charge did, "
            "else `engine_ran` (a setting that let a gate go, the engine itself)",
        ),
    )
}


@dataclass(frozen=True, slots=True)
class Fact:
    """One fact of a task's step, as the ledger keeps it."""

    id: str
    project_id: str
    owner_kind: str
    owner_id: str
    name: str
    value: Any
    level: str
    actor: str
    at: str
    step: str | None = None
    visit: int | None = None
    run_id: str | None = None
    subject: Subject = field(default_factory=Subject)
    #: The workflow instance; the store fills it in, in the transaction that writes the row.
    instance_id: str | None = None
    #: The order the ledger lists an owner's facts in; the store numbers it.
    seq: int | None = field(default=None, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "seq": self.seq,
            "instance_id": self.instance_id,
            "step": self.step,
            "visit": self.visit,
            "run_id": self.run_id,
            "name": self.name,
            "value": self.value,
            "level": self.level,
            "actor": self.actor,
            "subject": self.subject.as_dict(),
            "at": self.at,
        }


def check_fact(name: str, value: Any, level: str, actor: str | None) -> FactEntry:
    """The registry's entry for ``name``, once ``value``, ``level`` and ``actor`` hold for it.

    Raises :class:`FactError` for a name not in the registry, a level its
    entry does not allow, a value of another shape, or no actor.
    """

    entry = REGISTRY.get(name)
    if entry is None:
        raise FactError(f"No fact is named {name!r}; the registry has: {', '.join(REGISTRY)}.")
    if level not in LEVELS:
        raise FactError(f"Who established a fact is one of {', '.join(LEVELS)}, not {level!r}.")
    if level not in entry.levels:
        raise FactError(
            f"The fact {name!r} is established as {' or '.join(entry.levels)}; "
            f"it cannot be written as {level}."
        )
    problem = entry.shape.problem(value)
    if problem is not None:
        raise FactError(f"The value of {name!r} does not have its shape: {problem}.")
    if not (actor or "").strip():
        raise FactError(f"The fact {name!r} names who established it (a role, a person, or foreman).")
    return entry


def make_fact(
    *,
    project_id: str,
    owner_id: str,
    name: str,
    value: Any,
    level: str,
    actor: str,
    step: str | None = None,
    visit: int | None = None,
    run_id: str | None = None,
    subject: "Subject | str | None" = None,
    at: str | None = None,
    owner_kind: str = "task",
) -> Fact:
    """A fact, checked against the registry (:func:`check_fact`)."""

    check_fact(name, value, level, actor)
    return Fact(
        id=f"fact-{uuid4().hex}",
        project_id=project_id,
        owner_kind=owner_kind,
        owner_id=owner_id,
        name=name,
        value=_plain(value),
        level=level,
        actor=actor.strip(),
        at=at or utc_now_text(),
        step=step,
        visit=visit,
        run_id=run_id,
        subject=subject_of(subject),
    )


def _plain(value: Any) -> Any:
    """``value`` with tuples as lists, as JSON will give it back."""

    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def record_fact(
    task: "Task | SprintPlace",
    name: str,
    value: Any,
    *,
    level: str,
    actor: str,
    step: str | None = None,
    visit: int | None = None,
    run_id: str | None = None,
    subject: "Subject | str | None" = None,
    at: str | None = None,
) -> Fact:
    """Queue a fact of ``task`` (a task, or a sprint's place) on it, for the store to write with it.

    The store writes the queued facts in the transaction that writes the
    task, the step's move with them where there is one. ``visit`` defaults
    to the number of the step's latest visit (``Task.visit_number``), not
    the cap's count, which is given back and set back (FOR-F120).
    """

    if visit is None:
        visit = task.visit_number(step)
    fact = make_fact(
        project_id=task.project_id,
        owner_id=task.owner_id,
        owner_kind=task.owner_kind,
        name=name,
        value=value,
        level=level,
        actor=actor,
        step=step,
        visit=visit,
        run_id=run_id,
        subject=subject,
        at=at,
    )
    task.pending_facts.append(fact)
    return fact


# --- A block's start and end, from the task's record before and after a write.

#: Block kinds an agent's word caused: its blocker, its question.
_AGENT_KINDS = frozenset({"agent_blocker", "question"})


def _who_moved(moves: Sequence["Transition"]) -> "Transition | None":
    """The last move of a write that a person (or a setting) made, if any."""

    for move in reversed(moves):
        if move.actor and move.made_by in ("override", "policy", "step"):
            return move
    return None


def said_level(actor: str | None) -> str:
    """How sure a decision is known: a person's, or an agent's when ``actor`` is one (the manager in charge)."""

    return AGENT_SAID if (actor or "").startswith("agent:") else PERSON_SAID


def block_facts(
    task: "Task",
    *,
    stored_status: str | None,
    stored_block: "Block | None",
    stored_step: str | None,
    moves: Sequence["Transition"],
    requested_by: str | None = None,
    ended_by: str | None = None,
    ended_by_person: bool = True,
    how: str | None = None,
    subject: str | None = None,
) -> list[Fact]:
    """The facts a write of ``task`` makes of its block: a block that starts, or one that ends.

    ``stored_*`` are the task's record before the write, read in its
    transaction; ``moves`` are the moves written with it, whose actor says
    who acted. A block starts when the task becomes blocked, or stays
    blocked with a block of another kind; it ends when the task leaves
    blocked. ``requested_by`` names the person whose waiting Block is applied.
    A write with no move says who ended a block with ``ended_by`` (a person,
    or with ``ended_by_person`` false a setting) and ``how``.

    A block's fact is about the commit the move written with it names; a
    write with no such move gives ``subject``, the commit the task's ledger
    named last (ADR-0053 decision 3).
    """

    facts: list[Fact] = []
    blocked_now = task.status == "blocked"
    was_blocked = stored_status == "blocked"
    mover = _who_moved(moves)
    if blocked_now and task.block is not None and (
        not was_blocked or stored_block is None or stored_block.kind != task.block.kind
    ):
        block = task.block
        if block.kind == "person":
            actor = requested_by or (mover.actor if mover is not None else None) or "unrecorded"
            level = said_level(actor)
        elif block.kind in _AGENT_KINDS:
            level, actor = AGENT_SAID, task.assigned_role or "agent"
        else:
            level, actor = ENGINE_RAN, ENGINE_ACTOR
        step = block.step or stored_step or task.workflow_current_step
        value: dict[str, Any] = {
            "kind": block.kind,
            "scope": block.scope,
            "resume_at": block.resume_at,
            "reason": task.blocked_reason,
        }
        if was_blocked and stored_block is not None:
            value["replaced"] = stored_block.kind
        facts.append(
            _block_fact(
                task, "block.started", value, level=level, actor=actor, step=step, moves=moves, subject=subject
            )
        )
    elif was_blocked and not blocked_now:
        kind = stored_block.kind if stored_block is not None else "unrecorded"
        if ended_by:
            level, actor = (said_level(ended_by) if ended_by_person else ENGINE_RAN), ended_by
        elif mover is not None and mover.made_by != "policy":
            level, actor, how = said_level(mover.actor), mover.actor or "", how or mover.outcome
        elif mover is not None:
            level, actor, how = ENGINE_RAN, mover.actor or ENGINE_ACTOR, how or mover.outcome
        else:
            level, actor = ENGINE_RAN, ENGINE_ACTOR
        step = (stored_block.step if stored_block is not None else None) or stored_step
        facts.append(
            _block_fact(
                task,
                "block.ended",
                {"kind": kind, "status": task.status, "how": how},
                level=level,
                actor=actor,
                step=step,
                moves=moves,
                subject=subject,
            )
        )
    return facts


def _block_fact(
    task: "Task",
    name: str,
    value: dict[str, Any],
    *,
    level: str,
    actor: str,
    step: str | None,
    moves: Sequence["Transition"],
    subject: str | None = None,
) -> Fact:
    run_id = next((move.run_id for move in reversed(moves) if move.run_id), None)
    subject = next((commit_of(move.subject) for move in reversed(moves) if commit_of(move.subject)), subject)
    return make_fact(
        project_id=task.project_id,
        owner_id=task.id,
        name=name,
        value=value,
        level=level,
        actor=actor,
        step=step,
        visit=task.visit_number(step),
        run_id=run_id,
        subject=subject,
    )


__all__ = [
    "AGENT_SAID",
    "WORKER_SAID",
    "worker_actor",
    "ENGINE_ACTOR",
    "ENGINE_RAN",
    "ENGINE_SAW",
    "Fact",
    "FactEntry",
    "FactError",
    "LEVELS",
    "PERSON_SAID",
    "said_level",
    "REGISTRY",
    "SUBJECT_KINDS",
    "Shape",
    "Subject",
    "block_facts",
    "check_fact",
    "make_fact",
    "record_fact",
    "subject_of",
]
