"""Tasks a step of a sprint's workflow creates, under a cap (ADR-0053 decision 5, FOR-280).

``_builtin:create_tasks`` creates tasks in its owner sprint:

- **From its declaration:** each ``[[steps.tasks]]`` of the step (title,
  type, description, criteria, labels, workflow).
- **From a check's failure:** one fix task, from the recorded failure of the
  step it names (``from_failure``): the command, its exit code, the end of
  its output and the commit it ran on, read from the check's fact
  (``tests.result`` or ``command.result``), and the merges since that check
  last passed in the sprint (their tasks' keys and commits), read from
  ``task_merges`` and git. Since the sprint started when it has not passed.

The tasks are accepted by the step (``todo``, whatever the project's triage
policy): the workflow's declaration is the decision. The move out of the
step records it, and so do the ``tasks.created`` fact and each task's origin
(``task_origins``: which step, of which sprint's instance, at which visit,
made from what), all written in one transaction with the tasks.

**The cap.** ``max_tasks`` counts the tasks the step created in the
instance, whatever became of them since. When what it would create does not
fit, it creates nothing and ends ``capped``, which the workflow routes.

**No blame.** The fix task lists the merges; it does not say which one let
the defect in. ``introduced_by`` (ADR-0045) is set on a finding by whoever
diagnoses it, never here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..definitions.workflows import (
    CAPPED,
    CHECK_ROLES,
    RUN_TESTS_ROLE,
    TaskTemplate,
    WorkflowDefinition,
    WorkflowStep,
)
from ..domain.facts import ENGINE_ACTOR, ENGINE_RAN, Fact, record_fact
from ..domain.models import Project, Sprint, Task
from ..domain.transitions import commit_of
from ..domain.workflow_instances import (
    MADE_FROM_FAILURE,
    MADE_FROM_TEMPLATE,
    SprintPlace,
    TaskOrigin,
)
from ..repo.git import GitError, is_ancestor
from ..store import ForemanStore
from .backlog import BacklogMutations
from .base import MutationError

#: The facts a check's result is recorded as.
CHECK_RESULT_FACTS: tuple[str, ...] = ("tests.result", "command.result")
#: What a step's creation is: the step's outcome when it made tasks.
CREATED = "created"
#: How many of the output's last lines the fix task quotes.
_TAIL_LINES = 60


class SprintTasksError(MutationError):
    """A creating step that cannot do what its workflow declares (its failure is not on record)."""


@dataclass(frozen=True, slots=True)
class Creation:
    """What a creating step did: its outcome, the tasks it created, and the reason its move records."""

    outcome: str
    tasks: tuple[Task, ...]
    reason: str


def check_results(store: ForemanStore, sprint: Sprint, step_id: str) -> list[Fact]:
    """The recorded results of the sprint's check ``step_id``, oldest first."""

    return [
        fact
        for fact in store.facts(sprint.id, owner_kind="sprint")
        if fact.step == step_id and fact.name in CHECK_RESULT_FACTS
    ]


def passed(fact: Fact) -> bool:
    """Whether a check's result is a pass: exit 0, not timed out."""

    value = fact.value if isinstance(fact.value, Mapping) else {}
    return value.get("exit_code") == 0 and not value.get("timed_out")


def failing_checks(
    store: ForemanStore, sprint: Sprint, workflow: WorkflowDefinition
) -> dict[str, dict[str, Any]]:
    """The sprint's checks whose last result is a failure, by step: what is said of each, and what passing over it records."""

    failing: dict[str, dict[str, Any]] = {}
    for step in workflow.steps:
        if step.role not in CHECK_ROLES:
            continue
        results = check_results(store, sprint, step.id)
        if not results or passed(results[-1]):
            continue
        last = results[-1]
        value = last.value if isinstance(last.value, Mapping) else {}
        commit = commit_of(last.subject.commit) if last.subject is not None else None
        exit_code = value.get("exit_code")
        how = "timed out" if value.get("timed_out") else f"exit {exit_code}"
        failing[step.id] = {
            "said": f"{step.id!r} failed on {(commit or 'an unknown commit')[:12]} ({how})",
            "passed_over": {
                "check": step.id,
                "fact": last.id,
                "command": value.get("command"),
                "exit_code": exit_code,
                "timed_out": bool(value.get("timed_out")),
                "commit": commit,
            },
        }
    return failing


class SprintTaskCreation:
    """Creates the tasks a ``_builtin:create_tasks`` step declares, or the fix of a check's failure."""

    def __init__(self, store: ForemanStore, *, utc_now: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.utc_now = utc_now or (lambda: datetime.now(timezone.utc))

    def create(
        self,
        project: Project,
        sprint: Sprint,
        place: SprintPlace,
        workflow: WorkflowDefinition,
        step: WorkflowStep,
        *,
        subject: str | None,
    ) -> Creation:
        """Create the step's tasks in the sprint, with their origins and the step's fact, queued on ``place``.

        The tasks and their origins are written now, inside the caller's
        transaction if it holds one; the fact is queued on the place, for the
        move that leaves the step to write. At the cap nothing is created.
        """

        before = self.store.tasks_created_by_step(place.instance.id, step.id)
        cap = int(step.max_tasks or 0)
        failure: dict[str, Any] | None = None
        if step.from_failure is not None:
            failure = self._failure(project, sprint, workflow, step.from_failure)
            templates: tuple[TaskTemplate, ...] = (failure["template"],)
        else:
            templates = step.tasks
        if len(before) + len(templates) > cap:
            return Creation(
                outcome=CAPPED,
                tasks=(),
                reason=(
                    f"step {step.id!r} has created {len(before)} of its max_tasks = {cap} in this "
                    f"sprint, and {len(templates)} more does not fit: it created none"
                ),
            )
        mutations = BacklogMutations(self.store, via="engine", actor=ENGINE_ACTOR, role=step.role, now=self.utc_now)
        visit = place.visit_number(step.id)
        made_from = MADE_FROM_FAILURE if failure is not None else MADE_FROM_TEMPLATE
        created: list[Task] = []
        with self._one_write():
            for template in templates:
                try:
                    filed = mutations.file_task(
                        project,
                        title=template.title,
                        task_type=template.task_type,
                        description=template.description,
                        acceptance_criteria=template.criteria,
                        labels=list(template.labels),
                        workflow=template.workflow,
                        created_by=ENGINE_ACTOR,
                        responsible=None,
                        accept=True,
                        into=sprint,
                        event_type="sprint.task_created",
                        step=step.id,
                        event_payload={
                            "instance_id": place.instance.id,
                            "created_by_step": step.id,
                            "visit": visit,
                            "made_from": made_from,
                            **({"failed_step": step.from_failure} if failure is not None else {}),
                        },
                    )
                except MutationError as exc:
                    raise SprintTasksError(
                        f"Step {step.id!r} of sprint {sprint.title!r} could not create {template.title!r}: {exc}"
                    ) from exc
                self.store.record_task_origin(
                    TaskOrigin(
                        task_id=filed.task.id,
                        project_id=project.id,
                        instance_id=place.instance.id,
                        owner_kind="sprint",
                        owner_id=sprint.id,
                        step=step.id,
                        visit=visit,
                        made_from=made_from,
                        failed_step=step.from_failure if failure is not None else None,
                    )
                )
                created.append(filed.task)
        value: dict[str, Any] = {
            "tasks": [{"id": t.id, "key": t.task_key, "title": t.title} for t in created],
            "made_from": made_from,
            "cap": cap,
            "created_before": len(before),
        }
        if failure is not None:
            value.update(
                failed_step=step.from_failure,
                failure_fact=failure["fact"].id,
                merges=failure["merges"],
            )
        record_fact(
            place, "tasks.created", value, level=ENGINE_RAN, actor=ENGINE_ACTOR, step=step.id, subject=subject
        )
        keys = ", ".join(t.task_key or t.id for t in created)
        return Creation(
            outcome=CREATED,
            tasks=tuple(created),
            reason=f"created {keys}, accepted by the workflow's declaration ({len(before) + len(created)} of {cap})",
        )

    # ── a fix from a failure ──────────────────────────────────────────────

    def _failure(
        self, project: Project, sprint: Sprint, workflow: WorkflowDefinition, check_id: str
    ) -> dict[str, Any]:
        """The fix task of the check's last result, a failure, and what it is made from."""

        results = check_results(self.store, sprint, check_id)
        if not results or passed(results[-1]):
            raise SprintTasksError(
                f"Sprint {sprint.title!r}: the check {check_id!r} has no failure on record to file a fix from."
            )
        fact = results[-1]
        value = fact.value if isinstance(fact.value, Mapping) else {}
        commit = commit_of(fact.subject.commit) if fact.subject is not None else None
        last_pass = next((earlier for earlier in reversed(results[:-1]) if passed(earlier)), None)
        pass_commit = (
            commit_of(last_pass.subject.commit) if last_pass is not None and last_pass.subject is not None else None
        )
        merges = self._merges_since(project, sprint, last_pass, pass_commit, commit)
        check = workflow.get_step(check_id)
        command = str(value.get("command") or "")
        exit_code = value.get("exit_code")
        timed_out = bool(value.get("timed_out"))
        what = "The tests" if check is not None and check.role == RUN_TESTS_ROLE else f"`{command}`"
        branch = project.default_branch
        short = (commit or "")[:12] or "an unknown commit"
        tail = "\n".join(str(value.get("output_tail") or "").splitlines()[-_TAIL_LINES:])
        since = (
            f"since it last passed, at {pass_commit[:12]}" if pass_commit
            else "since the sprint started (it has not passed in this sprint)"
        )
        merge_lines = [
            f"- {m['task_key']} merged as {(m['sha'] or 'an unrecorded commit')[:12]}" for m in merges
        ] or ["- none on record"]
        description = "\n".join(
            [
                f"The sprint's check `{check_id}` failed on the default branch `{branch}` at {commit or 'an unknown commit'}.",
                "",
                f"- Command: `{command}`",
                f"- Exit code: {exit_code if exit_code is not None else 'none'}"
                + (" (it timed out and was killed)" if timed_out else ""),
                f"- Commit: {commit or 'unknown'}",
                "",
                f"The merges onto `{branch}` {since}:",
                *merge_lines,
                "",
                "Which of them let the defect in is not decided here: whoever diagnoses it says so "
                "on a finding (`introduced_by`).",
                "",
                "The end of its output:",
                "",
                "```",
                tail or "(no output)",
                "```",
            ]
        )
        template = TaskTemplate(
            title=f"Fix: {what} failed on {branch} at {short[:7]} (sprint check {check_id})",
            task_type="fix",
            description=description,
            criteria=f"`{command}` passes (exit 0) on the default branch's head once this task merges.",
        )
        return {"template": template, "fact": fact, "merges": merges}

    def _merges_since(
        self,
        project: Project,
        sprint: Sprint,
        last_pass: Fact | None,
        pass_commit: str | None,
        commit: str | None,
    ) -> list[dict[str, Any]]:
        """The merges onto the default branch between the check's last pass and its failure: keys and commits."""

        since = last_pass.at if last_pass is not None else sprint.started_at
        repo = Path(project.repo_path)
        found: list[dict[str, Any]] = []
        seen: set[tuple[str, str | None]] = set()
        for merge in self.store.merges_since(project.id, since):
            if merge.sha and commit:
                try:
                    if not is_ancestor(repo, merge.sha, commit):
                        continue  # merged after the commit the check ran on
                    if pass_commit and is_ancestor(repo, merge.sha, pass_commit):
                        continue  # already in what passed
                except (GitError, OSError):
                    pass  # read by its time alone
            key = (merge.task_key, merge.sha)
            if key in seen:
                continue
            seen.add(key)
            found.append({"task_key": merge.task_key, "sha": merge.sha})
        return found

    def _one_write(self):
        """One transaction, or the one a caller holds."""

        from contextlib import nullcontext

        if getattr(self.store._connection, "_atomic", False):
            return nullcontext()
        return self.store.atomic()


__all__ = [
    "CHECK_RESULT_FACTS",
    "CREATED",
    "Creation",
    "SprintTaskCreation",
    "SprintTasksError",
    "check_results",
    "failing_checks",
    "passed",
]
