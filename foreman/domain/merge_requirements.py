"""Named merge requirements, their ledger facts, and their evaluation (ADR-0053 decision 3).

A workflow's ``_builtin:merge`` step declares ``requires``: a list of named
requirements from :data:`REQUIREMENTS` (no expressions). Each entry names:

- the requirement's name,
- the ledger fact names (``domain/facts.py``) it reads,
- the lowest establishment level that meets it (``min_level``),
- whether a project policy transition may answer in a person's place, and
- how to evaluate it against a task's ledger for the commit to be merged.

A workflow may ask for a higher level than the registry's (e.g.
``code_review:person_said``), never a lower one (:func:`level_allowed`).

For tasks that ran before the ledger of facts existed (or unit tests that
build ``CompletionEvidence`` without ledger rows), an evaluator falls back to
the built ``CompletionEvidence`` only when the ledger holds no matching fact
for that requirement. Once the ledger holds any matching fact, the ledger is
the sole authority — including after old runs and events are pruned.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable

from .facts import (
    AGENT_SAID,
    ENGINE_RAN,
    ENGINE_SAW,
    LEVELS,
    PERSON_SAID,
    WORKER_SAID,
    Fact,
)
from .findings import parse_time
from .judged_criteria import criteria_changed
from .merge_checks import CRITERIA_CHANGED, PROOF_CHECKS, PassOver
from .models import CompletionEvidence
from .plan_checks import PLAN_CHECKS, checks_failed, evidence_text
from .transitions import POLICY, Transition, commit_of

#: Strength order of establishment levels: higher rank meets a lower requirement,
#: and a workflow may only ask for a level at least as strong as the registry's.
LEVEL_RANK: dict[str, int] = {
    AGENT_SAID: 1,
    WORKER_SAID: 2,
    PERSON_SAID: 3,
    ENGINE_SAW: 4,
    ENGINE_RAN: 5,
}

#: Task types to which implementation-task merge requirements apply today.
IMPL_TASK_TYPES: frozenset[str] = frozenset({"feature", "fix", "refactor"})

#: The requirement no merge step may leave out (ADR-0053 decision 4).
TESTS_PASSED = "tests_passed"
#: The requirement only a decision at one of the merge's own gates meets.
MERGE_APPROVED = "merge_approved"

#: The fact name the merge guard writes to the ledger (``domain/facts.py``).
MERGE_GUARD_FACT = "merge.guard"


class MergeRequirementError(ValueError):
    """A merge step's ``requires`` declaration that names an unknown requirement or invalid level."""


def level_meets(actual: str, required: str) -> bool:
    """Whether a fact established at ``actual`` meets a requirement asking for ``required``."""

    return actual in LEVEL_RANK and required in LEVEL_RANK and LEVEL_RANK[actual] >= LEVEL_RANK[required]


def level_allowed(asked: str, minimum: str) -> bool:
    """Whether a workflow may ask for ``asked`` on a requirement whose floor is ``minimum``."""

    return level_meets(asked, minimum)


def _short(sha: str) -> str:
    return sha[:7]


def uncommitted_tests_text(tested_sha: str) -> str:
    """Why a test run marked ``uncommitted`` is not the tests of the commit it names."""

    at = f" on {_short(tested_sha)}" if tested_sha else ""
    return f"The tests ran{at} with uncommitted changes, so they do not show the commit itself."


@dataclass(frozen=True, slots=True)
class MergeRequirement:
    """One requirement declared on a ``_builtin:merge`` step."""

    name: str
    #: A level higher than the registry's minimum, or ``None`` for the registry's floor.
    min_level: str | None = None

    @property
    def effective_level(self) -> str:
        spec = REQUIREMENTS[self.name]
        return self.min_level if self.min_level is not None else spec.min_level

    def to_toml(self) -> str:
        """Canonical string form for TOML serialization."""

        spec = REQUIREMENTS.get(self.name)
        if self.min_level is None or (spec is not None and self.min_level == spec.min_level):
            return self.name
        return f"{self.name}:{self.min_level}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "level": self.effective_level,
        }


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    """What a requirement evaluator reads for one merge decision."""

    task_type: str
    has_criteria: bool
    head_sha: str
    facts: Sequence[Fact]
    transitions: Sequence[Transition]
    evidence: CompletionEvidence | None
    #: Active pass-over lookup by check name -> PassOver (or None when not passed over).
    pass_over_for: Callable[[str], PassOver | None]
    #: The gate steps whose approval is this merge's
    #: (``WorkflowDefinition.merge_gates``); an approval elsewhere is not.
    merge_gates: Collection[str] = frozenset()
    #: The task's acceptance criteria as they are now: an approval that
    #: judged others does not count (ADR approval-of-criteria).
    criteria: str | None = None


@dataclass(frozen=True, slots=True)
class RequirementOutcome:
    """The result of evaluating one declared requirement."""

    name: str
    required_level: str
    #: One of ``met``, ``passed_over``, ``unmet``, ``not_applicable``.
    status: str
    #: When met by a ledger fact: its id, name, level, actor, and commit subject.
    fact_id: str | None = None
    fact_name: str | None = None
    level: str | None = None
    actor: str | None = None
    subject: str | None = None
    #: When met by a policy transition or passed over by an override transition.
    transition_id: str | None = None
    #: When met by legacy pre-ledger evidence (no fact row in the ledger).
    source: str | None = None
    #: When passed over: the check name(s) and the person who passed it over.
    check: str | None = None
    passed_over_by: str | None = None
    #: When unmet: ``(check_name, reason)`` pairs in evaluation order.
    refusals: tuple[tuple[str, str], ...] = ()
    #: Short explanation when ``unmet`` or ``not_applicable``.
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "required_level": self.required_level,
            "status": self.status,
        }
        if self.fact_id is not None:
            data["fact_id"] = self.fact_id
        if self.fact_name is not None:
            data["fact_name"] = self.fact_name
        if self.level is not None:
            data["level"] = self.level
        if self.actor is not None:
            data["actor"] = self.actor
        if self.subject is not None:
            data["subject"] = self.subject
        if self.transition_id is not None:
            data["transition_id"] = self.transition_id
        if self.source is not None:
            data["source"] = self.source
        if self.check is not None:
            data["check"] = self.check
        if self.passed_over_by is not None:
            data["passed_over_by"] = self.passed_over_by
        if self.refusals:
            data["checks"] = [name for name, _ in self.refusals]
        if self.reason is not None:
            data["reason"] = self.reason
        return data


@dataclass(frozen=True, slots=True)
class GuardEvaluation:
    """The complete result of evaluating the merge guard for one commit."""

    passed: bool
    commit: str | None
    requirements: tuple[RequirementOutcome, ...]
    #: All refusing ``(check_name, reason)`` pairs in guard order (non-ledger + requirements).
    refusals: tuple[tuple[str, str], ...]
    #: Non-ledger checks that refused or were passed over (for the recorded fact).
    other_refusals: tuple[dict[str, Any], ...] = ()

    def fact_value(self) -> dict[str, Any]:
        """The ``value`` written for the ``merge.guard`` ledger fact."""

        value: dict[str, Any] = {
            "passed": self.passed,
            "requirements": [item.as_dict() for item in self.requirements],
        }
        if self.other_refusals:
            value["other_refusals"] = [dict(item) for item in self.other_refusals]
        return value


@dataclass(frozen=True, slots=True)
class RequirementSpec:
    """One named merge requirement in the registry."""

    name: str
    meaning: str
    facts: tuple[str, ...]
    min_level: str
    evaluator: Callable[[EvaluationContext, str], RequirementOutcome]
    accepts_policy: bool = False
    impl_only: bool = True

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "meaning": self.meaning,
            "facts": list(self.facts),
            "min_level": self.min_level,
            "accepts_policy": self.accepts_policy,
        }


# ── Proof refusal text (ADR-0018, FOR-300) ────────────────────────────────────


def proof_refusal_text(
    evidence: CompletionEvidence,
    *,
    check: str | None = None,
    refusing: Collection[str] | None = None,
) -> str:
    """Say in plain sentences why a merge is refused for lack of proof.

    ``refusing`` names the parts of the proof that refuse (``PROOF_CHECKS``:
    those refusing, less any a person passed over; all of them when ``None``):
    a part passed over is not said. ``check`` heads the text with that part,
    the check the refusal is of; without it the most pressing part that refuses
    heads it.

    The first sentence is the heading a person reads; then the facts, each
    said once; the last says what they can do. The structured evidence is
    unchanged for the API and the reviewer's prompt.
    """

    parts = set(PROOF_CHECKS if refusing is None else refusing)
    rest = "proof" in parts
    head = evidence.head_sha
    tests_stale = rest and evidence.tests_status == "stale"
    review_stale = rest and bool(
        evidence.review_outcome == "approve"
        and evidence.reviewed_sha
        and head
        and evidence.reviewed_sha != head
    )
    tests_uncommitted = rest and evidence.tests_status == "uncommitted"
    tests_failed = rest and evidence.tests_status == "failed"
    tests_not_run = "tests_not_run" in parts and evidence.tests_status == "not_run"
    review_missing = rest and evidence.review_outcome != "approve"
    no_criteria = "missing_acceptance_criteria" in parts and any(
        "no acceptance criteria" in r.lower() for r in evidence.failure_reasons
    )

    details: list[str] = []
    if tests_stale and review_stale and evidence.tested_sha == evidence.reviewed_sha:
        details.append(
            f"Tests and review ran on {_short(evidence.tested_sha)}; the branch is now at {_short(head)}."
        )
    else:
        if tests_stale:
            details.append(f"Tests ran on {_short(evidence.tested_sha)}; the branch is now at {_short(head)}.")
        if review_stale:
            details.append(
                f"Review approved {_short(evidence.reviewed_sha)}; the branch is now at {_short(head)}."
            )
    if tests_uncommitted:
        details.append(uncommitted_tests_text(evidence.tested_sha))
    if tests_failed:
        code = evidence.test_exit_code
        if code == 0 and evidence.tests_plan_checks:
            details.append(evidence.tests_plan_checks)
        else:
            details.append(
                f"The tests failed with exit code {code}." if code is not None else "The tests failed."
            )
    if review_missing and not review_stale:
        details.append("No code review has approved the latest change.")
    if tests_not_run:
        details.append("The tests have not run.")
    if no_criteria:
        details.append("The task has no acceptance criteria.")

    if check == "missing_acceptance_criteria" and no_criteria:
        heading = "Not merged: the task has no acceptance criteria."
        step = "Add acceptance criteria to the task, then unblock it."
    elif check == "tests_not_run" and tests_not_run:
        heading = "Not merged: the tests have not run."
        step = "Unblock it to run the tests."
    elif tests_stale or review_stale:
        what = (
            "tested and reviewed" if tests_stale and review_stale else "tested" if tests_stale else "reviewed"
        )
        heading = f"Not merged: the branch changed after it was {what}."
        step = "Unblock it to test and review it again."
    elif tests_uncommitted:
        heading = "Not merged: the tests ran with uncommitted changes."
        step = "Unblock it to test it again."
    elif tests_failed:
        heading = "Not merged: the tests failed."
        step = "Send it back to fix the tests."
    elif review_missing:
        heading = "Not merged: no code review approved the latest change."
        step = "Unblock it to have the change reviewed."
    elif tests_not_run:
        heading = "Not merged: the tests have not run."
        step = "Unblock it to run the tests."
    elif no_criteria:
        heading = "Not merged: the task has no acceptance criteria."
        step = "Add acceptance criteria to the task, then unblock it."
    else:
        heading = "Not merged: the checks have not all passed."
        step = "Unblock it to run the checks again."
    return " ".join([heading, *details, step])


# ── Requirement evaluators ───────────────────────────────────────────────────


def _passed_over_outcome(name: str, required_level: str, passed: PassOver) -> RequirementOutcome:
    return RequirementOutcome(
        name=name,
        required_level=required_level,
        status="passed_over",
        check=passed.check,
        passed_over_by=passed.actor,
        transition_id=passed.transition_id,
        subject=passed.commit,
    )


def _eval_tests_passed(ctx: EvaluationContext, required_level: str) -> RequirementOutcome:
    """Evaluate ``tests_passed`` from the ledger's latest ``tests.result`` fact."""

    test_facts = [fact for fact in ctx.facts if fact.name == "tests.result"]
    if test_facts:
        latest = test_facts[-1]
        value = latest.value if isinstance(latest.value, Mapping) else {}
        tested_sha = latest.subject.commit or ""
        head = ctx.head_sha
        stale = bool(tested_sha and head and tested_sha != head)
        # A run in a tree that was not the commit alone is no result of it (FOR-F203).
        uncommitted = bool(value.get("uncommitted"))
        # The plan's checks are read with the result of their own run (FOR-398).
        checks = next(
            (
                fact.value
                for fact in reversed(ctx.facts)
                if fact.name == PLAN_CHECKS and latest.run_id and fact.run_id == latest.run_id
            ),
            None,
        )
        passed = (
            value.get("exit_code") == 0 and not value.get("timed_out") and not checks_failed(checks)
        )
        if passed and not stale and not uncommitted and level_meets(latest.level, required_level):
            return RequirementOutcome(
                name="tests_passed",
                required_level=required_level,
                status="met",
                fact_id=latest.id,
                fact_name=latest.name,
                level=latest.level,
                actor=latest.actor,
                subject=tested_sha or head or None,
            )
        override = ctx.pass_over_for("proof")
        if override is not None:
            return _passed_over_outcome("tests_passed", required_level, override)
        if stale:
            reason = f"Tests ran on {_short(tested_sha)}; the branch is now at {_short(head)}."
        elif uncommitted:
            reason = uncommitted_tests_text(tested_sha)
        elif not passed:
            code = value.get("exit_code")
            if code == 0 and checks_failed(checks):
                reason = evidence_text(checks)
            else:
                reason = f"The tests failed with exit code {code}." if code is not None else "The tests failed."
        else:
            reason = (
                f"Tests were established at {latest.level}, below the required {required_level}."
            )
        return RequirementOutcome(
            name="tests_passed",
            required_level=required_level,
            status="unmet",
            refusals=(("proof", reason),),
            reason=reason,
        )

    # Legacy fallback for pre-ledger tasks and tests that only construct CompletionEvidence.
    ev = ctx.evidence
    if ev is not None and (ev.tests_status != "not_run" or ev.proof_status == "passed"):
        if (ev.tests_status == "passed" or ev.proof_status == "passed") and level_meets(
            ENGINE_RAN, required_level
        ):
            return RequirementOutcome(
                name="tests_passed",
                required_level=required_level,
                status="met",
                fact_name="tests.result",
                level=ENGINE_RAN,
                actor="_builtin:run_tests",
                subject=ev.tested_sha or ev.head_sha or None,
                source="legacy_evidence",
            )
        override = ctx.pass_over_for("proof")
        if override is not None:
            return _passed_over_outcome("tests_passed", required_level, override)
        reason = proof_refusal_text(ev, check="proof", refusing=("proof",))
        return RequirementOutcome(
            name="tests_passed",
            required_level=required_level,
            status="unmet",
            refusals=(("proof", reason),),
            reason=reason,
        )

    override = ctx.pass_over_for("tests_not_run")
    if override is not None:
        return _passed_over_outcome("tests_passed", required_level, override)
    reason = "The tests have not run."
    return RequirementOutcome(
        name="tests_passed",
        required_level=required_level,
        status="unmet",
        refusals=(("tests_not_run", reason),),
        reason=reason,
    )


def _of_the_criteria(
    ctx: EvaluationContext, verdict: Mapping[str, Any], evaluated: RequirementOutcome, review: str
) -> RequirementOutcome:
    """``evaluated``, unless the approval judged other criteria than the task has now.

    An approval is of the commit and of the criteria the review was given
    when it started. The check has a name of its own, read beside the others:
    passing over the proof, or an older commit, does not let it through. A
    verdict that names no criteria was recorded before this and counts as it did.
    """

    if verdict.get("outcome") != "approve" or not criteria_changed(verdict, ctx.criteria):
        return evaluated
    override = ctx.pass_over_for(CRITERIA_CHANGED)
    if override is not None:
        if evaluated.status != "met":
            return evaluated
        return _passed_over_outcome(evaluated.name, evaluated.required_level, override)
    reason = (
        f"The task's acceptance criteria changed after the {review} that approved it started: "
        "the approval is of the earlier criteria."
    )
    return RequirementOutcome(
        name=evaluated.name,
        required_level=evaluated.required_level,
        status="unmet",
        refusals=(*evaluated.refusals, (CRITERIA_CHANGED, reason)),
        reason=reason,
    )


def _eval_code_review(ctx: EvaluationContext, required_level: str) -> RequirementOutcome:
    """Evaluate ``code_review`` from the ledger's latest ``review.verdict`` with ``review_kind='code'``."""

    verdicts = [
        fact
        for fact in ctx.facts
        if fact.name == "review.verdict"
        and isinstance(fact.value, Mapping)
        and (fact.value.get("review_kind") or "code") == "code"
    ]
    if verdicts:
        latest = verdicts[-1]
        value = latest.value if isinstance(latest.value, Mapping) else {}
        outcome = str(value.get("outcome") or "")
        reviewed_sha = latest.subject.commit or ""
        head = ctx.head_sha
        stale = bool(outcome == "approve" and reviewed_sha and head and reviewed_sha != head)
        if outcome == "approve" and not stale and level_meets(latest.level, required_level):
            evaluated = RequirementOutcome(
                name="code_review",
                required_level=required_level,
                status="met",
                fact_id=latest.id,
                fact_name=latest.name,
                level=latest.level,
                actor=latest.actor,
                subject=reviewed_sha or head or None,
            )
        else:
            evaluated = _unmet_code_review(
                ctx,
                required_level,
                outcome=outcome,
                stale=stale,
                reviewed_sha=reviewed_sha,
                level_too_low=(outcome == "approve" and not stale),
                actual_level=latest.level,
            )
        return _of_the_criteria(ctx, value, evaluated, "code review")

    # Legacy fallback for pre-ledger tasks and synthetic CompletionEvidence tests.
    ev = ctx.evidence
    if ev is not None and ev.review_outcome:
        outcome = ev.review_outcome
        reviewed_sha = ev.reviewed_sha
        head = ctx.head_sha or ev.head_sha
        stale = bool(outcome == "approve" and reviewed_sha and head and reviewed_sha != head)
        if outcome == "approve" and not stale and level_meets(AGENT_SAID, required_level):
            return RequirementOutcome(
                name="code_review",
                required_level=required_level,
                status="met",
                fact_name="review.verdict",
                level=AGENT_SAID,
                actor="code_reviewer",
                subject=reviewed_sha or head or None,
                source="legacy_evidence",
            )
        return _unmet_code_review(
            ctx,
            required_level,
            outcome=outcome,
            stale=stale,
            reviewed_sha=reviewed_sha,
            level_too_low=(outcome == "approve" and not stale),
            actual_level=AGENT_SAID,
        )

    return _unmet_code_review(ctx, required_level, outcome="", stale=False, reviewed_sha="")


def _unmet_code_review(
    ctx: EvaluationContext,
    required_level: str,
    *,
    outcome: str,
    stale: bool,
    reviewed_sha: str,
    level_too_low: bool = False,
    actual_level: str = "",
) -> RequirementOutcome:
    """Map an unmet code review into the exact check name(s) the guard refuses by."""

    head = ctx.head_sha
    if stale:
        override = ctx.pass_over_for("proof")
        if override is not None:
            return _passed_over_outcome("code_review", required_level, override)
        reason = f"Review approved {_short(reviewed_sha)}; the branch is now at {_short(head)}."
        return RequirementOutcome(
            name="code_review",
            required_level=required_level,
            status="unmet",
            refusals=(("proof", reason),),
            reason=reason,
        )

    if level_too_low:
        override = ctx.pass_over_for("code_review")
        if override is not None:
            return _passed_over_outcome("code_review", required_level, override)
        reason = (
            f"Code review was established at {actual_level}, below the required {required_level}. "
            "Blocking merge until code review meets the required level."
        )
        return RequirementOutcome(
            name="code_review",
            required_level=required_level,
            status="unmet",
            refusals=(("code_review", reason),),
            reason=reason,
        )

    # Not approved: code_review always refuses; when acceptance criteria exist,
    # proof also refuses (criteria are covered once code review approves, ADR-0018).
    needed: list[tuple[str, str]] = []
    if ctx.has_criteria:
        needed.append(("proof", "Acceptance criteria are covered once code review approves."))
    needed.append(
        (
            "code_review",
            f"Code review not approved (outcome: {outcome!r}). "
            "Blocking merge until code review approves.",
        )
    )
    remaining: list[tuple[str, str]] = []
    passed: PassOver | None = None
    for check_name, reason in needed:
        override = ctx.pass_over_for(check_name)
        if override is not None:
            passed = override
        else:
            remaining.append((check_name, reason))
    if not remaining and passed is not None:
        return _passed_over_outcome("code_review", required_level, passed)
    return RequirementOutcome(
        name="code_review",
        required_level=required_level,
        status="unmet",
        refusals=tuple(remaining),
        reason=remaining[-1][1],
    )


def _ledger_security_review(
    ctx: EvaluationContext, required_level: str, latest: Fact, value: Mapping[str, Any]
) -> RequirementOutcome:
    """The ledger's latest security verdict read for its outcome, commit and level."""

    outcome = str(value.get("outcome") or "")
    reviewed_sha = latest.subject.commit or ""
    head = ctx.head_sha
    stale = bool(outcome == "approve" and reviewed_sha and head and reviewed_sha != head)
    if outcome == "approve" and not stale and level_meets(latest.level, required_level):
        return RequirementOutcome(
            name="security_review",
            required_level=required_level,
            status="met",
            fact_id=latest.id,
            fact_name=latest.name,
            level=latest.level,
            actor=latest.actor,
            subject=reviewed_sha or head or None,
        )
    override = ctx.pass_over_for("security_review")
    if override is not None:
        return _passed_over_outcome("security_review", required_level, override)
    if stale:
        reason = (
            f"Security review approved {_short(reviewed_sha)}; the branch is now at {_short(head)}. "
            "Blocking merge until security review approves."
        )
    elif outcome == "approve":
        reason = (
            f"Security review was established at {latest.level}, below the required {required_level}. "
            "Blocking merge until security review meets the required level."
        )
    else:
        reason = (
            f"Security review not approved (outcome: {outcome!r}). "
            "Blocking merge until security review approves."
        )
    return RequirementOutcome(
        name="security_review",
        required_level=required_level,
        status="unmet",
        refusals=(("security_review", reason),),
        reason=reason,
    )


def _eval_security_review(ctx: EvaluationContext, required_level: str) -> RequirementOutcome:
    """Evaluate ``security_review`` from the ledger's latest ``review.verdict`` with ``review_kind='security'``."""

    verdicts = [
        fact
        for fact in ctx.facts
        if fact.name == "review.verdict"
        and isinstance(fact.value, Mapping)
        and fact.value.get("review_kind") == "security"
    ]
    if verdicts:
        latest = verdicts[-1]
        value = latest.value if isinstance(latest.value, Mapping) else {}
        return _of_the_criteria(
            ctx, value, _ledger_security_review(ctx, required_level, latest, value), "security review"
        )

    # Legacy fallback for pre-ledger tasks and synthetic CompletionEvidence tests.
    ev = ctx.evidence
    outcome = ev.security_review_outcome if ev is not None else ""
    reviewed_sha = ev.security_reviewed_sha if ev is not None else ""
    head = ctx.head_sha or (ev.head_sha if ev is not None else "")
    if outcome == "approve" and level_meets(AGENT_SAID, required_level):
        return RequirementOutcome(
            name="security_review",
            required_level=required_level,
            status="met",
            fact_name="review.verdict",
            level=AGENT_SAID,
            actor="security_reviewer",
            subject=reviewed_sha or head or None,
            source="legacy_evidence",
        )
    override = ctx.pass_over_for("security_review")
    if override is not None:
        return _passed_over_outcome("security_review", required_level, override)
    if outcome == "approve":
        reason = (
            f"Security review was established at {AGENT_SAID}, below the required {required_level}. "
            "Blocking merge until security review meets the required level."
        )
    else:
        reason = (
            f"Security review not approved (outcome: {outcome!r}). "
            "Blocking merge until security review approves."
        )
    return RequirementOutcome(
        name="security_review",
        required_level=required_level,
        status="unmet",
        refusals=(("security_review", reason),),
        reason=reason,
    )


def _later(at: str, than: str) -> bool:
    """Whether the recorded time ``at`` is after ``than``.

    Compared as times: the store leaves the fraction out of a time on an exact
    second, so as text ``10:00:00Z`` sorts after ``10:00:00.5Z``. A time that
    cannot be read is after nothing, so it takes no decision's place.
    """

    moment, other = parse_time(at), parse_time(than)
    return moment is not None and other is not None and moment > other


def _eval_merge_approved(ctx: EvaluationContext, required_level: str) -> RequirementOutcome:
    """Evaluate ``merge_approved`` from ``gate.decision`` (``person_said``) or a ``policy`` transition.

    Only what was decided at one of the merge's own gates counts: the
    approval of a plan is no approval of the merge (FOR-F229). Of what was
    decided there about this commit, the latest counts, at whichever of the
    gates: a denial takes an earlier approval away, a person's or a
    setting's, and a later approval takes the denial away (FOR-F309). A
    decision about another commit says nothing of this one; one that names no
    commit is read as about this one.
    """

    head = ctx.head_sha

    def about_head(sha: str) -> bool:
        return not (sha and head and sha != head)

    said = next(
        (
            fact
            for fact in reversed(ctx.facts)
            if fact.name == "gate.decision"
            and fact.step in ctx.merge_gates
            and about_head(fact.subject.commit or "")
        ),
        None,
    )
    value = said.value if said is not None and isinstance(said.value, Mapping) else {}
    approved = value.get("decision") == "approve"
    if said is not None and approved and level_meets(said.level, required_level):
        return RequirementOutcome(
            name="merge_approved",
            required_level=required_level,
            status="met",
            fact_id=said.id,
            fact_name=said.name,
            level=said.level,
            actor=said.actor,
            subject=said.subject.commit or head or None,
        )

    # A project policy answers in a person's place when the workflow asks for
    # person_said (not when it asks for a higher level). It is a move, not a
    # fact, so its place among the decisions is read from the time of each.
    if required_level == PERSON_SAID:
        for move in reversed(ctx.transitions):
            if (
                move.made_by != POLICY
                or move.outcome != "approve"
                or move.from_step not in ctx.merge_gates
                or not about_head(commit_of(move.subject) or "")
            ):
                continue
            if said is not None and not _later(move.at, said.at):
                break
            return RequirementOutcome(
                name="merge_approved",
                required_level=required_level,
                status="met",
                transition_id=move.id,
                level=POLICY,
                actor=move.actor,
                subject=commit_of(move.subject) or head or None,
            )

    override = ctx.pass_over_for("merge_approved")
    if override is not None:
        return _passed_over_outcome("merge_approved", required_level, override)
    if not ctx.merge_gates:
        # A task that started with such a workflow before it was refused.
        reason = (
            "No gate of the task's workflow gives the merge's approval, so no approval of this "
            "commit counts: a human gate is missing just before the merge step."
        )
    elif said is not None and not approved:
        reason = "The latest decision at the merge's gate denied this commit."
    else:
        reason = "Merge has not been approved for this commit."
    return RequirementOutcome(
        name="merge_approved",
        required_level=required_level,
        status="unmet",
        refusals=(("merge_approved", reason),),
        reason=reason,
    )


def approval_of(
    facts: Sequence[Fact], transitions: Sequence[Transition], commit: str, merge_gates: Collection[str]
) -> RequirementOutcome | None:
    """The approval of ``commit`` that counts at ``merge_gates``, a person's or a setting's, or None.

    By the rule ``merge_approved`` is judged by, for a merge whose workflow
    does not declare it: what the merge landed was approved all the same.
    """

    outcome = _eval_merge_approved(
        EvaluationContext(
            task_type="",
            has_criteria=False,
            head_sha=commit,
            facts=facts,
            transitions=transitions,
            evidence=None,
            pass_over_for=lambda check: None,
            merge_gates=merge_gates,
        ),
        PERSON_SAID,
    )
    return outcome if outcome.status == "met" else None


#: Every named requirement a workflow's merge step may declare in ``requires``.
#: Closed: a name not here is refused when the workflow is loaded or saved.
REQUIREMENTS: dict[str, RequirementSpec] = {
    spec.name: spec
    for spec in (
        RequirementSpec(
            name="tests_passed",
            meaning=(
                "The tests passed on the commit being merged, and no test check of the task's plan "
                "failed, was skipped or is absent from the report."
            ),
            facts=("tests.result", PLAN_CHECKS),
            min_level=ENGINE_RAN,
            evaluator=_eval_tests_passed,
        ),
        RequirementSpec(
            name="code_review",
            meaning="A code review approved the commit being merged, for the acceptance criteria the task has.",
            facts=("review.verdict",),
            min_level=AGENT_SAID,
            evaluator=_eval_code_review,
        ),
        RequirementSpec(
            name="security_review",
            meaning="A security review approved the commit being merged, for the acceptance criteria the task has.",
            facts=("review.verdict",),
            min_level=AGENT_SAID,
            evaluator=_eval_security_review,
        ),
        RequirementSpec(
            name="merge_approved",
            meaning="A person approved the commit at a merge gate, or the project's policy answered in a person's place.",
            facts=("gate.decision",),
            min_level=PERSON_SAID,
            evaluator=_eval_merge_approved,
            accepts_policy=True,
        ),
    )
}


#: Fallback requirements when a workflow cannot be looked up (not in definitions).
BASE_REQUIREMENTS: tuple[MergeRequirement, ...] = (
    MergeRequirement("tests_passed"),
    MergeRequirement("code_review"),
)

#: Careful fallback requirements when the project's definitions fail to load:
#: includes every standard test and review requirement rather than landing unchecked.
STRICT_REQUIREMENTS: tuple[MergeRequirement, ...] = (
    MergeRequirement("tests_passed"),
    MergeRequirement("code_review"),
    MergeRequirement("security_review"),
)


def requires_tests(declared: Collection[MergeRequirement]) -> bool:
    """Whether a merge step's declared requirements include the tests, as they must."""

    return any(requirement.name == TESTS_PASSED for requirement in declared)


def parse_requirement(entry: Any) -> MergeRequirement:
    """Parse and validate one entry of a merge step's ``requires`` list.

    Accepts a string ``"name"`` or ``"name:level"``, or a mapping
    ``{"name": "...", "level": "..."}``. Refuses unknown names, unknown
    levels, and any level below the registry's floor (:data:`REQUIREMENTS`).
    """

    level: str | None = None
    if isinstance(entry, str):
        raw = entry.strip()
        if not raw:
            raise MergeRequirementError("a requirement name cannot be empty")
        if ":" in raw:
            name_part, level_part = raw.split(":", 1)
            name = name_part.strip()
            level = level_part.strip()
            if not level:
                raise MergeRequirementError(f"requirement {raw!r} names no level after ':'")
        else:
            name = raw
    elif isinstance(entry, Mapping):
        unknown = sorted(set(entry) - {"name", "level"})
        if unknown:
            raise MergeRequirementError(
                f"a requirement has 'name' and optional 'level', not {', '.join(unknown)}"
            )
        raw_name = entry.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise MergeRequirementError("a requirement must name a requirement ('name')")
        name = raw_name.strip()
        raw_level = entry.get("level")
        if raw_level is not None:
            if not isinstance(raw_level, str) or not raw_level.strip():
                raise MergeRequirementError(f"requirement {name!r}: level must be text")
            level = raw_level.strip()
    else:
        raise MergeRequirementError(
            f"each entry of requires must be a requirement name or {{name, level}}, got {entry!r}"
        )

    spec = REQUIREMENTS.get(name)
    if spec is None:
        raise MergeRequirementError(
            f"unknown merge requirement {name!r}; known requirements are: {', '.join(REQUIREMENTS)}"
        )
    if level is not None:
        if level not in LEVELS:
            raise MergeRequirementError(
                f"requirement {name!r}: unknown level {level!r}; levels are: {', '.join(LEVELS)}"
            )
        if not level_allowed(level, spec.min_level):
            raise MergeRequirementError(
                f"requirement {name!r} requires at least {spec.min_level}; cannot lower it to {level}"
            )
        if level == spec.min_level:
            level = None
    return MergeRequirement(name=name, min_level=level)


def evaluate_requirements(
    declared: Sequence[MergeRequirement],
    ctx: EvaluationContext,
) -> list[RequirementOutcome]:
    """Evaluate every declared requirement against ``ctx`` in the declaration's order."""

    results: list[RequirementOutcome] = []
    for req in declared:
        spec = REQUIREMENTS[req.name]
        required_level = req.effective_level
        if spec.impl_only and ctx.task_type not in IMPL_TASK_TYPES:
            results.append(
                RequirementOutcome(
                    name=req.name,
                    required_level=required_level,
                    status="not_applicable",
                    reason=f"task type {ctx.task_type!r}",
                )
            )
            continue
        results.append(spec.evaluator(ctx, required_level))
    return results


__all__ = [
    "BASE_REQUIREMENTS",
    "EvaluationContext",
    "GuardEvaluation",
    "IMPL_TASK_TYPES",
    "LEVEL_RANK",
    "MERGE_GUARD_FACT",
    "MergeRequirement",
    "MergeRequirementError",
    "REQUIREMENTS",
    "RequirementOutcome",
    "RequirementSpec",
    "STRICT_REQUIREMENTS",
    "approval_of",
    "evaluate_requirements",
    "level_allowed",
    "level_meets",
    "parse_requirement",
    "proof_refusal_text",
    "uncommitted_tests_text",
]
