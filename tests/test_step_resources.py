"""A workflow step declares the resources it needs, and the engine holds them for it (ADR-0051 decision 9)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from engine_support import SEEDED_CRITERIA
from foreman.cli import main
from foreman.definitions.layers import DefinitionError, remove_definition, save_workflow
from foreman.definitions.needs import plans_for_step, workflow_need_errors
from foreman.definitions.task_workflow import pin_task_workflow
from foreman.definitions.usable import project_unusable
from foreman.definitions.workflows import WorkflowLoadError, load_workflow_text
from foreman.domain.blocks import Block, resuming
from foreman.domain.models import Project, Sprint, Task
from foreman.domain.resources import RESOURCE_LEASE_TYPE
from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.domain.transitions import OVERRIDE, move_task
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.step_resources import RESOURCE_WAIT_EVENT, RESOURCE_WAITED_EVENT
from foreman.mutations import MutationError, Mutations
from foreman.mutations import resources
from foreman.mutations.projects import SettingError
from foreman.services.resources import resource_waits
from foreman.store import ForemanStore


_WORKFLOW = """
[workflow]
id = "{id}"
name = "Held"
methodology = "development"

[[steps]]
id = "test"
role = "_builtin:run_tests"
{needs}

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
"""


#: What a step's tests do here: change a file on the task's branch, so it has work to merge.
_WORK = 'echo "$$" > work.txt && git add work.txt && git commit -qm "feat: work"'


def _workflow(needs: str = 'needs = ["staging"]', workflow_id: str = "development"):
    return load_workflow_text(_WORKFLOW.format(id=workflow_id, needs=needs), "the workflow")


def _repo(root: Path, name: str) -> Path:
    repo = root / name
    repo.mkdir()
    for args in (
        ("init",),
        ("checkout", "-b", "main"),
        ("config", "user.email", "t@example.com"),
        ("config", "user.name", "T"),
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# r\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def _seed(store: ForemanStore, root: Path, key: str, *, test_command: str = _WORK) -> Project:
    """A project ``p<key>`` with an active sprint and one task ``t<key>`` (key ``K<key>-1``)."""

    project = Project(
        id=f"p{key}",
        name=f"Project {key}",
        repo_path=str(_repo(root, f"repo-{key}")),
        workflow_id="development",
        default_branch="main",
        settings={
            "task_selection_mode": "directed",
            "test_command": test_command,
            "completion_guard_enabled": False,
        },
    )
    store.save_project(project)
    store.save_sprint(Sprint(id=f"s{key}", project_id=project.id, title="S", status="active"))
    store.save_task(
        Task(
            id=f"t{key}",
            sprint_id=f"s{key}",
            project_id=project.id,
            title=f"Task {key}",
            status="todo",
            task_key=f"K{key}-1",
            acceptance_criteria=SEEDED_CRITERIA,
        )
    )
    return project


def _staging(store: ForemanStore, *projects: Project, holders: int = 1) -> None:
    resources.add_resource(store, "staging", holders=holders, host_level=True)
    for project in projects:
        resources.use_server_resource(store, "staging", project.id)


def _engine(database: str) -> tuple[ForemanStore, ForemanOrchestrator]:
    store = ForemanStore(database)
    orchestrator = ForemanOrchestrator(store, workflows={"development": _workflow()})
    return store, orchestrator


def _events(store: ForemanStore, task_id: str, event_type: str):
    return [event for event in store.list_events(task_id=task_id) if event.event_type == event_type]


def _wait_for(path: Path, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError(f"{path} never appeared")
        time.sleep(0.05)


# --- The workflow file ------------------------------------------------------


def test_a_step_declares_what_it_needs() -> None:
    assert _workflow('needs = ["staging", "gpu"]').get_step("test").needs == ("staging", "gpu")
    assert _workflow("").get_step("test").needs == ()


@pytest.mark.parametrize(
    "needs",
    ['needs = "staging"', 'needs = ["Not A Name!"]', 'needs = ["a", "a"]', "needs = [1]"],
)


def test_needs_that_are_not_a_list_of_names_are_refused(needs: str) -> None:
    with pytest.raises(WorkflowLoadError):
        _workflow(needs)


def test_a_human_gate_takes_no_needs() -> None:
    text = _WORKFLOW.format(id="w", needs="") + (
        '\n[[steps]]\nid = "gate"\nrole = "_builtin:human_gate"\nneeds = ["staging"]\n'
    )
    with pytest.raises(WorkflowLoadError, match="human gate"):
        load_workflow_text(text, "w")


def test_label_needs_is_a_label_then_a_step_then_names() -> None:
    settings = ProjectSettings.from_raw({"label_needs": {"ui": {"test": ["screen", "screen"]}}})
    assert settings.label_needs == {"ui": {"test": ("screen",)}}
    for bad in ("x", {"ui": ["screen"]}, {"ui": {"test": ["Bad Name"]}}):
        with pytest.raises(SettingsError):
            ProjectSettings.from_raw({"label_needs": bad})


# --- Refused when loaded ----------------------------------------------------


def test_a_workflow_naming_a_resource_the_project_may_not_use_is_refused_when_loaded(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, "A")
        # The server has it, but the project does not use it.
        resources.add_resource(store, "staging", holders=1, host_level=True)

        orchestrator = ForemanOrchestrator(store, workflows={"development": _workflow()})
        result = orchestrator.run_project(project.id)
        assert result.stop_reason == "unusable_definitions" and "needs 'staging'" in result.detail
        assert store.get_task("tA").status == "todo"

        # Saved as the project's own version of the workflow it runs: refused too.
        with pytest.raises(DefinitionError, match="needs 'staging'"):
            save_workflow(store, project.id, _WORKFLOW.format(id="development", needs='needs = ["staging"]'), changed_by="tests")
        # Another workflow may be saved, but the project cannot change to it.
        save_workflow(store, project.id, _WORKFLOW.format(id="held", needs='needs = ["staging"]'), changed_by="tests")
        mutations = Mutations(store, via="tests")
        with pytest.raises(MutationError, match="needs 'staging'"):
            mutations.change_project(store.get_project(project.id), fields={"workflow_id": "held"}, host_level=True)

        # Once the project uses it, the workflow loads and runs.
        resources.use_server_resource(store, "staging", project.id)
        mutations.change_project(store.get_project(project.id), fields={"workflow_id": "held"}, host_level=True)
        result = ForemanOrchestrator(store).run_project(project.id)
        assert store.get_task("tA").status == "done", result

        # And the project cannot stop using what its steps need.
        with pytest.raises(MutationError, match="need staging"):
            resources.use_server_resource(store, "staging", project.id, use=False)
        with pytest.raises(MutationError, match="need staging"):
            resources.remove_resource(store, "staging", host_level=True)


def test_label_needs_are_checked_against_the_project(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project = _seed(store, tmp_path, "A")
        mutations = Mutations(store, via="tests")

        def change(settings: dict) -> None:
            mutations.change_project(
                store.get_project(project.id), settings=settings, host_level=True
            )

        change({"labels": {"ui": "Drives the screen"}})
        with pytest.raises(MutationError, match="'screen'"):
            change({"label_needs": {"ui": {"test": ["screen"]}}})
        with pytest.raises(MutationError, match="does not name"):
            change({"label_needs": {"x": {"test": ["screen"]}}})

        resources.add_resource(store, "screen", holders=1, project_id=project.id, host_level=True)
        change({"label_needs": {"ui": {"test": ["screen"]}}})
        project = store.get_project(project.id)
        task = store.get_task("tA")
        step = _workflow("").get_step("test")
        settings = ProjectSettings.from_raw(project.settings)
        assert plans_for_step(store, project, task, step, settings).needs == ()
        task.labels = ["ui"]
        planned = plans_for_step(store, project, task, step, settings)
        assert planned.needs == ("screen",)
        assert [planned.resources[i].name for i in planned.plans[0]] == ["screen"]


def _secure_project(store: ForemanStore, tmp_path: Path):
    """A project whose label ``security`` is named, with a resource ``vault``, and a way to change it."""

    project = _seed(store, tmp_path, "A")
    resources.add_resource(store, "vault", holders=1, project_id=project.id, host_level=True)

    def change(settings: dict | None = None, **fields) -> None:
        Mutations(store, via="tests").change_project(
            store.get_project(project.id), settings=settings, fields=fields, host_level=True
        )

    change({"labels": {"security": "Touches secrets"}})
    return project, change


_SECURE_RULE = [{"labels": ["security"], "workflow": "development_secure"}]
_SECURE_NEEDS = {"security": {"security_review": ["vault"]}}


def test_label_needs_may_name_a_step_only_a_rules_workflow_has(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, change = _secure_project(store, tmp_path)

        with pytest.raises(SettingError, match="'security_review', which no workflow") as refused:
            change({"label_needs": _SECURE_NEEDS})
        assert refused.value.field == "label_needs"
        change({"workflow_rules": _SECURE_RULE})
        change({"label_needs": _SECURE_NEEDS})
        assert store.get_project(project.id).settings["label_needs"] == _SECURE_NEEDS

        # What the label adds is still checked in the rule's workflow.
        with pytest.raises(SettingError, match="needs 'nothing'"):
            change({"label_needs": {"security": {"security_review": ["nothing"]}}})
        # A step only a sprint's workflow has is no task's.
        with pytest.raises(SettingError, match="'close', which no workflow"):
            change({"label_needs": {"security": {"close": ["vault"]}}})
        # The project's own workflow has no such step, and is usable all the same.
        assert project_unusable(store, store.get_project(project.id)) == ()
        # Taking away the rule would leave the step nowhere.
        with pytest.raises(SettingError, match="'security_review', which no workflow") as refused:
            change({"workflow_rules": []})
        assert refused.value.field == "workflow_rules"
        change({"workflow_rules": [], "label_needs": {}})


def test_label_needs_may_name_a_step_only_a_waiting_tasks_workflow_has(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, change = _secure_project(store, tmp_path)
        store.set_task_named_workflow("tA", "development_secure")
        change({"label_needs": _SECURE_NEEDS})

        # The task no longer waits: the entry is left over, and stops neither
        # the engine nor another setting.
        store.set_task_named_workflow("tA", None)
        assert project_unusable(store, store.get_project(project.id)) == ()
        change({"labels": {"security": "Touches secrets", "ui": "Drives the screen"}})
        # A new entry at a step nothing has is refused still.
        with pytest.raises(SettingError, match=r"label_needs\['ui'\] names step 'security_review'"):
            change({"label_needs": {**_SECURE_NEEDS, "ui": {"security_review": ["vault"]}}})


def test_a_workflow_or_its_text_is_not_changed_away_from_a_step_label_needs_names(
    database: str, tmp_path: Path, capsys
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, change = _secure_project(store, tmp_path)
        change(workflow_id="development_secure")
        change({"label_needs": _SECURE_NEEDS})
        with pytest.raises(SettingError, match="'security_review', which no workflow") as refused:
            change(workflow_id="development")
        assert refused.value.field == "workflow_id"
        with pytest.raises(DefinitionError, match="'security_review', which no workflow"):
            save_workflow(
                store, project.id, _WORKFLOW.format(id="development_secure", needs=""), changed_by="tests"
            )
        repo = store.get_project(project.id).repo_path
    arguments = ["init", repo, "--name", "A", "--spec", "README.md", "--workflow", "development"]
    (Path(repo) / "README.md").touch()
    assert main([*arguments, "--db", database]) == 1
    assert "'security_review', which no workflow" in capsys.readouterr().err


@pytest.mark.parametrize("named_by", ["workflow rule 1", "task KA-1"])
def test_a_resource_a_rules_or_a_waiting_tasks_workflow_needs_is_not_removed(
    database: str, tmp_path: Path, named_by: str
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, change = _secure_project(store, tmp_path)
        _staging(store, project)
        for workflow_id, name in (("held", "staging"), ("own", "vault")):
            text = _WORKFLOW.format(id=workflow_id, needs=f'needs = ["{name}"]')
            save_workflow(store, project.id, text, changed_by="tests")

        def use(workflow_id: str | None) -> None:
            if named_by.startswith("task"):
                store.set_task_named_workflow("tA", workflow_id)
            else:
                rule = [{"labels": ["security"], "workflow": workflow_id}]
                change({"workflow_rules": rule if workflow_id else []})

        use("held")
        says = rf"pA need staging \(pA: workflow 'held' at step 'test' \(used by {named_by}\)\)"
        with pytest.raises(MutationError, match=says):
            resources.use_server_resource(store, "staging", project.id, use=False)
        with pytest.raises(MutationError, match=says):
            resources.remove_resource(store, "staging", host_level=True)
        use("own")
        with pytest.raises(MutationError, match=f"need vault .*'own' at step 'test' .*{named_by}"):
            resources.remove_resource(store, "vault", project_id=project.id, host_level=True)

        # Nothing names either any more: both go.
        use(None)
        resources.remove_resource(store, "staging", host_level=True)
        resources.remove_resource(store, "vault", project_id=project.id, host_level=True)


#: A workflow of two steps before the merge, each with the needs a test gives it.
_THREE_STEPS = """
[workflow]
id = "{id}"
name = "Three"
methodology = "development"

[[steps]]
id = "first"
role = "_builtin:command"
command = "true"
{first}

[[steps]]
id = "test"
role = "_builtin:run_tests"
{test}

[[steps]]
id = "merge"
role = "_builtin:merge"

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "first"
trigger = "completion:success"
to = "test"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "merge"

[[transitions]]
from = "merge"
trigger = "completion:success"
to = "done"
{more}
"""

_BACK_TO_FIRST = """
[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "first"
"""


def _started(
    store: ForemanStore,
    project: Project,
    *,
    first: str = "",
    test: str = "",
    more: str = "",
    step: str | None = "first",
) -> None:
    """Task tA starts through workflow ``own``, which it alone names and the project no longer has after."""

    text = _THREE_STEPS.format(id="own", first=first, test=test, more=more)
    save_workflow(store, project.id, text, changed_by="tests")
    store.set_task_named_workflow("tA", "own")
    pin_task_workflow(store, store.get_task("tA"))
    remove_definition(store, project.id, "workflow", "own", changed_by="tests")
    _at(store, step)


def _at(store: ForemanStore, step: str | None, *, status: str = "in_progress", block: Block | None = None) -> None:
    task = store.get_task("tA")
    move_task(task, step, made_by=OVERRIDE, outcome="move", actor="tests", reason="a test's place")
    task.status, task.block = status, block
    task.blocked_reason = "Blocked." if status == "blocked" else None
    store.save_task(task)
    assert store.get_task("tA").workflow_current_step == step


@pytest.mark.parametrize("step", [None, "first", "test"])
def test_a_resource_a_started_tasks_pinned_workflow_needs_ahead_is_not_removed(
    database: str, tmp_path: Path, step: str | None
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, _ = _secure_project(store, tmp_path)
        _staging(store, project)
        _started(store, project, test='needs = ["staging", "vault"]', step=step)

        says = r"task KA-1 at step 'test' of the workflow it started with, 'own'"
        with pytest.raises(MutationError, match=f"need staging .*{says}.*stop using it"):
            resources.use_server_resource(store, "staging", project.id, use=False)
        with pytest.raises(MutationError, match=f"need staging .*{says}.*remove it"):
            resources.remove_resource(store, "staging", host_level=True)
        with pytest.raises(MutationError, match=f"need vault .*{says}"):
            resources.remove_resource(store, "vault", project_id=project.id, host_level=True)


@pytest.mark.parametrize("ended", ["done", "cancelled"])
def test_a_finished_or_cancelled_task_holds_no_resource(
    database: str, tmp_path: Path, ended: str
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, _ = _secure_project(store, tmp_path)
        _staging(store, project)
        # The project no longer has the workflow, and the task ends short of the step.
        _started(store, project, test='needs = ["staging", "vault"]')
        with pytest.raises(MutationError, match="task KA-1"):
            resources.remove_resource(store, "staging", host_level=True)
        _at(store, "first", status=ended)
        resources.use_server_resource(store, "staging", project.id, use=False)
        resources.remove_resource(store, "staging", host_level=True)
        resources.remove_resource(store, "vault", project_id=project.id, host_level=True)


def test_a_step_behind_a_started_task_holds_no_resource_unless_a_route_leads_back(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, _ = _secure_project(store, tmp_path)
        _started(store, project, first='needs = ["vault"]', more=_BACK_TO_FIRST, step="test")
        with pytest.raises(MutationError, match="task KA-1 at step 'first'"):
            resources.remove_resource(store, "vault", project_id=project.id, host_level=True)
        # Past the merge nothing leads back.
        _at(store, "done")
        resources.remove_resource(store, "vault", project_id=project.id, host_level=True)


def test_a_blocked_tasks_steps_ahead_are_those_an_unblock_leads_to(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, _ = _secure_project(store, tmp_path)
        _started(store, project, first='needs = ["vault"]')

        def remove() -> None:
            resources.remove_resource(store, "vault", project_id=project.id, host_level=True)

        # The first two start the workflow over, whatever step the task shows; the third goes on at the step.
        for block in (Block(kind="agent_blocker", step="test"), None, resuming("step_lost", "first")):
            _at(store, "test", status="blocked", block=block)
            with pytest.raises(MutationError, match="task KA-1 at step 'first'"):
                remove()
        # Each of these goes on after the step that needs it.
        for block in (
            resuming("step_lost", "test"),
            Block(kind="step_cap", step="test"),
            Block(kind="route_unreadable", step="first"),
        ):
            _at(store, None, status="blocked", block=block)
            remove()
            resources.add_resource(store, "vault", holders=1, project_id=project.id, host_level=True)


def test_a_resource_a_started_tasks_label_adds_to_a_step_ahead_names_the_task(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, change = _secure_project(store, tmp_path)
        change({"label_needs": {"security": {"test": ["vault"]}}})
        _started(store, project)

        def refusal() -> str:
            with pytest.raises(MutationError, match="need vault") as refused:
                resources.remove_resource(store, "vault", project_id=project.id, host_level=True)
            return str(refused.value)

        assert "KA-1" not in refusal()  # It does not carry the label.
        task = store.get_task("tA")
        task.labels = ["security"]
        store.save_task(task)
        assert "task KA-1 at step 'test' (its label 'security') of the workflow it started with" in refusal()
        _at(store, "done")
        assert "KA-1" not in refusal()


def test_the_last_workers_resource_a_started_task_needs_is_not_taken_away(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        project, change = _secure_project(store, tmp_path)
        for name in ("box", "other"):
            assert main(["worker", "add", name, "--resource", "screen=1", "--db", database]) == 0
        change({"tests_run_on": "worker"})
        _started(store, project, test='needs = ["screen"]')
        # The other worker's does as well.
        resources.set_worker_resources(store, "box", drop=["screen"], host_level=True)
        with pytest.raises(MutationError, match="need screen .*task KA-1 at step 'test'"):
            resources.set_worker_resources(store, "other", drop=["screen"], host_level=True)
        _at(store, "merge")
        resources.set_worker_resources(store, "other", drop=["screen"], host_level=True)


# --- Held for the step, and given back ---------------------------------------


def test_two_projects_steps_take_one_server_resource_in_turn_in_the_order_they_asked(
    database: str, tmp_path: Path, capsys
) -> None:
    started, go = tmp_path / "started", tmp_path / "go"
    holding = f"touch {started}; while [ ! -f {go} ]; do sleep 0.05; done; {_WORK}"
    with ForemanStore(database) as store:
        store.initialize()
        a = _seed(store, tmp_path, "A", test_command=holding)
        b = _seed(store, tmp_path, "B")
        c = _seed(store, tmp_path, "C")
        _staging(store, a, b, c)

    # Project A's engine takes staging and holds it while its tests run.
    store_a, engine_a = _engine(database)
    thread = threading.Thread(target=engine_a.run_project, args=(a.id,), daemon=True)
    thread.start()
    try:
        _wait_for(started)
        store_b, engine_b = _engine(database)
        store_c, engine_c = _engine(database)

        # B asks first, then C: both wait, keeping their task at the step.
        first_b = engine_b.run_project(b.id)
        first_c = engine_c.run_project(c.id)
        for result, store, task_id in ((first_b, store_b, "tB"), (first_c, store_c, "tC")):
            assert result.stop_reason == "waiting", result
            task = store.get_task(task_id)
            assert (task.status, task.workflow_current_step) == ("in_progress", "test")
            assert task.step_visit_counts.get("test", 0) == 0
            assert len(_events(store, task_id, RESOURCE_WAIT_EVENT)) == 1
        assert "staging is held by a task of another project" in first_b.detail

        # foreman board and foreman task show say what it waits for, and who holds it.
        assert main(["board", b.id, "--db", database]) == 0
        board = capsys.readouterr().out
        assert "waits_for_resources=staging (held by a task of another project)" in board
        assert main(["task", "show", "tB", "--db", database]) == 0
        assert "Waits for resources (step test" in capsys.readouterr().out
        # Project A's own reading names its holder.
        assert store_b.list_leases(resource_type=RESOURCE_LEASE_TYPE, status="active")[0].task_id == "tA"
    finally:
        go.touch()
        thread.join(timeout=60)
    assert store_a.get_task("tA").status == "done"
    assert store_a.list_leases(resource_type=RESOURCE_LEASE_TYPE, status="active") == []

    # C's pass comes first now, but B asked first: C still waits, B goes on.
    again_c = engine_c.run_project(c.id)
    assert again_c.stop_reason == "waiting", again_c
    assert "asked for first by 1 step" in again_c.detail
    assert engine_b.run_project(b.id).stop_reason != "waiting"
    assert store_b.get_task("tB").status == "done"
    assert engine_c.run_project(c.id).stop_reason != "waiting"
    assert store_c.get_task("tC").status == "done"

    # The time each waited, for each resource, is on the task.
    for store, task_id in ((store_b, "tB"), (store_c, "tC")):
        waited = _events(store, task_id, RESOURCE_WAITED_EVENT)
        assert len(waited) == 1
        [item] = waited[0].payload["waited"]
        assert item["name"] == "staging" and item["seconds"] > 0
        assert resource_waits(store, project_id=store.get_task(task_id).project_id) == {}
    # (Each project's merge step holds its own project's merge, too.)
    staging = store_a.find_resource("staging").id
    order = [
        lease.task_id
        for lease in store_a.list_leases(resource_type=RESOURCE_LEASE_TYPE)
        if lease.resource_id == staging
    ]
    assert order == ["tA", "tB", "tC"]
    for engine, opened in ((engine_a, store_a), (engine_b, store_b), (engine_c, store_c)):
        engine.close()
        opened.close()


_HOLDER = """
import sys, time
from foreman.store import ForemanStore
database, resource_id = sys.argv[1], sys.argv[2]
store = ForemanStore(database)
store.take_resources(
    project_id="pA", task_id="tA", step="test", holder_id="killed-engine", lease_token="k",
    needs=["staging"], plans=[[resource_id]], lease_seconds=3.0,
)
print("held", flush=True)
time.sleep(600)
"""


def test_a_killed_holders_lease_lapses_and_the_other_goes_on(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        a = _seed(store, tmp_path, "A")
        b = _seed(store, tmp_path, "B")
        _staging(store, a, b)
        staging = store.find_resource("staging")

    script = tmp_path / "holder.py"
    script.write_text(_HOLDER, encoding="utf-8")
    holder = subprocess.Popen(
        [sys.executable, str(script), database, staging.id],
        stdout=subprocess.PIPE,
        text=True,
        cwd=str(Path(__file__).resolve().parent.parent),
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)},
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=10)

        store_b, engine_b = _engine(database)
        # Killed, it renews nothing; until its time passes it still holds staging.
        assert engine_b.run_project(b.id).stop_reason == "waiting"
        assert store_b.get_task("tB").status == "in_progress"
        time.sleep(3.5)
        engine_b.run_project(b.id)
        assert store_b.get_task("tB").status == "done"
        [lapsed] = [
            lease
            for lease in store_b.list_leases(resource_type=RESOURCE_LEASE_TYPE)
            if lease.holder_id == "killed-engine"
        ]
        assert lapsed.status == "expired"
        engine_b.close()
        store_b.close()
    finally:
        if holder.poll() is None:
            holder.kill()


def test_a_step_gives_back_its_resources_when_it_fails(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        a = _seed(store, tmp_path, "A", test_command="false")
        _staging(store, a)
        engine = ForemanOrchestrator(store, workflows={"development": _workflow()})
        engine.run_project(a.id)
        assert store.get_task("tA").status == "blocked"
        assert store.list_leases(resource_type=RESOURCE_LEASE_TYPE, status="active") == []
        [lease] = store.list_leases(resource_type=RESOURCE_LEASE_TYPE)
        assert (lease.status, lease.task_id) == ("released", "tA")
        assert lease.run_id is not None


def test_a_resource_of_several_holders_lets_that_many_hold_it(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        a = _seed(store, tmp_path, "A")
        _staging(store, a, holders=2)
        staging = store.find_resource("staging").id
        taken = [
            store.take_resources(
                project_id=a.id, task_id=f"t{n}", step="test", holder_id="h", lease_token=f"k{n}",
                needs=["staging"], plans=[[staging]],
            )  # fmt: skip
            for n in range(3)
        ]
        assert [take.ready for take in taken] == [True, True, False]
        assert store.release_resource_leases(task_id="t0", holder_id="h", lease_token="k0") == 1
        assert store.take_resources(
            project_id=a.id, task_id="t2", step="test", holder_id="h", lease_token="k2",
            needs=["staging"], plans=[[staging]],
        ).ready  # fmt: skip


def test_a_command_step_with_a_workers_resource_runs_where_the_projects_steps_run(
    database: str, tmp_path: Path
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        a = _seed(store, tmp_path, "A")
        assert main(["worker", "add", "box", "--resource", "screen=1", "--db", database]) == 0
        text = (
            _WORKFLOW.format(id="development", needs="")
            .replace(
                '[[steps]]\nid = "merge"',
                '[[steps]]\nid = "check"\nrole = "_builtin:command"\ncommand = "true"\n'
                'needs = ["screen"]\n\n[[steps]]\nid = "merge"',
            )
            .replace(
                'from = "test"\ntrigger = "completion:success"\nto = "merge"',
                'from = "test"\ntrigger = "completion:success"\nto = "check"\n\n[[transitions]]\n'
                'from = "check"\ntrigger = "completion:success"\nto = "merge"',
            )
        )
        workflow = load_workflow_text(text, "the workflow")
        assert workflow.get_step("check").needs == ("screen",)
        settings = ProjectSettings.from_raw(store.get_project(a.id).settings)

        # Its steps run on the server: no worker can run the command. Where the
        # tests run (tests_run_on) says nothing about it.
        [error] = workflow_need_errors(store, store.get_project(a.id), workflow, settings)
        assert "steps_run_on" in error and "tests_run_on" not in error
        mutations = Mutations(store, via="tests")
        mutations.change_project(
            store.get_project(a.id), settings={"tests_run_on": "worker"}, host_level=True
        )
        project = store.get_project(a.id)
        [error] = workflow_need_errors(
            store, project, workflow, ProjectSettings.from_raw(project.settings)
        )
        assert "steps_run_on" in error
        mutations.change_project(project, settings={"steps_run_on": "worker"}, host_level=True)
        project = store.get_project(a.id)
        settings = ProjectSettings.from_raw(project.settings)
        assert workflow_need_errors(store, project, workflow, settings) == []

        planned = plans_for_step(store, project, store.get_task("tA"), workflow.get_step("check"), settings)
        [plan] = planned.plans
        box = store.get_worker_by_name("box")
        assert [planned.resources[i].worker_id for i in plan] == [box.id]


def test_a_workers_resource_picks_the_worker_that_runs_the_step(database: str, tmp_path: Path) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        a = _seed(store, tmp_path, "A")
        assert main(["worker", "add", "box", "--resource", "screen=1", "--db", database]) == 0
        assert main(["worker", "add", "other", "--db", database]) == 0
        workflow = _workflow('needs = ["screen"]')
        mutations = Mutations(store, via="tests")
        # Its tests run on the server: no worker can run the step.
        settings = ProjectSettings.from_raw(store.get_project(a.id).settings)

        [error] = workflow_need_errors(store, store.get_project(a.id), workflow, settings)
        assert "tests_run_on" in error
        mutations.change_project(
            store.get_project(a.id), settings={"tests_run_on": "worker"}, host_level=True
        )
        project = store.get_project(a.id)
        settings = ProjectSettings.from_raw(project.settings)
        assert workflow_need_errors(store, project, workflow, settings) == []

        task = store.get_task("tA")
        planned = plans_for_step(store, project, task, workflow.get_step("test"), settings)
        [plan] = planned.plans
        box = store.get_worker_by_name("box")
        assert [planned.resources[i].worker_id for i in plan] == [box.id]
        assert store.take_resources(
            project_id=a.id, task_id="tA", step="test", holder_id="h", lease_token="k",
            needs=planned.needs, plans=planned.plans,
        ).ready  # fmt: skip
        # Only that worker may run the step: a step sent to a worker is pinned to it.
        assert store.worker_held_by_task("tA") == box.id
        store.release_resource_leases(task_id="tA", holder_id="h", lease_token="k")
        assert store.worker_held_by_task("tA") is None
