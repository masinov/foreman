"""A person's move names the commit it is about, by the rule the engine's moves follow (FOR-294).

Block, unblock, cancel, reopen, a close by hand, an answered question,
``foreman task move``, a merge waiver, a Block applied when the step ends and
a gate's answer: each writes a transition whose subject is the commit the task
was at, decided by ``move_subject`` (``foreman/history/subjects.py``), the one
function the engine's moves use too. A task with no commit says so
(``NO_COMMIT``), apart from a move written before moves had a subject
(``NULL``).
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

from foreman.definitions.question import QUESTION_KIND
from foreman.domain.blocks import Block
from foreman.domain.models import Run, utc_now_text
from foreman.domain.outcomes import ASK
from foreman.domain.transitions import NO_COMMIT, commit_of, move_task
from foreman.engine.selection import TaskSelector
from foreman.history.records import RunRecords
from foreman.history.subjects import move_subject
from foreman.mutations import Mutations
from foreman.notifications.delivery import NotificationDispatcher
from foreman.store import ForemanStore
from test_task_move import _git, _mias_task, _repo
from test_task_responsible import _as

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "feat/mias"


def _with_branch(store: ForemanStore, tmp_path: Path, **kwargs):
    """Mia's task, its branch one commit ahead of ``main``; returns the branch head too."""

    repo = _repo(tmp_path, BRANCH)
    _git(repo, "checkout", "-q", BRANCH)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "work")
    _git(repo, "checkout", "-q", "main")
    head = _git(repo, "rev-parse", BRANCH)
    assert head != _git(repo, "rev-parse", "main")
    project, olga, mia, max_, task = _mias_task(store, repo=repo, **kwargs)
    return project, olga, mia, task, head


def _last(store: ForemanStore, task_id: str):
    return store.transitions(task_id)[-1]


def test_a_block_and_an_unblock_name_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    _, _, mia, task, head = _with_branch(store, tmp_path, status="in_progress")

    blocked = _as(store, mia).block_task(task, "Wait for the owner.")
    move = _last(store, task.id)
    assert (move.made_by, move.outcome, move.subject) == ("override", "block", head)

    _as(store, mia).unblock_task(blocked)
    move = _last(store, task.id)
    assert (move.made_by, move.outcome, move.subject) == ("override", "unblock", head)


def test_a_cancel_and_a_reopen_name_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    _, _, mia, task, head = _with_branch(store, tmp_path)

    cancelled = _as(store, mia).cancel_task(task).task
    move = _last(store, task.id)
    assert (move.outcome, move.subject) == ("cancel", head)

    _as(store, mia).reopen_task(store.get_task(cancelled.id))
    move = _last(store, task.id)
    assert (move.outcome, move.subject) == ("reopen", head)


def test_a_close_by_hand_names_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    _, _, mia, task, head = _with_branch(store, tmp_path)

    _as(store, mia).complete_task(task, "Finished elsewhere.")
    move = _last(store, task.id)
    assert (move.made_by, move.outcome, move.subject) == ("override", "complete", head)


def test_foreman_task_move_names_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    _, _, mia, task, head = _with_branch(store, tmp_path)

    moved = _as(store, mia).move_task_to_step(task, "develop", reason="Again, with the spec.")
    assert (moved.transition.outcome, moved.transition.subject) == ("move", head)
    assert _last(store, task.id).subject == head


def test_an_answered_question_is_a_move_naming_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    _, _, mia, task, head = _with_branch(store, tmp_path, status="in_progress")
    now = utc_now_text()
    asked = Run(
        id="run-asked", task_id=task.id, project_id=task.project_id, role_id="developer",
        workflow_step="review", agent_backend="claude_code", status="completed", outcome=ASK,
        started_at=now, created_at=now,
    )
    asked.record = {"kind": QUESTION_KIND, "fields": {"question": "Which spec?", "options": ["v3", "v2"]}}
    store.save_run(asked)
    task = store.get_task(task.id)
    task.status = "blocked"
    task.blocked_reason = "A question."
    task.block = Block(kind="question", step="review", resume_at="review")
    store.save_task(task)

    Mutations(store, via="cli", actor="mia").answer_question(store.get_task(task.id), option=1)
    move = _last(store, task.id)
    assert (move.from_step, move.to_step, move.outcome, move.actor) == ("review", "review", "answered", "mia")
    assert move.subject == head


def test_a_block_that_waited_for_the_step_names_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    project, _, mia, task, head = _with_branch(store, tmp_path, status="in_progress")
    now = utc_now_text()
    running = Run(
        id="run-review", task_id=task.id, project_id=task.project_id, role_id="code_reviewer",
        workflow_step="review", agent_backend="claude_code", status="running",
        started_at=now, created_at=now,
    )
    store.save_run(running)
    _as(store, mia).block_task(task, "Stop after this step.")
    assert store.get_task(task.id).block_requested
    running.status = "completed"
    store.save_run(running)

    selector = TaskSelector(store, leases=None, tasks=None, block_task_for_error=lambda *a, **k: None)
    selector._apply_left_block_requests(store.get_sprint(task.sprint_id))
    move = _last(store, task.id)
    assert (move.outcome, move.subject) == ("block", head)
    assert store.get_task(task.id).status == "blocked"


def test_a_merge_waiver_names_the_branch_head(store: ForemanStore, tmp_path: Path) -> None:
    _, _, mia, task, head = _with_branch(store, tmp_path)
    move = _as(store, mia).waive_merge(task, waiver_type="no_code_delta", reason="A config change only.")
    assert (move.outcome, move.subject) == ("waive", head)


# --- No commit, and the one rule ---------------------------------------------------


def test_a_task_with_no_branch_and_no_merge_records_no_commit(store: ForemanStore, tmp_path: Path) -> None:
    repo = _repo(tmp_path, "unused")
    _, _, mia, _, task = _mias_task(store, repo=repo)
    task.branch_name = None
    store.save_task(task)
    # A move written before moves named a subject has none (``NULL``).
    old = store.get_task(task.id)
    move_task(old, "develop", made_by="step", outcome="approve")
    store.save_task(old)

    _as(store, mia).complete_task(store.get_task(task.id), "Not needed.")
    before, after = store.transitions(task.id)[-2:]
    assert before.subject is None
    assert after.subject == NO_COMMIT
    assert after.as_dict()["subject"] == "no-commit"
    # It names no commit to a reader of commits.
    assert commit_of(after.subject) is None
    assert commit_of(before.subject) is None


def test_a_merged_task_whose_branch_is_gone_names_its_merge(store: ForemanStore, tmp_path: Path) -> None:
    project, _, _, task, head = _with_branch(store, tmp_path)
    repo = Path(project.repo_path)
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", BRANCH)
    merge_sha = _git(repo, "rev-parse", "main")
    assert move_subject(store, project, task) == head
    _git(repo, "branch", "-D", BRANCH)
    # Recorded the way the merge step records it (the trigger fills ``task_merges``).
    now = utc_now_text()
    run = Run(
        id="run-merge", task_id=task.id, project_id=task.project_id, role_id="_builtin:merge",
        workflow_step="merge", agent_backend="builtin", status="completed", outcome="success",
        started_at=now, created_at=now,
    )
    store.save_run(run)
    RunRecords(store, NotificationDispatcher(store)).emit_event(
        run, "engine.merge", {"sha": merge_sha, "branch_head": head}
    )
    assert [m.sha for m in store.task_merges(project.id, task.task_key)] == [merge_sha]
    assert move_subject(store, project, store.get_task(task.id)) == merge_sha


def test_one_function_decides_a_moves_subject() -> None:
    """The engine's moves and a person's call ``move_subject``; nothing else reads a head for a move."""

    def calls(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        return {
            node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
        }

    for relative in (
        "foreman/engine/workflow_runner/base.py",
        "foreman/mutations/base.py",
        "foreman/mutations/gates.py",
        "foreman/engine/selection.py",
    ):
        assert "move_subject" in calls(ROOT / relative), relative
    base = (ROOT / "foreman/engine/workflow_runner/base.py").read_text(encoding="utf-8")
    start = base.index("def _task_head(")
    body = base[start : base.index("\n    def ", start + 1)]
    assert "branch_head(" not in body and "move_subject(self.store, project, task)" in body
