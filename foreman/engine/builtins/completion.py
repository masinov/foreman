"""The completion guard: whether declared requirements and repository checks allow landing a commit.

Each declared requirement is defined in ``domain/merge_requirements.py`` and
evaluated against the ledger of facts for the commit to be merged. A person
passes over a check by its name (``domain/merge_checks.py``): the pass-over is
an override move in the ledger, reported with the person who gave it.

Four checks that read repository or task state directly rather than the ledger
(``frozen_files_touched``, ``no_code_delta``, ``docs_only_impl_task``,
``missing_acceptance_criteria``) are evaluated here unchanged.

This module names no workflow, no step, and no kind of review.
"""

from __future__ import annotations

import copy
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ...definitions.layers import project_definitions
from ...definitions.roles import RoleDefinition, load_roles
from ...definitions.task_workflow import task_workflow
from ...definitions.workflows import WorkflowDefinition, load_workflows
from ...domain.errors import ForemanError
from ...domain.frozen import touched_text
from ...domain.judged_criteria import criteria_digest
from ...domain.merge_checks import CRITERIA_CHANGED, PROOF_CHECKS, PassOver
from ...domain.merge_requirements import (
    BASE_REQUIREMENTS,
    IMPL_TASK_TYPES,
    STRICT_REQUIREMENTS,
    EvaluationContext,
    GuardEvaluation,
    TESTS_PASSED,
    MergeRequirement,
    evaluate_requirements,
    proof_refusal_text,
    requires_tests,
)
from ...domain.models import CompletionEvidence, Project, Task
from ...domain.settings import settings_of
from ...repo.frozen import refresh_touched
from ...repo.git import same_branch_diff
from ...store import ForemanStore
from ..evidence import EvidenceBuilder
from .base import BuiltinExecutorBase


def only_stale(evidence: CompletionEvidence) -> bool:
    """Whether the evidence falls short only because its checks are not of the branch's head.

    The checks ran on a commit the branch has since left, or the tests ran in
    a tree with uncommitted changes (FOR-F203): the head itself is just
    unchecked. Such a task is checked again rather than blocked.
    """

    head = evidence.head_sha
    if not head or evidence.review_outcome != "approve":
        return False
    tests_stale = evidence.tests_status in {"stale", "uncommitted"}
    review_stale = bool(evidence.reviewed_sha and evidence.reviewed_sha != head)
    if not (tests_stale or review_stale):
        return False
    if evidence.tests_status not in {"stale", "uncommitted", "passed"}:
        return False
    return not any("no acceptance criteria" in r.lower() for r in evidence.failure_reasons)


def frozen_refusal_text(task: Task) -> str:
    """Say why landing is refused for a frozen file a later step changed, and what to do."""

    count = len({touch.path for touch in task.frozen.touched})
    return (
        f"Not merged: {count} file{'s' if count != 1 else ''} frozen by step {task.frozen.step!r} "
        f"{'was' if count == 1 else 'were'} changed after the freeze: "
        f"{touched_text(task.frozen.touched)}. Send the task back to the step that froze them, "
        "or, if the change is right, accept it "
        "(foreman task accept-frozen <task>, or the control on the task page) "
        "and unblock the task."
    )


#: Why a merge step that does not require the tests merges nothing (FOR-F230).
UNTESTED_MERGE_TEXT = (
    f"Not merged: the workflow this task started with does not require {TESTS_PASSED!r} at its merge "
    "step (its `requires` leaves it out), and a merge always rests on passed tests. A task keeps the "
    f"workflow it started with: add {TESTS_PASSED!r} to that step's requires, and file the work as a new "
    "task; or, if the tests passed on this commit, pass over this check by its name "
    "(foreman task move <task> --to <merge step> --pass-over tests_not_required --reason ...)."
)


def _ended(expires_at: str | None, now: datetime) -> bool:
    """Whether an end a pass-over had has passed (one that cannot be read has)."""

    if not expires_at:
        return False
    try:
        end = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return end <= now


def _completion_guard_payload(evidence: CompletionEvidence) -> dict[str, Any]:
    """Return the facts a blocked landing is recorded with."""

    return {
        "proof_status": evidence.proof_status,
        "tests_status": evidence.tests_status,
        "review_outcome": evidence.review_outcome,
        "head_sha": evidence.head_sha,
        "changed_files": list(evidence.changed_files),
        "reasons": [*evidence.failure_reasons, *evidence.outstanding],
    }


def _frozen_payload(task: Task) -> dict[str, Any]:
    return {
        "frozen_touched": [touch.as_dict() for touch in task.frozen.touched],
        "frozen_commit": task.frozen.commit,
        "frozen_step": task.frozen.step,
    }


def _has_criteria(task: Task, evidence: CompletionEvidence) -> bool:
    if evidence.criteria_count > 0 or evidence.criteria_checklist:
        return True
    text = evidence.acceptance_criteria or task.acceptance_criteria or ""
    return any(line.strip() for line in text.split("\n"))


def _proof_reason(
    evidence: CompletionEvidence,
    *,
    check: str | None,
    refusing: Sequence[str],
    fallback_reasons: Mapping[str, str],
) -> str:
    """Format a proof-family refusal using ``proof_refusal_text``, falling back when ledger-only."""

    text = proof_refusal_text(evidence, check=check, refusing=refusing)
    if text.startswith("Not merged: the checks have not all passed."):
        if check is not None and check in fallback_reasons:
            return fallback_reasons[check]
        for name in refusing:
            if name in fallback_reasons:
                return fallback_reasons[name]
    return text


class CompletionGuard(BuiltinExecutorBase):
    """Deciding from declared requirements, the ledger, and repository checks whether a task may land."""

    def _build_completion_evidence(
        self,
        *,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        evidence_builder: Callable[[Task, Project], CompletionEvidence | None] | None = None,
    ) -> CompletionEvidence | None:
        """Best-effort completion evidence build for pre-landing guard checks."""

        try:
            if evidence_builder is not None:
                return evidence_builder(task, project)
            if store is None:
                return None
            return EvidenceBuilder(store, project_definitions(store, project.id).roles).build(task, project)
        except Exception:  # pragma: no cover - guard logic must not crash execution
            return None

    def _completion_guard_block_reason(
        self,
        task: Task,
        evidence: CompletionEvidence,
        project: Project,
        store: ForemanStore | None = None,
        merge_commit: str | None = None,
        *,
        requires: Sequence[MergeRequirement] | None = None,
        merge_gates: Collection[str] | None = None,
        _out: list[GuardEvaluation] | None = None,
    ) -> str | None:
        """Return a block reason when guard checks refuse, or ``None`` when allowed."""

        evaluation = self.evaluate_guard(
            task,
            evidence,
            project,
            store,
            merge_commit,
            requires=requires,
            merge_gates=merge_gates,
        )
        if _out is not None:
            _out.append(evaluation)
        return self._block_reason_for(evaluation, evidence)

    @staticmethod
    def _block_reason_for(evaluation: GuardEvaluation, evidence: CompletionEvidence) -> str | None:
        """Turn a refusing :class:`GuardEvaluation` into the block reason shown to a person."""

        if not evaluation.refusals:
            return None
        if evaluation.refusals[0][0] in PROOF_CHECKS:
            proof = [name for name, _ in evaluation.refusals if name in PROOF_CHECKS]
            fallback = {name: text for name, text in evaluation.refusals if name in PROOF_CHECKS}
            return _proof_reason(evidence, check=None, refusing=proof, fallback_reasons=fallback)
        return evaluation.refusals[0][1]

    def refused_checks(
        self,
        task: Task,
        evidence: CompletionEvidence,
        project: Project,
        store: ForemanStore | None = None,
        merge_commit: str | None = None,
        *,
        requires: Sequence[MergeRequirement] | None = None,
        merge_gates: Collection[str] | None = None,
        frozen_only: bool = False,
    ) -> list[tuple[str, str]]:
        """The guard's checks that refuse this commit, by name, each with its reason, in order."""

        evaluation = self.evaluate_guard(
            task,
            evidence,
            project,
            store,
            merge_commit,
            requires=requires,
            merge_gates=merge_gates,
            frozen_only=frozen_only,
        )
        return list(evaluation.refusals)

    def evaluate_guard(
        self,
        task: Task,
        evidence: CompletionEvidence,
        project: Project,
        store: ForemanStore | None = None,
        merge_commit: str | None = None,
        *,
        requires: Sequence[MergeRequirement] | None = None,
        merge_gates: Collection[str] | None = None,
        frozen_only: bool = False,
    ) -> GuardEvaluation:
        """Evaluate repository checks and declared requirements against the ledger for ``merge_commit``.

        ``requires`` and ``merge_gates`` are the running merge step's: what it
        declares, and the gates whose approval is its approval. Without them
        they are read from the task's own workflow. A declaration that leaves
        out the tests is refused by a check of its own, and the tests are read
        as if it had them.
        """

        head_sha = evidence.head_sha or merge_commit or ""
        refused: list[tuple[str, str]] = []
        other_refusals: list[dict[str, Any]] = []

        # Non-ledger check 1: frozen files changed after the freeze (for every
        # task type, whatever the completion guard's setting says).
        frozen_reason, frozen_passed = self._frozen_check(
            project, task, store, evidence.head_sha, merge_commit
        )
        if frozen_reason is not None:
            refused.append(("frozen_files_touched", frozen_reason))
            other_refusals.append(
                {"check": "frozen_files_touched", "status": "unmet", "reason": frozen_reason}
            )
        elif frozen_passed is not None:
            other_refusals.append(
                {
                    "check": "frozen_files_touched",
                    "status": "passed_over",
                    "passed_over_by": frozen_passed.actor,
                    "transition_id": frozen_passed.transition_id,
                }
            )

        if frozen_only:
            return GuardEvaluation(
                passed=not refused,
                commit=merge_commit or evidence.head_sha or None,
                requirements=(),
                refusals=tuple(refused),
                other_refusals=tuple(other_refusals),
            )

        declared = (
            tuple(requires)
            if requires is not None
            else self._workflow_merge_requirements(project, task, store)
        )

        # The criteria as they are now: a person may have edited them since
        # the step read its task.
        stored = store.get_task(task.id) if store is not None else None
        criteria = (stored or task).acceptance_criteria

        def pass_over_for(check_name: str) -> PassOver | None:
            return self._active_pass_over(
                store,
                task,
                evidence.head_sha,
                check_name,
                project=project,
                criteria=criteria_digest(criteria) if check_name == CRITERIA_CHANGED else None,
            )

        def non_ledger_check(name: str, reason: str) -> None:
            passed = pass_over_for(name)
            if passed is not None:
                other_refusals.append(
                    {
                        "check": name,
                        "status": "passed_over",
                        "passed_over_by": passed.actor,
                        "transition_id": passed.transition_id,
                    }
                )
            else:
                refused.append((name, reason))
                other_refusals.append({"check": name, "status": "unmet", "reason": reason})

        # A merge always rests on passed tests, for every kind of task
        # (ADR-0053 decision 4). A workflow kept from before that was refused
        # is told so here, and its tests are read all the same.
        if not requires_tests(declared):
            non_ledger_check("tests_not_required", UNTESTED_MERGE_TEXT)
            declared = (MergeRequirement(TESTS_PASSED), *declared)

        facts = store.facts(task.id) if store is not None else []
        transitions = store.transitions(task.id) if store is not None else []
        ctx = EvaluationContext(
            task_type=task.task_type,
            has_criteria=_has_criteria(task, evidence),
            head_sha=head_sha,
            facts=facts,
            transitions=transitions,
            evidence=evidence,
            pass_over_for=pass_over_for,
            criteria=criteria,
            merge_gates=(
                merge_gates if merge_gates is not None else self._workflow_merge_gates(project, task, store)
            ),
        )

        if task.task_type not in IMPL_TASK_TYPES:
            outcomes = evaluate_requirements(declared, ctx)
            for outcome in outcomes:
                for check_name, reason in outcome.refusals:
                    refused.append((check_name, reason))
            return GuardEvaluation(
                passed=not refused,
                commit=merge_commit or evidence.head_sha or None,
                requirements=tuple(outcomes),
                refusals=tuple(refused),
                other_refusals=tuple(other_refusals),
            )

        # Non-ledger checks 2 & 3: branch delta checks (implementation tasks).
        if not evidence.changed_files:
            non_ledger_check(
                "no_code_delta",
                "Blocking merge because the task branch has no file changes.",
            )
        if self._changes_are_docs_or_tests_only(evidence.changed_files):
            non_ledger_check(
                "docs_only_impl_task",
                "Blocking merge because only docs or tests changed for an implementation task.",
            )

        # Non-ledger check 4: missing acceptance criteria (part of PROOF_CHECKS).
        proof_fallbacks: dict[str, str] = {}
        proof_refusing_set: set[str] = set()
        if any("no acceptance criteria" in r.lower() for r in evidence.failure_reasons):
            passed = pass_over_for("missing_acceptance_criteria")
            if passed is not None:
                other_refusals.append(
                    {
                        "check": "missing_acceptance_criteria",
                        "status": "passed_over",
                        "passed_over_by": passed.actor,
                        "transition_id": passed.transition_id,
                    }
                )
            else:
                proof_refusing_set.add("missing_acceptance_criteria")
                other_refusals.append(
                    {
                        "check": "missing_acceptance_criteria",
                        "status": "unmet",
                        "reason": "The task has no acceptance criteria.",
                    }
                )

        # Declared requirements: evaluated against the ledger (in declaration order).
        outcomes = evaluate_requirements(declared, ctx)
        trailing_refusals: list[tuple[str, str]] = []
        seen_trailing: set[str] = set()
        for outcome in outcomes:
            for check_name, reason in outcome.refusals:
                if check_name in PROOF_CHECKS:
                    proof_refusing_set.add(check_name)
                    proof_fallbacks.setdefault(check_name, reason)
                elif check_name not in seen_trailing:
                    seen_trailing.add(check_name)
                    trailing_refusals.append((check_name, reason))

        # Order proof-family checks by PROOF_CHECKS so each heads its own refusal
        # and omits any part passed over, matching ADR-0018 and FOR-300.
        proof_refusing = [name for name in PROOF_CHECKS if name in proof_refusing_set]
        for name in proof_refusing:
            refused.append(
                (
                    name,
                    _proof_reason(
                        evidence,
                        check=name,
                        refusing=proof_refusing,
                        fallback_reasons=proof_fallbacks,
                    ),
                )
            )
        refused.extend(trailing_refusals)

        return GuardEvaluation(
            passed=not refused,
            commit=merge_commit or evidence.head_sha or None,
            requirements=tuple(outcomes),
            refusals=tuple(refused),
            other_refusals=tuple(other_refusals),
        )

    def _task_workflow_and_roles(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> tuple[WorkflowDefinition | None, Mapping[str, RoleDefinition]]:
        """The task's own workflow (ADR-0053 decision 1) and the roles it is read with.

        Raises :class:`ForemanError` when the project's definitions do not load.
        """

        if store is not None:
            definitions = project_definitions(store, project.id)
            roles = definitions.roles
            workflow = task_workflow(
                store, task, roles=roles, workflows=definitions.workflows, project=project
            )
        else:
            roles = load_roles()
            workflow = task_workflow(
                None,
                task,
                roles=roles,
                workflows=load_workflows(available_role_ids=roles, roles=roles),
                project=project,
            )
        return workflow, roles

    def _workflow_merge_requirements(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> tuple[MergeRequirement, ...]:
        """The requirements declared on the task's workflow's merge step.

        For a guard the engine did not hand the running step's declaration.
        When the project's definitions do not load, the careful answer is
        :data:`STRICT_REQUIREMENTS`, rather than landing unchecked. A workflow
        the definitions do not hold falls back to :data:`BASE_REQUIREMENTS`.
        """

        try:
            workflow, _ = self._task_workflow_and_roles(project, task, store)
        except ForemanError:
            return STRICT_REQUIREMENTS
        if workflow is None:
            return BASE_REQUIREMENTS
        return workflow.merge_requires

    def _workflow_merge_gates(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> frozenset[str]:
        """The gates whose approval is the merge's in the task's own workflow; none when it cannot be read."""

        try:
            workflow, _ = self._task_workflow_and_roles(project, task, store)
        except ForemanError:
            return frozenset()
        return workflow.merge_gates() if workflow is not None else frozenset()

    def _steps_to_review_again(
        self, project: Project, task: Task, store: ForemanStore | None, step_id: str
    ) -> tuple[str, ...]:
        """The review steps of a workflow that has no route for ``updated`` out of ``step_id``; else none."""

        try:
            workflow, roles = self._task_workflow_and_roles(project, task, store)
        except ForemanError:
            return ()
        if workflow is None or workflow.find_transition(step_id, "updated") is not None:
            return ()
        return tuple(
            step.id
            for step in workflow.steps
            if (role := roles.get(step.role)) is not None and role.completion.output.extract_decision
        )

    def _workflow_has_merge_step(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> bool:
        """Whether the task's own workflow ends through a merge (ADR-0053 decision 4)."""

        try:
            workflow, _ = self._task_workflow_and_roles(project, task, store)
        except ForemanError:
            return True
        return workflow is None or workflow.has_merge_step

    def _frozen_check(
        self,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        head_sha: str | None,
        merge_commit: str | None = None,
    ) -> tuple[str | None, PassOver | None]:
        """Evaluate frozen files: ``(refusal_reason, pass_over_that_cleared_it)``."""

        if not task.frozen:
            return None, None
        refresh_touched(project.repo_path, task, project.default_branch, commit=merge_commit)
        if not task.frozen.touched:
            return None, None
        passed = self._active_pass_over(
            store, task, head_sha, "frozen_files_touched", project=project
        )
        if passed is not None:
            return None, passed
        return frozen_refusal_text(task), None

    def _frozen_block_reason(
        self,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        head_sha: str | None,
        merge_commit: str | None = None,
    ) -> str | None:
        """Why landing is refused for a frozen file changed after the freeze, or ``None``."""

        reason, _ = self._frozen_check(project, task, store, head_sha, merge_commit)
        return reason

    def _active_pass_over(
        self,
        store: ForemanStore | None,
        task: Task,
        head_sha: str | None,
        check: str,
        *,
        project: Project | None = None,
        criteria: str | None = None,
    ) -> PassOver | None:
        """The active pass-over clearing ``check`` for this branch at ``head_sha``, or ``None``.

        ``criteria``, when given, is the digest of the criteria it must be of.
        """

        if not store or not task.branch_name or not head_sha:
            return None
        now = datetime.now(timezone.utc)
        held = [
            passed
            for passed in store.pass_overs(task.id, check)
            if passed.branch == task.branch_name
            and passed.commit
            and not _ended(passed.expires_at, now)
            and (criteria is None or passed.criteria == criteria)
        ]
        # Exact commit match first (most recent override wins).
        for passed in reversed(held):
            if passed.commit == head_sha:
                return passed
        if project is None or not project.repo_path:
            return None
        default_ref = f"refs/heads/{project.default_branch}"
        for passed in reversed(held):
            if same_branch_diff(
                project.repo_path,
                waiver_base=passed.base or default_ref,
                waiver_head=str(passed.commit),
                current_base=default_ref,
                current_head=head_sha,
            ):
                return passed
        return None

    def _uncommitted_tests_passed_over(
        self, store: ForemanStore | None, project: Project, task: Task, evidence: CompletionEvidence
    ) -> bool:
        """Whether a person let the merge past tests that ran with uncommitted changes.

        A test command that itself changes tracked files is marked every time
        it runs, so testing again would never satisfy the merge: the person's
        pass-over of the proof is what ends it.
        """

        return evidence.tests_status == "uncommitted" and self._waiver_applies(
            store, task, evidence.head_sha, "proof", project=project
        )

    def _waiver_applies(
        self,
        store: ForemanStore | None,
        task: Task,
        head_sha: str | None,
        check: str,
        *,
        project: Project | None = None,
    ) -> bool:
        """Whether a person passed over ``check`` for this task's branch at ``head_sha``."""

        return (
            self._active_pass_over(store, task, head_sha, check, project=project)
            is not None
        )

    def _changes_are_docs_or_tests_only(self, changed_files: tuple[str, ...]) -> bool:
        """Return True when every changed path is documentation or test-only."""

        normalized = [path.strip().lower() for path in changed_files if path.strip()]
        if not normalized:
            return False
        return all(self._is_docs_or_tests_path(path) for path in normalized)

    def _is_docs_or_tests_path(self, path: str) -> bool:
        """Classify one path as documentation or test-only."""

        candidate = Path(path)
        name = candidate.name.lower()
        parts = [part.lower() for part in candidate.parts]
        if name.endswith(".md") or name in {"readme", "readme.txt"}:
            return True
        if parts and parts[0] == "docs":
            return True
        if "tests" in parts:
            return True
        if name.startswith("test_") or name.endswith("_test.py"):
            return True
        return False


def merge_refusals(store: ForemanStore, project: Project, task: Task) -> list[tuple[str, str]]:
    """The checks that refuse ``task`` now, by name, each with its reason.

    What the guard would read if it ran now (:meth:`CompletionGuard.refused_checks`),
    for a person's move (``mutations/moves.py``): a check a person already passed
    over, and that still holds, does not refuse. A branch whose evidence is only
    out of date refuses nothing: it is checked again. Tests that ran with
    uncommitted changes do refuse, so that a person can pass them over: testing
    again does not help when the test command itself changes tracked files.
    So does an approval of other acceptance criteria than the task has now.
    With the completion guard switched off only the frozen files are read.
    Raises :class:`ForemanError` when the evidence cannot be built.
    """

    guard = CompletionGuard()
    judged = copy.deepcopy(task)
    evidence = guard._build_completion_evidence(project=project, task=judged, store=store)
    if evidence is None:
        raise ForemanError("the completion evidence could not be built")
    if only_stale(evidence) and evidence.tests_status != "uncommitted":
        return []
    return guard.refused_checks(
        judged,
        evidence,
        project,
        store,
        frozen_only=not settings_of(project).completion_guard_enabled,
    )
