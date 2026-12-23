"""Nothing saves a whole task row over what the engine or a person changed meanwhile (FOR-F288).

``save_task`` writes every column of a task from the object it is given, so a
caller that read the task before its transaction undoes whatever another
writer stored since. Reclaiming and pruning worktrees did, and so did a
person's changes of a task: their hold compares the task's status, step and
last move, and an edited title or priority is none of these. Each now writes
its own columns; the last tests keep ``save_task`` to the places named here.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest

from foreman.domain.blocks import Block
from foreman.domain.models import Project, Sprint, Task
from foreman.mutations import MutationError, Mutations
from foreman.repo.git import run_git
from foreman.repo.worktrees import WorktreeManager, enforce_worktree_limit, prune_project_worktrees
from foreman.store import ForemanStore
from test_change_under_one_hold import _row, _with_step_start
from test_override_does_what_it_names import _mias_task, _repo_with_change
from test_person_unblock_delete_take_the_hold import _before_the_write, _stored
from test_task_responsible import _as

ROOT = Path(__file__).resolve().parent.parent


# --- Worktrees: the paths alone are forgotten ----------------------------------------


@pytest.fixture
def project(store: ForemanStore, tmp_path: Path) -> Project:
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q")
    run_git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    run_git(repo, "add", ".")
    run_git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "one")
    made = store.save_project(
        Project(
            id="p1", name="P", repo_path=str(repo), workflow_id="development", default_branch="main",
            settings={"max_live_worktrees": 1},
        )
    )
    store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
    return made


def _with_a_tree(store: ForemanStore, project: Project, task_id: str, status: str) -> Task:
    task = Task(
        id=task_id, sprint_id="s1", project_id="p1", title=task_id, status=status,
        branch_name=f"feat/{task_id}",
    )
    store.save_task(task)
    task.worktree_path = str(WorktreeManager(project).ensure(task))
    store.save_task(task)
    return task


def _after_the_last_listing(store: ForemanStore, monkeypatch, listing: int, act: Callable[[], None]) -> None:
    """Run ``act`` right after the ``listing``-th ``list_tasks``, before what is done with its rows."""

    listed = store.list_tasks
    calls: list[int] = []

    def list_then_act(*args, **kwargs):
        rows = listed(*args, **kwargs)
        calls.append(1)
        if len(calls) == listing:
            act()
        return rows

    monkeypatch.setattr(store, "list_tasks", list_then_act)


def _engine_starts(store: ForemanStore, task_id: str) -> None:
    task = store.get_task(task_id)
    task.status = "in_progress"
    task.step_visit_counts = {"develop": 2}
    task.workflow_carried_output = "The review's findings."
    assert store.update_task_engine_state(task) is True


def test_reclaiming_a_worktree_keeps_what_the_engine_and_a_person_wrote_after_the_listing(
    store: ForemanStore, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _with_a_tree(store, project, "t1", "todo")
    tree = Path(task.worktree_path)
    expected: dict = {}

    def meanwhile() -> None:
        _engine_starts(store, "t1")
        store.write_task_edit("t1", {"title": "New title"})
        expected.update(_row(store, "t1"), worktree_path=None)

    # The limit lists once to choose the trees, and again to forget their paths.
    _after_the_last_listing(store, monkeypatch, 2, meanwhile)
    outcome = enforce_worktree_limit(store, project, keep_slug="another", in_use=())

    assert len(outcome.reclaimed) == 1 and not tree.exists()
    assert expected["status"] == "in_progress"
    assert _row(store, "t1") == expected


def test_pruning_worktrees_keeps_what_was_written_after_the_listing(
    store: ForemanStore, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _with_a_tree(store, project, "t1", "done")
    tree = Path(task.worktree_path)
    expected: dict = {}

    def meanwhile() -> None:
        Mutations(store, via="cli", actor="alice").reopen_task(store.get_task("t1"))
        _engine_starts(store, "t1")
        expected.update(_row(store, "t1"), worktree_path=None)

    _after_the_last_listing(store, monkeypatch, 2, meanwhile)
    removed, _ = prune_project_worktrees(store, project)

    assert len(removed) == 1 and not tree.exists()
    assert expected["status"] == "in_progress"
    assert _row(store, "t1") == expected


def test_a_path_named_since_the_listing_is_not_forgotten(
    store: ForemanStore, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_a_tree(store, project, "t1", "done")

    def moved() -> None:
        task = store.get_task("t1")
        task.worktree_path = "/trees/elsewhere"
        store.update_task_engine_state(task)

    _after_the_last_listing(store, monkeypatch, 2, moved)
    prune_project_worktrees(store, project)
    assert store.get_task("t1").worktree_path == "/trees/elsewhere"


# --- A person's change: its own columns, whatever was edited meanwhile ---------------

#: The status each change is made from, the change, and the status after it.
CHANGES: dict[str, tuple[str, Callable, str]] = {
    "done": ("todo", lambda people, task: people.complete_task(task, "Elsewhere."), "done"),
    "cancel": ("todo", lambda people, task: people.cancel_task(task), "cancelled"),
    "block": ("todo", lambda people, task: people.block_task(task, "Wait."), "blocked"),
    "reopen": ("cancelled", lambda people, task: people.reopen_task(task), "todo"),
    "unblock": ("blocked", lambda people, task: people.unblock_task(task), "todo"),
    "move": (
        "blocked",
        lambda people, task: people.move_task_to_step(task, "develop", reason="Again.").task,
        "todo",
    ),
}


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("name", list(CHANGES))
def test_a_persons_change_keeps_what_was_edited_between_its_read_and_its_write(
    store: ForemanStore, tmp_path: Path, name: str, started: bool
) -> None:
    status, change, after = CHANGES[name]
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    task.status = status
    if status == "blocked":
        task.block = Block(kind="person", step="review")
    store.save_task(task)
    if started:
        _with_step_start(store, repo, task)
    people = _as(store, mia)

    with ForemanStore(store.location) as other:
        done = _before_the_write(
            people, lambda: other.write_task_edit(task.id, {"title": "New title", "priority": 7})
        )
        changed = change(people, store.get_task(task.id))

    assert done, "the edit was made after the change read the task"
    row = store.get_task(task.id)
    assert (row.status, row.title, row.priority) == (after, "New title", 7)
    assert row.step_start_step is None
    # What the caller is given is the task as it is stored now.
    assert changed is not None
    shown = getattr(changed, "task", changed)
    assert (shown.status, shown.title, shown.priority) == (after, "New title", 7)


def test_an_answer_keeps_what_was_edited_between_its_read_and_its_write(
    store: ForemanStore, tmp_path: Path
) -> None:
    _, mia, task = _stored(store, tmp_path, "answer")
    people = _as(store, mia)
    with ForemanStore(store.location) as other:
        done = _before_the_write(people, lambda: other.write_task_edit(task.id, {"title": "New title"}))
        people.answer_question(task, option=1)
    row = store.get_task(task.id)
    assert done and (row.status, row.title, row.block) == ("in_progress", "New title", None)


def test_a_block_does_not_name_a_worktree_removed_since_it_read_the_task(
    store: ForemanStore, tmp_path: Path
) -> None:
    """The start of a cut-off step is written alone too, not with the engine's other columns."""

    repo = _repo_with_change(tmp_path, "feat/mias")
    _, _, mia, task = _mias_task(store, repo)
    task.status = "todo"
    task.worktree_path = "/trees/mias"
    store.save_task(task)
    _with_step_start(store, repo, task)
    people = _as(store, mia)
    with ForemanStore(store.location) as other:
        _before_the_write(people, lambda: other.clear_task_worktree(task.id, "/trees/mias"))
        people.block_task(store.get_task(task.id), "Wait.")
    row = store.get_task(task.id)
    assert (row.status, row.worktree_path, row.step_start_step) == ("blocked", None, None)


def test_settling_a_waiting_block_writes_the_step_start_alone(
    store: ForemanStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo_with_change(tmp_path, "feat/mias")
    _, olga, _, task = _mias_task(store, repo)
    _with_step_start(store, repo, task, status="in_progress")
    store.request_task_block(task.id, reason="Hold on.")
    engine = Mutations(store, via="engine")
    check = engine._check_step_start

    def check_then_cancelled(fresh: Task):
        account = check(fresh)
        with ForemanStore(store.location) as other:
            _as(other, olga).cancel_task(other.get_task(task.id))
        return account

    monkeypatch.setattr(engine, "_check_step_start", check_then_cancelled)
    engine.settle_requested_block(store.get_task(task.id))
    row = store.get_task(task.id)
    assert (row.status, row.step_start_step) == ("cancelled", None)


def test_planning_a_request_accepts_it_in_the_move_and_writes_nothing_else(
    store: ForemanStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_project(Project(id="p1", name="P", repo_path="/tmp/p", workflow_id="development"))
    store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="planned"))
    backlog = store.ensure_backlog("p1", created_at="2026-12-23T00:00:00Z")
    for task_id, status in (("asked", "triage"), ("accepted", "todo")):
        store.save_task(
            Task(id=task_id, sprint_id=backlog.id, project_id="p1", title=task_id, status=status)
        )
    move = store.move_tasks_to_sprint
    seen: list[str] = []

    def move_then_declined(*args, **kwargs):
        move(*args, **kwargs)
        # In the sprint, it is accepted already: no moment shows it unaccepted there.
        seen.append(store.get_task("asked").status)
        with ForemanStore(store.location) as other:
            people = Mutations(other, via="cli", actor="bob")
            people.edit_task(other.get_task("asked"), {"title": "New title"})
            people.cancel_task(other.get_task("asked"))

    monkeypatch.setattr(store, "move_tasks_to_sprint", move_then_declined)
    Mutations(store, via="cli", actor="alice").plan_tasks(
        [store.get_task("asked"), store.get_task("accepted")], sprint=store.get_sprint("s1")
    )
    asked = store.get_task("asked")
    assert seen == ["todo"]
    assert (asked.sprint_id, asked.status, asked.title) == ("s1", "cancelled", "New title")
    assert store.get_task("accepted").status == "todo"


def test_a_gate_decision_never_makes_a_deleted_task_again(store: ForemanStore) -> None:
    gone = Task(id="gone", sprint_id="s1", project_id="p1", title="Gone")
    with pytest.raises(MutationError, match="gone"):
        Mutations(store, via="cli")._save_engine_state(gone)
    assert store.get_task("gone") is None


# --- Who may write a whole row -------------------------------------------------------

#: Each function that may call ``save_task``, how many times, and why.
ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("foreman/engine/task_writes.py", "TaskWrites.save"): (1, "creates a task the store does not know"),
    ("foreman/mutations/backlog.py", "BacklogMutations.file_task"): (1, "creates the task"),
    ("foreman/mutations/tasks.py", "TaskMutations.add_task"): (1, "creates the task"),
    ("foreman/mutations/backlog.py", "BacklogMutations.decline_task"): (
        1, "reads the task again and holds it inside the writing transaction",
    ),
    ("foreman/mutations/tasks.py", "TaskMutations.accept_task"): (
        1, "reads the task again and holds it inside the writing transaction",
    ),
}

INSTEAD = (
    "save_task writes the whole row, so it undoes what the engine or a person stored since the task "
    "was read. Write only your own columns instead: write_task_change for a person's change of a "
    "task's state (Mutations._write_change, under _hold_for_change), write_task_edit for an edit, "
    "clear_task_worktree for a removed worktree, write_step_start for a step's start, "
    "update_task_engine_state for the engine. Only a call that creates a task, or that reads it "
    "again and holds it inside the writing transaction, may be added to ALLOWED in "
    "tests/test_no_whole_task_row_saved.py, with why."
)


def _uses(source: str) -> Counter[str]:
    """The functions of ``source`` that name ``save_task`` (called, passed on, or by its text), counted."""

    found: Counter[str] = Counter()

    def visit(node: ast.AST, inside: tuple[str, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inside = (*inside, node.name)
        if (isinstance(node, ast.Attribute) and node.attr == "save_task") or (
            isinstance(node, ast.Constant) and node.value == "save_task"
        ):
            found[".".join(inside) or "<module>"] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(ast.parse(source), ())
    return found


def _not_allowed(uses: Counter[tuple[str, str]]) -> list[str]:
    return [
        f"{path}: {name} uses save_task {count} time(s), {ALLOWED.get((path, name), (0,))[0]} allowed. {INSTEAD}"
        for (path, name), count in sorted(uses.items())
        if count > ALLOWED.get((path, name), (0,))[0]
    ]


def test_save_task_is_called_only_where_it_is_allowed_by_name() -> None:
    uses: Counter[tuple[str, str]] = Counter()
    for folder in ("foreman", "scripts"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            for name, count in _uses(path.read_text(encoding="utf-8")).items():
                uses[(path.relative_to(ROOT).as_posix(), name)] += count
    refused = _not_allowed(uses)
    assert not refused, "\n".join(refused)
    left = sorted(key for key, (count, _) in ALLOWED.items() if uses[key] != count)
    assert not left, f"These no longer call save_task as ALLOWED says; correct it: {left}"


def test_a_new_caller_is_refused_and_told_what_to_use() -> None:
    source = (
        "class TaskMutations:\n"
        "    def rename(self, task):\n"
        "        self.store.save_task(task)\n"
        "    def accept_task(self, task):\n"
        "        self.store.save_task(task)\n"
        "        save = self.store.save_task\n"
    )
    uses = Counter({("foreman/mutations/tasks.py", name): n for name, n in _uses(source).items()})
    refused = _not_allowed(uses)
    assert [line.split(" uses ")[0] for line in refused] == [
        "foreman/mutations/tasks.py: TaskMutations.accept_task",
        "foreman/mutations/tasks.py: TaskMutations.rename",
    ]
    assert all("write_task_change" in line and "clear_task_worktree" in line for line in refused)
    # The methods the message names are the store's.
    for name in (
        "write_task_change", "write_task_edit", "clear_task_worktree", "write_step_start",
        "update_task_engine_state",
    ):
        assert name in INSTEAD and callable(getattr(ForemanStore, name))
