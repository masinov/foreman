"""A task names its workflow, or the project's rules choose it by type and labels (ADR-0053 decision 1).

When a task's instance is created its workflow is the one it names, else the
first of the project's ``workflow_rules`` that matches its type and labels,
else the project's; the instance records which chose, and for a rule its
position and its text. A name is refused once the task has started; a rule
is checked when it is saved.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from foreman.cli import main
from foreman.definitions.layers import DefinitionError, project_definitions, remove_definition, save_workflow
from foreman.definitions.task_workflow import describe_task_workflow, pin_task_workflow, task_workflow
from foreman.definitions.workflows import workflow_text
from foreman.domain.models import Task
from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.domain.workflow_rules import (
    WorkflowRule,
    choose_workflow,
    parse_workflow_rules,
)
from foreman.engine.builtins.base import BuiltinResult
from foreman.engine.builtins.completion import CompletionGuard
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.results import AgentExecutionResult
from foreman.mutations import Mutations
from foreman.mutations.projects import SettingError
from foreman.repo.git import run_git
from foreman.store import ForemanStore

from resume_support import make_store_project, now_text
from sign_in_support import signed_in_dashboard_app

SECURE = "development_secure"
LABELS = {"security": "Touches sign-in or secrets", "ui": "Changes the dashboard"}


def _project(tmp_path: Path, database: str, **settings):
    return make_store_project(tmp_path, database, settings={"labels": dict(LABELS), **settings})


def _task(sprint, project, task_id: str, **fields) -> Task:
    fields.setdefault("task_type", "feature")
    return Task(
        id=task_id,
        sprint_id=sprint.id,
        project_id=project.id,
        title=task_id,
        acceptance_criteria="- Works",
        created_at=now_text(),
        **fields,
    )


def _set_rules(store, project, rules) -> None:
    Mutations(store, via="cli").change_project(
        project, host_level=True, settings={"workflow_rules": rules}
    )


# ── the rule and the choice, alone ───────────────────────────────────────────


def test_a_rule_matches_by_type_by_labels_and_by_both() -> None:
    by_type = WorkflowRule(workflow="a", types=("chore", "fix"))
    by_labels = WorkflowRule(workflow="b", labels=("security", "ui"))
    by_both = WorkflowRule(workflow="c", types=("feature",), labels=("security",))

    assert by_type.matches("fix", []) and not by_type.matches("feature", ["security"])
    # Every label of the rule, not one of them.
    assert by_labels.matches("docs", ["ui", "security", "other"])
    assert not by_labels.matches("docs", ["security"])
    assert by_both.matches("feature", ["security"])
    assert not by_both.matches("fix", ["security"]) and not by_both.matches("feature", [])


def test_the_task_s_name_then_the_first_matching_rule_then_the_project_s() -> None:
    rules = parse_workflow_rules(
        [
            {"types": ["fix"], "workflow": "quick"},
            {"labels": ["security"], "workflow": SECURE},
            {"types": ["fix"], "labels": ["security"], "workflow": "never"},
        ]
    )

    def choose(named=None, task_type="feature", labels=()):
        return choose_workflow(
            named=named, task_type=task_type, labels=labels, rules=rules,
            project_workflow_id="development",
        )

    assert choose(named="mine", task_type="fix").chosen_by == "task"
    assert choose(named="mine", task_type="fix").workflow_id == "mine"
    # A fix carrying the label: the first rule that matches chooses, not the third.
    first = choose(task_type="fix", labels=["security"])
    assert (first.workflow_id, first.chosen_by, first.rule_position) == ("quick", "rule", 1)
    assert first.rule_text == '{"types": ["fix"], "workflow": "quick"}'
    second = choose(labels=["security"])
    assert (second.workflow_id, second.rule_position) == (SECURE, 2)
    assert second.rule_text == '{"labels": ["security"], "workflow": "development_secure"}'
    project = choose(labels=["ui"])
    assert (project.workflow_id, project.chosen_by, project.rule_position) == ("development", "project", None)
    # No rules: the project's, as before.
    assert choose_workflow(
        named=None, task_type="fix", labels=["security"], rules=(), project_workflow_id="development"
    ).chosen_by == "project"


@pytest.mark.parametrize(
    "rules, says",
    [
        ({"labels": ["security"], "workflow": SECURE}, "must be a list of rules"),
        ([{"workflow": SECURE}], "neither types nor labels"),
        ([{"types": [], "workflow": SECURE}], "at least one name"),
        ([{"types": ["epic"], "workflow": SECURE}], "'epic' is not a task type"),
        ([{"labels": ["Not A Name"], "workflow": SECURE}], "is not a name"),
        ([{"labels": ["security"]}], "must name a workflow"),
        ([{"labels": ["security"], "workflow": SECURE, "paths": ["a/**"]}], "unknown keys 'paths'"),
        (["security"], "must be an object"),
    ],
)
def test_a_rule_s_shape_is_checked(rules, says: str) -> None:
    with pytest.raises(SettingsError, match=says):
        ProjectSettings.from_raw({"workflow_rules": rules})


# ── the setting, saved ───────────────────────────────────────────────────────


def test_workflow_rules_are_checked_against_the_project_when_saved(tmp_path: Path, database: str) -> None:
    store, project, _, _ = _project(tmp_path, database)
    try:
        with pytest.raises(SettingError, match="neither types nor labels") as refused:
            _set_rules(store, project, [{"workflow": SECURE}])
        assert refused.value.field == "workflow_rules"
        with pytest.raises(SettingError, match="workflow 'nope', which does not exist"):
            _set_rules(store, project, [{"labels": ["security"], "workflow": "nope"}])
        with pytest.raises(SettingError, match="label 'backend', which project proj does not name"):
            _set_rules(store, project, [{"labels": ["backend"], "workflow": SECURE}])

        # A workflow the project cannot run: its route reads a label the project does not name.
        routed = project_definitions(store, project.id).workflows["development"]
        text = workflow_text(dataclasses.replace(routed, id="routed")).replace(
            'trigger = "completion:approve"\nto = "merge_approval"',
            'trigger = "completion:approve"\nto = "merge"\nwhen = ["label:ui"]\n\n'
            '[[transitions]]\nfrom = "review"\ntrigger = "completion:approve"\nto = "merge_approval"',
            1,
        )
        save_workflow(store, project.id, text, changed_by="alice")
        project = store.get_project(project.id)
        project.settings = {"labels": {"security": LABELS["security"]}}
        store.save_project(project)
        with pytest.raises(SettingError, match="cannot use"):
            _set_rules(store, project, [{"types": ["fix"], "workflow": "routed"}])

        rules = [
            {"types": ["fix", "chore"], "workflow": "development"},
            {"labels": ["security"], "workflow": SECURE},
        ]
        _set_rules(store, project, rules)
        saved = store.get_project(project.id)
        assert saved.settings["workflow_rules"] == rules
        # Taking away a label a rule names is refused, as for a route.
        with pytest.raises(SettingError, match="label 'security'"):
            Mutations(store, via="cli").change_project(saved, host_level=True, settings={"labels": {}})
        # And so is removing a workflow a rule names.
        own = workflow_text(
            dataclasses.replace(project_definitions(store, project.id).workflows[SECURE], id="mine")
        )
        save_workflow(store, project.id, own, changed_by="alice")
        _set_rules(store, saved, [{"labels": ["security"], "workflow": "mine"}])
        with pytest.raises(DefinitionError, match=r"\(workflow rule 1\)\. Change its workflow_rules first"):
            remove_definition(store, project.id, "workflow", "mine", changed_by="alice")
    finally:
        store.close()


def test_foreman_config_sets_and_shows_the_rules(tmp_path: Path, database: str, capsys) -> None:
    store, project, _, _ = _project(tmp_path, database)
    database = str(store.location)
    store.close()

    rules = '[{"labels": ["security"], "workflow": "development_secure"}, {"types": ["docs"], "labels": ["ui"], "workflow": "development"}]'
    assert main(["config", "proj", "--set", f"workflow_rules={rules}", "--db", database]) == 0
    out = capsys.readouterr().out
    assert "Workflow rules (the first that matches a task without its own workflow chooses):" in out
    assert "1. labels=security -> development_secure" in out
    assert "2. types=docs labels=ui -> development" in out
    assert "Otherwise: development" in out

    assert main(["config", "proj", "--set", 'workflow_rules=[{"workflow": "development"}]', "--db", database]) == 1
    assert "Invalid setting workflow_rules: workflow_rules rule 1 has neither types nor labels" in capsys.readouterr().err

    assert main(["config", "proj", "--set", "workflow_rules=[]", "--db", database]) == 0
    assert "Workflow rules: none (a task without its own workflow gets development)" in capsys.readouterr().out


# ── a task names its workflow ────────────────────────────────────────────────


def test_a_task_names_its_workflow_from_the_command_line(tmp_path: Path, database: str, capsys) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    database = str(store.location)
    store.close()

    capsys.readouterr()
    assert main(["backlog", "add", "proj", "--title", "Sign-in", "--workflow", SECURE, "--accept", "--db", database]) == 0
    out = capsys.readouterr().out
    assert f"Workflow: {SECURE} (named by the task)" in out
    assert main(["backlog", "add", "proj", "--title", "Odd", "--workflow", "nope", "--db", database]) == 1
    assert "There is no workflow 'nope' for project proj" in capsys.readouterr().err

    assert main(["backlog", "list", "proj", "--json", "--db", database]) == 0
    key = json.loads(capsys.readouterr().out)["tasks"][0]["task_key"]
    assert main(["task", "show", key, "--json", "--db", database]) == 0
    shown = json.loads(capsys.readouterr().out)["task"]["workflow"]
    assert (shown["workflow_id"], shown["named_workflow"], shown["chosen_by"], shown["pinned"]) == (
        SECURE, SECURE, "task", False
    )

    assert main(["task", "edit", key, "--no-workflow", "--db", database]) == 0
    assert f"Workflow: {SECURE} -> none named" in capsys.readouterr().out
    assert main(["task", "edit", key, "--workflow", "nope", "--db", database]) == 1
    assert "There is no workflow 'nope'" in capsys.readouterr().err
    assert main(["task", "edit", key, "--workflow", SECURE, "--no-workflow", "--db", database]) == 1
    capsys.readouterr()
    assert main(["task", "edit", key, "--workflow", SECURE, "--db", database]) == 0
    assert f"Workflow: none named -> {SECURE}" in capsys.readouterr().out

    # Once it has started, the name is refused: its workflow was chosen.
    with ForemanStore(database) as again:
        task = again.find_tasks_by_key(key, project_id="proj")[0]
        pin_task_workflow(again, task)
    assert main(["task", "edit", key, "--workflow", "development", "--db", database]) == 1
    err = capsys.readouterr().err
    assert "has started" in err and f"It runs through '{SECURE}' (named by the task)" in err
    assert main(["task", "edit", key, "--no-workflow", "--db", database]) == 1
    assert main(["task", "show", key, "--db", database]) == 0
    assert f"Workflow: {SECURE} (digest " in capsys.readouterr().out


def test_a_task_names_its_workflow_through_the_api(tmp_path: Path, database: str) -> None:
    store, project, _, _ = _project(tmp_path, database)
    database = str(store.location)
    store.close()
    app = signed_in_dashboard_app(database)

    def request(method: str, path: str, **kwargs) -> httpx.Response:
        async def call():
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(call())

    filed = request("POST", "/api/v1/projects/proj/backlog", json={"title": "Keys", "workflow": SECURE})
    assert filed.status_code == 201, filed.text
    body = filed.json()
    task_id = body["id"]
    assert body["workflow"]["named_workflow"] == SECURE
    assert body["workflow"]["chosen_by"] == "task"

    refused = request("POST", "/api/v1/projects/proj/backlog", json={"title": "X", "workflow": "nope"})
    assert refused.status_code == 400 and "There is no workflow 'nope'" in refused.text

    cleared = request("PATCH", f"/api/v1/tasks/{task_id}", json={"workflow": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["workflow"]["named_workflow"] is None
    assert cleared.json()["workflow"]["chosen_by"] == "project"
    bad = request("PATCH", f"/api/v1/tasks/{task_id}", json={"workflow": "nope"})
    assert bad.status_code == 400

    named = request("PATCH", f"/api/v1/tasks/{task_id}", json={"workflow": SECURE})
    assert named.status_code == 200 and named.json()["workflow"]["workflow_id"] == SECURE
    with ForemanStore(database) as again:
        pin_task_workflow(again, again.get_task(task_id))
    late = request("PATCH", f"/api/v1/tasks/{task_id}", json={"workflow": "development"})
    assert late.status_code == 400 and "has started" in late.text


def test_a_workflow_a_waiting_task_names_is_not_removed(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        own = workflow_text(
            dataclasses.replace(project_definitions(store, project.id).workflows[SECURE], id="mine")
        )
        save_workflow(store, project.id, own, changed_by="alice")
        filed = Mutations(store, via="cli").file_task(project, title="Mine", workflow="mine").task
        with pytest.raises(DefinitionError, match=rf"task {filed.task_key}\)"):
            remove_definition(store, project.id, "workflow", "mine", changed_by="alice")
        # Once it has started it has its own copy: the definition may go.
        pin_task_workflow(store, store.get_task(filed.id))
        remove_definition(store, project.id, "workflow", "mine", changed_by="alice")
        assert task_workflow(store, store.get_task(filed.id)).id == "mine"
    finally:
        store.close()


# ── the instance records what chose ──────────────────────────────────────────


def test_the_instance_records_what_chose_its_workflow(tmp_path: Path, database: str, capsys) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        _set_rules(
            store, project,
            [
                {"types": ["fix"], "workflow": "development"},
                {"types": ["feature"], "labels": ["security"], "workflow": SECURE},
            ],
        )
        project = store.get_project(project.id)
        named = _task(sprint, project, "task-named", named_workflow=SECURE, task_type="fix")
        by_rule = _task(sprint, project, "task-rule", labels=["security"])
        by_project = _task(sprint, project, "task-project", task_type="docs", labels=["security"])
        for task in (named, by_rule, by_project):
            store.save_task(task)

        # Before it starts, what would choose now is shown.
        shown = describe_task_workflow(store, by_rule).as_dict()
        assert (shown["pinned"], shown["chosen_by"], shown["rule_position"]) == (False, "rule", 2)

        assert pin_task_workflow(store, named).id == SECURE
        assert pin_task_workflow(store, by_rule).id == SECURE
        assert pin_task_workflow(store, by_project).id == "development"
        instance = store.workflow_instance("task", named.id)
        assert (instance.chosen_by, instance.rule_position, instance.rule_text) == ("task", None, None)
        instance = store.workflow_instance("task", by_rule.id)
        assert (instance.chosen_by, instance.rule_position) == ("rule", 2)
        assert instance.rule_text == '{"types": ["feature"], "labels": ["security"], "workflow": "development_secure"}'
        instance = store.workflow_instance("task", by_project.id)
        assert (instance.chosen_by, instance.rule_position) == ("project", None)

        # The rule as it was is kept: changing the rules changes no started task.
        recorded = store.workflow_instance("task", by_rule.id).rule_text
        _set_rules(store, store.get_project(project.id), [])
        assert store.workflow_instance("task", by_rule.id).rule_text == recorded
        assert task_workflow(store, store.get_task(by_rule.id)).id == SECURE
        database = str(store.location)
    finally:
        store.close()

    capsys.readouterr()
    assert main(["task", "show", "task-rule", "--db", database]) == 0
    out = capsys.readouterr().out
    assert (
        'chosen by workflow rule 2: {"types": ["feature"], "labels": ["security"], '
        '"workflow": "development_secure"}, kept since' in out
    )
    assert "workflow development_secure is the same now" in out
    assert main(["task", "show", "task-named", "--db", database]) == 0
    assert "named by the task, kept since" in capsys.readouterr().out
    assert main(["task", "show", "task-project", "--db", database]) == 0
    assert "the project's, kept since" in capsys.readouterr().out
    assert main(["task", "show", "task-project", "--json", "--db", database]) == 0
    shown = json.loads(capsys.readouterr().out)["task"]["workflow"]
    assert (shown["chosen_by"], shown["rule_position"], shown["rule_text"]) == ("project", None, None)


def test_a_name_changed_while_the_workflow_is_chosen_is_chosen_again(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        task = _task(sprint, project, "task-raced")
        store.save_task(task)
        stale = store.get_task(task.id)
        # A person names a workflow after the engine read the task.
        Mutations(store, via="cli").edit_task(store.get_task(task.id), {"workflow": SECURE})
        assert pin_task_workflow(store, stale).id == SECURE
        assert store.workflow_instance("task", task.id).chosen_by == "task"
        # An engine's save of the task it read before does not undo the name.
        store.save_task(stale)
        assert store.get_task(task.id).named_workflow == SECURE
    finally:
        store.close()


def test_a_project_without_rules_and_tasks_without_a_name_behave_as_before(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = make_store_project(tmp_path, database)
    try:
        task = _task(sprint, project, "task-plain", task_type="fix", labels=[])
        store.save_task(task)
        assert task_workflow(store, task).id == "development"
        assert pin_task_workflow(store, task).id == "development"
        instance = store.workflow_instance("task", task.id)
        assert (instance.workflow_id, instance.chosen_by, instance.rule_position, instance.rule_text) == (
            "development", "project", None, None
        )
        assert store.get_task(task.id).named_workflow is None
    finally:
        store.close()


def test_a_named_workflow_the_project_can_no_longer_run_blocks_the_task_at_its_start(tmp_path: Path, database: str) -> None:
    store, project, sprint, _ = _project(tmp_path, database)
    try:
        task = _task(sprint, project, "task-gone", named_workflow="vanished")
        store.save_task(task)
        with pytest.raises(Exception, match="Unknown workflow 'vanished'.*named by the task"):
            pin_task_workflow(store, task)
        assert store.workflow_instance("task", task.id) is None
    finally:
        store.close()


# ── two tasks, two workflows, one sprint ─────────────────────────────────────


def test_two_tasks_of_one_sprint_run_through_their_own_workflows(tmp_path: Path, database: str) -> None:
    """Each with its own steps, gates, caps and merge checks."""

    store, project, sprint, repo = _project(tmp_path, database, merge_approval="human")
    try:
        # As a project Foreman set up: its runtime context is not committed.
        (repo / ".gitignore").write_text(".foreman/\n")
        run_git(repo, "add", ".gitignore")
        run_git(repo, "commit", "-m", "ignore the runtime context")
        # The project keeps its own secure workflow: its security review is capped at one visit.
        shipped = project_definitions(store, project.id).workflows[SECURE]
        capped = dataclasses.replace(
            shipped,
            steps=tuple(
                dataclasses.replace(step, max_visits=1) if step.id == "security_review" else step
                for step in shipped.steps
            ),
        )
        save_workflow(store, project.id, workflow_text(capped), changed_by="alice")
        _set_rules(store, project, [{"labels": ["security"], "workflow": SECURE}])
        project = store.get_project(project.id)
        definitions = project_definitions(store, project.id)
        orch = ForemanOrchestrator(store, roles=definitions.roles, workflows=definitions.workflows)

        plain = _task(sprint, project, "task-plain")
        secure = _task(sprint, project, "task-secure", labels=["security"])
        store.save_task(plain)
        store.save_task(secure)
        visited: list[tuple[str, str]] = []

        def fake_exec(**kwargs):
            step = kwargs["workflow_step"]
            task_id = kwargs["task"].id
            visited.append((task_id, step))
            if step == "develop":
                return AgentExecutionResult(outcome="done", detail="ok", status="completed", events=())
            if step == "security_review":
                return AgentExecutionResult(outcome="deny", detail="a secret is logged", status="completed", events=())
            return AgentExecutionResult(outcome="approve", detail="ok", status="completed", events=())

        builtins = orch.builtin_executor.execute

        def fake_builtin(role_id, **kwargs):
            if role_id == "_builtin:run_tests":
                return BuiltinResult(outcome="success", detail="ok")
            return builtins(role_id, **kwargs)

        with patch.object(orch.runner.agent_steps, "execute_guarded", side_effect=fake_exec), \
                patch.object(orch.builtin_executor, "execute", side_effect=fake_builtin):
            for task in (plain, secure):
                token = orch.leases.acquire(task, project)
                assert token is not None
                orch.run_task(project, store.get_task(task.id))

        # Its own steps: the plain task has no security review; the secure one has.
        assert [s for t, s in visited if t == plain.id] == ["develop", "review"]
        assert [s for t, s in visited if t == secure.id] == [
            "develop", "code_review", "security_review", "develop", "code_review",
        ]
        # Its own gate: the plain task waits at its merge approval for a person.
        at_gate = store.get_task(plain.id)
        assert at_gate.workflow_current_step == "merge_approval"
        # Its own cap: the secure task's security review is capped at one visit.
        capped_task = store.get_task(secure.id)
        assert capped_task.status == "blocked"
        assert capped_task.block is not None and capped_task.block.kind == "step_cap"
        assert "Security review ran once, its cap" in (capped_task.blocked_reason or "")

        # Its own merge checks: only the secure task's merge needs a security approval.
        guard = CompletionGuard()
        assert "security_review" not in {
            r.name for r in guard._workflow_merge_requirements(project, at_gate, store)
        }
        assert "security_review" in {
            r.name for r in guard._workflow_merge_requirements(project, capped_task, store)
        }

        instances = {i.owner_id: i for i in store.workflow_instances(project.id)}
        assert (instances[plain.id].workflow_id, instances[plain.id].chosen_by) == ("development", "project")
        assert (instances[secure.id].workflow_id, instances[secure.id].chosen_by) == (SECURE, "rule")
        assert instances[secure.id].rule_position == 1
    finally:
        store.close()
