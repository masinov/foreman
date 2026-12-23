"""A workflow that cannot finish a task is refused, or warned about, when it is saved (FOR-371).

FOR-F310: a merge that requires an approval no gate gives. FOR-F335: going
back to a version without the step ``label_needs`` names. FOR-F257: a test
step with no route for a conflict, which is only warned about.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from foreman.cli import main
from foreman.data import WORKFLOWS_DIR
from foreman.definitions.layers import (
    DefinitionError,
    project_definitions,
    remove_definition,
    save_workflow,
    workspace_definitions,
)
from foreman.definitions.task_workflow import TaskWorkflowError, pin_task_workflow
from foreman.definitions.usable import project_unusable
from foreman.definitions.workflows import WorkflowLoadError, load_workflow, load_workflows, workflow_text
from foreman.engine.builtins.completion import merge_refusals
from foreman.store import ForemanStore

from sign_in_support import signed_in_dashboard_app
from test_merge_rests_on_tests import _branch, _development, _keep, _load, _pin, _record
from test_step_resources import _secure_project
from test_task_responsible import _as, _team

APPROVED = '["tests_passed", "merge_approved"]'
GATE_TO_MERGE = '[[transitions]]\nfrom = "merge_approval"\ntrigger = "completion:approve"\nto = "merge"\n'
CONFLICT = '[[transitions]]\nfrom = "test"\ntrigger = "completion:conflict"\nto = "develop"\ncarry_output = true\n'


def _agent_after_the_gate(workflow_id: str = "late", requires: str = APPROVED) -> str:
    """merge_approval -> a reviewer -> merge: the finding's workflow."""

    text = _development(workflow_id, requires)
    assert GATE_TO_MERGE in text
    routes = GATE_TO_MERGE.replace('"merge"\n', '"between"\n') + "".join(
        f'\n[[transitions]]\nfrom = "between"\ntrigger = "completion:{outcome}"\nto = "{to}"\n'
        for outcome, to in (("approve", "merge"), ("deny", "develop"), ("steer", "develop"))
    )
    step = '[[steps]]\nid = "between"\nrole = "code_reviewer"\n\n'
    return text.replace(GATE_TO_MERGE, routes).replace("[[transitions]]", step + "[[transitions]]", 1)


def _no_gate(workflow_id: str = "gateless", requires: str = APPROVED) -> str:
    """develop -> test -> review -> merge, with no gate at all."""

    head, *tables = _development(workflow_id, requires).split("[[")
    kept = [t for t in tables if 'id = "merge_approval"' not in t and 'from = "merge_approval"' not in t]
    return "[[".join([head, *kept]).replace('to = "merge_approval"', 'to = "merge"')


def _no_conflict_route(workflow_id: str = "plain") -> str:
    text = _development(workflow_id, '["tests_passed", "code_review"]')
    assert CONFLICT in text
    return text.replace(CONFLICT, "")


# --- FOR-F310: an approval no gate gives -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "says"),
    [
        (_no_gate(), r"is missing between 'review' and 'merge'"),
        (
            _agent_after_the_gate(),
            r"is missing between 'between' and 'merge'.*An approval at 'merge_approval' is not the merge's",
        ),
        (
            _development("high", '["tests_passed", "merge_approved:engine_ran"]'),
            r"names 'merge_approved:engine_ran', and a human gate's approval is 'person_said' at most",
        ),
    ],
    ids=["no gate", "an agent after the gate", "a level no gate gives"],
)
def test_a_merge_needing_an_approval_no_gate_gives_is_refused(
    store: ForemanStore, tmp_path: Path, text: str, says: str
) -> None:
    project, *_ = _team(store)
    with pytest.raises(WorkflowLoadError, match=says):
        _load(text)
    path = tmp_path / "w.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(WorkflowLoadError, match=says):
        load_workflow(path)
    for scope in (project.id, None):
        with pytest.raises(DefinitionError, match=says):
            save_workflow(store, scope, text, changed_by="olga")
        assert not store.current_definitions(scope)


def test_the_same_shapes_are_sound_when_the_merge_asks_for_no_approval_or_a_gate_gives_it(
    store: ForemanStore,
) -> None:
    project, *_ = _team(store)
    plain = '["tests_passed", "code_review"]'
    for text in (_no_gate(requires=plain), _agent_after_the_gate(requires=plain), _development("gated", APPROVED)):
        assert save_workflow(store, project.id, text, changed_by="olga").merge_requires_errors() == []


def test_a_stored_one_still_loads_and_starts_no_task(store: ForemanStore) -> None:
    project, olga, *_ = _team(store)
    _keep(store, project, "gateless", _no_gate())
    assert "gateless" in project_definitions(store, project.id).workflows
    assert project_unusable(store, project) == ()

    project.workflow_id = "gateless"
    store.save_project(project)
    (found,) = project_unusable(store, project)
    assert "is missing between 'review' and 'merge'" in found.reason
    sprint = _as(store, olga).create_sprint(project, title="S1")
    task = store.get_task(_as(store, olga).add_task(sprint, title="Work").id)
    with pytest.raises(TaskWorkflowError, match="no gate gives that approval"):
        pin_task_workflow(store, task)


def test_a_task_pinned_to_one_is_told_that_no_gate_approves(store: ForemanStore, tmp_path: Path) -> None:
    _, project, _, task, head = _branch(store, tmp_path)
    _record(store, task, head)
    _pin(store, task, _no_gate())
    ((name, reason),) = merge_refusals(store, project, task)
    assert name == "merge_approved"
    assert "No gate of the task's workflow gives the merge's approval" in reason


# --- FOR-F335: going back takes the step away ------------------------------------------------


def _special(workflow_id: str = "development") -> str:
    return _development(workflow_id, '["tests_passed", "code_review"]').replace('"review"', '"special"')


@pytest.mark.parametrize("workspace", [False, True], ids=["the project's", "the workspace's"])
def test_going_back_to_a_version_without_the_step_label_needs_names_is_refused_as_saving_it_is(
    store: ForemanStore, tmp_path: Path, capsys, workspace: bool
) -> None:
    project, change = _secure_project(store, tmp_path)
    scope = None if workspace else project.id
    save_workflow(store, scope, _special(), changed_by="olga")
    change({"label_needs": {"security": {"special": ["vault"]}}})
    shipped = (WORKFLOWS_DIR / "development.toml").read_text(encoding="utf-8")

    with pytest.raises(DefinitionError) as saving:
        save_workflow(store, scope, shipped, changed_by="olga")
    with pytest.raises(DefinitionError) as removing:
        remove_definition(store, scope, "workflow", "development", changed_by="olga")
    assert str(removing.value) == str(saving.value)
    assert "label_needs['security'] names step 'special', which no workflow" in str(removing.value)
    assert project_definitions(store, project.id).workflows["development"].get_step("special")

    where = ["--workspace"] if workspace else [project.id]
    assert main(["workflow", "reset", *where, "development", "--db", str(store.location)]) == 1
    assert "names step 'special'" in capsys.readouterr().err

    change({"label_needs": {}})
    assert remove_definition(store, scope, "workflow", "development", changed_by="olga")


def test_going_back_is_allowed_when_the_version_below_has_the_step(store: ForemanStore, tmp_path: Path) -> None:
    project, change = _secure_project(store, tmp_path)
    save_workflow(store, None, _special(), changed_by="olga")
    save_workflow(store, project.id, _special(), changed_by="olga")
    change({"label_needs": {"security": {"special": ["vault"]}}})
    # The project's own replaces the workspace's: neither removal takes the step away while the other stands.
    assert remove_definition(store, project.id, "workflow", "development", changed_by="olga")
    save_workflow(store, project.id, _special(), changed_by="olga")
    assert remove_definition(store, None, "workflow", "development", changed_by="olga")


# --- FOR-F257: a warning, not a refusal ------------------------------------------------------


def test_a_test_step_without_a_conflict_route_is_warned_about() -> None:
    (warning,) = _load(_no_conflict_route()).warnings()
    assert warning.startswith("Step 'test' (_builtin:run_tests) has no route for a conflict")
    # A test step a merge does not follow never meets one that matters.
    after = _development("after", '["tests_passed", "code_review"]')
    success = 'from = "merge"\ntrigger = "completion:success"\nto = "done"'
    assert success in after
    after = after.replace(success, success.replace('"done"', '"check"')).replace(
        "[[transitions]]", '[[steps]]\nid = "check"\nrole = "_builtin:run_tests"\n\n[[transitions]]', 1
    ) + "".join(
        f'\n[[transitions]]\nfrom = "check"\ntrigger = "completion:{end}"\nto = "done"\n'
        for end in ("success", "failure")
    )
    assert _load(after).warnings() == []


@pytest.mark.parametrize("workspace", [False, True], ids=["the project's", "the workspace's"])
def test_the_command_line_and_the_api_give_the_warning_and_save(
    store: ForemanStore, tmp_path: Path, capsys, workspace: bool
) -> None:
    project, *_ = _team(store)
    path = tmp_path / "plain.toml"
    path.write_text(_no_conflict_route(), encoding="utf-8")
    where = ["--workspace"] if workspace else [project.id]
    db = ["--db", str(store.location)]
    assert main(["workflow", "set", *where, "--file", str(path), *db]) == 0
    said = capsys.readouterr()
    assert "Saved workflow plain" in said.out
    assert "Warning: Step 'test' (_builtin:run_tests) has no route for a conflict" in said.err
    assert main(["workflow", "show", *where, "plain", *db]) == 0
    said = capsys.readouterr()
    assert "Warning" not in said.out and "Warning: Step 'test'" in said.err
    assert main(["workflow", "show", *where, "development", *db]) == 0
    assert capsys.readouterr().err == ""

    app = signed_in_dashboard_app(str(store.location))
    base = "/api/v1" if workspace else f"/api/v1/projects/{project.id}"

    async def save() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await client.put(f"{base}/workflows/plain", json={"text": _no_conflict_route()})

    answer = asyncio.run(save())
    assert answer.status_code == 200, answer.text
    warnings = {item["id"]: item["warnings"] for item in answer.json()["workflows"]}
    assert len(warnings.pop("plain")) == 1
    assert not any(warnings.values())
    assert answer.json()["blank"]["workflow"]["warnings"] == []


# --- What was sound stays so -----------------------------------------------------------------


def test_every_shipped_workflow_and_a_copy_of_each_loads_without_a_warning(store: ForemanStore) -> None:
    project, *_ = _team(store)
    shipped = load_workflows()
    for workflow_id, workflow in shipped.items():
        assert workflow.merge_requires_errors() == [] and workflow.warnings() == [], workflow_id
        text = workflow_text(workflow)
        for scope in (None, project.id):
            assert workflow_text(save_workflow(store, scope, text, changed_by="olga")) == text
    assert set(project_definitions(store, project.id).workflows) == set(shipped)
    assert project_unusable(store, project) == ()
    for workflow_id in shipped:
        assert remove_definition(store, project.id, "workflow", workflow_id, changed_by="olga")
        assert remove_definition(store, None, "workflow", workflow_id, changed_by="olga")
    assert set(workspace_definitions(store).workflows) == set(shipped)
