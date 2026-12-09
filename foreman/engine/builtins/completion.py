"""The completion guard: whether the evidence lets a task merge (ADR-0018).

Each check has a name (``domain/merge_checks.py``). A person passes over
one by its name (``foreman task move --pass-over``, or a merge waiver,
``foreman waive-merge``): the pass-over is an override move in the ledger,
and lets the merge past that check at the commit it was given for.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Collection, Mapping
from typing import Any, Callable

from ...definitions.layers import project_definitions
from ...definitions.roles import REVIEW_KINDS, RoleDefinition, load_roles
from ...definitions.task_workflow import task_workflow
from ...definitions.workflows import WorkflowDefinition, load_workflows, review_kinds
from ...domain.errors import ForemanError
from ...domain.frozen import touched_text
from ...domain.merge_checks import PROOF_CHECKS
from ...domain.settings import settings_of
from ...domain.models import CompletionEvidence, Project, Task
from ...repo.frozen import refresh_touched
from ...repo.git import same_branch_diff
from ...store import ForemanStore
from ..evidence import EvidenceBuilder
from .base import BuiltinExecutorBase


def _short(sha: str) -> str:
    """A commit id as every page shows it."""

    return sha[:7]


def only_stale(evidence: CompletionEvidence) -> bool:
    """Whether the evidence falls short only because the branch moved since it was checked.

    The tests passed and the review approved, on a commit the branch has
    since left: nothing failed, the new commits are just unchecked. Such a
    task is tested and reviewed again rather than blocked.
    """

    head = evidence.head_sha
    if not head or evidence.review_outcome != "approve":
        return False
    tests_stale = evidence.tests_status == "stale"
    review_stale = bool(evidence.reviewed_sha and evidence.reviewed_sha != head)
    if not (tests_stale or review_stale):
        return False
    if evidence.tests_status not in {"stale", "passed"}:
        return False
    return not any("no acceptance criteria" in r.lower() for r in evidence.failure_reasons)


def proof_refusal_text(
    evidence: CompletionEvidence,
    *,
    check: str | None = None,
    refusing: Collection[str] | None = None,
) -> str:
    """Say in plain sentences why a merge is refused for lack of proof.

    ``refusing`` names the parts of the proof that refuse (``PROOF_CHECKS``:
    those ``proof_checks`` gives, less any a person passed over; all of them
    when ``None``): a part passed over is not said. ``check`` heads the text
    with that part, the check the refusal is of; without it the most pressing
    part that refuses heads it.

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
    if tests_failed:
        code = evidence.test_exit_code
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
        # Nothing said above is left: the proof lacks what cannot be told here.
        heading = "Not merged: the checks have not all passed."
        step = "Unblock it to run the checks again."
    return " ".join([heading, *details, step])


def frozen_refusal_text(task: Task) -> str:
    """Say why a merge is refused for a frozen file a later step changed, and what to do."""

    count = len({touch.path for touch in task.frozen.touched})
    return (
        f"Not merged: {count} file{'s' if count != 1 else ''} frozen by step {task.frozen.step!r} "
        f"{'was' if count == 1 else 'were'} changed after the freeze: "
        f"{touched_text(task.frozen.touched)}. Send the task back to the step that froze them, "
        "or, if the change is right, accept it "
        "(foreman task accept-frozen <task>, or the control on the task page) "
        "and unblock the task."
    )


def proof_checks(evidence: CompletionEvidence) -> list[str]:
    """The checks a proof that is not passed is refused by, in the guard's order (``PROOF_CHECKS``).

    ``missing_acceptance_criteria`` when the task has no acceptance criteria;
    ``tests_not_run`` when the test step has not run; ``proof`` for anything
    else the proof lacks (tests that failed or ran on an older commit, a
    review's approval of an older commit, criteria no approving review
    covers yet), or when what it lacks cannot be told. Each is refused on
    its own, so a pass-over of one never lets another through.
    """

    if evidence.proof_status == "passed":
        return []
    no_criteria = [r for r in evidence.failure_reasons if "no acceptance criteria" in r.lower()]
    not_run = evidence.tests_status == "not_run"
    rest = [
        *(r for r in evidence.failure_reasons if "no acceptance criteria" not in r.lower()),
        *(o for o in evidence.outstanding if "tests have not run" not in o.lower()),
    ]
    names = []
    if no_criteria:
        names.append("missing_acceptance_criteria")
    if not_run:
        names.append("tests_not_run")
    if rest or not names:
        names.append("proof")
    return names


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
    """Return the facts a blocked merge is recorded with."""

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


class CompletionGuard(BuiltinExecutorBase):
    """Deciding from the evidence whether a task may merge."""

    def _build_completion_evidence(
        self,
        *,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        evidence_builder: Callable[[Task, Project], CompletionEvidence | None] | None = None,
    ) -> CompletionEvidence | None:
        """Best-effort completion evidence build for pre-merge guard checks."""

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
        review_kinds: frozenset[str] | None = None,
    ) -> str | None:
        """Return a block reason when merge-time evidence is too weak.

        ``merge_commit`` is the commit a merge is about to land when a gate
        approved one: the frozen files are judged as that commit holds them.
        The reason is the first check that refuses (:meth:`refused_checks`);
        a check a person passed over, by its name, does not refuse.
        """

        refused = self.refused_checks(
            task, evidence, project, store, merge_commit, review_kinds=review_kinds
        )
        if not refused:
            return None
        if refused[0][0] in PROOF_CHECKS:
            # A block says the most pressing part of the proof that refuses
            # first (the tests that failed before the criteria that are missing).
            proof = [name for name, _ in refused if name in PROOF_CHECKS]
            return proof_refusal_text(evidence, refusing=proof)
        return refused[0][1]

    def refused_checks(
        self,
        task: Task,
        evidence: CompletionEvidence,
        project: Project,
        store: ForemanStore | None = None,
        merge_commit: str | None = None,
        *,
        review_kinds: frozenset[str] | None = None,
        frozen_only: bool = False,
    ) -> list[tuple[str, str]]:
        """The guard's checks that refuse this merge, by name, each with its reason, in order.

        The names are ``domain/merge_checks.py``'s. A check a person passed
        over (an override move that names it, a merge waiver among them)
        does not refuse while the pass-over holds for the branch's head.
        ``frozen_only`` reads only the frozen files, as a merge does when the
        completion guard is switched off.
        """

        refused: list[tuple[str, str]] = []
        # A frozen file whose content changed: refused as a lack of proof is, for
        # every kind of task. A person accepts the change (ADR-0041 section 3).
        frozen = self._frozen_block_reason(project, task, store, evidence.head_sha, merge_commit)
        if frozen is not None:
            refused.append(("frozen_files_touched", frozen))
        if frozen_only or task.task_type not in {"feature", "fix", "refactor"}:
            return refused

        def check(name: str, reason: str) -> None:
            if not self._waiver_applies(store, task, evidence.head_sha, name, project=project):
                refused.append((name, reason))

        if not evidence.changed_files:
            check("no_code_delta", "Blocking merge because the task branch has no file changes.")
        if self._changes_are_docs_or_tests_only(evidence.changed_files):
            check(
                "docs_only_impl_task",
                "Blocking merge because only docs or tests changed for an implementation task.",
            )
        # Gate on proof status - require explicit "passed". Each part of the
        # proof that falls short is a check of its own, passed over by its
        # own name (``PROOF_CHECKS``): passing over one lets the others refuse.
        # Each refusal is headed by its own check, and says nothing of a
        # part passed over.
        if evidence.proof_status != "passed":
            refusing = [
                name
                for name in proof_checks(evidence)
                if not self._waiver_applies(store, task, evidence.head_sha, name, project=project)
            ]
            for name in refusing:
                refused.append((name, proof_refusal_text(evidence, check=name, refusing=refusing)))
        # Gate on code review approval - require explicit approve
        if evidence.review_outcome != "approve":
            check(
                "code_review",
                f"Code review not approved (outcome: {evidence.review_outcome!r}). "
                "Blocking merge until code review approves.",
            )
        # Gate on security review when the workflow declares one - require explicit approve
        if "security" in (
            review_kinds if review_kinds is not None else self._workflow_review_kinds(project, task, store)
        ):
            if evidence.security_review_outcome != "approve":
                check(
                    "security_review",
                    f"Security review not approved (outcome: {evidence.security_review_outcome!r}). "
                    "Blocking merge until security review approves.",
                )
        return refused

    def _task_workflow_and_roles(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> tuple[WorkflowDefinition | None, Mapping[str, RoleDefinition]]:
        """The task's own workflow (the one it started with, ADR-0053 decision 1) and the roles it is read with.

        Raises :class:`ForemanError` when the project's definitions do not load.
        """

        if store is not None:
            definitions = project_definitions(store, project.id)
            roles = definitions.roles
            workflow = task_workflow(
                store, task, roles=roles, workflows=definitions.workflows, project=project
            )
        else:
            # No database: no instance to read, only the shipped definitions.
            roles = load_roles()
            workflow = task_workflow(
                None,
                task,
                roles=roles,
                workflows=load_workflows(available_role_ids=roles),
                project=project,
            )
        return workflow, roles

    def _workflow_review_kinds(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> frozenset[str]:
        """The reviews the task's workflow declares, read from its definitions.

        For a guard the engine did not hand the running workflow's reviews.
        The task's workflow is the one it started with (ADR-0053 decision 1).
        Decided by what the workflow's roles declare (``review_kind``), never
        by the workflow's id. When the project's definitions do not load, the
        careful answer is every review: the merge then needs an approval it
        may not have, rather than landing without one it needed. A workflow
        the definitions do not hold (one an engine was handed directly)
        declares none.
        """

        try:
            workflow, roles = self._task_workflow_and_roles(project, task, store)
        except ForemanError:
            return frozenset(REVIEW_KINDS)
        if workflow is None:
            return frozenset()
        return review_kinds(workflow, roles)

    def _workflow_has_merge_step(
        self, project: Project, task: Task, store: ForemanStore | None
    ) -> bool:
        """Whether the task's own workflow ends through a merge (ADR-0053 decision 4).

        For a guard the engine did not hand the running workflow. Told by
        the step's role (:attr:`WorkflowDefinition.has_merge_step`). When it
        cannot be read (the definitions do not load, or do not hold the
        task's workflow) the careful answer is yes: the task is then held to
        its merge, as every task was before.
        """

        try:
            workflow, _ = self._task_workflow_and_roles(project, task, store)
        except ForemanError:
            return True
        return workflow is None or workflow.has_merge_step

    def _frozen_block_reason(
        self,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        head_sha: str | None,
        merge_commit: str | None = None,
    ) -> str | None:
        """Why the merge is refused for a frozen file changed after the freeze, or ``None``.

        Judged now, by content (``repo/frozen.py``), whatever the guard's
        setting says, and as the commit a merge lands holds them. A pass-over
        of ``frozen_files_touched`` for this very commit still clears it.
        """

        if not task.frozen:
            return None
        refresh_touched(project.repo_path, task, project.default_branch, commit=merge_commit)
        if not task.frozen.touched:
            return None
        if self._waiver_applies(
            store, task, head_sha, "frozen_files_touched", project=project
        ):
            return None
        return frozen_refusal_text(task)

    def _waiver_applies(
        self,
        store: ForemanStore | None,
        task: Task,
        head_sha: str | None,
        check: str,
        *,
        project: Project | None = None,
    ) -> bool:
        """Whether a person passed over ``check`` for this task's branch at ``head_sha``.

        Read from the ledger of moves (``TransitionStore.pass_overs``). A
        pass-over holds for the commit it was given at, and for a later one
        whose own diff against the default branch is the same, until it is
        revoked or its end, if it had one, has passed (``domain/merge_checks.py``).
        """

        if not store or not task.branch_name or not head_sha:
            return False
        now = datetime.now(timezone.utc)
        held = [
            passed
            for passed in store.pass_overs(task.id, check)
            if passed.branch == task.branch_name
            and passed.commit
            and not _ended(passed.expires_at, now)
        ]
        # Of its own check: another check passed over on the same commit must not hide it.
        if any(passed.commit == head_sha for passed in held):
            return True
        if project is None or not project.repo_path:
            return False
        default_ref = f"refs/heads/{project.default_branch}"
        for passed in held:
            if same_branch_diff(
                project.repo_path,
                waiver_base=passed.base or default_ref,
                waiver_head=str(passed.commit),
                current_base=default_ref,
                current_head=head_sha,
            ):
                return True
        return False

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
    """The merge's checks that refuse ``task`` now, by name, each with its reason.

    What the merge step's guard would read if it ran now (``refused_checks``),
    for a person's move to the merge step (``mutations/moves.py``): a check a
    person already passed over, and that still holds, does not refuse. A
    branch whose tests and review are only out of date refuses nothing: the
    merge step sends it to be tested and reviewed again. With the completion
    guard switched off only the frozen files are read, as the merge does.
    Raises :class:`ForemanError` when the evidence cannot be built.
    """

    guard = CompletionGuard()
    judged = copy.deepcopy(task)
    evidence = guard._build_completion_evidence(project=project, task=judged, store=store)
    if evidence is None:
        raise ForemanError("the completion evidence could not be built")
    if only_stale(evidence):
        return []
    return guard.refused_checks(
        judged,
        evidence,
        project,
        store,
        frozen_only=not settings_of(project).completion_guard_enabled,
    )
