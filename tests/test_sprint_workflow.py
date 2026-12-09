"""A sprint runs through a workflow: its tasks, the decision to finish, the close (ADR-0053 decision 1, FOR-279)."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from foreman.cli import main
from foreman.definitions.layers import DefinitionError, project_definitions, remove_definition, save_workflow
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.definitions.workflow_choice import named_workflow_error
from foreman.definitions.workflows import (
    WorkflowLoadError,
    default_workflows_dir,
    load_workflow_text,
    load_workflows,
)
from foreman.domain.models import Project, Sprint, Task
from foreman.domain.settings import settings_of
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.mutations.base import MutationError
from foreman.services import Services
from foreman.store import ForemanStore

SHIPPED = (default_workflows_dir() / "sprint_default.toml").read_text(encoding="utf-8")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def sprint_workflow_text(workflow_id: str, *, gate_policy: str | None = "sprint_completion", extra: str = "") -> str:
    policy = f'policy = "{gate_policy}"\n' if gate_policy else ""
    return textwrap.dedent(
        f"""
        [workflow]
        id = "{workflow_id}"
        name = "{workflow_id}"
        methodology = "sprint"

        [[steps]]
        id = "tasks"
        role = "_builtin:run_tasks"

        [[steps]]
        id = "finish"
        role = "_builtin:human_gate"
        {policy}
        [[steps]]
        id = "close"
        role = "_builtin:close_sprint"
        {extra}
        [[transitions]]
        from = "tasks"
        trigger = "completion:done"
        to = "finish"

        [[transitions]]
        from = "finish"
        trigger = "completion:approve"
        to = "close"
        """
    )


class SprintWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for args in (("init", "-q"), ("checkout", "-q", "-b", "main"),
                     ("config", "user.email", "t@example.com"), ("config", "user.name", "T")):
            git(self.repo, *args)
        (self.repo / "README.md").write_text("# r\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "init")
        self.store = ForemanStore(self.root / "foreman.db")
        self.store.initialize()
        self.addCleanup(self.store.close)

    # ── helpers ───────────────────────────────────────────────────────────

    def project(self, **settings: object) -> Project:
        project = Project(
            id="p", name="P", repo_path=str(self.repo), workflow_id="development",
            default_branch="main", settings=dict(settings),
        )
        self.store.save_project(project)
        return project

    def sprint(self, sprint_id: str = "s", *, status: str = "planned", order_index: int = 0) -> Sprint:
        sprint = Sprint(id=sprint_id, project_id="p", title=f"Sprint {sprint_id}", status=status, order_index=order_index)  # type: ignore[arg-type]
        self.store.save_sprint(sprint)
        return sprint

    def task(self, task_id: str, sprint_id: str = "s", status: str = "done") -> Task:
        task = Task(id=task_id, sprint_id=sprint_id, project_id="p", title=task_id, status=status)  # type: ignore[arg-type]
        self.store.save_task(task)
        return task

    def mutations(self) -> Mutations:
        return Mutations(self.store, via="cli", actor="olga")

    def orchestrator(self) -> ForemanOrchestrator:
        roles = load_roles(default_roles_dir())
        workflows = load_workflows(default_workflows_dir(), available_role_ids=set(roles))
        return ForemanOrchestrator(self.store, roles=roles, workflows=workflows)

    def orchestrator_running_tasks(self) -> ForemanOrchestrator:
        orchestrator = self.orchestrator()
        self.ran: list[str] = []

        def run_task(project, task):
            task.status = "done"
            self.store.save_task(task)
            self.ran.append(task.id)
            return task

        orchestrator.run_task = run_task  # type: ignore[method-assign]
        return orchestrator

    def moves(self, sprint_id: str = "s") -> list[tuple]:
        return [
            (m.from_step, m.to_step, m.outcome, m.made_by)
            for m in self.store.transitions(sprint_id, owner_kind="sprint")
        ]

    def step(self, sprint_id: str = "s") -> str | None:
        place = self.store.sprint_place(sprint_id)
        return place.workflow_current_step if place is not None else None

    # ── the shipped workflow ──────────────────────────────────────────────

    def test_the_shipped_sprint_workflow_is_the_tasks_the_decision_and_the_close(self) -> None:
        workflow = load_workflows()["sprint_default"]
        self.assertEqual(workflow.owner_kind, "sprint")
        self.assertEqual(
            [(s.id, s.role, s.policy) for s in workflow.steps],
            [
                ("tasks", "_builtin:run_tasks", None),
                ("finish", "_builtin:human_gate", "sprint_completion"),
                ("close", "_builtin:close_sprint", None),
            ],
        )
        self.assertEqual(settings_of(self.project()).sprint_workflow, "sprint_default")

    # ── pinned at activation ──────────────────────────────────────────────

    def test_activation_pins_the_workflow_and_starts_at_the_tasks(self) -> None:
        self.project()
        self.sprint()
        self.task("t1", status="todo")
        self.mutations().transition_sprint(self.store.get_sprint("s"), "active")

        place = self.store.sprint_place("s")
        self.assertIsNotNone(place)
        self.assertEqual(place.instance.workflow_id, "sprint_default")
        self.assertEqual(place.instance.chosen_by, "project")
        self.assertEqual(place.workflow_current_step, "tasks")
        self.assertEqual(self.moves(), [(None, "tasks", "start", "step")])

    def test_an_edit_of_the_sprint_workflow_after_activation_does_not_reach_the_sprint(self) -> None:
        self.project(sprint_completion="auto")
        self.sprint()
        self.task("t1")
        self.mutations().transition_sprint(self.store.get_sprint("s"), "active")
        pinned = self.store.sprint_place("s").instance.definition_digest

        # The project's sprint_default now always waits for a person.
        save_workflow(self.store, "p", sprint_workflow_text("sprint_default", gate_policy=None), changed_by="olga")
        self.assertIsNone(project_definitions(self.store, "p").workflows["sprint_default"].get_step("finish").policy)

        result = self.orchestrator().run_project("p")

        # The pinned definition's gate is the setting's: Foreman finished it.
        self.assertEqual(result.stop_reason, "idle")
        self.assertEqual(self.store.get_sprint("s").status, "completed")
        self.assertEqual(self.store.sprint_place("s").instance.definition_digest, pinned)
        self.assertIn(("finish", "close", "approve", "policy"), self.moves())

        # A sprint activated after the edit pins the edited one.
        self.sprint("s2", order_index=1)
        self.task("t2", "s2")
        self.mutations().transition_sprint(self.store.get_sprint("s2"), "active")
        self.assertNotEqual(self.store.sprint_place("s2").instance.definition_digest, pinned)
        result = self.orchestrator().run_project("p")
        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertEqual(self.step("s2"), "finish")

    def test_a_sprint_names_its_own_workflow(self) -> None:
        self.project()
        save_workflow(self.store, "p", sprint_workflow_text("sprint_quick", gate_policy=None), changed_by="olga")
        sprint = self.mutations().create_sprint(self.store.get_project("p"), title="Quick", workflow="sprint_quick")
        self.assertEqual(self.store.get_sprint(sprint.id).named_workflow, "sprint_quick")
        with self.assertRaisesRegex(MutationError, "is a task's"):
            self.mutations().create_sprint(self.store.get_project("p"), title="Wrong", workflow="development")
        self.mutations().transition_sprint(self.store.get_sprint(sprint.id), "active")
        place = self.store.sprint_place(sprint.id)
        self.assertEqual((place.instance.workflow_id, place.instance.chosen_by), ("sprint_quick", "sprint"))
        with self.assertRaisesRegex(MutationError, "pinned"):
            self.mutations().edit_sprint(self.store.get_sprint(sprint.id), {"workflow": "sprint_default"})

    def test_the_project_setting_names_a_sprints_workflow_only(self) -> None:
        project = self.project()
        with self.assertRaisesRegex(MutationError, "is a task's"):
            self.mutations().change_project(project, settings={"sprint_workflow": "development"}, host_level=True)
        with self.assertRaisesRegex(MutationError, "no workflow 'nothing'"):
            self.mutations().change_project(project, settings={"sprint_workflow": "nothing"}, host_level=True)
        workflows = project_definitions(self.store, "p").workflows
        refused = named_workflow_error(self.store, project, "sprint_default", workflows, settings_of(project))
        self.assertIn("is a sprint's", refused or "")

    def test_a_sprint_workflow_in_use_is_not_removed(self) -> None:
        project = self.project()
        save_workflow(self.store, "p", sprint_workflow_text("sprint_mine"), changed_by="olga")
        self.mutations().change_project(project, settings={"sprint_workflow": "sprint_mine"}, host_level=True)
        with self.assertRaisesRegex(DefinitionError, "the project's sprints.*its sprint_workflow setting"):
            remove_definition(self.store, "p", "workflow", "sprint_mine", changed_by="olga")

    # ── adopted when it was active before ─────────────────────────────────

    def test_a_sprint_active_before_with_tasks_to_run_is_adopted_at_its_tasks(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1", status="todo")
        self.assertIsNone(self.store.sprint_place("s"))
        orchestrator = self.orchestrator()
        orchestrator.sprints.adopt(self.store.get_project("p"))

        self.assertEqual(self.step(), "tasks")
        [move] = self.store.transitions("s", owner_kind="sprint")
        self.assertEqual((move.from_step, move.to_step, move.made_by), (None, "tasks", "step"))
        self.assertTrue(move.reason.startswith("adopted"))

        runner = self.orchestrator_running_tasks()
        runner.run_project("p")
        self.assertEqual(self.ran, ["t1"])
        self.assertEqual(self.step(), "finish")

    def test_a_sprint_active_before_with_every_task_finished_is_adopted_at_the_decision(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1")
        self.task("t2", status="cancelled")

        result = self.orchestrator().run_project("p")

        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertEqual(self.step(), "finish")
        self.assertEqual(self.moves(), [(None, "tasks", "start", "step"), ("tasks", "finish", "done", "step")])
        self.assertEqual(self.store.get_sprint("s").status, "active")

    # ── its moves are transitions ─────────────────────────────────────────

    def test_an_automatic_completion_is_a_policy_move_with_the_setting(self) -> None:
        self.project(sprint_completion="auto")
        self.sprint()
        self.task("t1", status="todo")
        self.mutations().transition_sprint(self.store.get_sprint("s"), "active")

        self.orchestrator_running_tasks().run_project("p")

        self.assertEqual(
            self.moves(),
            [
                (None, "tasks", "start", "step"),
                ("tasks", "finish", "done", "step"),
                ("finish", "close", "approve", "policy"),
                ("close", None, "success", "step"),
            ],
        )
        decision = self.store.transitions("s", owner_kind="sprint")[2]
        self.assertEqual(decision.actor, "sprint_completion=auto")
        self.assertTrue(all(m.instance_id == self.store.sprint_place("s").instance.id
                            for m in self.store.transitions("s", owner_kind="sprint")))
        self.assertEqual(self.store.get_sprint("s").status, "completed")
        self.assertIsNotNone(self.store.sprint_place("s").instance.ended_at)
        # A setting's answer is no person's decision: no gate.decision fact.
        self.assertNotIn("gate.decision", [f.name for f in self.store.facts("s", owner_kind="sprint")])

    def test_a_persons_completion_answers_the_gate_and_the_close_records_its_facts(self) -> None:
        self.project(write_checkpoint_notes=True)
        self.sprint(status="active")
        self.task("t1")

        self.mutations().transition_sprint(self.store.get_sprint("s"), "completed")

        self.assertEqual(
            self.moves(),
            [
                (None, "tasks", "start", "step"),
                ("tasks", "finish", "done", "step"),
                ("finish", "close", "approve", "step"),
                ("close", None, "success", "step"),
            ],
        )
        self.assertEqual(self.store.transitions("s", owner_kind="sprint")[2].actor, "olga")
        facts = {f.name: f for f in self.store.facts("s", owner_kind="sprint")}
        self.assertEqual(facts["gate.decision"].level, "person_said")
        self.assertEqual(facts["gate.decision"].actor, "olga")
        head = git(self.repo, "rev-parse", "main")
        tag = facts["sprint.tag"]
        self.assertEqual((tag.level, tag.actor, tag.step), ("engine_ran", "foreman", "close"))
        self.assertEqual(tag.value["sha"], head)
        self.assertEqual(git(self.repo, "rev-parse", f"{tag.value['tag']}^{{commit}}"), head)
        commit = facts["sprint.commit"]
        self.assertEqual(commit.value["sha"], head)
        self.assertEqual(commit.value["paths"], [commit.value["note_path"]])
        self.assertEqual(commit.subject.commit, head)

    def test_a_sprint_with_tasks_to_finish_is_not_completed(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1", status="todo")
        with self.assertRaisesRegex(MutationError, "unresolved tasks remain: P-1"):
            self.mutations().transition_sprint(self.store.get_sprint("s"), "completed")
        self.assertEqual(self.step(), "tasks")

    def test_a_task_added_at_the_decision_sends_the_sprint_back_to_its_tasks(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1")
        runner = self.orchestrator_running_tasks()
        runner.run_project("p")
        self.assertEqual(self.step(), "finish")
        self.task("t2", status="todo")

        result = runner.run_project("p")

        self.assertEqual(self.ran, ["t2"])
        self.assertEqual(result.stop_reason, "sprint_resolved")
        self.assertIn(("finish", "tasks", "unfinished", "step"), self.moves())
        self.assertEqual(self.step(), "finish")

    def test_no_task_runs_while_the_sprint_is_not_at_a_tasks_step(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1")
        runner = self.orchestrator_running_tasks()
        runner.run_project("p")
        self.assertEqual(self.step(), "finish")
        self.assertFalse(runner.sprints.runs_tasks(self.store.get_project("p")))
        # A task of the sprint the selector would take is not run there.
        self.store.save_task(Task(id="t2", sprint_id="s", project_id="p", title="t2", status="todo"))
        self.assertFalse(runner.sprints.runs_tasks(self.store.get_project("p")))

    def test_cancel_and_reopen_are_a_persons_moves(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1")
        self.mutations().transition_sprint(self.store.get_sprint("s"), "completed")
        self.mutations().transition_sprint(self.store.get_sprint("s"), "active")
        self.assertEqual(self.moves()[-1], (None, "tasks", "reopen", "override"))
        self.assertIsNone(self.store.sprint_place("s").instance.ended_at)
        self.mutations().transition_sprint(self.store.get_sprint("s"), "cancelled")
        self.assertEqual(self.moves()[-1], ("tasks", None, "cancel", "override"))
        self.assertEqual(self.store.transitions("s", owner_kind="sprint")[-1].actor, "olga")

    def test_an_older_engine_completing_a_sprint_ends_its_instance(self) -> None:
        # An engine of the version before completes a sprint in its own code,
        # writing only the sprint's row: its instance ends all the same, and
        # its name for a workflow is left as it was.
        self.project()
        save_workflow(self.store, "p", sprint_workflow_text("sprint_quick"), changed_by="olga")
        sprint = self.mutations().create_sprint(self.store.get_project("p"), title="Q", workflow="sprint_quick")
        self.task("t1", sprint.id)
        self.mutations().transition_sprint(self.store.get_sprint(sprint.id), "active")
        with self.store._connection:
            self.store._connection.execute(
                "INSERT INTO sprints (id, project_id, title, goal, status, order_index, created_at, "
                "started_at, completed_at, kind) VALUES (%s, 'p', 'Q', NULL, 'completed', 0, now(), "
                "now(), now(), 'sprint') ON CONFLICT(id) DO UPDATE SET status = excluded.status, "
                "completed_at = excluded.completed_at",
                (sprint.id,),
            )
        self.assertIsNotNone(self.store.sprint_place(sprint.id).instance.ended_at)
        self.assertEqual(self.store.get_sprint(sprint.id).named_workflow, "sprint_quick")

    # ── what is shown ─────────────────────────────────────────────────────

    def test_the_sprint_list_and_the_api_say_the_workflow_and_the_step(self) -> None:
        self.project()
        self.sprint(status="active")
        self.task("t1", status="todo")
        self.sprint("s2", order_index=1)
        self.orchestrator().sprints.adopt(self.store.get_project("p"))

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["sprint", "list", "p", "--db", str(self.root / "foreman.db")]), 0)
        text = out.getvalue()
        self.assertIn("workflow=sprint_default (the project's) | step=tasks", text)
        self.assertIn("workflow=sprint_default (the project's) | step=none: pinned when it is activated", text)

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["sprint", "list", "p", "--json", "--db", str(self.root / "foreman.db")]), 0)
        listed = {s["id"]: s["workflow"] for s in json.loads(out.getvalue())["sprints"]}
        self.assertEqual((listed["s"]["workflow_id"], listed["s"]["step"], listed["s"]["pinned"]), ("sprint_default", "tasks", True))

        shown = Services(self.store).sprints.get_sprint("s")["workflow"]
        self.assertEqual((shown["workflow_id"], shown["step"], shown["chosen_by"]), ("sprint_default", "tasks", "project"))


class SoundnessByOwnerTests(unittest.TestCase):
    """A workflow with a tasks step or a close is a sprint's; a task's may contain neither."""

    def load(self, text: str):
        roles = load_roles(default_roles_dir())
        return load_workflow_text(
            text, "test", available_role_ids=set(roles),
            role_outcomes={rid: role.completion.outcomes for rid, role in roles.items()},
        )

    def test_the_shipped_one_loads(self) -> None:
        self.assertEqual(self.load(SHIPPED).owner_kind, "sprint")

    def test_an_agents_step_is_refused_in_a_sprints_workflow(self) -> None:
        text = sprint_workflow_text("s_agent").replace(
            'id = "finish"\nrole = "_builtin:human_gate"', 'id = "finish"\nrole = "code_reviewer"'
        ).replace('policy = "sprint_completion"\n', "")
        with self.assertRaisesRegex(WorkflowLoadError, "an agent's step in a sprint's workflow is not built"):
            self.load(text)

    def test_a_sprints_workflow_without_a_close_is_refused(self) -> None:
        text = textwrap.dedent(
            """
            [workflow]
            id = "s_open"
            name = "open"
            methodology = "sprint"

            [[steps]]
            id = "tasks"
            role = "_builtin:run_tasks"

            [[steps]]
            id = "finish"
            role = "_builtin:human_gate"

            [[transitions]]
            from = "tasks"
            trigger = "completion:done"
            to = "finish"

            [[transitions]]
            from = "finish"
            trigger = "completion:approve"
            to = "tasks"
            """
        )
        with self.assertRaisesRegex(WorkflowLoadError, "No step closes the sprint"):
            self.load(text)

    def test_a_sprints_workflow_that_cannot_reach_its_close_is_refused(self) -> None:
        text = textwrap.dedent(
            """
            [workflow]
            id = "s_stuck"
            name = "stuck"
            methodology = "sprint"

            [[steps]]
            id = "tasks"
            role = "_builtin:run_tasks"

            [[steps]]
            id = "finish"
            role = "_builtin:human_gate"

            [[steps]]
            id = "wait"
            role = "_builtin:human_gate"

            [[steps]]
            id = "close"
            role = "_builtin:close_sprint"

            [[transitions]]
            from = "tasks"
            trigger = "completion:done"
            to = "finish"

            [[transitions]]
            from = "finish"
            trigger = "completion:approve"
            to = "close"

            [[transitions]]
            from = "finish"
            trigger = "completion:deny"
            to = "wait"

            [[transitions]]
            from = "wait"
            trigger = "completion:approve"
            to = "wait"
            """
        )
        with self.assertRaisesRegex(WorkflowLoadError, "From step 'wait' a sprint can never reach the close"):
            self.load(text)

    def test_a_tasks_workflow_with_a_tasks_step_or_a_close_is_refused(self) -> None:
        development = (default_workflows_dir() / "development.toml").read_text(encoding="utf-8")
        with_tasks = development.replace('role = "_builtin:run_tests"', 'role = "_builtin:run_tasks"')
        with self.assertRaisesRegex(WorkflowLoadError, "a task's workflow may not contain either"):
            self.load(with_tasks)
        with_close = development.replace(
            'id = "done"\nrole = "_builtin:mark_done"', 'id = "done"\nrole = "_builtin:close_sprint"'
        )
        with self.assertRaisesRegex(WorkflowLoadError, "a task's workflow may not contain either"):
            self.load(with_close)

    def test_a_gates_policy_is_its_owners(self) -> None:
        with self.assertRaisesRegex(WorkflowLoadError, "a sprint's gate takes sprint_completion"):
            self.load(sprint_workflow_text("s_policy", gate_policy="merge_approval"))
        development = (default_workflows_dir() / "development.toml").read_text(encoding="utf-8")
        with self.assertRaisesRegex(WorkflowLoadError, "a sprint's: a task's workflow decides"):
            self.load(development.replace('policy = "merge_approval"', 'policy = "sprint_completion"'))


if __name__ == "__main__":
    unittest.main()
