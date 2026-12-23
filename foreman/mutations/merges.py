"""A task merged by hand: a person's merge, recorded as the task's merge.

A person who merged a task's branch into the default branch outside the
engine says so with ``foreman task done KEY --merged <commit> --reason ...``.
Foreman checks the commit is on the default branch and holds the task
branch's head, then records the merge the way its own merge step does (a run
of the workflow's merge step and an ``engine.merge`` event on it), and the
person's approval at the merge-approval gate, both named for the person
(``docs/adr/new-a-hand-merge-is-the-tasks-merge.md``). Every reader of a
task's merges counts it; the steps that ran keep their own results.

Which commit is recorded as a merged task's merge is corrected with ``foreman
task correct-merge KEY --merged <commit> --reason ...``: checked as above,
recorded as its own event, the earlier record kept
(``docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..definitions.gate_steps import HUMAN_GATE_ROLE
from ..definitions.task_workflow import task_workflow
from ..domain.gate_version import MERGE_APPROVAL
from ..domain.facts import PERSON_SAID, make_fact
from ..domain.findings import TaskMerge
from ..domain.hand_merge import (
    DEFAULT_MERGE_STEP,
    MERGE_CORRECTED_EVENT,
    MERGE_EVENT,
    MERGE_ROLE,
    PERSON_BACKEND,
    hand_merge_record,
    is_hand_merge_payload,
    merge_recorded_at,
    not_before,
)
from ..domain.models import Event, HumanGateDecision, Project, Run, Task
from ..history.records import RunRecords, new_id
from ..notifications.delivery import NotificationDispatcher
from ..repo.facts import merge_facts
from ..repo.git import (
    GitError,
    commit_parents,
    commit_time,
    head_sha,
    is_ancestor,
    resolve_commit,
)
from .base import _RESOLVED_TASK_STATUSES, MutationBase, MutationError

#: The role of the engine's own records on a task, which are not steps of it.
_ENGINE_RECORD_ROLE = "_builtin:orchestrator"


@dataclass(frozen=True, slots=True)
class HandMerge:
    """A merge a person made, checked against the repository."""

    #: The commit on the default branch that holds the task's work.
    sha: str
    #: The task branch's head the commit holds, or None for a task with no branch.
    branch_head: str | None
    #: The default branch's commit before the merge, when git can say.
    target_before: str | None
    #: When the merge was committed, as the records keep times.
    at: str


#: A commit named by its id, whole or shortened.
_COMMIT_ID = re.compile(r"[0-9a-fA-F]{7,64}")


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


class MergeMutations(MutationBase):
    """Recording a merge a person made outside the engine."""

    def _check_hand_merge(self, task: Task, project: Project, commit: str) -> HandMerge:
        """The merge ``commit`` is, once the repository shows it holds the task's work.

        Refused when the commit is unknown, not on the default branch, does
        not hold the head of the task's branch, or is a later commit than the
        one that brought the head in (its first parent already held it). A
        branch that is gone is
        judged by the last commit a step of the task recorded. A task that
        never had a branch (backlog work built by hand) gives git nothing to
        check against, so its commit is named by id, and is not one another
        task already has as its merge.
        """

        repo = Path(project.repo_path)
        branch = project.default_branch
        if not task.branch_name and not _COMMIT_ID.fullmatch(commit.strip()):
            # Nothing of the task is in git to check the commit against: a name
            # that moves (`main`, `HEAD`) would close it with whatever is there.
            raise MutationError(
                f"Name the commit by its id (at least seven characters of it), not {commit!r}: "
                f"task {task.id} has no branch to check a moving name against."
            )
        try:
            sha = resolve_commit(repo, commit)
            if sha is None:
                raise MutationError(f"Commit {commit!r} is not in the repository at {repo}.")
            if not is_ancestor(repo, sha, f"refs/heads/{branch}"):
                raise MutationError(
                    f"Commit {sha[:10]} is not on {branch}: merge the task into {branch} first, "
                    "then record the merge."
                )
            head: str | None = None
            if not task.branch_name:
                others = [
                    key
                    for key in self.store.task_keys_merged_as(task.project_id, sha)
                    if key != task.task_key
                ]
                if others:
                    raise MutationError(
                        f"Commit {sha[:10]} is already the recorded merge of {', '.join(others)}. "
                        "Name the commit that carried this task's work."
                    )
            if task.branch_name:
                head = head_sha(repo, f"refs/heads/{task.branch_name}")
                if head is None:
                    head = next(
                        (run.commit_sha for run in reversed(self.store.list_runs(task_id=task.id)) if run.commit_sha),
                        None,
                    )
                if head is None:
                    raise MutationError(
                        f"Branch {task.branch_name} is gone and no step of task {task.id} recorded "
                        "a commit, so Foreman cannot check the commit holds the task's work."
                    )
                if not is_ancestor(repo, head, sha):
                    raise MutationError(
                        f"Commit {sha[:10]} does not contain the head of branch {task.branch_name} "
                        f"({head[:10]}): the task's work is not all in it."
                    )
            parents = commit_parents(repo, sha)
            # The commit must be the one that brought the head in, not any
            # later commit on the default branch: one whose first parent
            # already holds the head merged nothing of the task's.
            if head is not None and sha != head and parents and is_ancestor(repo, head, parents[0]):
                raise MutationError(
                    f"Commit {sha[:10]} is not the merge of branch {task.branch_name}: {branch} held its "
                    f"head ({head[:10]}) before it. Name the commit that merged the task."
                )
            # A merge commit's first parent is the default branch before it; a
            # squashed commit's only parent is too. A fast-forward (the
            # commit is the branch's head) leaves it unknown.
            before = parents[0] if parents and (len(parents) > 1 or sha != head) else None
            at = min(commit_time(repo, sha), self._now())
        except (GitError, OSError, ValueError) as exc:
            raise MutationError(f"Git could not check commit {commit!r}: {exc}") from exc
        return HandMerge(sha=sha, branch_head=head, target_before=before, at=_stamp(at))

    def _merge_steps(self, project: Project, task: Task) -> tuple[str, str | None]:
        """The task's workflow's merge step, and its merge-approval gate if it has one."""

        workflow = task_workflow(self.store, task, project=project)
        steps = list(workflow.steps) if workflow is not None else []
        merge = next((step.id for step in steps if step.role == MERGE_ROLE), DEFAULT_MERGE_STEP)
        gate = next(
            (step.id for step in steps if step.role == HUMAN_GATE_ROLE and step.policy == MERGE_APPROVAL),
            None,
        )
        return merge, gate

    def _merge_recorded_since_reopen(self, task: Task) -> Event | None:
        """The task's merge recorded since it was last reopened, if there is one.

        By when it was recorded, not by its commit's time: a person may
        record, after a reopening, a merge they made before it.
        """

        merged = self.store.last_recorded_merge(task.id)
        if merged is None:
            return None
        reopened = self.store.latest_task_event(task.id, "human.task_reopened")
        if reopened is None or not_before(merge_recorded_at(merged), reopened.timestamp):
            return merged
        return None

    def _closed_by_hand_since_reopen(self, task: Task) -> bool:
        closed = self.store.latest_task_event(task.id, "human.task_completed")
        if closed is None:
            return False
        reopened = self.store.latest_task_event(task.id, "human.task_reopened")
        return reopened is None or not_before(closed.timestamp, reopened.timestamp)

    def _refuse_second_merge(self, task: Task) -> None:
        merged = self._merge_recorded_since_reopen(task)
        if merged is not None:
            sha = (self._recorded_merge_sha(task) or "")[:10]
            who = "by hand" if is_hand_merge_payload(merged.payload) else "by Foreman"
            raise MutationError(
                f"Task {task.id}'s merge is already recorded ({who}{f' as {sha}' if sha else ''}). "
                "To correct which commit it is: "
                f"`foreman task correct-merge {task.task_key or task.id} --merged <commit> --reason ...`."
            )

    def _hand_merge_project(self, task: Task) -> Project:
        project = self.store.get_project(task.project_id)
        if project is None:
            raise MutationError(f"Task {task.id} references unknown project {task.project_id!r}.")
        return project

    def record_merge_of_done_task(self, task: Task, commit: str, reason: str) -> Event:
        """Record the hand merge of a task already marked done by hand, without closing it again.

        For a task closed with ``foreman task done --reason`` before its merge
        could be recorded: the merge and the person's approval are added, and
        the task's own close (who, when, why) stays as it was.
        """

        if task.status != "done" or not self._closed_by_hand_since_reopen(task):
            raise MutationError(
                f"Task {task.id} is {task.status}"
                f"{'' if task.status != 'done' else ', and Foreman finished it'}; only a task "
                "marked done by hand can have a hand merge recorded after."
            )
        self._refuse_second_merge(task)
        project = self._hand_merge_project(task)
        merge = self._check_hand_merge(task, project, commit)
        with self._one_transaction():
            event = self._write_hand_merge(task, project, merge, reason)
        self._announce(event)
        return event

    def correct_merge(self, task: Task, commit: str, reason: str) -> Event:
        """Correct which commit is recorded as a merged task's merge, on a person's word.

        ``commit`` is checked as a hand merge is (``_check_hand_merge``). The
        record that stands is replaced, never rewritten: its ``task_merges``
        row, its event and its run stay, the row marked as replaced, and the
        correction is an event (``human.merge_corrected``) and a fact
        (``merge.corrected``) of its own, naming the person, the reason and
        the earlier record. The task is not reopened: its status, its step
        and its moves stay as they were.
        """

        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise MutationError("Say why the recorded merge is corrected: a reason is required.")
        if not self.decides_gates or not self.acting_as_person():  # type: ignore[attr-defined]
            raise MutationError(
                "Only a person may correct a task's recorded merge, themselves; "
                f"{self.actor or self.role} ({self.role}, via {self.via}) may not."
            )
        read = self._read_for_change(task)
        name = task.task_key or task.id
        earlier = self._standing_merge(task)
        project = self._hand_merge_project(task)
        merge = self._check_hand_merge(task, project, commit)
        if merge.sha == earlier.sha:
            raise MutationError(
                f"Commit {merge.sha[:10]} is already the recorded merge of task {name}: "
                "there is nothing to correct."
            )
        merge_step, _ = self._merge_steps(project, task)
        landed = {
            "sha": merge.sha,
            "target": project.default_branch,
            "merged_at": merge.at,
            "branch": task.branch_name,
            "branch_head": merge.branch_head,
            **merge_facts(project.repo_path, merge.target_before, merge.branch_head, merge.sha),
        }
        before = {
            "sha": earlier.sha,
            "merged_at": str(earlier.merged_at),
            "event_id": earlier.event_id,
            **self._merged_by_hand_as_recorded(task),
        }
        with self._one_transaction():
            self._hold_for_change(task, read, "correct the merge of")
            event = self._audit(
                task,
                MERGE_CORRECTED_EVENT,
                step="correct_merge",
                reason=clean_reason,
                earlier=before,
                **landed,
            )
            corrected = TaskMerge(
                event_id=event.id,
                project_id=task.project_id,
                task_key=task.task_key,
                merged_at=merge.at,
                sha=merge.sha,
                target_before=merge.target_before,
            )
            if not self.store.replace_task_merge(earlier, corrected):
                raise MutationError(
                    f"The recorded merge of task {name} was corrected since it was read; "
                    "nothing was changed. Look at it again."
                )
            self.store.write_facts(
                self.store._connection,
                [
                    make_fact(
                        project_id=task.project_id,
                        owner_id=task.id,
                        name="merge.corrected",
                        value={**landed, "reason": clean_reason, "earlier": before},
                        level=PERSON_SAID,
                        actor=self._who(),
                        step=merge_step,
                        # Of no visit: it is made after the workflow has ended.
                        subject=merge.sha,
                        at=event.timestamp,
                    )
                ],
            )
        self._announce(event)
        return event

    def _merged_by_hand_as_recorded(self, task: Task) -> dict[str, object]:
        """Who made the merge by hand, as recorded: a correction changes the commit, not who merged.

        Read from the merge's event, or from an earlier correction when
        retention has pruned it; empty for a merge Foreman made.
        """

        merged = self.store.last_recorded_merge(task.id)
        if merged is not None:
            recorded = merged.payload
        else:
            corrected = self.store.latest_task_event(task.id, MERGE_CORRECTED_EVENT)
            recorded = (corrected.payload.get("earlier") or {}) if corrected is not None else {}
        if not is_hand_merge_payload(recorded):
            return {}
        return {"by_hand": True, "by": recorded.get("by")}

    def _standing_merge(self, task: Task) -> TaskMerge:
        """The merge record a correction replaces, or a refusal saying why there is none."""

        name = task.task_key or task.id
        merges = self.store.task_merges(task.project_id, task.task_key) if task.task_key else []
        if not merges:
            raise MutationError(
                f"Task {name} has no recorded merge to correct. A merge a person made by hand is "
                f"recorded with `foreman task done {name} --merged <commit> --reason ...`."
            )
        if task.status not in _RESOLVED_TASK_STATUSES:
            raise MutationError(
                f"Task {name} is {task.status}; the recorded merge is corrected once the task is finished."
            )
        reopened = self.store.latest_task_event(task.id, "human.task_reopened")
        if reopened is not None and self._merge_recorded_since_reopen(task) is None:
            raise MutationError(
                f"The merge recorded for task {name} is from before it was reopened, and none is recorded "
                f"since. Record it with `foreman task done {name} --merged <commit> --reason ...`."
            )
        return merges[-1]

    def _write_hand_merge(self, task: Task, project: Project, merge: HandMerge, reason: str) -> Event:
        """Write the person's approval at the merge gate, the merge run and its ``engine.merge`` event.

        The caller holds the transaction. Each is stamped with the time the
        merge was committed, so a merge recorded later still reads in the
        order it happened; ``recorded_at`` says when it was recorded.
        """

        who = (self.actor or "").strip() or self.via
        recorded_at = _stamp(self._now())
        merge_step, gate_step = self._merge_steps(project, task)
        short = merge.sha[:7]
        runs = [run for run in self.store.list_runs(task_id=task.id) if run.role_id != _ENGINE_RECORD_ROLE]
        latest = runs[-1] if runs else None
        approved = (
            latest is not None
            and latest.role_id == HUMAN_GATE_ROLE
            and latest.workflow_step == gate_step
            and (latest.outcome or "").lower() == "approve"
        )
        if gate_step is not None and not approved:
            gate_run = Run(
                id=new_id("run"),
                task_id=task.id,
                project_id=task.project_id,
                role_id=HUMAN_GATE_ROLE,
                workflow_step=gate_step,
                agent_backend=PERSON_BACKEND,
                status="completed",
                outcome="approve",
                outcome_detail=reason,
                commit_sha=merge.branch_head,
                started_at=merge.at,
                completed_at=merge.at,
                created_at=merge.at,
            )
            self.store.save_run(gate_run)
            self.store.save_human_gate_decision(
                HumanGateDecision(
                    id=new_id("hg"),
                    task_id=task.id,
                    project_id=task.project_id,
                    workflow_step=gate_step,
                    decision="approve",
                    note=reason,
                    decided_by=who,
                    decided_at=merge.at,
                    run_id=gate_run.id,
                    branch_sha=merge.branch_head,
                    base_sha=merge.target_before,
                    # The person named the commit they merged, which holds the head.
                    version_named=True,
                )
            )
        merge_run = Run(
            id=new_id("run"),
            task_id=task.id,
            project_id=task.project_id,
            role_id=MERGE_ROLE,
            workflow_step=merge_step,
            agent_backend=PERSON_BACKEND,
            status="completed",
            outcome="success",
            outcome_detail=f"Merged by hand into {project.default_branch} as {short} by {who}.",
            branch_name=task.branch_name,
            record=hand_merge_record(
                merged_by=who,
                merged_via=self.via,
                sha=merge.sha,
                target=project.default_branch,
                branch_head=merge.branch_head,
                reason=reason,
                recorded_at=recorded_at,
            ),
            started_at=merge.at,
            completed_at=merge.at,
            created_at=merge.at,
        )
        self.store.save_run(merge_run)
        event = RunRecords(self.store, NotificationDispatcher(self.store)).run_event(
            merge_run,
            MERGE_EVENT,
            {
                "task_key": task.task_key,
                "branch": task.branch_name,
                "target": project.default_branch,
                "sha": merge.sha,
                "branch_head": merge.branch_head,
                "by": who,
                "via": self.via,
                "by_hand": True,
                "reason": reason,
                "recorded_at": recorded_at,
                **merge_facts(project.repo_path, merge.target_before, merge.branch_head, merge.sha),
            },
            role_id=self.role,
            timestamp=merge.at,
        )
        # The person's word that this commit is the task's merge: a fact of
        # the merge step, theirs (ADR-0053 decision 3), written with the merge's
        # event in one transaction (the caller's, which holds the run too).
        landed = {
            key: event.payload[key]
            for key in ("sha", "target", "target_before", "branch", "branch_head", "commits", "commits_total", "changes")
            if key in event.payload
        }
        self.store.save_event_with_facts(
            event,
            [
                make_fact(
                    project_id=task.project_id,
                    owner_id=task.id,
                    name="merge.landed",
                    value=landed,
                    level=PERSON_SAID,
                    actor=who,
                    step=merge_step,
                    run_id=merge_run.id,
                    subject=merge.sha,
                    at=merge.at,
                )
            ],
        )
        return event

    def _announce(self, event: Event) -> None:
        """Offer a committed merge to the process log and the notifier, as the engine's are."""

        RunRecords(self.store, NotificationDispatcher(self.store)).announce(event, step=None)
