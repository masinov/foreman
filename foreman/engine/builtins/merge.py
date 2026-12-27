"""``_builtin:merge``: merging a task's branch into the default branch.

A branch behind the default branch is brought up to date and tested again
first (ADR-0026); the operator's checkout follows a merge when it is on the
default branch (ADR-0031).

Merges of one project are taken one at a time (ADR-0051 decision 4): the
merge step needs the project's built-in ``merge`` resource, of one holder,
which the engine takes before the step starts (``foreman.engine.step_resources``)
and gives back when it ends, so it is held from the preflight to the landed
commit. A merge that cannot take it waits at its step, in the order tasks
reached it. The step checks, when it starts and again just before git lands
the merge, that no other task holds the merge.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from typing import Callable

from ...domain.blocks import Block

from ...domain.errors import FencedWriteError
from ...domain.hand_merge import (
    DEFAULT_MERGE_STEP,
    MERGE_ROLE,
    REOPENED_EVENT,
    merge_recorded_at,
    not_before,
)
from ...domain.merge_checks import CRITERIA_CHANGED
from ...domain.merge_requirements import GuardEvaluation, MergeRequirement
from ...domain.models import CompletionEvidence, Project, Task
from ...domain.settings import settings_of
from ...repo.adrs import Settlement, settle, touches_adrs
from ...repo.git import (
    CarriedWork,
    CheckoutFollow,
    GitError,
    GitMergeResult,
    MergeOf,
    carried_by_merge,
    commits_behind,
    follow_branch_in_checkout,
    head_sha,
    is_worktree_clean,
    merge_branch,
    merge_of,
    merge_preflight,
    push_branch,
    read_file_at,
    run_git,
    sync_branch_with_base,
)
from ...repo.facts import changes_between, merge_facts
from ...repo.worktrees import WorktreeError, WorktreeManager
from ...store import ForemanStore
from .adr_references import refuse_code_references
from .base import BuiltinEventRecord, BuiltinExecutorBase, BuiltinResult, _task_worktree
from .completion import _completion_guard_payload, _frozen_payload, only_stale


def _follow_operator_checkout(project: Project, sha: str | None) -> BuiltinEventRecord | None:
    """Bring the project's own checkout to the merge, and say what happened.

    Nothing is said when that checkout is on another branch or already shows
    the merge. A checkout that could not be brought along is reported, not an
    error: the merge is done whatever happens there.
    """

    if not sha:
        return None
    try:
        followed = follow_branch_in_checkout(project.repo_path, project.default_branch, sha)
    except (GitError, OSError) as exc:
        followed = CheckoutFollow("left", reason=str(exc))
    if followed.state == "updated":
        return BuiltinEventRecord(
            event_type="engine.checkout_updated",
            payload={
                "path": str(project.repo_path),
                "branch": project.default_branch,
                "from_sha": followed.from_sha,
                "sha": sha,
            },
        )
    if followed.state == "left":
        return BuiltinEventRecord(
            event_type="engine.checkout_behind",
            payload={
                "path": str(project.repo_path),
                "branch": project.default_branch,
                "sha": sha,
                "reason": followed.reason,
            },
        )
    return None


def _assert_merge_is_ours(store: ForemanStore | None, project: Project, task: Task) -> None:
    """Refuse to go on while another task holds the project's merge.

    Raised as a lost lease (``FencedWriteError``): this step's own hold
    lapsed and another merge has the integration worktree now. The task
    resumes at its merge, and waits its turn.
    """

    if store is None:
        return
    other = store.merge_held_by_another(project.id, task.id)
    if other is not None:
        raise FencedWriteError(
            f"Project {project.id}'s merge is held by another task ({other.task_id}): "
            f"task {task.id} does not merge until it holds it."
        )


def _merge_failed(branch: str, error: str) -> BuiltinResult:
    return BuiltinResult(
        outcome="failure",
        detail=error,
        events=(
            BuiltinEventRecord(
                event_type="engine.merge_failed",
                payload={"branch": branch, "error": error},
            ),
        ),
    )


def _read_head(repo_path: Path | str, ref: str) -> str | None:
    """The commit a ref points at, or None; a failed read is not the merge's failure."""

    try:
        return head_sha(repo_path, ref)
    except (GitError, OSError):
        return None


def _merge_message(project: Project, task: Task, *, commit: str | None = None) -> str:
    """The merge commit's message (ADR-0040): the task's key and title, then its change file's text.

    The change file is read from ``commit`` (what the merge actually lands)
    falling back to the branch ref, at ``changes/<task key>.md`` (a branch
    with no key uses its name, slashes as dashes). A branch without one gets
    the first line only.
    """

    key = _merge_key(task)
    subject = f"Merge {key}: {task.title}".strip() if key else f"Merge {task.title}".strip()
    ref = commit or task.branch_name or ""
    change = read_file_at(project.repo_path, ref, f"changes/{key}.md") if key and ref else None
    body = (change or "").strip()
    return f"{subject}\n\n{body}" if body else subject


def _merge_key(task: Task) -> str:
    """What the merge commit's subject names the task by: its key, else its branch's name."""

    return task.task_key or (task.branch_name or "").replace("/", "-")


def _is_our_merge_of(task: Task, subject: str) -> bool:
    """Whether a merge commit's subject is the one the merge step writes for ``task``.

    Read by the task's key alone (``Merge <key>: ...``): its title may have
    been edited since.
    """

    key = _merge_key(task)
    if key:
        return subject.startswith(f"Merge {key}: ") or subject == f"Merge {key}:"
    return subject == f"Merge {task.title}".strip()


@dataclass(frozen=True, slots=True)
class LandedMerge:
    """A merge of the task branch's head that is already on the default branch."""

    merge: MergeOf
    #: The branch head it merged: the head the branch is at now.
    branch_head: str
    #: Whether it is on record (in the task's merges, from its ``engine.merge``).
    recorded: bool


def merge_already_landed(
    store: ForemanStore | None, project: Project, task: Task
) -> LandedMerge | None:
    """The merge of this task's branch head already on the default branch, or None.

    The one way the merge step knows it has nothing left to land (FOR-F134,
    FOR-F142): the merge commit on the default branch's first-parent line
    whose second parent is the head the branch is at now (``merge_of``), that
    is either on record as one of the task's merges (its ``engine.merge``) or,
    when the record was never written, the commit the merge step made for
    this task (its subject names the task's key). It is matched by the branch
    head, never by the task alone: a branch brought up to date or given new
    commits since has another head, and is merged as any branch is.
    """

    if not task.branch_name:
        return None
    head = _read_head(project.repo_path, f"refs/heads/{task.branch_name}")
    if not head:
        return None
    found = merge_of(project.repo_path, head, project.default_branch)
    if found is None:
        return None
    if _is_recorded_merge(store, project, task, found.merge_sha):
        return LandedMerge(merge=found, branch_head=head, recorded=True)
    if _is_our_merge_of(task, found.subject):
        return LandedMerge(merge=found, branch_head=head, recorded=False)
    return None


def _finished(project: Project, task: Task, landed: LandedMerge) -> BuiltinResult:
    """The merge step's result when its merge already landed: that merge, recorded once.

    On record, nothing is written again: its ``engine.merge`` and its
    ``merge.landed`` are there, and the step's move names the branch head it
    merged (the head the branch is at). Not on record (the engine stopped
    between git landing it and the event), what the landing would have
    recorded is recorded now, as :func:`_landed` does for a merge it made:
    the person's checkout is brought along and the default branch pushed
    where the project asks; nothing is merged.
    """

    short = landed.merge.merge_sha[:7]
    if landed.recorded:
        return BuiltinResult(
            outcome="success",
            detail=(
                f"Branch {task.branch_name!r} at {landed.branch_head[:7]} is already merged "
                f"into {project.default_branch!r} as {short}, on record."
            ),
        )
    try:
        integration_path = WorktreeManager(project).ensure_integration()
    except WorktreeError:
        # Only a push reads it; the repository's refs are the same.
        integration_path = Path(project.repo_path)
    result = _landed(
        project,
        task,
        integration_path,
        GitMergeResult(
            success=True,
            detail=(
                f"Branch {task.branch_name!r} at {landed.branch_head[:7]} was merged into "
                f"{project.default_branch!r} as {short} before the engine stopped; "
                "the merge is recorded now."
            ),
            sha=landed.merge.merge_sha,
        ),
        target_before=landed.merge.target_before,
        branch_head=landed.branch_head,
    )
    events = tuple(
        BuiltinEventRecord(
            event_type=event.event_type,
            payload={**event.payload, "recovered": True},
            schema_version=event.schema_version,
        )
        if event.event_type == "engine.merge"
        else event
        for event in result.events
    )
    return BuiltinResult(outcome=result.outcome, detail=result.detail, events=events)


def _landed(
    project: Project,
    task: Task,
    integration_path: Path,
    result: GitMergeResult,
    *,
    target_before: str | None = None,
    branch_head: str | None = None,
    settlements: tuple[Settlement, ...] = (),
) -> BuiltinResult:
    """A merge that landed: bring a person's checkout along and push when asked.

    ``target_before`` and ``branch_head`` are the default branch's and the task
    branch's commits just before the merge; what the merge brought in is
    recorded on the event from them (ADR-0038).
    """

    numbered = [list(pair) for s in settlements for pair in s.numbered]
    adr_facts = {"adrs": numbered} if numbered else {}
    events = [
        BuiltinEventRecord(
            event_type="engine.merge",
            payload={
                "branch": task.branch_name,
                "target": project.default_branch,
                "worktree": str(integration_path),
                "sha": result.sha,
                # The branch's commit it merged: what the step's move is about,
                # and what a merge that already landed is matched by.
                **({"branch_head": branch_head} if branch_head else {}),
                **merge_facts(project.repo_path, target_before, branch_head, result.sha),
                **adr_facts,
            },
        )
    ]
    detail = result.detail
    for settlement in settlements:
        for old, new in settlement.numbered:
            detail = f"{detail}\nNumbered {old} as {new}."
    followed = _follow_operator_checkout(project, result.sha)
    if followed is not None:
        events.append(followed)
    remote = settings_of(project).merge_push_remote
    if remote:
        # The merge is done whatever the push does: a remote that is
        # down or refuses must not send finished work back to develop.
        pushed = push_branch(
            integration_path, remote=remote, branch=project.default_branch
        )
        if pushed.returncode == 0:
            events.append(
                BuiltinEventRecord(
                    event_type="engine.push",
                    payload={
                        "remote": remote,
                        "branch": project.default_branch,
                        "sha": result.sha,
                    },
                )
            )
            detail = f"{detail}\nPushed {project.default_branch} to {remote}."
        else:
            error = pushed.stderr or pushed.stdout or "git push failed"
            events.append(
                BuiltinEventRecord(
                    event_type="engine.push_failed",
                    payload={
                        "remote": remote,
                        "branch": project.default_branch,
                        "sha": result.sha,
                        "error": error,
                    },
                )
            )
            detail = (
                f"{detail}\nMerged, but not pushed: pushing "
                f"{project.default_branch} to {remote} failed. {error}"
            )
    return BuiltinResult(outcome="success", detail=detail, events=tuple(events))


def _is_recorded_merge(store: ForemanStore | None, project: Project, task: Task, sha: str) -> bool:
    """Whether ``sha`` is a merge this task already has on record.

    A task merged once and opened again has its branch on the default branch
    through its own earlier merge. That is not new work carried by another
    task: the merge goes on to the guards, which say there is nothing to merge.
    """

    if store is None or not task.task_key:
        return False
    return any(merge.sha == sha for merge in store.task_merges(project.id, task.task_key))


def carried_merge_on_record(
    store: ForemanStore | None, project: Project, task: Task
) -> CarriedWork | None:
    """The carrying merge this task's last ``engine.merge`` already names, or None.

    What :func:`merge_already_landed` is for a merge of the branch's own
    head: the engine stopped after recording that another task's merge
    carried the work and before the step's move (FOR-F322). The record is
    this step's result only while it is still true of the branch: git finds
    the same carrying merge for the same commit of work, so a branch given
    new work since, or whose carrying merge was reverted, is not finished on
    it. Nor is a task reopened since: that merge ended its earlier life.
    """

    if store is None or not task.branch_name:
        return None
    event = store.last_recorded_merge(task.id)
    if event is None or not event.payload.get("carried_by"):
        return None
    reopened = store.latest_task_event(task.id, REOPENED_EVENT)
    if reopened is not None and not not_before(merge_recorded_at(event), reopened.timestamp):
        return None
    carried = carried_by_merge(project.repo_path, task.branch_name, project.default_branch)
    if carried is None:
        return None
    recorded = (event.payload["carried_by"], event.payload.get("branch_head"))
    return carried if recorded == (carried.merge_sha, carried.work_sha) else None


def _carried_detail(project: Project, task: Task, carried: CarriedWork) -> str:
    return (
        f"Nothing to merge: the work of branch {task.branch_name!r} is already on "
        f"{project.default_branch!r}, carried by {carried.merge_sha[:7]}"
        f"{f' ({carried.subject})' if carried.subject else ''}."
    )


def _carried(project: Project, task: Task, carried: CarriedWork) -> BuiltinResult:
    """A branch whose work another merge already landed: the task's merge is that merge.

    Recorded as the merge step records its own (an ``engine.merge`` event),
    naming the commit that carried the work, so every reader of a task's
    merges finds it; nothing is merged and nothing is pushed. The commits and
    the files named are this branch's own: the carrying merge's other work
    belongs to the task that was merged.
    """

    detail = _carried_detail(project, task, carried)
    events = [
        BuiltinEventRecord(
            event_type="engine.merge",
            payload={
                "branch": task.branch_name,
                "target": project.default_branch,
                "sha": carried.merge_sha,
                "branch_head": carried.work_sha,
                "carried_by": carried.merge_sha,
                "carried_by_subject": carried.subject,
                **_carried_facts(project, carried),
            },
        )
    ]
    return BuiltinResult(outcome="success", detail=detail, events=tuple(events))


def _carried_facts(project: Project, carried: CarriedWork) -> dict:
    """The carried branch's commits, and the files it changed since it left the default branch."""

    facts = merge_facts(project.repo_path, carried.target_before, carried.work_sha, None)
    try:
        base = run_git(
            project.repo_path, "merge-base", carried.target_before, carried.work_sha, check=False
        ).stdout.strip()
        changes = changes_between(project.repo_path, base, carried.work_sha) if base else None
    except (GitError, OSError):
        changes = None
    if changes is not None:
        facts["changes"] = changes
    return facts


def _not_landed(project: Project, task: Task, result: GitMergeResult) -> BuiltinResult:
    """A conflict goes back to develop; any other failure fails the step."""

    if result.conflict:
        detail = (
            f"Merge conflict against {project.default_branch!r}. Reconcile branch "
            f"{task.branch_name!r} with the latest {project.default_branch!r}, then "
            "complete another develop pass. Conflict-resolution changes must go back "
            "through code review before merge.\n\n"
            f"{result.detail}"
        )
        return BuiltinResult(
            outcome="conflict",
            detail=detail,
            events=(
                BuiltinEventRecord(
                    event_type="engine.merge_conflict",
                    payload={
                        "branch": task.branch_name,
                        "target": project.default_branch,
                        "error": result.detail,
                    },
                ),
            ),
        )

    return BuiltinResult(
        outcome="failure",
        detail=result.detail,
        events=(
            BuiltinEventRecord(
                event_type="engine.merge_failed",
                payload={
                    "branch": task.branch_name,
                    "error": result.detail,
                },
            ),
        ),
    )


class MergeStep(BuiltinExecutorBase):
    """Merging a task's branch."""

    def _merge(
        self,
        *,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        evidence_builder: Callable[[Task, Project], CompletionEvidence | None] | None = None,
        working_dir: Path | None = None,
        merge_commit: str | None = None,
        step_id: str = DEFAULT_MERGE_STEP,
        requires: Sequence[MergeRequirement] | None = None,
        merge_gates: Collection[str] | None = None,
    ) -> BuiltinResult:
        if not task.branch_name:
            return _merge_failed("", "Task branch is not set.")

        # A merge cannot be taken back, so an engine whose lease on the task
        # lapsed or was taken over does not start one (``FencedWriteError``,
        # which the workflow runner turns into a lost lease).
        if store is not None:
            store.assert_task_fence(task.id)
        _assert_merge_is_ours(store, project, task)

        # A merge of the branch's head that already landed is this step's
        # result, however the task came to be here again (the engine stopped
        # after git landed it, before the event or before the move): it is
        # recorded where it is not, and nothing is merged again.
        already = merge_already_landed(store, project, task)
        if already is not None:
            return _finished(project, task, already)
        # So is a merge of another task's on record as the one that carried
        # this branch's work: its event and its fact are there.
        on_record = carried_merge_on_record(store, project, task)
        if on_record is not None:
            return BuiltinResult(
                outcome="success", detail=f"{_carried_detail(project, task, on_record)} It is on record."
            )

        # Work the developer left uncommitted in the task's own tree is not on
        # the branch, so merging would silently drop it. Refuse instead.
        task_dir = _task_worktree(project, task, working_dir)
        if task_dir is not None and not is_worktree_clean(task_dir):
            return self._block_task(
                task,
                detail=(
                    f"Task worktree {task_dir} has uncommitted changes. Commit or discard "
                    "them before merging."
                ),
                event_type="engine.merge_blocked",
                payload={
                    "branch": task.branch_name,
                    "target": project.default_branch,
                    "reason": "dirty_worktree",
                    "worktree": str(task_dir),
                },
            )

        # Work another branch's merge already brought in (a task that merged
        # this branch into its own and was merged first) is delivered: the
        # task finishes, recording the merge that carried it. Bringing the
        # branch up to date would leave it with nothing to merge.
        carried = carried_by_merge(project.repo_path, task.branch_name, project.default_branch)
        if carried is not None and not _is_recorded_merge(store, project, task, carried.merge_sha):
            return _carried(project, task, carried)

        # What lands must be what was tested and reviewed (ADR-0026). A branch
        # that lacks the default branch's head is brought up to date in the
        # task's own worktree and goes back to the test step; it is not merged.
        behind = commits_behind(project.repo_path, task.branch_name, project.default_branch)
        if behind > 0:
            return self._update_behind_branch(
                project=project, task=task, task_dir=task_dir, behind=behind, step_id=step_id
            )

        try:
            integration_path = WorktreeManager(project).ensure_integration()
        except WorktreeError as exc:
            # The trees are at fault, not the work: the task waits at its merge
            # for a person, and nothing before it is done again (FOR-F8).
            return self._block_task(
                task,
                detail=str(exc),
                event_type="engine.merge_blocked",
                payload={
                    "branch": task.branch_name,
                    "target": project.default_branch,
                    "reason": "integration_worktree",
                },
            )

        # The commit the guards judge is the commit that lands: the approved
        # one, or the branch head read once here. A branch that moves while the
        # guards run is not merged at its new head, which nothing judged.
        judged = merge_commit or _read_head(project.repo_path, f"refs/heads/{task.branch_name}")

        # Numbering a decision renames its file in the merge commit, which no
        # test runs on, so it changes documents only: code that names the file
        # goes back to be changed and tested (ADR-0040).
        if judged:
            try:
                refused = refuse_code_references(project, task, judged, step_id=step_id)
            except (GitError, OSError) as exc:
                return _merge_failed(task.branch_name, str(exc))
            if refused is not None:
                return refused

        # Run full merge preflight in the integration worktree: the tree the
        # merge will actually happen in is the one that has to be clean.
        preflight = merge_preflight(
            integration_path,
            source_branch=task.branch_name,
            target_branch=project.default_branch,
            source_commit=judged,
        )
        if not preflight.success:
            return self._block_task(
                task,
                detail=preflight.detail,
                event_type="engine.merge_blocked",
                payload={
                    "branch": task.branch_name,
                    "target": project.default_branch,
                    "reason": preflight.reason or "preflight_failed",
                },
            )

        guard_eval: GuardEvaluation | None = None
        if settings_of(project).completion_guard_enabled:
            refused, guard_eval = self._guard_completion(
                project=project,
                task=task,
                store=store,
                evidence_builder=evidence_builder,
                merge_commit=judged,
                approved=merge_commit is not None,
                requires=requires,
                merge_gates=merge_gates,
                step_id=step_id,
            )
            if refused is not None:
                return refused
        else:
            # A frozen file changed after the freeze is refused whatever the
            # completion guard's setting says (ADR-0041 section 3).
            refused = self._guard_frozen(project=project, task=task, store=store, merge_commit=judged)
            if refused is not None:
                return refused

        # The merge lands in Foreman's own integration worktree. A person's
        # checkout sitting on the default branch is then brought along, the
        # way a fast-forward pull would (ADR-0031).
        target_before = _read_head(integration_path, f"refs/heads/{project.default_branch}")
        branch_head = judged
        # A decision a branch wrote as ``new-<slug>.md`` is numbered in the
        # merge commit, against the default branch as it is now (ADR-0040).
        # The branch is not touched and only documents are changed, so the code
        # that lands is what was tested, and the number cannot be taken by a
        # merge that landed since.
        settled: list[Settlement] = []
        adr_dir = settings_of(project).adr_dir

        def number_adrs(tree: Path) -> str | None:
            staged = run_git(tree, "diff", "--cached", "--name-only", "-z", "HEAD", check=False)
            changed = [path for path in staged.stdout.split("\0") if path]
            if not touches_adrs(changed, adr_dir):
                return None
            settlement = settle(tree, adr_dir, changed)
            if settlement is None:
                return None
            settled.append(settlement)
            return settlement.refusal()

        # The guards above take time: the lease is checked again as late as it
        # can be before git lands the merge.
        if store is not None:
            store.assert_task_fence(task.id)
        _assert_merge_is_ours(store, project, task)

        result: GitMergeResult = merge_branch(
            integration_path,
            # The commit the guards judged (the approved one, when a gate
            # approved one): a branch that moves now is not merged with it.
            source_branch=judged or task.branch_name,
            target_branch=project.default_branch,
            # Only a branch that brings a decision is merged in two steps.
            finish=number_adrs
            if _brings_adrs(integration_path, project, task, adr_dir, commit=judged)
            else None,
            message=_merge_message(project, task, commit=judged),
        )
        if result.refused:
            return self._block_task(
                task,
                detail=result.detail,
                event_type="engine.merge_blocked",
                payload={
                    "branch": task.branch_name,
                    "target": project.default_branch,
                    "reason": next(
                        ("adr_not_text" for s in settled if s.problem), "duplicate_adr_numbers"
                    ),
                    "duplicates": [
                        {"number": number, "files": list(files)}
                        for s in settled
                        for number, files in s.duplicates
                    ],
                },
            )
        if result.success:
            landed = _landed(
                project,
                task,
                integration_path,
                result,
                target_before=target_before,
                branch_head=branch_head,
                settlements=tuple(settled),
            )
            # If the branch moved while the merge ran, do not mark the task done
            # and silently abandon the new commit: record a retest event and
            # route back to test (FOR-154).
            after_head = _read_head(project.repo_path, f"refs/heads/{task.branch_name}")
            if judged and after_head and after_head != judged:
                retest_event = BuiltinEventRecord(
                    event_type="engine.merge_retest",
                    payload={
                        "branch": task.branch_name,
                        "target": project.default_branch,
                        "reason": "branch_moved_during_merge",
                        "landed_sha": judged,
                        "head_sha": after_head,
                        "sha": result.sha,
                    },
                )
                return BuiltinResult(
                    outcome="updated",
                    detail=(
                        f"{landed.detail}\nBranch {task.branch_name!r} moved to "
                        f"{after_head[:7]} while {judged[:7]} was merging. "
                        "Returning to test before marking done."
                    ),
                    events=(*landed.events, retest_event),
                    guard_result=guard_eval,
                )
            landed.guard_result = guard_eval
            return landed
        not_landed = _not_landed(project, task, result)
        not_landed.guard_result = guard_eval
        return not_landed

    def _guard_frozen(
        self, *, project: Project, task: Task, store: ForemanStore | None, merge_commit: str | None = None
    ) -> BuiltinResult | None:
        """Refuse the merge when a frozen file's content changed after the freeze.

        Judged as the commit the merge lands holds the files (the approved one,
        when a gate approved one), not as the branch's head does.
        """

        head = merge_commit or (
            _read_head(project.repo_path, f"refs/heads/{task.branch_name}") if task.branch_name else None
        )
        reason = self._frozen_block_reason(project, task, store, head, merge_commit)
        if reason is None:
            return None
        task.status = "blocked"
        task.blocked_reason = reason
        task.block = Block(kind="no_route", step=task.workflow_current_step)
        # The step stays: the runner moves the task on from it (``move_task``).
        task.workflow_carried_output = None
        return BuiltinResult(
            outcome="blocked",
            detail=reason,
            events=(
                BuiltinEventRecord(
                    event_type="engine.completion_guard",
                    payload={"reasons": [reason], "head_sha": head, **_frozen_payload(task)},
                ),
            ),
        )

    def _guard_completion(
        self,
        *,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        evidence_builder: Callable[[Task, Project], CompletionEvidence | None] | None,
        merge_commit: str | None = None,
        approved: bool = False,
        requires: Sequence[MergeRequirement] | None = None,
        merge_gates: Collection[str] | None = None,
        step_id: str = DEFAULT_MERGE_STEP,
    ) -> tuple[BuiltinResult | None, GuardEvaluation | None]:
        """Build the task's evidence and refuse the merge when declared requirements fall short.

        ``merge_commit`` is the commit the merge lands; ``approved`` says a
        gate approved it. A branch head read for the merge that is not the
        head the evidence was built from moved meanwhile: it is tested and
        reviewed again, as a branch that moved after its tests is. So is a task
        whose acceptance criteria changed after the review that approved it.
        Returns ``(refusal_result_or_None, guard_evaluation_or_None)``.
        """

        evidence = self._build_completion_evidence(
            project=project,
            task=task,
            store=store,
            evidence_builder=evidence_builder,
        )
        task.completion_evidence = evidence
        if evidence is None:
            return (
                self._block_task(
                    task,
                    detail="Completion evidence could not be built. Cannot merge.",
                    event_type="engine.completion_guard",
                    payload={"error": "evidence_build_failed"},
                ),
                None,
            )
        moved = (
            not approved
            and merge_commit is not None
            and bool(evidence.head_sha)
            and evidence.head_sha != merge_commit
        )
        if moved or (
            only_stale(evidence)
            and not self._uncommitted_tests_passed_over(store, project, task, evidence)
        ):
            # The branch moved after its tests and review (a commit while the
            # task waited at its gate), or its tests ran with changes that
            # were not committed: it goes back to be tested and reviewed, as a
            # branch brought up to date does, not to a person.
            why = (
                f"Branch {task.branch_name!r} was tested with uncommitted changes, not as it is "
                f"at {evidence.head_sha[:7]}."
                if evidence.tests_status == "uncommitted" and not moved
                else f"Branch {task.branch_name!r} changed after it was tested and reviewed "
                f"(it is now at {evidence.head_sha[:7]})."
            )
            return (
                BuiltinResult(
                    outcome="updated",
                    detail=f"{why} It is tested and reviewed again before it is merged.",
                    events=(
                        BuiltinEventRecord(
                            event_type="engine.completion_guard",
                            payload={**_completion_guard_payload(evidence), "retest": True},
                        ),
                    ),
                ),
                None,
            )
        captured: list[GuardEvaluation] = []
        block_reason = self._completion_guard_block_reason(
            task,
            evidence,
            project,
            store,
            merge_commit,
            requires=requires,
            merge_gates=merge_gates,
            _out=captured,
        )
        evaluation = captured[0] if captured else None
        criteria_reason = next(
            (why for name, why in (evaluation.refusals if evaluation else ()) if name == CRITERIA_CHANGED), None
        )
        if criteria_reason is not None:
            return (
                self._review_again(project, task, store, evidence, evaluation, criteria_reason, step_id),
                evaluation,
            )
        if block_reason is not None:
            task.status = "blocked"
            task.blocked_reason = block_reason
            task.block = Block(kind="no_route", step=task.workflow_current_step)
            # The step stays: the runner moves the task on from it (``move_task``).
            task.workflow_carried_output = None
            return (
                BuiltinResult(
                    outcome="blocked",
                    detail=block_reason,
                    events=(
                        BuiltinEventRecord(
                            event_type="engine.completion_guard",
                            payload={**_completion_guard_payload(evidence), **_frozen_payload(task)},
                        ),
                    ),
                    guard_result=evaluation,
                ),
                evaluation,
            )
        return None, evaluation

    def _review_again(
        self,
        project: Project,
        task: Task,
        store: ForemanStore | None,
        evidence: CompletionEvidence,
        evaluation: GuardEvaluation | None,
        reason: str,
        step_id: str,
    ) -> BuiltinResult:
        """Send a task whose criteria changed after its approval back to be reviewed (ADR approval-of-criteria).

        By the route a branch brought up to date takes (``updated``, ADR-0026):
        in the shipped workflows, the test step and then the review. What
        else refuses the merge is read again when the task is back at it. A
        workflow without that route keeps the task at its merge, and the
        reason says what a person does.
        """

        payload = {**_completion_guard_payload(evidence), "criteria_changed": True}
        payload["reasons"] = list(dict.fromkeys([reason, *payload["reasons"]]))
        review_steps = self._steps_to_review_again(project, task, store, step_id)
        if not review_steps:
            return BuiltinResult(
                outcome="updated",
                detail=f"{reason} It is reviewed again before it is merged.",
                events=(
                    BuiltinEventRecord(
                        event_type="engine.completion_guard", payload={**payload, "retest": True}
                    ),
                ),
                guard_result=evaluation,
            )
        blocked = self._block_task(
            task,
            detail=(
                f"Not merged: {reason} The task's workflow has no route for 'updated' out of its step "
                f"{step_id!r}, so it was not sent back by itself. Move it to its review: foreman task move "
                f"{task.task_key or task.id} --to {review_steps[0]} --reason \"The criteria changed\". "
                f"For later tasks, add a transition from {step_id!r} on 'completion:updated' to the "
                "workflow, to its test step."
            ),
            event_type="engine.merge_blocked",
            payload={
                **payload,
                "branch": task.branch_name,
                "target": project.default_branch,
                "reason": "criteria_changed",
            },
        )
        blocked.guard_result = evaluation
        return blocked

    def _update_behind_branch(
        self,
        *,
        project: Project,
        task: Task,
        task_dir: Path | None,
        behind: int,
        step_id: str = DEFAULT_MERGE_STEP,
    ) -> BuiltinResult:
        branch = task.branch_name or ""
        if task_dir is None:
            # The operator's checkout and the integration worktree are not
            # places to update a task branch (ADR-0012).
            return self._block_task(
                task,
                detail=(
                    f"Branch {branch!r} is {behind} commit(s) behind "
                    f"{project.default_branch!r} and the task has no worktree of its own "
                    "to update it in."
                ),
                event_type="engine.merge_blocked",
                payload={
                    "branch": branch,
                    "target": project.default_branch,
                    "reason": "no_task_worktree",
                    "commits_behind": behind,
                },
            )
        sync = sync_branch_with_base(task_dir, branch, project.default_branch)
        if sync.success:
            return BuiltinResult(
                outcome="updated",
                detail=(
                    f"Branch {branch!r} was {behind} commit(s) behind "
                    f"{project.default_branch!r}; merged {project.default_branch!r} into it. "
                    "It is tested again before it is merged."
                ),
                events=(
                    BuiltinEventRecord(
                        event_type="engine.branch_sync",
                        payload={
                            "step": step_id,
                            "branch": branch,
                            "target": project.default_branch,
                            "mode": "merge_update",
                            "commits_behind": behind,
                            "detail": sync.detail,
                        },
                    ),
                ),
            )
        if sync.conflict:
            detail = (
                f"Merge conflict against {project.default_branch!r}. Reconcile branch "
                f"{branch!r} with the latest {project.default_branch!r}, then "
                "complete another develop pass. Conflict-resolution changes must go back "
                "through code review before merge.\n\n"
                f"{sync.detail}"
            )
            return BuiltinResult(
                outcome="conflict",
                detail=detail,
                events=(
                    BuiltinEventRecord(
                        event_type="engine.merge_conflict",
                        payload={
                            "branch": branch,
                            "target": project.default_branch,
                            "error": sync.detail,
                        },
                    ),
                ),
            )
        return BuiltinResult(
            outcome="failure",
            detail=sync.detail,
            events=(
                BuiltinEventRecord(
                    event_type="engine.merge_failed",
                    payload={"branch": branch, "error": sync.detail},
                ),
            ),
        )

    def _task_branch_is_absorbed(self, project: Project, task: Task) -> bool:
        if not task.branch_name:
            return False
        if carried_by_merge(project.repo_path, task.branch_name, project.default_branch) is not None:
            return True
        ancestor_check = run_git(
            project.repo_path,
            "merge-base",
            "--is-ancestor",
            task.branch_name,
            project.default_branch,
            check=False,
        )
        return ancestor_check.returncode == 0

    def _task_has_successful_merge_run(self, task: Task, store: ForemanStore) -> bool:
        """Whether a run of the workflow's merge step, whatever its id, merged the task.

        The step is known by its role (``_builtin:merge``), never by its id: a
        workflow may call its merge step anything.
        """

        return any(
            run.role_id == MERGE_ROLE and run.status == "completed" and run.outcome == "success"
            for run in store.list_runs(task_id=task.id)
        )


def _brings_adrs(
    integration_path: Path,
    project: Project,
    task: Task,
    adr_dir: str,
    *,
    commit: str | None = None,
) -> bool:
    """Whether the commit being merged changes the project's decisions since the default branch."""

    if not adr_dir:
        return False
    source_ref = commit or task.branch_name
    changed = run_git(
        integration_path,
        "diff",
        "--name-only",
        "-z",
        f"{project.default_branch}...{source_ref}",
        "--",
        adr_dir,
        check=False,
    )
    if changed.returncode != 0:
        # Unknown: take the careful path, which numbers what it finds.
        return True
    return touches_adrs([path for path in changed.stdout.split("\0") if path], adr_dir)
