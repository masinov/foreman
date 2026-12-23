"""Merges of one project are taken one at a time, as a resource of the project (ADR-0051 decision 4)."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest

from engine_support import SEEDED_CRITERIA
from foreman.cli import main
from foreman.definitions.needs import plans_for_step
from foreman.definitions.workflows import load_workflow_text
from foreman.domain.errors import FencedWriteError
from foreman.domain.models import Project, Sprint, Task
from foreman.domain.resources import (
    MERGE_RESOURCE,
    RESOURCE_LEASE_TYPE,
    RESOURCE_WAITED_EVENT,
    merge_resource_id,
    sprint_of_writer,
)
from foreman.domain.settings import ProjectSettings
from foreman.engine.builtins import BuiltinExecutor
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.step_resources import RESOURCE_WAIT_EVENT
from foreman.mutations import MutationError
from foreman.mutations import merge_hold, resources
from foreman.mutations.checkpoint import SprintCheckpoints
from foreman.repo.git import is_worktree_clean
from foreman.repo.worktrees import WorktreeManager
from foreman.services.resources import resource_waits
from foreman.store import ForemanStore


_WORKFLOW = """
[workflow]
id = "development"
name = "Merged one at a time"
methodology = "development"

[[steps]]
id = "test"
role = "_builtin:run_tests"

[[steps]]
id = "merge"
role = "_builtin:merge"

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "merge"

[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"

[[transitions]]
from = "merge"
trigger = "completion:updated"
to = "test"
"""


def _workflow():
    return load_workflow_text(_WORKFLOW, "the workflow")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "checkout", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "README.md").write_text("# r\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def _test_command(root: Path) -> str:
    """Each branch's tests: say they started, wait for the word, and commit the branch's own file once."""

    go = root / "go"
    return (
        'b=$(git rev-parse --abbrev-ref HEAD | tr / -); '
        f'touch "{root}/started-$b"; '
        f'while [ ! -f "{go}" ]; do sleep 0.05; done; '
        '[ -f "$b.txt" ] || { echo "$b" > "$b.txt" && git add "$b.txt" '
        '&& git commit -qm "feat: $b"; }'
    )


def _seed(store: ForemanStore, root: Path, *, tasks: int = 2) -> Project:
    project = Project(
        id="p",
        name="Project",
        repo_path=str(_repo(root)),
        workflow_id="development",
        default_branch="main",
        settings={
            "task_selection_mode": "directed",
            "test_command": _test_command(root),
            "completion_guard_enabled": False,
        },
    )
    store.save_project(project)
    store.save_sprint(Sprint(id="s", project_id=project.id, title="S", status="active"))
    for number in range(1, tasks + 1):
        store.save_task(
            Task(
                id=f"t{number}",
                sprint_id="s",
                project_id=project.id,
                title=f"Task {number}",
                status="todo",
                task_key=f"K-{number}",
                acceptance_criteria=SEEDED_CRITERIA,
            )
        )
    return project


def _events(store: ForemanStore, task_id: str, event_type: str):
    return [event for event in store.list_events(task_id=task_id) if event.event_type == event_type]


def _until(check, what: str, seconds: float = 90.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError(f"{what} never happened")
        time.sleep(0.05)


# --- The resource itself ----------------------------------------------------


def test_every_project_has_its_merge_as_a_resource_of_one_holder(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        merge = store.find_resource(MERGE_RESOURCE, project_id=project.id)
        assert merge is not None
        assert (merge.id, merge.place, merge.decided_by, merge.holders) == (
            merge_resource_id(project.id), "project", "foreman", 1,
        )  # fmt: skip
        # Saved again, the project keeps the one it has.
        store.save_project(store.get_project(project.id))
        assert [r.name for r in store.list_resources(project_id=project.id)] == [MERGE_RESOURCE]

        # Nobody adds another, at the server, a project or a worker, and it is not removed.
        with pytest.raises(MutationError, match="built-in"):
            resources.add_resource(store, MERGE_RESOURCE, holders=1, host_level=True)
        with pytest.raises(MutationError, match="built-in"):
            resources.add_resource(store, MERGE_RESOURCE, holders=2, project_id=project.id, host_level=True)
        with pytest.raises(MutationError, match="built-in"):
            resources.remove_resource(store, MERGE_RESOURCE, project_id=project.id, host_level=True)

        # The merge step needs it, whatever the workflow names; no other step does.
        workflow = _workflow()
        settings = ProjectSettings.from_raw(project.settings)
        task = store.get_task("t1")
        planned = plans_for_step(store, project, task, workflow.get_step("merge"), settings)
        assert planned.needs == (MERGE_RESOURCE,)
        assert planned.plans == ((merge.id,),)
        assert plans_for_step(store, project, task, workflow.get_step("test"), settings).needs == ()


def test_a_project_made_before_the_merge_resource_gets_one_from_the_migration(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        store._connection.execute("DELETE FROM resources WHERE project_id = %s", (project.id,))
        store._connection.commit()
        assert store.find_resource(MERGE_RESOURCE, project_id=project.id) is None
        from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS

        [(_, _, sql)] = [migration for migration in POSTGRES_MIGRATIONS if migration[0] == 62]
        store._connection.execute(sql)
        store._connection.commit()
        assert store.find_resource(MERGE_RESOURCE, project_id=project.id).holders == 1


def test_foreman_resource_list_shows_the_merge_and_its_holder(
    database: str, tmp_path: Path, capsys
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        merge = merge_resource_id(project.id)
        assert main(["resource", "list", "--db", database]) == 0
        assert "- merge | project p | Foreman counts it: 1 holder at once, held by none" in (
            capsys.readouterr().out
        )
        assert store.take_resources(
            project_id=project.id, task_id="t1", step="merge", holder_id="engine-1",
            lease_token="k", needs=[MERGE_RESOURCE], plans=[[merge]],
        ).ready  # fmt: skip
        assert main(["resource", "list", "--project", project.id, "--db", database]) == 0
        out = capsys.readouterr().out
        assert "- merge | project p | Foreman counts it: 1 holder at once, held by 1: K-1 (engine engine-1)" in out
        assert main(["resource", "show", MERGE_RESOURCE, "--project", project.id, "--json", "--db", database]) == 0
        assert '"task_key": "K-1"' in capsys.readouterr().out


def test_a_merge_does_not_land_while_another_task_holds_the_merge(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        task = store.get_task("t1")
        task.branch_name = "feat/one"
        _git(Path(project.repo_path), "branch", "feat/one")
        assert store.take_resources(
            project_id=project.id, task_id="another", step="merge", holder_id="engine-2",
            lease_token="k", needs=[MERGE_RESOURCE], plans=[[merge_resource_id(project.id)]],
        ).ready  # fmt: skip
        with pytest.raises(FencedWriteError, match="merge is held by another task"):
            BuiltinExecutor().execute(
                "_builtin:merge", project=project, task=task, step_id="merge",
                carried_output=None, store=store,
            )  # fmt: skip


# --- Two merges at once -----------------------------------------------------


def test_two_merges_started_together_land_one_after_the_other(
    database: str, tmp_path: Path, capsys
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path)
    merge_id = merge_resource_id(project.id)
    go = tmp_path / "go"

    # A person holds the project's merge while both tasks are tested, so both
    # reach their merge step while it is taken.
    hand = ForemanStore(database)
    assert hand.take_resources(
        project_id=project.id, task_id="hand", step="merge", holder_id="a-person",
        lease_token="h", needs=[MERGE_RESOURCE], plans=[[merge_id]],
    ).ready  # fmt: skip

    errors: list[BaseException] = []

    def engine(task_id: str) -> None:
        # Each thread is an engine of its own, with its own connection.
        store = ForemanStore(database)
        orchestrator = ForemanOrchestrator(store, workflows={"development": _workflow()})
        try:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                orchestrator.run_project(project.id, task_id=task_id, maintenance=False)
                if store.get_task(task_id).status in {"done", "blocked", "cancelled"}:
                    return
                time.sleep(0.1)
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            errors.append(exc)
        finally:
            orchestrator.close()
            store.close()

    threads = [threading.Thread(target=engine, args=(t,), daemon=True) for t in ("t1", "t2")]
    for thread in threads:
        thread.start()
    try:
        _until(lambda: len(list(tmp_path.glob("started-*"))) == 2, "both tests started")
        go.touch()
        # Both merges ask for the merge and wait, in the order they reached it.
        _until(lambda: len(hand.open_resource_waits(project_id=project.id)) == 2, "both waits")
        order = [wait.task_id for wait in hand.open_resource_waits(project_id=project.id)]
        assert main(["resource", "list", "--project", project.id, "--db", database]) == 0
        assert "- merge | project p | Foreman counts it: 1 holder at once, held by 1: a-person" in (
            capsys.readouterr().out
        )
        for task_id in order:
            task = hand.get_task(task_id)
            assert (task.status, task.workflow_current_step) == ("in_progress", "merge")
            [wait] = _events(hand, task_id, RESOURCE_WAIT_EVENT)
            assert "merge is held by" in wait.payload["reason"]
    finally:
        go.touch()
        hand.release_resource_leases(task_id="hand", holder_id="a-person", lease_token="h")
        for thread in threads:
            thread.join(timeout=240)
    assert not errors, errors
    first, second = order

    # Both landed.
    assert hand.get_task(first).status == "done"
    assert hand.get_task(second).status == "done"

    # One after the other: the merge's holds never overlap, the first's first.
    holds = [
        lease
        for lease in hand.list_leases(resource_type=RESOURCE_LEASE_TYPE)
        if lease.resource_id == merge_id and lease.task_id != "hand"
    ]
    holds.sort(key=lambda lease: lease.acquired_at)
    assert holds[0].task_id == first
    assert {lease.task_id for lease in holds[1:]} == {second}
    for before, after in zip(holds, holds[1:]):
        assert before.status == "released" and before.released_at <= after.acquired_at
    assert all(lease.status == "released" for lease in holds)

    # The second was brought up to date and tested again before it landed.
    assert _events(hand, first, "engine.branch_sync") == []
    [synced] = _events(hand, second, "engine.branch_sync")
    assert synced.payload["mode"] == "merge_update"
    assert hand.get_task(first).step_visit_counts["test"] == 1
    assert hand.get_task(second).step_visit_counts["test"] == 2
    [landed_first] = _events(hand, first, "engine.merge")
    [landed_second] = _events(hand, second, "engine.merge")
    repo = Path(project.repo_path)
    # The second merge's commit stands on the first's, on the default branch.
    assert _git(repo, "rev-parse", f"{landed_second.payload['sha']}^1") == landed_first.payload["sha"]
    assert _git(repo, "rev-parse", "main") == landed_second.payload["sha"]
    for task_id in (first, second):
        branch = hand.get_task(task_id).branch_name
        _git(repo, "merge-base", "--is-ancestor", branch, "main")

    # The integration worktree is clean after.
    integration = WorktreeManager(hand.get_project(project.id)).integration_path
    assert is_worktree_clean(integration)
    assert hand.open_resource_waits(project_id=project.id) == []
    hand.close()


# --- A sprint's commit beside a merge ----------------------------------------


def _finished_sprint(store: ForemanStore, project: Project, **settings: object) -> Sprint:
    """A sprint finished before the active one, in a project that has its files written."""

    project.settings = {**project.settings, **settings}
    store.save_project(project)
    sprint = Sprint(
        id="before", project_id=project.id, title="Before", status="completed",
        completed_at="2026-12-20T10:00:00+00:00",
    )  # fmt: skip
    store.save_sprint(sprint)
    return sprint


def _sprint_events(store: ForemanStore, event_type: str):
    return store.list_sprint_events("before", event_types=[event_type])


def _take_by_hand(store: ForemanStore, project: Project) -> None:
    assert store.take_resources(
        project_id=project.id, task_id="t1", step="merge", holder_id="a-person",
        lease_token="h", needs=[MERGE_RESOURCE], plans=[[merge_resource_id(project.id)]],
    ).ready  # fmt: skip


def test_a_checkpoint_recorded_during_a_merge_is_committed_after_it_lands(
    database: str, tmp_path: Path
) -> None:
    merging, land = tmp_path / "merging", tmp_path / "land"
    (tmp_path / "go").touch()
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        sprint = _finished_sprint(store, project, write_checkpoint_notes=True, generate_copies=True)
        repo = Path(project.repo_path)
        # Git stops in the middle of the merge, its files in the integration
        # worktree and its commit not made, until the test lets it land.
        hook = repo / ".git" / "hooks" / "pre-merge-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(
            f'#!/bin/sh\ntouch "{merging}"\nwhile [ ! -f "{land}" ]; do sleep 0.05; done\n', encoding="utf-8"
        )
        hook.chmod(0o755)
        before = _git(repo, "rev-parse", "main")

        errors: list[BaseException] = []
        made = []

        def in_thread(work) -> threading.Thread:
            def run() -> None:
                own = ForemanStore(database)
                try:
                    work(own)
                except BaseException as exc:  # noqa: BLE001 - reported by the test
                    errors.append(exc)
                finally:
                    own.close()

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            return thread

        def merge(own: ForemanStore) -> None:
            orchestrator = ForemanOrchestrator(own, workflows={"development": _workflow()})
            try:
                orchestrator.run_project(project.id, task_id="t1", maintenance=False)
            finally:
                orchestrator.close()

        threads = [in_thread(merge)]
        try:
            _until(lambda: merging.exists() or errors, "the merge started")
            threads.append(in_thread(lambda own: made.append(SprintCheckpoints(own).record(project, sprint))))
            _until(lambda: _sprint_events(store, RESOURCE_WAIT_EVENT) or made or errors, "the checkpoint's wait")
            assert (made, errors) == ([], [])
            [wait] = _sprint_events(store, RESOURCE_WAIT_EVENT)
            assert wait.payload["reason"] == (
                "The commit of the checkpoint waits for the project's merge: it is held by K-1."
            )
            # Nothing was written while the merge is half-made.
            assert _git(repo, "rev-parse", "main") == before
        finally:
            land.touch()
            for thread in threads:
                thread.join(timeout=120)
        assert errors == []

        [checkpoint] = made
        assert checkpoint.problem is None
        [landed] = _events(store, "t1", "engine.merge")
        # The checkpoint's commit stands on the merge's, and its tag on it.
        assert _git(repo, "rev-parse", "main") == checkpoint.commit_sha
        assert _git(repo, "rev-parse", f"{checkpoint.commit_sha}^") == landed.payload["sha"]
        assert _git(repo, "rev-parse", f"{checkpoint.tag}^{{commit}}") == checkpoint.commit_sha
        assert store.get_task("t1").status == "done"

        # The two holds do not overlap, and both were given back.
        holds = [
            lease
            for lease in store.list_leases(resource_type=RESOURCE_LEASE_TYPE)
            if lease.resource_id == merge_resource_id(project.id)
        ]
        holds.sort(key=lambda lease: lease.acquired_at)
        first, second = holds
        assert first.task_id == "t1" and sprint_of_writer(second.task_id) == sprint.id
        assert first.status == second.status == "released"
        assert first.released_at <= second.acquired_at
        assert len(_sprint_events(store, RESOURCE_WAITED_EVENT)) == 1
        assert store.open_resource_waits(project_id=project.id) == []

        assert is_worktree_clean(WorktreeManager(project).integration_path)


@pytest.mark.parametrize("writing", ["changelog", "copies"])
def test_the_changelog_and_the_copies_wait_for_the_merge_too(
    database: str, tmp_path: Path, monkeypatch, writing: str
) -> None:
    with ForemanStore(database) as store, ForemanStore(database) as holder:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        repo = Path(project.repo_path)
        (repo / "changes").mkdir()
        (repo / "changes" / "K-9.md").write_text("# A change\n\n- Seen.\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "a change file")
        sprint = _finished_sprint(store, project, generate_changelog=True, generate_copies=True)
        before = _git(repo, "rev-parse", "main")
        _take_by_hand(holder, project)
        heads: list[str] = []

        def merge_ends(_seconds: float) -> None:
            # What the writing sleeps for: the merge ends at its second look.
            heads.append(_git(repo, "rev-parse", "main"))
            if len(heads) == 2:
                holder.release_resource_leases(task_id="t1", holder_id="a-person", lease_token="h")

        monkeypatch.setattr(merge_hold.time, "sleep", merge_ends)
        checkpoints = SprintCheckpoints(store)
        if writing == "changelog":
            result = checkpoints.write_changelog(project, sprint)
        else:
            result = checkpoints.write_copies(project, sprint, why="by hand")
        assert result.problem is None
        assert heads == [before, before]
        assert _git(repo, "rev-parse", "main") == result.sha != before
        assert len(_sprint_events(store, RESOURCE_WAIT_EVENT)) == 1
        assert store.resource_holders([merge_resource_id(project.id)]) == {}
        assert is_worktree_clean(WorktreeManager(project).integration_path)


def test_a_checkpoint_whose_turn_does_not_come_writes_nothing_and_says_who_holds_the_merge(
    database: str, tmp_path: Path, monkeypatch
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        sprint = _finished_sprint(store, project, write_checkpoint_notes=True)
        before = _git(Path(project.repo_path), "rev-parse", "main")
        _take_by_hand(store, project)
        monkeypatch.setattr(merge_hold, "MERGE_WAIT_SECONDS", 0.0)
        made = SprintCheckpoints(store).record(project, sprint)
        assert made.tag is None
        assert "(it is held by K-1); nothing was written" in made.problem
        [failed] = _sprint_events(store, "engine.checkpoint_failed")
        assert failed.payload["reason"] == made.problem
        assert _git(Path(project.repo_path), "rev-parse", "main") == before
        # The merge's own hold stands, and the checkpoint waits no more.
        [hold] = store.resource_holders([merge_resource_id(project.id)])[merge_resource_id(project.id)]
        assert hold.task_id == "t1"
        assert store.open_resource_waits(project_id=project.id) == []


def test_a_sprints_commit_that_holds_the_merge_is_shown_as_the_sprints(
    database: str, tmp_path: Path, capsys
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, tasks=1)
        sprint = _finished_sprint(store, project)
        checkpoints = SprintCheckpoints(store)
        with merge_hold.merge_held(store, checkpoints.records, project, sprint, "checkpoint") as hold:
            hold.require()
            assert main(["resource", "list", "--project", project.id, "--db", database]) == 0
            assert "held by 1: sprint before (" in capsys.readouterr().out
            # A merge asked for meanwhile waits, and says for whom.
            assert not store.take_resources(
                project_id=project.id, task_id="t1", step="merge", holder_id="engine-1",
                lease_token="k", needs=[MERGE_RESOURCE], plans=[[merge_resource_id(project.id)]],
            ).ready  # fmt: skip
            words = resource_waits(store, project_id=project.id)["t1"]["words"]
            assert words == "merge (held by the commit of sprint 'Before')"
        # A hold that is gone is not written under.
        with pytest.raises(merge_hold.MergeNotHeld, match="lapsed"):
            hold.require()
