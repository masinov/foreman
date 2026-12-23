"""A stored role or workflow that cannot be used stops the project with one message (FOR-F125, FOR-F179).

The engine stays up, starts nothing, blocks no task and says which definition
it is and why, once: in its status, on the board and as an attention notice.
A person can open and correct the definition, and the project goes on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from foreman.cli import main
from foreman.definitions.layers import (
    DefinitionError,
    readable_definitions,
    remove_definition,
    save_role,
    save_workflow,
)
from foreman.definitions.roles import default_roles_dir
from foreman.definitions.usable import project_unusable
from foreman.domain.models import Sprint, Task, utc_now_text
from foreman.domain.workflow_rules import parse_workflow_rules, shadowed_rules
from foreman.engine.errors import DefinitionsUnusableError
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.engine.resident import ResidentEngine
from foreman.mutations import Mutations
from foreman.notifications.notice import notice_for
from foreman.services import Services
from foreman.store import ForemanStore

from test_parallel_tasks import _WORKFLOW, _HeldRunner, _seed

PLACEHOLDER = "{task_title!r}"


def _role(role_id: str = "developer", *, broken: bool = False) -> str:
    text = (default_roles_dir() / "developer.toml").read_text(encoding="utf-8")
    text = text.replace('id = "developer"', f'id = "{role_id}"', 1)
    if broken:
        text = text.replace("## Task: {task_title}", f"## Task: {PLACEHOLDER}", 1)
        assert PLACEHOLDER in text
    return text


def _workflow(workflow_id: str = "development", *, needs: str = "") -> str:
    return _WORKFLOW.format(needs=needs).replace('id = "development"', f'id = "{workflow_id}"', 1)


def _store_unchecked(store: ForemanStore, project_id: str | None, kind: str, definition_id: str, body: str) -> None:
    """A text as an older Foreman stored it: past the check a save makes now."""

    store.add_definition_revision(
        project_id=project_id,
        kind=kind,
        definition_id=definition_id,
        body=body,
        removed=False,
        changed_by="tests",
        changed_at=utc_now_text(),
    )


def _set(store: ForemanStore, **settings) -> None:
    project = store.get_project("p")
    project.settings = {**project.settings, **settings}
    store.save_project(project)


class _Clock:
    """The resident engine's waits, without waiting: each runs the next thing a person does."""

    def __init__(self, engine_of, *acts) -> None:
        self.now = 0.0
        self.engine_of = engine_of
        self.acts = list(acts)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.now < 10:
            return  # two polls with nothing changed: nothing is said again
        if self.acts:
            self.acts.pop(0)()
            self.now = 5.0
        elif self.now > 40:
            self.engine_of()._stopping = True


def _serve(store: ForemanStore, *acts):
    """Run a resident engine to its end; the acts happen while it waits."""

    runner = _HeldRunner()
    for title in ("Task A", "Task B"):
        runner.release(title)
    orchestrator = ForemanOrchestrator(store, agent_runners={"claude_code": runner})
    clock = _Clock(lambda: engine, *acts)
    engine = ResidentEngine(
        store=store,
        project_id="p",
        orchestrator=orchestrator,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        tick_seconds=1.0,
    )
    try:
        return engine.run()
    finally:
        orchestrator.close()


def _events(store: ForemanStore, event_type: str):
    return [event for event in store.list_events(project_id="p") if event.event_type == event_type]


def _notices(store: ForemanStore):
    return [
        event
        for event in _events(store, "engine.attention_needed")
        if event.payload.get("trigger") == "definitions_unusable"
    ]


@pytest.fixture
def store(database: str, tmp_path: Path):
    with ForemanStore(database) as opened:
        opened.initialize()
        _seed(opened, tmp_path, ["Task A", "Task B"], parallel_tasks=1)
        save_workflow(opened, "p", _workflow(), changed_by="tests")
        yield opened


# ── the engine ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("places", [1, 2])
@pytest.mark.parametrize("scope", ["p", None])
def test_a_stored_role_the_check_refuses_leaves_the_engine_up_and_the_tasks_held(
    store: ForemanStore, scope: str | None, places: int
) -> None:
    """The tasks that need it start nothing, with the placeholder named, and go on once it is corrected."""

    _set(store, parallel_tasks=places)
    _store_unchecked(store, scope, "role", "developer", _role(broken=True))
    seen: list[dict] = []

    def look() -> None:
        seen.append(Services(store).reports.engine("p", command_limit=0)["unusable_definitions"])
        assert [task.status for task in store.list_tasks(project_id="p")] == ["todo", "todo"]
        assert store.list_runs(project_id="p") == []

    result = _serve(store, look, lambda: save_role(store, scope, _role(), changed_by="a person"))

    assert (result.stop_reason, result.exit_code) == ("stopped", 0)
    [held] = seen
    assert "role 'developer'" in held["message"] and PLACEHOLDER in held["message"]
    assert [(item["kind"], item["id"]) for item in held["definitions"]] == [("role", "developer")]
    # Said once, however many passes met it; and that it is over, once.
    assert len(_events(store, "engine.definitions_unusable")) == 1
    [notice] = _notices(store)
    assert PLACEHOLDER in notice.payload["reason"]
    assert len(_events(store, "engine.definitions_usable")) == 1
    # Nobody unblocked anything.
    assert [task.status for task in store.list_tasks(project_id="p")] == ["done", "done"]
    assert Services(store).reports.engine("p", command_limit=0)["unusable_definitions"] is None


@pytest.mark.parametrize("named_by", ["rule", "task"])
def test_a_workflow_that_is_gone_holds_the_project_and_blocks_no_task(
    store: ForemanStore, named_by: str
) -> None:
    if named_by == "rule":
        _set(store, workflow_rules=[{"types": ["feature"], "workflow": "vanished"}])
    else:
        for task in store.list_tasks(project_id="p"):
            assert store.set_task_named_workflow(task.id, "vanished")

    def look() -> None:
        assert [task.status for task in store.list_tasks(project_id="p")] == ["todo", "todo"]

    result = _serve(
        store, look, lambda: save_workflow(store, "p", _workflow("vanished"), changed_by="a person")
    )

    assert result.exit_code == 0
    [notice] = _notices(store)
    assert "Unknown workflow 'vanished'" in notice.payload["reason"]
    assert ("workflow rule 1" if named_by == "rule" else "tasks ") in notice.payload["reason"]
    assert [task.status for task in store.list_tasks(project_id="p")] == ["done", "done"]
    assert store.workflow_instance("task", "tA").workflow_id == "vanished"


def test_an_engine_started_again_does_not_say_the_same_again(store: ForemanStore) -> None:
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    for _ in range(2):
        engine = ForemanOrchestrator(store)
        assert engine.run_project("p").stop_reason == "unusable_definitions"
        engine.close()
    assert len(_notices(store)) == 1
    # Another definition is something new to say.
    _store_unchecked(store, "p", "workflow", "other", "not a workflow")
    engine = ForemanOrchestrator(store)
    engine.run_project("p")
    engine.close()
    assert len(_notices(store)) == 2
    assert "workflow 'other'" in _notices(store)[-1].payload["reason"]


@pytest.mark.parametrize("restarted", [False, True])
def test_a_definition_that_breaks_again_is_told_again_while_another_stays_broken(
    store: ForemanStore, restarted: bool
) -> None:
    """FOR-F325: what was told of is what has not been usable since, one definition at a time."""

    engine = ForemanOrchestrator(store)

    def passes(times: int = 2) -> int:
        nonlocal engine
        for _ in range(times):
            if restarted:
                engine.close()
                engine = ForemanOrchestrator(store)
            assert engine.run_project("p").stop_reason == "unusable_definitions"
        return len(_notices(store))

    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    _store_unchecked(store, "p", "role", "stray", "not a role")
    assert passes() == 1
    save_role(store, "p", _role(), changed_by="a person")
    # One less is nothing to tell a person, and is on record once.
    assert passes() == 1
    held = _events(store, "engine.definitions_unusable")
    assert [event.payload["told"] for event in held] == [["role:developer", "role:stray"], ["role:stray"]]
    assert "developer" not in held[-1].payload["reason"]
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    assert passes() == 2
    assert "role 'developer'" in _notices(store)[-1].payload["reason"]
    # Both corrected: over, said once.
    save_role(store, "p", _role(), changed_by="a person")
    remove_definition(store, "p", "role", "stray", changed_by="a person")
    engine._load_workflow_for_project(store.get_project("p"))
    assert len(_events(store, "engine.definitions_usable")) == 1
    engine.close()


def test_a_task_that_names_a_missing_workflow_during_a_pass_holds_the_next_choice(
    store: ForemanStore,
) -> None:
    """Neither the project nor a definition changed: what the queue names did."""

    engine = ForemanOrchestrator(store)
    project = store.get_project("p")
    engine._load_workflow_for_project(project)
    assert engine._project_now(project) == project
    assert store.set_task_named_workflow("tB", "vanished")
    with pytest.raises(DefinitionsUnusableError, match="'vanished'.*named by task "):
        engine._project_now(project)
    engine.close()


def test_a_request_to_run_a_task_is_held_too_and_blocks_nothing(store: ForemanStore) -> None:
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    engine = ForemanOrchestrator(store)
    result = engine.run_project("p", task_id="tA")
    engine.close()
    assert result.stop_reason == "unusable_definitions" and result.executed_task_ids == ()
    assert store.get_task("tA").status == "todo"


def test_what_does_not_start_now_holds_nothing_up(store: ForemanStore) -> None:
    """The backlog's, a planned sprint's and a blocked task's names are not the queue's."""

    store.save_sprint(Sprint(id="later", project_id="p", title="Later", status="planned", order_index=9))
    store.save_task(
        Task(id="tL", sprint_id="later", project_id="p", title="Later", status="todo", named_workflow="vanished")
    )
    blocked = store.get_task("tB")
    blocked.status, blocked.blocked_reason = "blocked", "a person"
    store.save_task(blocked)
    assert store.set_task_named_workflow("tB", "vanished")
    assert project_unusable(store, store.get_project("p")) == ()


def test_the_active_sprints_own_workflow_is_checked(store: ForemanStore) -> None:
    sprint = store.get_active_sprint("p")
    sprint.named_workflow = "vanished"
    store.save_sprint(sprint)
    engine = ForemanOrchestrator(store)
    result = engine.run_project("p")
    engine.close()
    assert result.stop_reason == "unusable_definitions"
    assert "'vanished'" in result.detail and "has no workflow to run through" in result.detail


def test_a_workspace_text_the_project_replaces_does_not_hold_it(store: ForemanStore) -> None:
    save_role(store, "p", _role(), changed_by="tests")
    _store_unchecked(store, None, "role", "developer", _role(broken=True))
    assert project_unusable(store, store.get_project("p")) == ()
    assert [found.definition_id for found in readable_definitions(store, None).broken] == ["developer"]


# ── correcting it ────────────────────────────────────────────────────────────


def test_two_broken_definitions_are_corrected_one_after_the_other(store: ForemanStore) -> None:
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    _store_unchecked(store, "p", "role", "stray", "not a role")
    # Neither correction is refused for the other one; a wrong one still is.
    with pytest.raises(DefinitionError, match="cannot be filled"):
        save_role(store, "p", _role(broken=True), changed_by="a person")
    save_role(store, "p", _role(), changed_by="a person")
    assert [found.definition_id for found in readable_definitions(store, "p").broken] == ["stray"]
    remove_definition(store, "p", "role", "stray", changed_by="a person")
    assert readable_definitions(store, "p").broken == ()


def test_a_save_still_may_not_break_what_loads_beside_what_is_broken(store: ForemanStore) -> None:
    save_role(store, "p", _role("polisher"), changed_by="tests")
    save_workflow(
        store, "p", _workflow("polished").replace('role = "developer"', 'role = "polisher"'), changed_by="tests"
    )
    _store_unchecked(store, "p", "role", "stray", "not a role")
    with pytest.raises(DefinitionError, match="polisher"):
        remove_definition(store, "p", "role", "polisher", changed_by="a person")


def test_the_command_line_opens_and_corrects_it(store: ForemanStore, database: str, tmp_path: Path, capsys) -> None:
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    capsys.readouterr()
    assert main(["engine", "status", "p", "--db", database]) == 0
    status = capsys.readouterr().out
    assert "Held: Nothing runs for this project until role 'developer'" in status and PLACEHOLDER in status
    assert main(["serve", "p", "--check", "--db", database]) == 1
    assert PLACEHOLDER in capsys.readouterr().err
    assert main(["role", "list", "p", "--db", database]) == 0
    assert "developer | cannot be used: " in capsys.readouterr().out
    assert main(["role", "show", "p", "developer", "--db", database]) == 0
    shown = capsys.readouterr()
    assert shown.out == _role(broken=True) and "It cannot be used" in shown.err
    assert main(["run", "p", "--db", database]) == 1
    assert "Stop reason: unusable_definitions" in capsys.readouterr().out

    corrected = tmp_path / "developer.toml"
    corrected.write_text(shown.out.replace(PLACEHOLDER, "{task_title}"), encoding="utf-8")
    assert main(["role", "set", "p", "--file", str(corrected), "--db", database]) == 0
    capsys.readouterr()
    assert main(["engine", "status", "p", "--db", database]) == 0
    assert "Held:" not in capsys.readouterr().out


def test_the_settings_page_and_the_board_get_it(store: ForemanStore) -> None:
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    services = Services(store)
    page = services.definitions.get_project_definitions("p")
    [broken] = page["broken"]
    assert (broken["kind"], broken["id"], broken["origin"]) == ("role", "developer", "changed")
    assert broken["text"] == _role(broken=True) and PLACEHOLDER in broken["reason"]
    assert "developer" not in [role["id"] for role in page["roles"]]
    [card] = services.workspace.get_workspace()["projects"]
    assert card["work"]["state"] == "unusable_definitions"
    assert PLACEHOLDER in card["work"]["unusable"]["message"]

    page = services.definitions.save_project_definition("p", "role", "developer", {"text": _role()})
    assert page["broken"] == []
    [card] = services.workspace.get_workspace()["projects"]
    assert (card["work"]["state"], card["work"]["unusable"]) == ("waiting", None)


def test_the_notice_says_what_and_where_to_correct_it(store: ForemanStore) -> None:
    _store_unchecked(store, "p", "role", "developer", _role(broken=True))
    engine = ForemanOrchestrator(store)
    engine.run_project("p")
    engine.close()
    [event] = _notices(store)
    notice = notice_for(event=event, project=store.get_project("p"), task=None)
    assert notice.moment == "definitions_unusable" and "role 'developer'" in notice.reason
    assert notice.command == "foreman engine status p"
    assert notice.page == "/dashboard/projects/p/settings/workflow"


# ── the rules ────────────────────────────────────────────────────────────────


def test_rules_are_saved_while_the_projects_own_workflow_cannot_be_used(store: ForemanStore) -> None:
    """It raised IndexError (FOR-F125)."""

    _store_unchecked(store, "p", "workflow", "development", _workflow(needs='needs = ["nowhere"]'))
    save_workflow(store, "p", _workflow("other"), changed_by="tests")
    rules = [{"types": ["fix"], "workflow": "other"}]
    saved = Mutations(store, via="cli").change_project(
        store.get_project("p"), host_level=True, settings={"workflow_rules": rules}
    )
    assert saved.settings["workflow_rules"] == rules


def test_a_rule_an_earlier_one_shadows_is_warned_of(store: ForemanStore, database: str, capsys) -> None:
    def shadowed(*rules: dict) -> list[tuple[int, int]]:
        return shadowed_rules(parse_workflow_rules([{**rule, "workflow": "development"} for rule in rules]))

    assert shadowed({"types": ["fix"]}, {"types": ["fix"], "labels": ["ui"]}) == [(2, 1)]
    assert shadowed({"types": ["fix", "docs"]}, {"types": ["docs"]}) == [(2, 1)]
    assert shadowed({"labels": ["ui"]}, {"types": ["fix"], "labels": ["ui", "api"]}) == [(2, 1)]
    assert shadowed({"types": ["fix"], "labels": ["ui"]}, {"types": ["fix"]}) == []
    assert shadowed({"types": ["fix"]}, {"labels": ["ui"]}) == []

    _set(
        store,
        labels={"ui": "Changes the dashboard"},
        workflow_rules=[
            {"types": ["fix"], "workflow": "development"},
            {"types": ["fix"], "labels": ["ui"], "workflow": "development"},
        ],
    )
    [warning] = Services(store).projects.get_project_settings("p")["workflow_rule_warnings"]
    assert "Rule 2 never chooses: rule 1 comes first" in warning
    capsys.readouterr()
    assert main(["config", "p", "--db", database]) == 0
    assert f"Warning: {warning}" in capsys.readouterr().out
