"""An override does exactly what it names, and is checked where it is written (FOR-300).

- A pass-over passes the check it names and nothing else: the tests that
  never ran are a check of their own (``tests_not_run``), so passing over
  ``missing_acceptance_criteria`` alone does not let them through, at the
  merge step itself (FOR-F167).
- "No step is running" is checked in the transaction that writes the move,
  with the task's lease, as the engine's fenced writes check it: a task an
  engine took between the check and the write is not moved, and nothing is
  written (FOR-F168).
- Whether a move leaves out the merge is read from the workflow's graph: a
  move past the merge records it as passed over, whatever the target step is
  called, and the task ends saying it was not merged (FOR-F169).
"""

from __future__ import annotations

import re
import subprocess
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from foreman.cli import main
from foreman.definitions.layers import project_definitions, save_workflow
from foreman.definitions.workflows import load_workflows
from foreman.domain.actors import person_actor
from foreman.domain.hand_merge import ENDED_WITHOUT_MERGE_EVENT, MERGE_EVENT
from foreman.domain.merge_checks import MERGE_CHECKS, PROOF_CHECKS, merge_passed_over
from foreman.domain.models import Event, Run, utc_now_text
from foreman.domain.transitions import move_task
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.builtins.completion import merge_refusals
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.engine.step_facts import ENGINE_BACKEND
from foreman.mutations import MutationError
from foreman.services.task_finish import task_finish
from foreman.store import ForemanStore
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS
from test_task_responsible import _as, _team

ROOT = Path(__file__).resolve().parents[1]

#: A workflow with a step after its merge, and an end not called ``done``.
SHIPPING = """\
[workflow]
id = "shipping"
name = "Shipping"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"

[[steps]]
id = "test"
role = "_builtin:run_tests"

[[steps]]
id = "review"
role = "code_reviewer"

[[steps]]
id = "land"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]

[[steps]]
id = "announce"
role = "developer"

[[steps]]
id = "finish"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "review"

[[transitions]]
from = "test"
trigger = "completion:failure"
to = "develop"

[[transitions]]
from = "review"
trigger = "completion:approve"
to = "land"

[[transitions]]
from = "review"
trigger = "completion:deny"
to = "develop"

[[transitions]]
from = "land"
trigger = "completion:success"
to = "announce"

[[transitions]]
from = "land"
trigger = "completion:updated"
to = "test"

[[transitions]]
from = "land"
trigger = "completion:conflict"
to = "develop"

[[transitions]]
from = "land"
trigger = "completion:failure"
to = "develop"

[[transitions]]
from = "announce"
trigger = "completion:done"
to = "finish"
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo_with_change(tmp_path: Path, branch: str) -> Path:
    """A repository with ``main``, and ``branch`` one commit of code ahead of it."""

    repo = tmp_path / "alpha"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "checkout", "-q", "-b", branch)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feat: the change")
    _git(repo, "checkout", "-q", "main")
    return repo


def _mias_task(store: ForemanStore, repo: Path, *, at: str = "review", workflow: str | None = None):
    """A feature of Mia's with no acceptance criteria, at ``at``, blocked after its step's outcome."""

    project, olga, mia, _ = _team(store)
    project.repo_path = str(repo)
    project = store.save_project(project)
    if workflow is not None:
        save_workflow(store, project.id, workflow, changed_by="olga")
    sprint = _as(store, olga).create_sprint(project, title="First")
    task = store.get_task(_as(store, mia).add_task(sprint, title="Mia's").id)
    if workflow is not None:
        assert store.set_task_named_workflow(task.id, "shipping")
        task = store.get_task(task.id)
    task.task_type = "feature"
    task.acceptance_criteria = ""
    task.status = "in_progress"
    task.branch_name = "feat/mias"
    move_task(task, at, made_by="step", outcome="deny")
    store.save_task(task)
    task = store.get_task(task.id)
    task.status = "blocked"
    store.save_task(task)
    return store.get_project(project.id), olga, mia, store.get_task(task.id)


def _approving_review(store: ForemanStore, task) -> None:
    now = utc_now_text()
    store.save_run(
        Run(
            id=f"run-review-{task.id[:8]}", task_id=task.id, project_id=task.project_id,
            role_id="code_reviewer", workflow_step="review", agent_backend="claude_code",
            status="completed", outcome="approve", outcome_detail="APPROVE",
            branch_name=task.branch_name, created_at=now, completed_at=now,
        )
    )


def _passing_tests(store: ForemanStore, task, head: str) -> None:
    """The test step's own run, passed on ``head``."""

    now = utc_now_text()
    run = Run(
        id=f"run-test-{task.id[:8]}", task_id=task.id, project_id=task.project_id,
        role_id="_builtin:run_tests", workflow_step="test", agent_backend=ENGINE_BACKEND,
        status="completed", outcome="success", outcome_detail="Tests passed.",
        branch_name=task.branch_name, created_at=now, completed_at=now,
    )
    store.save_run(run)
    store.save_event(
        Event(
            id=f"event-test-{task.id[:8]}", run_id=run.id, task_id=task.id,
            project_id=task.project_id, event_type="engine.test_run",
            payload={"command": "true", "exit_code": 0, "head_sha": head},
            timestamp=now,
        )
    )


def _merge_step(store: ForemanStore, project, task, step_id: str = "merge"):
    """The merge step itself, as the engine runs it."""

    task = store.get_task(task.id)
    task.status = "in_progress"
    result = BuiltinExecutor().execute(
        "_builtin:merge", project=project, task=task, step_id=step_id,
        carried_output=None, store=store,
    )
    return result, task


# --- A pass-over passes the check it names, and nothing else ------------------------


def test_a_task_whose_tests_never_ran_is_refused_at_the_merge_under_a_pass_over_of_the_criteria_alone(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, mia, task = _mias_task(store, repo)
    _approving_review(store, task)
    people = _as(store, mia)
    refusals = lambda p, t: merge_refusals(store, p, t)  # noqa: E731

    # No criteria and no tests run: two checks, each by its own name.
    assert [name for name, _ in merge_refusals(store, project, task)] == [
        "missing_acceptance_criteria", "tests_not_run",
    ]

    # A merge waiver of the criteria alone (FOR-F167): the merge step still refuses.
    waiver = people.waive_merge(task, waiver_type="missing_acceptance_criteria", reason="None needed.")
    assert [entry["check"] for entry in waiver.passed_over] == ["missing_acceptance_criteria"]
    result, merged = _merge_step(store, project, task)
    assert result.outcome == "blocked", result.detail
    assert "The tests have not run." in result.detail
    assert merged.status == "blocked"
    assert store.latest_task_event(task.id, MERGE_EVENT) is None
    assert store.task_merges(project.id, task.task_key) == []

    # A move to the merge passing over the criteria alone is refused by the tests' own check.
    task = store.get_task(task.id)
    with pytest.raises(MutationError, match=r"refuse it: tests_not_run"):
        people.move_task_to_step(
            task, "merge", reason="Ship it.", pass_over=["missing_acceptance_criteria"],
            merge_refusals=refusals,
        )

    # Each thing passed over is named in the ledger, and then the merge step lands it.
    moved = people.move_task_to_step(
        task, "merge", reason="No criteria and no tests: a one-line change, read by hand.",
        pass_over=["tests_not_run"], merge_refusals=refusals,
    )
    assert [entry["check"] for entry in moved.transition.passed_over] == ["tests_not_run"]
    assert {passed.check for passed in store.pass_overs(task.id)} == {
        "missing_acceptance_criteria", "tests_not_run",
    }
    result, merged = _merge_step(store, project, task)
    assert result.outcome == "success", result.detail
    assert _git(repo, "show", "main:app.py") == "x = 2"


def test_each_part_of_the_proof_refuses_on_its_own(store: ForemanStore, tmp_path: Path) -> None:
    """The criteria's pass-over does not hold the tests' check, nor the other way round."""

    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, mia, task = _mias_task(store, repo)
    _approving_review(store, task)
    people = _as(store, mia)
    people.waive_merge(task, waiver_type="missing_acceptance_criteria", reason="None needed.")
    assert [name for name, _ in merge_refusals(store, project, task)] == ["tests_not_run"]

    # With criteria and tests that never ran, the criteria's check is gone and the tests' stays.
    task = store.get_task(task.id)
    task.acceptance_criteria = "- x is 2"
    store.save_task(task)
    assert [name for name, _ in merge_refusals(store, project, task)] == ["tests_not_run"]
    # Tests passed on the head: nothing refuses.
    _passing_tests(store, task, _git(repo, "rev-parse", "refs/heads/feat/mias"))
    assert merge_refusals(store, project, store.get_task(task.id)) == []
    assert PROOF_CHECKS == ("missing_acceptance_criteria", "tests_not_run", "proof")


def test_a_criteria_waiver_given_before_and_copied_by_migration_72_holds_as_it_did(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, _, task = _mias_task(store, repo, at="merge")
    _approving_review(store, task)
    head = _git(repo, "rev-parse", "refs/heads/feat/mias")
    base = _git(repo, "rev-parse", "refs/heads/main")
    _passing_tests(store, task, head)
    assert [name for name, _ in merge_refusals(store, project, task)] == ["missing_acceptance_criteria"]
    with store._connection:
        store._connection.execute(
            "INSERT INTO merge_waivers (id, task_id, project_id, waiver_type, reason, approved_by, "
            "approved_at, branch_name, head_sha, base_sha, expires_at, revoked_at) "
            "VALUES ('waiver-criteria', %s, %s, 'missing_acceptance_criteria', 'Given before.', 'ada', "
            "'2026-01-01T00:00:00+00:00', 'feat/mias', %s, %s, NULL, NULL)",
            (task.id, project.id, head, base),
        )
    [script] = [script for version, _, script in POSTGRES_MIGRATIONS if version == 72]
    with store._connection:
        store._connection.execute(script[script.index("INSERT INTO transitions"):])

    assert merge_refusals(store, project, store.get_task(task.id)) == []
    result, _ = _merge_step(store, project, task)
    assert result.outcome == "success", result.detail


# --- What each check lets through: the code, the manual and the help say the same --------


def _manual_checks() -> dict[str, str]:
    text = (ROOT / "docs" / "MANUAL.md").read_text(encoding="utf-8")
    section = text[text.index("### Moving a task: a person's override"):]
    table = section[section.index("| Check | Passing it over lets through |"):]
    table = table[: table.index("\n\n")]
    rows = re.findall(r"^\| `([a-z_]+)` \| (.+?) \|$", table, flags=re.MULTILINE)
    return dict(rows)


def test_the_manual_says_for_each_check_what_it_lets_through_as_the_code_does() -> None:
    assert _manual_checks() == MERGE_CHECKS


def test_task_move_help_says_for_each_check_what_it_lets_through_as_the_code_does() -> None:
    out = StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit):
        main(["task", "move", "--help"])
    text = out.getvalue()
    listed = dict(re.findall(r"^  ([a-z_]+): (.+)$", text[text.index("The merge's checks"):], flags=re.MULTILINE))
    assert listed == MERGE_CHECKS


# --- "No step is running" is checked where the move is written -----------------------


def _taken_between_check_and_write(store: ForemanStore, people, task) -> None:
    """An engine takes the task's lease after the move's check and before its write."""

    checked = people._refuse_unmovable

    def check_then_taken(current):
        checked(current)
        assert store.acquire_lease(
            project_id=current.project_id, resource_type="task", resource_id=current.id,
            holder_id="engine-1", lease_token="token-1",
        ) is not None

    people._refuse_unmovable = check_then_taken


@pytest.mark.parametrize("to_step", ["develop", "done"])
def test_a_move_whose_task_an_engine_takes_between_the_check_and_the_write_is_refused_and_writes_nothing(
    store: ForemanStore, tmp_path: Path, to_step: str
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    before = store.get_task(task.id)
    moves_before = store.transitions(task.id)
    people = _as(store, mia)
    _taken_between_check_and_write(store, people, task)

    with pytest.raises(MutationError, match="taken or changed since it was read"):
        people.move_task_to_step(task, to_step, reason="Again.")

    after = store.get_task(task.id)
    assert (after.status, after.workflow_current_step) == (before.status, before.workflow_current_step)
    assert store.transitions(task.id) == moves_before
    assert store.latest_task_event(task.id, "human.task_moved") is None
    assert store.latest_task_event(task.id, "human.task_completed") is None
    # The engine's lease is as it took it.
    lease = store.get_active_lease(project_id=task.project_id, resource_type="task", resource_id=task.id)
    assert lease is not None and lease.holder_id == "engine-1"


def test_a_move_whose_task_changed_status_since_it_was_read_is_refused(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    people = _as(store, mia)
    checked = people._refuse_unmovable

    def check_then_cancelled(current):
        checked(current)
        with store._connection:
            store._connection.execute("UPDATE tasks SET status = 'cancelled' WHERE id = %s", (current.id,))

    people._refuse_unmovable = check_then_cancelled
    with pytest.raises(MutationError, match="is cancelled now, not blocked"):
        people.move_task_to_step(task, "develop", reason="Again.")
    assert store.get_task(task.id).workflow_current_step == "review"


def test_a_move_gives_the_lease_back_so_the_engine_takes_the_task_after_it(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    moved = _as(store, mia).move_task_to_step(task, "develop", reason="Again.")
    assert moved.task.workflow_current_step == "develop"
    assert store.get_active_lease(project_id=task.project_id, resource_type="task", resource_id=task.id) is None
    assert store.acquire_lease(
        project_id=task.project_id, resource_type="task", resource_id=task.id,
        holder_id="engine-1", lease_token="token-1",
    ) is not None


# --- Leaving out the merge is read from the graph -----------------------------------


def _shipping():
    from foreman.definitions.workflows import load_workflow_text

    return load_workflow_text(SHIPPING, "shipping.toml")


def test_the_merges_a_move_leaves_out_are_read_from_the_graph() -> None:
    shipped = load_workflows()["development"]
    left = lambda wf, a, b: [step.id for step in wf.merges_left_out(a, b)]  # noqa: E731
    assert left(shipped, "review", "done") == ["merge"]
    assert left(shipped, "merge", "done") == ["merge"]
    assert left(shipped, None, "done") == ["merge"]
    assert left(shipped, "review", "merge") == []
    assert left(shipped, "review", "develop") == []
    assert left(shipped, "done", "done") == []

    shipping = _shipping()
    assert left(shipping, "review", "announce") == ["land"]
    assert left(shipping, "develop", "finish") == ["land"]
    assert left(shipping, "land", "announce") == ["land"]
    # Already after the merge: nothing between.
    assert left(shipping, "announce", "finish") == []
    assert left(shipping, "announce", "announce") == []
    # Back before it: nothing left out.
    assert left(shipping, "announce", "develop") == []


def test_a_move_past_the_merge_to_a_step_after_it_records_the_merge_passed_over_and_the_task_ends_not_merged(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    project, _, mia, task = _mias_task(store, repo, workflow=SHIPPING)
    main_before = _git(repo, "rev-parse", "refs/heads/main")

    moved = _as(store, mia).move_task_to_step(task, "announce", reason="Shipped by the release team.")
    move = moved.transition
    assert (move.from_step, move.to_step, move.made_by) == ("review", "announce", "override")
    assert move.passed_over == ({"check": "merge", "step": "land"},)
    assert not moved.closed and moved.task.status == "todo"
    held = merge_passed_over(store.transitions(task.id), store.revoked_overrides(task.id))
    assert held is not None and held.step == "land" and held.actor == person_actor(mia.id)

    # The engine runs the task on from there: the step after the merge, then the end.
    definitions = project_definitions(store, project.id)
    orch = ForemanOrchestrator(store, roles=definitions.roles, workflows=definitions.workflows)
    visited: list[str] = []

    def fake_exec(**kwargs):
        visited.append(kwargs["workflow_step"])
        return AgentExecutionResult(outcome="done", detail="announced", status="completed", events=())

    with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec):
        assert orch.leases.acquire(task, project) is not None
        orch.run_task(project, store.get_task(task.id))

    done = store.get_task(task.id)
    assert visited == ["announce"]
    assert done.status == "done", done.blocked_reason
    # Not merged: no merge, the default branch where it was, and its end says so.
    assert store.latest_task_event(task.id, MERGE_EVENT) is None
    assert store.task_merges(project.id, task.task_key) == []
    assert _git(repo, "rev-parse", "refs/heads/main") == main_before
    ended = store.latest_task_event(task.id, ENDED_WITHOUT_MERGE_EVENT)
    assert ended is not None
    assert ended.payload["merge_passed_over"] == {
        "step": "land", "transition_id": move.id, "by": person_actor(mia.id),
    }
    finished = task_finish(store, done)
    assert finished["how"] == "merge_passed_over"
    assert finished["by"] == person_actor(mia.id)
    assert finished["reason"] == "Shipped by the release team."


def test_a_merge_passed_over_no_longer_holds_once_the_task_is_sent_back_through_it(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, olga, mia, task = _mias_task(store, repo, workflow=SHIPPING)
    _as(store, mia).move_task_to_step(task, "announce", reason="Shipped elsewhere.")
    assert merge_passed_over(store.transitions(task.id)) is not None
    # Sent back to the merge step: its merge runs, and the pass-over is spent.
    _as(store, olga).move_task_to_step(
        store.get_task(task.id), "land", reason="Merge it after all.",
        merge_refusals=lambda p, t: [],
    )
    assert merge_passed_over(store.transitions(task.id)) is None
