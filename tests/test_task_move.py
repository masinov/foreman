"""A person moves a task with a reason, and a merge waiver is such a move (ADR-0053 decision 2, FOR-275)."""

from __future__ import annotations

import json
import re
import subprocess
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

from foreman.cli import main
from foreman.domain.actors import person_actor
from foreman.domain.merge_checks import MERGE_CHECKS, WAIVER_CHECKS
from foreman.domain.models import Run, utc_now_text
from foreman.domain.transitions import move_task
from foreman.engine.builtins.completion import CompletionGuard, merge_refusals
from foreman.mutations import MutationError, Mutations, NotAllowed
from foreman.store import ForemanStore
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS
from test_task_responsible import _as, _client, _team

ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo(tmp_path: Path, branch: str) -> Path:
    """A repository with ``main`` and a task branch at the same commit."""

    repo = tmp_path / "alpha"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "branch", branch)
    return repo


def _mias_task(store: ForemanStore, *, at: str = "review", status: str = "blocked", repo: Path | None = None):
    """The team of ``olga`` (owner), ``mia`` and ``max``; a task of Mia's at ``at``, after its step's outcome."""

    project, olga, mia, max_ = _team(store)
    if repo is not None:
        project.repo_path = str(repo)
        project = store.save_project(project)
    sprint = _as(store, olga).create_sprint(project, title="First")
    task = store.get_task(_as(store, mia).add_task(sprint, title="Mia's").id)
    assert task.responsible_id == mia.id
    task.status = "in_progress"
    task.branch_name = "feat/mias"
    move_task(task, at, made_by="step", outcome="deny")
    store.save_task(task)
    task = store.get_task(task.id)
    task.status = status
    store.save_task(task)
    return project, olga, mia, max_, store.get_task(task.id)


# --- Who may, and what is refused ---------------------------------------------------


def test_the_responsible_person_or_an_owner_moves_a_task_another_member_and_a_token_may_not(
    store: ForemanStore,
) -> None:
    _, olga, mia, max_, task = _mias_task(store)

    with pytest.raises(NotAllowed):
        _as(store, max_).move_task_to_step(task, "develop", reason="Do it again.")
    token = Mutations(store, via="api", person=olga, decides_gates=False)
    with pytest.raises(NotAllowed, match="signed in"):
        token.move_task_to_step(task, "develop", reason="Do it again.")
    assert [m.outcome for m in store.transitions(task.id)] == ["deny"]

    moved = _as(store, mia).move_task_to_step(task, "develop", reason="The review missed the point.")
    assert moved.task.workflow_current_step == "develop"
    assert moved.task.status == "todo" and moved.task.block is None
    move = moved.transition
    assert (move.from_step, move.to_step, move.made_by, move.outcome) == ("review", "develop", "override", "move")
    assert move.actor == person_actor(mia.id)
    assert move.reason == "The review missed the point."
    # Where the task's last outcome had led: the reviewer's denial, to review's next step.
    assert move.led_to == {"step": "review", "outcome": "deny", "status": "blocked"}
    assert move.passed_over is None

    again = _as(store, olga).move_task_to_step(store.get_task(task.id), "test", reason="Owner's call.")
    assert again.transition.actor == person_actor(olga.id)
    assert again.transition.led_to["step"] == "review"
    assert store.transitions(task.id)[-1].as_dict()["led_to"] == again.transition.led_to


@pytest.mark.parametrize("reason", ["", "   ", None])
def test_a_move_without_a_reason_is_refused(store: ForemanStore, reason) -> None:
    _, _, mia, _, task = _mias_task(store)
    with pytest.raises(MutationError, match="reason is required"):
        _as(store, mia).move_task_to_step(task, "develop", reason=reason)
    assert store.get_task(task.id).workflow_current_step == "review"


def test_a_move_while_a_step_runs_is_refused(store: ForemanStore) -> None:
    _, _, mia, _, task = _mias_task(store, status="in_progress")
    now = utc_now_text()
    store.save_run(
        Run(
            id="run-running", task_id=task.id, project_id=task.project_id, role_id="code_reviewer",
            workflow_step="review", agent_backend="claude_code", status="running",
            started_at=now, created_at=now,
        )
    )
    with pytest.raises(MutationError, match="has a step running"):
        _as(store, mia).move_task_to_step(task, "develop", reason="Again.")
    assert store.get_task(task.id).workflow_current_step == "review"


def test_a_move_to_a_step_not_in_the_tasks_workflow_is_refused(store: ForemanStore) -> None:
    _, _, mia, _, task = _mias_task(store)
    with pytest.raises(MutationError, match=r"not in the workflow .*its steps are: develop, test, review"):
        _as(store, mia).move_task_to_step(task, "deploy", reason="Ship it.")
    with pytest.raises(MutationError, match="passed over only on a move to the merge step"):
        _as(store, mia).move_task_to_step(task, "develop", reason="Again.", pass_over=["proof"])
    with pytest.raises(MutationError, match="not a check of the merge"):
        _as(store, mia).move_task_to_step(task, "merge", reason="Ship it.", pass_over=["tests"])
    assert [m.outcome for m in store.transitions(task.id)] == ["deny"]


def test_a_finished_task_is_not_moved(store: ForemanStore) -> None:
    _, _, mia, _, task = _mias_task(store, status="done")
    with pytest.raises(MutationError, match="is done"):
        _as(store, mia).move_task_to_step(task, "develop", reason="Again.")


# --- The merge's checks -------------------------------------------------------------


def test_a_move_to_the_merge_is_refused_by_each_check_until_it_is_passed_over_by_name(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo(tmp_path, "feat/mias")
    _, _, mia, _, task = _mias_task(store, at="merge_approval", repo=repo)
    refusing = [("no_code_delta", "No file changes."), ("code_review", "Not approved.")]

    def checks(project, judged):
        return list(refusing)

    people = _as(store, mia)
    with pytest.raises(MutationError, match=r"no_code_delta: No file changes\.; code_review: Not approved\."):
        people.move_task_to_step(task, "merge", reason="Ship it.", merge_refusals=checks)
    with pytest.raises(MutationError, match=r"refuse it: code_review"):
        people.move_task_to_step(
            task, "merge", reason="Ship it.", pass_over=["no_code_delta"], merge_refusals=checks
        )
    with pytest.raises(MutationError, match="proof does not refuse this merge"):
        people.move_task_to_step(
            task, "merge", reason="Ship it.", pass_over=["no_code_delta", "code_review", "proof"],
            merge_refusals=checks,
        )
    with pytest.raises(MutationError, match="could not be read"):
        people.move_task_to_step(task, "merge", reason="Ship it.", pass_over=["no_code_delta", "code_review"])
    assert [m.outcome for m in store.transitions(task.id)] == ["deny"]

    moved = people.move_task_to_step(
        task, "merge", reason="Reviewed by hand.", pass_over=["code_review", "no_code_delta"],
        merge_refusals=checks,
    )
    head = _git(repo, "rev-parse", "refs/heads/feat/mias")
    move = moved.transition
    assert (move.to_step, move.actor, move.subject) == ("merge", person_actor(mia.id), head)
    assert [entry["check"] for entry in move.passed_over] == ["code_review", "no_code_delta"]
    assert move.passed_over[0] == {"check": "code_review", "branch": "feat/mias", "commit": head, "base": head}
    assert moved.task.workflow_current_step == "merge" and moved.task.status == "todo"
    # Read back by the guard, by name, with the person who passed it over.
    passed = {p.check: p for p in store.pass_overs(task.id)}
    assert set(passed) == {"code_review", "no_code_delta"}
    assert passed["code_review"].actor == person_actor(mia.id)


def test_the_guard_honours_what_the_move_passed_over_at_its_commit_and_not_after(
    store: ForemanStore, tmp_path: Path
) -> None:
    repo = _repo(tmp_path, "feat/mias")
    project, _, mia, _, task = _mias_task(store, at="merge_approval", repo=repo)
    project = store.get_project(project.id)

    refused = [name for name, _ in merge_refusals(store, project, task)]
    # A feature with no change, no criteria, no tests run and no review: refused by
    # these, in the guard's order; the tests that never ran by a name of their own.
    assert refused == ["no_code_delta", "missing_acceptance_criteria", "tests_not_run", "code_review"]
    with pytest.raises(MutationError, match="refuse it: no_code_delta"):
        _as(store, mia).move_task_to_step(
            task, "merge", reason="Ship it.",
            merge_refusals=lambda p, t: merge_refusals(store, p, t),
        )

    _as(store, mia).move_task_to_step(
        task, "merge", reason="Nothing to change; the owner asked for it.",
        pass_over=refused, merge_refusals=lambda p, t: merge_refusals(store, p, t),
    )
    task = store.get_task(task.id)
    guard = CompletionGuard()
    evidence = guard._build_completion_evidence(project=project, task=task, store=store)
    assert guard._completion_guard_block_reason(task, evidence, project, store) is None

    # A commit of the branch's own is not covered.
    _git(repo, "checkout", "-q", "feat/mias")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "change")
    _git(repo, "checkout", "-q", "main")
    evidence = guard._build_completion_evidence(project=project, task=task, store=store)
    assert guard._completion_guard_block_reason(task, evidence, project, store) is not None


def test_a_move_that_leaves_out_the_merge_passes_over_it_and_closes_the_task_by_hand(
    store: ForemanStore,
) -> None:
    _, _, mia, _, task = _mias_task(store, at="merge_approval")
    moved = _as(store, mia).move_task_to_step(task, "done", reason="Merged elsewhere.")
    assert moved.closed
    assert moved.task.status == "done" and moved.task.workflow_current_step is None
    move = moved.transition
    assert (move.from_step, move.to_step, move.made_by, move.outcome) == ("merge_approval", None, "override", "move")
    assert move.passed_over == ({"check": "merge", "step": "merge"},)
    assert move.reason == "Merged elsewhere."
    # As ``foreman task done`` ends one: its event, and no merge.
    assert store.latest_task_event(task.id, "human.task_completed") is not None
    assert store.task_merges(task.project_id, task.task_key) == []


# --- A waiver is an override --------------------------------------------------------


def test_a_waiver_given_before_the_migration_still_holds(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo(tmp_path, "feat/mias")
    project, _, _, _, task = _mias_task(store, at="merge", repo=repo)
    project = store.get_project(project.id)
    head = _git(repo, "rev-parse", "refs/heads/feat/mias")
    with store._connection:
        for waiver_id, check, revoked in (
            ("waiver-old", "no_code_delta", None),
            ("waiver-revoked", "code_review", "2026-01-02T00:00:00+00:00"),
        ):
            store._connection.execute(
                "INSERT INTO merge_waivers (id, task_id, project_id, waiver_type, reason, approved_by, "
                "approved_at, branch_name, head_sha, base_sha, expires_at, revoked_at) "
                "VALUES (%s, %s, %s, %s, 'Given before.', 'ada', '2026-01-01T00:00:00+00:00', "
                "'feat/mias', %s, %s, NULL, %s)",
                (waiver_id, task.id, project.id, check, head, head, revoked),
            )
    [script] = [script for version, _, script in POSTGRES_MIGRATIONS if version == 72]
    with store._connection:
        store._connection.execute(script[script.index("INSERT INTO transitions"):])

    copied = store.get_transition("waiver-old")
    assert (copied.made_by, copied.outcome, copied.actor, copied.reason, copied.subject) == (
        "override", "waive", "ada", "Given before.", head,
    )
    assert copied.passed_over == (
        {"check": "no_code_delta", "branch": "feat/mias", "commit": head, "base": head},
    )
    guard = CompletionGuard()
    assert guard._waiver_applies(store, task, head, "no_code_delta", project=project)
    assert not guard._waiver_applies(store, task, head, "code_review", project=project)
    assert store.is_revoked("waiver-revoked")


def test_the_waiver_command_writes_an_override_and_reads_nothing_of_merge_waivers(
    database: str, tmp_path: Path
) -> None:
    repo = _repo(tmp_path, "feat/mias")
    with ForemanStore(database) as store:
        store.initialize()
        project, _, mia, _, task = _mias_task(store, at="merge", repo=repo)
    out = StringIO()
    with redirect_stdout(out):
        assert main([
            "waive-merge", task.id, "--project", project.id, "--type", "no_code_delta",
            "--reason", "Nothing to change.", "--db", database,
        ]) == 0
    waiver_id = re.search(r"Waiver ID: (\S+)", out.getvalue()).group(1)
    with ForemanStore(database) as store:
        move = store.get_transition(waiver_id)
        assert (move.made_by, move.outcome, move.from_step, move.to_step) == ("override", "waive", "merge", "merge")
        assert move.led_to == {"step": "merge", "outcome": "deny", "status": "blocked"}
        assert store.get_task(task.id).status == "blocked"
        assert store._connection.execute("SELECT count(*) AS n FROM merge_waivers").fetchone()["n"] == 0
    with redirect_stdout(StringIO()):
        assert main(["revoke-waiver", waiver_id, "--db", database]) == 0
    with ForemanStore(database) as store:
        assert store.pass_overs(task.id) == []


def test_no_code_reads_or_writes_merge_waivers() -> None:
    """The table stays for a later migration to drop; only the migrations name it."""

    for path in (ROOT / "foreman").rglob("*.py"):
        if path.name == "postgres_migrations.py":
            continue
        assert "merge_waivers" not in path.read_text(encoding="utf-8"), path


def test_a_waiver_names_four_of_the_merges_checks() -> None:
    assert WAIVER_CHECKS < set(MERGE_CHECKS)


# --- The command line and the API --------------------------------------------------


def test_task_move_help_lists_each_check_and_what_it_means() -> None:
    out = StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit):
        main(["task", "move", "--help"])
    text = out.getvalue()
    for name, meaning in MERGE_CHECKS.items():
        assert f"  {name}: " in text
    assert "--pass-over CHECK" in text and "--reason" in text


def test_the_command_and_the_api_move_a_task(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _, _, mia, _, task = _mias_task(store)

    out = StringIO()
    with redirect_stdout(out):
        assert main([
            "task", "move", task.id, "--to", "develop", "--reason", "Start again.", "--db", database,
        ]) == 0
    assert "Moved the task to develop" in out.getvalue()
    assert "Its last outcome had led to: review (deny)" in out.getvalue()

    client = _client(database, "max")
    refused = client.post(f"/api/v1/tasks/{task.id}/move", json={"to_step": "test", "reason": "Mine now."})
    assert refused.status_code == 403, refused.text
    mias = _client(database, "mia")
    empty = mias.post(f"/api/v1/tasks/{task.id}/move", json={"to_step": "test", "reason": " "})
    assert empty.status_code == 400, empty.text
    response = mias.post(f"/api/v1/tasks/{task.id}/move", json={"to_step": "test", "reason": "Test it."})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["transition"]["to_step"] == "test"
    assert body["transition"]["made_by"] == "override"
    assert body["transition"]["reason"] == "Test it."
    # The API shows a person by login (ADR-0050 section 4).
    assert body["transition"]["actor"] == "mia"
    with ForemanStore(database) as store:
        assert [m.to_step for m in store.transitions(task.id)][-2:] == ["develop", "test"]
    assert json.loads(json.dumps(body["transition"]))["led_to"]["outcome"] == "deny"
