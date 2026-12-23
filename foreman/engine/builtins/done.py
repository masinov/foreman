"""``_builtin:mark_done``: a task finished, and its worktree removed.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Callable

from ...domain.blocks import Block
from ...domain.hand_merge import ENDED_WITHOUT_MERGE_EVENT
from ...domain.merge_checks import PassOver, merge_passed_over
from ...domain.merge_requirements import GuardEvaluation, MergeRequirement
from ...domain.models import CompletionEvidence, Project, Task, utc_now_text
from ...domain.settings import settings_of
from ...history.worktree_kept import WORKTREE_KEPT_EVENT, kept_payload
from ...notifications.policy import resolve_notification_policy
from ...repo.frozen import forget_frozen
from ...repo.git import (
    GitError,
    head_sha,
    is_worktree_clean,
)
from ...repo.worktrees import WorktreeError, WorktreeManager
from ...store import ForemanStore
from .base import BuiltinEventRecord, BuiltinExecutorBase, BuiltinResult, _task_worktree
from .completion import _completion_guard_payload


#: The removal of a finished task's worktree failed; the path stays on the task.
WORKTREE_REMOVE_FAILED_EVENT = "engine.worktree_remove_failed"


class MarkDoneStep(BuiltinExecutorBase):
    """Marking a task done."""

    def _mark_done(
        self,
        *,
        task: Task,
        project: Project,
        store: ForemanStore,
        evidence_builder: Callable[[Task, Project], CompletionEvidence | None] | None = None,
        working_dir: Path | None = None,
        requires: Sequence[MergeRequirement] | None = None,
        merge_gates: Collection[str] | None = None,
        merges: bool | None = None,
    ) -> BuiltinResult:
        """Mark the task done, once its work is committed and, where its workflow merges, merged.

        ``merges`` says whether the task's workflow has a merge step, as the
        engine running it read it; without it the guard asks the task's own
        workflow (:meth:`_workflow_has_merge_step`). A task whose workflow
        has none ends without a merge (ADR-0053 decision 4): the merge's
        guard does not apply, its branch is kept as what it produced, and
        an ``engine.task_ended_without_merge`` event says so, so the task
        is never read as merged. So does a task a person moved past its
        merge (``domain/merge_checks.py`` ``merge_passed_over``): its guard
        does not apply either, and the event names the move and the person.
        """

        task_dir = _task_worktree(project, task, working_dir)
        if task.branch_name and task_dir is not None and not is_worktree_clean(task_dir):
            return self._block_task(
                task,
                detail=(
                    "Task branch has uncommitted changes. Commit or discard task work before "
                    "marking the task done."
                ),
                event_type="engine.task_finalization_blocked",
                payload={
                    "branch": task.branch_name,
                    "target": project.default_branch,
                    "reason": "dirty_worktree",
                },
            )

        if merges is None:
            merges = self._workflow_has_merge_step(project, task, store)
        if not merges:
            return self._done(project, task, ended=self._ended_without_merge_event(project, task))
        # A person moved the task past its merge (``foreman task move``): it
        # is not merged, and its end says so, with who passed the merge over.
        passed = (
            merge_passed_over(store.transitions(task.id), store.revoked_overrides(task.id))
            if store is not None
            else None
        )
        if passed is not None:
            return self._done(
                project, task, ended=self._ended_without_merge_event(project, task, passed_over=passed)
            )

        if settings_of(project).completion_guard_enabled:
            # The guard evaluates completion evidence via git diff against the
            # default branch.  After a successful merge the branch tip may equal
            # HEAD (fast-forward or --no-ff with no new commit), making the diff
            # empty even though real implementation was merged.  Detect this by
            # checking whether the default branch is now a direct ancestor of
            # the task branch — if it is, the branch has been absorbed.
            # The merge step already ran this guard before allowing the merge.
            if task.branch_name:
                if self._task_branch_is_absorbed(project, task):
                    if not self._task_has_successful_merge_run(task, store):
                        return self._block_task(
                            task,
                            detail=(
                                f"Task branch {task.branch_name!r} has no recorded successful "
                                f"merge into {project.default_branch!r}. Refusing to mark the "
                                "task done from unmerged branch state."
                            ),
                            event_type="engine.task_finalization_blocked",
                            payload={
                                "branch": task.branch_name,
                                "target": project.default_branch,
                                "reason": "missing_merge_record",
                            },
                        )
                else:
                    evidence = self._build_completion_evidence(
                        project=project,
                        task=task,
                        store=store,
                        evidence_builder=evidence_builder,
                    )
                    task.completion_evidence = evidence
                    if evidence is not None:
                        captured: list[GuardEvaluation] = []
                        block_reason = self._completion_guard_block_reason(
                            task,
                            evidence,
                            project,
                            store,
                            requires=requires,
                            merge_gates=merge_gates,
                            _out=captured,
                        )
                        evaluation = captured[0] if captured else None
                        if block_reason is not None:
                            task.status = "blocked"
                            task.blocked_reason = block_reason
                            task.block = Block(kind="no_route", step=task.workflow_current_step)
                            # The step stays: the runner moves the task on from it (``move_task``).
                            task.workflow_carried_output = None
                            return BuiltinResult(
                                outcome="blocked",
                                detail=block_reason,
                                events=(
                                    BuiltinEventRecord(
                                        event_type="engine.completion_guard",
                                        payload=_completion_guard_payload(evidence),
                                    ),
                                ),
                                guard_result=evaluation,
                            )
        return self._done(project, task)

    def _done(
        self, project: Project, task: Task, *, ended: BuiltinEventRecord | None = None
    ) -> BuiltinResult:
        """The task done; ``ended`` records that it ended without a merge.

        Nothing outside the task's record changes here. ``task.completed`` is
        written with the task's status and its move (``closing_events``), and
        the worktree and the frozen refs go once that write is made
        (``after_close``): a task cancelled while this step works is not
        announced and keeps its tree, and a step run again after an error
        announces once.
        """

        task.status = "done"
        task.blocked_reason = None
        # The step stays: the runner moves the task on from it (``move_task``).
        task.workflow_carried_output = None
        task.completed_at = task.completed_at or utc_now_text()

        return BuiltinResult(
            outcome="success",
            detail="Task marked done." if ended is None else "Task marked done without a merge.",
            events=(ended,) if ended is not None else (),
            closing_events=(self._task_completed_event(project, task),),
            after_close=lambda: self.after_done(project, task),
        )

    def after_done(self, project: Project, task: Task) -> tuple[BuiltinEventRecord, ...]:
        """What follows the write that made the task done: its frozen refs and its worktree go.

        Safe to do again, so an engine that stopped before or during it does
        it when it starts (``Recovery.finish_done_tasks``). The branch is never
        deleted: a task that ended without a merge keeps what it produced.
        """

        if task.frozen:
            forget_frozen(project.repo_path, task)
        return self._remove_task_worktree(project, task)

    @staticmethod
    def _ended_without_merge_event(
        project: Project, task: Task, *, passed_over: PassOver | None = None
    ) -> BuiltinEventRecord:
        """Record that the task ended without a merge: nothing was merged.

        Through a workflow without a merge step, or, with ``passed_over``,
        past a merge a person passed over: the move that did it, its merge
        step and the person are named.
        """

        return BuiltinEventRecord(
            event_type=ENDED_WITHOUT_MERGE_EVENT,
            payload={
                **(
                    {
                        "merge_passed_over": {
                            "step": passed_over.step,
                            "transition_id": passed_over.transition_id,
                            "by": passed_over.actor,
                        }
                    }
                    if passed_over is not None
                    else {}
                ),
                "branch": task.branch_name,
                # What the task produced: its branch's commit as it ended.
                "head_sha": (
                    head_sha(project.repo_path, f"refs/heads/{task.branch_name}")
                    if task.branch_name and project.repo_path
                    else None
                ),
                "target": project.default_branch,
            },
        )

    @staticmethod
    def _task_completed_event(project: Project, task: Task) -> BuiltinEventRecord:
        """Announce that a task reached done.

        The single point where a task becomes done, so it is the only honest
        anchor for "a task finished": a workflow step completing is not the
        same claim, and the task row's ``completed_at`` is state rather than a
        moment in the log. ``notify`` records the policy that governed the
        announcement at the time it was made -- see ``foreman.notifications.delivery``.
        """

        return BuiltinEventRecord(
            event_type="task.completed",
            payload={
                "task_id": task.id,
                "title": task.title,
                "task_type": task.task_type,
                "branch": task.branch_name,
                "completed_at": task.completed_at,
                "notify": resolve_notification_policy(project, task),
            },
        )

    def _remove_task_worktree(
        self,
        project: Project,
        task: Task,
    ) -> tuple[BuiltinEventRecord, ...]:
        """Delete the finished task's worktree and forget its path.

        A done task has nothing left to edit, and leaving its tree behind
        would accumulate one full checkout per completed task. A tree that
        holds work on no branch (a commit made with HEAD detached, uncommitted
        files) is kept and still named by the task, and
        ``engine.worktree_kept`` says what it holds. A removal that
        fails is recorded (``engine.worktree_remove_failed``) and the path is
        kept on the task: the tree is then reclaimed as any finished task's
        is, first when a new tree needs room under ``max_live_worktrees``
        (``enforce_worktree_limit``), or by ``foreman worktree prune``.
        """

        recorded = task.worktree_path
        if not recorded:
            task.worktree_path = None
            return ()
        try:
            holds = WorktreeManager(project).remove_unless_held(Path(recorded), task.branch_name or "")
        except (WorktreeError, GitError, OSError) as exc:
            return (
                BuiltinEventRecord(
                    event_type=WORKTREE_REMOVE_FAILED_EVENT,
                    payload={"path": recorded, "error": str(exc)},
                ),
            )
        if holds:
            return (
                BuiltinEventRecord(
                    event_type=WORKTREE_KEPT_EVENT, payload=kept_payload(recorded, holds)
                ),
            )
        task.worktree_path = None
        return (
            BuiltinEventRecord(
                event_type="engine.worktree_removed",
                payload={"path": recorded, "reason": "task_done"},
            ),
        )
