"""A person's change to a task is read, checked and written under one hold (FOR-303).

- Nothing of a move, or of a close by hand, is written before the hold: what
  the checks of a cut-off step find (a stored step start) is read before it
  and written after it, in the same transaction. A task an engine takes, or
  another person blocks, between the read and the hold is refused, and its
  row is exactly as the other writer left it (FOR-F193).
- The hold compares what the move is made from: the task's status, its step,
  its step start and its last transition (FOR-F194).
- A move backwards across the merge leaves nothing out, and a refusal is
  headed by the check that refuses (FOR-F195).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from foreman.definitions.workflows import load_workflow_text
from foreman.domain.hand_merge import MERGE_EVENT
from foreman.domain.actors import person_actor
from foreman.domain.merge_checks import PassOver, merge_passed_over
from foreman.domain.models import Event, Run, utc_now_text
from foreman.domain.transitions import move_task
from foreman.engine.builtins.completion import merge_refusals
from foreman.engine.step_facts import ENGINE_BACKEND
from foreman.mutations import MutationError
from foreman.store import ForemanStore
from test_override_does_what_it_names import (
    SHIPPING,
    _approving_review,
    _git,
    _merge_step,
    _mias_task,
    _repo_with_change,
)
from test_task_responsible import _as

#: SHIPPING, with a way back from the step after the merge to the first step.
SHIPPING_BACK = SHIPPING + """
[[transitions]]
from = "announce"
trigger = "completion:blocked"
to = "develop"
"""


def _row(store: ForemanStore, task_id: str) -> dict:
    """The task's row as stored, every column."""

    row = store._connection.execute("SELECT * FROM tasks WHERE id = %s", (task_id,)).fetchone()
    return dict(row)


def _with_step_start(store: ForemanStore, repo: Path, task, *, status: str | None = None):
    """``task`` with a stored step start at its branch's head: what a stop, a restart or a lost lease leaves."""

    task = store.get_task(task.id)
    task.step_start_step = task.workflow_current_step
    task.step_start_head = _git(repo, "rev-parse", f"refs/heads/{task.branch_name}")
    if status is not None:
        task.status = status
    store.save_task(task)
    stored = store.get_task(task.id)
    assert stored.step_start_step == "review"
    return stored


def _between_read_and_hold(people, act) -> None:
    """Run ``act`` once the move has read the task and checked it, before its hold."""

    checked = people._refuse_unmovable

    def check_then_act(current):
        checked(current)
        act(current)

    people._refuse_unmovable = check_then_act


# --- Nothing is written before the hold ---------------------------------------------


@pytest.mark.parametrize("to_step", ["develop", "done"])
def test_a_task_with_a_step_start_an_engine_takes_between_the_read_and_the_hold_is_left_as_the_engine_has_it(
    store: ForemanStore, tmp_path: Path, to_step: str
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    task = _with_step_start(store, repo, task)
    people = _as(store, mia)

    with ForemanStore(store.location) as engine:
        taken: dict = {}

        def engine_takes(current):
            assert engine.acquire_lease(
                project_id=current.project_id, resource_type="task", resource_id=current.id,
                holder_id="engine-1", lease_token="token-1",
            ) is not None
            taken.update(_row(engine, current.id))

        _between_read_and_hold(people, engine_takes)
        with pytest.raises(MutationError, match="taken or changed since it was read"):
            people.move_task_to_step(task, to_step, reason="Again.")
        assert _row(engine, task.id) == taken
    # The start is kept for the engine to account for: nothing was written over it.
    assert store.get_task(task.id).step_start_step == "review"
    assert store.latest_task_event(task.id, "human.task_moved") is None
    assert store.latest_task_event(task.id, "human.task_completed") is None


@pytest.mark.parametrize("to_step", ["develop", "done"])
def test_a_task_with_a_step_start_another_person_blocks_between_the_read_and_the_hold_stays_blocked(
    store: ForemanStore, tmp_path: Path, to_step: str
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, olga, mia, task = _mias_task(store, repo)
    task = _with_step_start(store, repo, task, status="todo")
    people = _as(store, mia)

    with ForemanStore(store.location) as other:
        left: dict = {}

        def olga_blocks(current):
            _as(other, olga).block_task(other.get_task(current.id), "Hold on, I am looking at it.")
            left.update(_row(other, current.id))

        _between_read_and_hold(people, olga_blocks)
        with pytest.raises(MutationError, match="is blocked now, not todo"):
            people.move_task_to_step(task, to_step, reason="Again.")
        assert _row(other, task.id) == left
    blocked = store.get_task(task.id)
    assert blocked.status == "blocked"
    assert blocked.blocked_reason == "Hold on, I am looking at it."


@pytest.mark.parametrize("to_step", ["develop", "done"])
def test_a_task_with_a_step_start_nobody_else_touched_is_moved_and_its_start_accounted_for(
    store: ForemanStore, tmp_path: Path, to_step: str
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    task = _with_step_start(store, repo, task)

    moved = _as(store, mia).move_task_to_step(task, to_step, reason="Again.")

    after = store.get_task(task.id)
    assert after.step_start_step is None and after.step_start_head is None
    if to_step == "done":
        assert moved.closed and after.status == "done"
    else:
        assert (after.status, after.workflow_current_step) == ("todo", "develop")


# --- The hold compares what the move is made from -----------------------------------


def _changed_by_another(store: ForemanStore, people, change) -> None:
    def act(current):
        with ForemanStore(store.location) as other:
            fresh = other.get_task(current.id)
            change(fresh)
            other.save_task(fresh)

    _between_read_and_hold(people, act)


def test_a_move_is_refused_when_the_task_s_step_changed_though_its_status_did_not(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    people = _as(store, mia)
    # An engine moved it on and let it go: blocked still, at another step.
    _changed_by_another(store, people, lambda t: move_task(t, "test", made_by="step", outcome="failure"))

    with pytest.raises(MutationError, match="at step 'test' now, not 'review'"):
        people.move_task_to_step(task, "develop", reason="Again.")
    after = store.get_task(task.id)
    assert (after.status, after.workflow_current_step) == ("blocked", "test")


def test_a_move_is_refused_when_the_task_s_last_transition_changed_though_its_status_and_step_did_not(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    people = _as(store, mia)
    _changed_by_another(
        store, people, lambda t: move_task(t, "review", made_by="step", outcome="deny", again=True)
    )

    with pytest.raises(MutationError, match="was moved since it was read"):
        people.move_task_to_step(task, "develop", reason="Again.")
    assert store.get_task(task.id).workflow_current_step == "review"
    assert store.latest_task_event(task.id, "human.task_moved") is None
    assert store.transitions(task.id)[-1].made_by == "step"


def test_a_move_is_refused_when_the_task_s_step_start_changed_since_it_was_read(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    people = _as(store, mia)
    head = _git(repo, "rev-parse", "refs/heads/feat/mias")

    def started(t):
        t.step_start_step, t.step_start_head = "review", head

    _changed_by_another(store, people, started)
    with pytest.raises(MutationError, match="another step start"):
        people.move_task_to_step(task, "develop", reason="Again.")
    assert store.get_task(task.id).step_start_step == "review"


def test_the_hold_refuses_a_task_whose_run_started_between_the_read_and_the_hold(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    people = _as(store, mia)

    def runs(current):
        now = utc_now_text()
        store.save_run(
            Run(
                id="run-running", task_id=current.id, project_id=current.project_id,
                role_id="developer", workflow_step="develop", agent_backend="claude_code",
                status="running", branch_name=current.branch_name, created_at=now,
            )
        )

    _between_read_and_hold(people, runs)
    with pytest.raises(MutationError, match="has a step running"):
        people.move_task_to_step(task, "develop", reason="Again.")
    assert store.get_task(task.id).workflow_current_step == "review"


def test_a_task_with_a_lapsed_lease_and_no_running_run_is_moved(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    assert store.acquire_lease(
        project_id=task.project_id, resource_type="task", resource_id=task.id,
        holder_id="engine-gone", lease_token="token-1", duration_seconds=-60.0,
    ) is not None
    lapsed = store.get_active_lease(project_id=task.project_id, resource_type="task", resource_id=task.id)
    assert lapsed is not None and lapsed.holder_id == "engine-gone"

    moved = _as(store, mia).move_task_to_step(task, "develop", reason="Its engine is gone.")
    assert moved.task.workflow_current_step == "develop" and moved.task.status == "todo"
    assert store.get_active_lease(project_id=task.project_id, resource_type="task", resource_id=task.id) is None


# --- A move backwards leaves nothing out ---------------------------------------------


def test_a_step_the_entry_reaches_without_the_merge_is_before_it() -> None:
    back = load_workflow_text(SHIPPING_BACK, "shipping.toml")
    left = lambda a, b: [step.id for step in back.merges_left_out(a, b)]  # noqa: E731
    # Back before the merge, from the merge or after it: nothing left out.
    assert left("land", "develop") == []
    assert left("land", "review") == []
    assert left("announce", "develop") == []
    assert left("finish", "test") == []
    # Past the merge still leaves it out.
    assert left("review", "announce") == ["land"]
    assert left("land", "announce") == ["land"]
    assert left("develop", "finish") == ["land"]


def test_a_move_back_across_the_merge_records_no_pass_over_of_it(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo, at="land", workflow=SHIPPING_BACK)

    moved = _as(store, mia).move_task_to_step(task, "develop", reason="Not ready to land.")
    assert (moved.transition.from_step, moved.transition.to_step) == ("land", "develop")
    assert not moved.transition.passed_over
    assert merge_passed_over(store.transitions(task.id)) is None


def test_a_merge_on_record_is_not_passed_over_by_a_move_past_it(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo, at="land", workflow=SHIPPING)
    now = utc_now_text()
    store.save_run(
        Run(
            id="run-merge", task_id=task.id, project_id=task.project_id, role_id="_builtin:merge",
            workflow_step="land", agent_backend=ENGINE_BACKEND, status="completed", outcome="success",
            branch_name=task.branch_name, created_at=now, completed_at=now,
        )
    )
    store.save_event(
        Event(
            id="event-merge", run_id="run-merge", task_id=task.id, project_id=task.project_id,
            event_type=MERGE_EVENT, payload={"sha": _git(repo, "rev-parse", "refs/heads/feat/mias")},
            timestamp=now,
        )
    )

    moved = _as(store, mia).move_task_to_step(task, "announce", reason="It landed; announce it.")
    assert not moved.transition.passed_over
    assert merge_passed_over(store.transitions(task.id)) is None


def test_a_revoked_pass_over_of_the_merge_no_longer_holds(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, olga, mia, task = _mias_task(store, repo, workflow=SHIPPING)
    move = _as(store, mia).move_task_to_step(task, "announce", reason="Shipped elsewhere.").transition
    assert merge_passed_over(store.transitions(task.id), store.revoked_overrides(task.id)) is not None

    _as(store, olga).revoke_waiver(move.id)
    assert store.revoked_overrides(task.id) == {move.id}
    assert merge_passed_over(store.transitions(task.id), store.revoked_overrides(task.id)) is None


# --- A refusal is headed by the check that refuses ------------------------------------


def _pass_over(store: ForemanStore, repo: Path, task, check: str, actor: str) -> None:
    """A person's pass-over of ``check`` at the branch's head, as a waiver records it."""

    current = store.get_task(task.id)
    head = _git(repo, "rev-parse", f"refs/heads/{current.branch_name}")
    move = move_task(
        current, current.workflow_current_step, made_by="override", outcome="waive", actor=actor,
        reason="Passed over by hand.", subject=head, led_to={},
        passed_over=(
            PassOver(
                check=check, branch=current.branch_name, commit=head,
                base=_git(repo, "rev-parse", "refs/heads/main"),
            ).as_dict(),
        ),
    )
    store.write_moves_alone([move])


def test_with_the_tests_passed_over_the_refusal_is_headed_by_the_missing_criteria(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, mia, task = _mias_task(store, repo)
    _approving_review(store, task)
    _pass_over(store, repo, task, "tests_not_run", person_actor(mia.id))

    [(name, text)] = merge_refusals(store, project, store.get_task(task.id))
    assert name == "missing_acceptance_criteria"
    assert text.startswith("Not merged: the task has no acceptance criteria."), text
    assert "tests have not run" not in text

    result, _ = _merge_step(store, project, task)
    assert result.outcome == "blocked"
    assert result.detail.startswith("Not merged: the task has no acceptance criteria."), result.detail


def test_with_the_criteria_passed_over_the_refusal_is_headed_by_the_tests(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, mia, task = _mias_task(store, repo)
    _approving_review(store, task)
    _as(store, mia).waive_merge(task, waiver_type="missing_acceptance_criteria", reason="None needed.")

    [(name, text)] = merge_refusals(store, project, store.get_task(task.id))
    assert name == "tests_not_run"
    assert text.startswith("Not merged: the tests have not run."), text
    assert "acceptance criteria" not in text


def test_each_check_that_refuses_heads_its_own_refusal(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, _, task = _mias_task(store, repo)
    _approving_review(store, task)

    refused = dict(merge_refusals(store, project, task))
    assert refused["missing_acceptance_criteria"].startswith("Not merged: the task has no acceptance criteria.")
    assert refused["tests_not_run"].startswith("Not merged: the tests have not run.")
    # The merge step's block says the most pressing part first, as before.
    result, _ = _merge_step(store, project, task)
    assert result.detail.startswith("Not merged: the tests have not run."), result.detail
    assert "The task has no acceptance criteria." in result.detail


def _failed_tests(store: ForemanStore, task, head: str) -> None:
    """The test step's own run, failed on ``head``."""

    now = utc_now_text()
    run = Run(
        id=f"run-test-{task.id[:8]}", task_id=task.id, project_id=task.project_id,
        role_id="_builtin:run_tests", workflow_step="test", agent_backend=ENGINE_BACKEND,
        status="completed", outcome="failure", outcome_detail="Tests failed.",
        branch_name=task.branch_name, created_at=now, completed_at=now,
    )
    store.save_run(run)
    store.save_event(
        Event(
            id=f"event-test-{task.id[:8]}", run_id=run.id, task_id=task.id,
            project_id=task.project_id, event_type="engine.test_run",
            payload={"command": "false", "exit_code": 1, "head_sha": head},
            timestamp=now,
        )
    )


def test_a_criteria_pass_over_with_failed_tests_is_refused_at_the_merge(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, mia, task = _mias_task(store, repo)
    _approving_review(store, task)
    _failed_tests(store, task, _git(repo, "rev-parse", "refs/heads/feat/mias"))
    names = [name for name, _ in merge_refusals(store, project, task)]
    assert names == ["missing_acceptance_criteria", "proof"]

    _as(store, mia).waive_merge(task, waiver_type="missing_acceptance_criteria", reason="None needed.")
    [(name, text)] = merge_refusals(store, project, store.get_task(task.id))
    assert name == "proof"
    assert text.startswith("Not merged: the tests failed"), text
    result, merged = _merge_step(store, project, task)
    assert result.outcome == "blocked", result.detail
    assert store.latest_task_event(task.id, MERGE_EVENT) is None
