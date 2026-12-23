"""Regression coverage for the sprint-53 workflow order and merge gate slice.

Every shipped workflow now tests before it reviews, so reviewers see real
test results, and every workflow ends in a ``merge_approval`` gate whose
policy (project setting or per-task override) decides whether a person must
authorize the merge or the engine may approve it with an audit record.
"""

from __future__ import annotations

from datetime import datetime
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine_support import SEEDED_CRITERIA, DEV_REPORT, ran_tests, reviewed
from foreman.domain.transitions import move_task
from foreman.domain.models import Project, Sprint, Task, validate_executor_overrides
from foreman.engine.orchestrator import ForemanOrchestrator
from foreman.mutations import Mutations
from foreman.mutations.gates import gate_waits
from foreman.definitions.roles import default_roles_dir, load_role, load_roles
from foreman.runner import AgentRunConfig
from foreman.runner.base import AgentEvent
from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.store import ForemanStore
from foreman.definitions.workflows import load_workflow

from plan_workflow import ARCHITECT_TOML, PLAN_WORKFLOW_TOML
from foreman.definitions.workflows import WorkflowLoadError, default_workflows_dir, load_workflows


def _shipped_workflows():
    """The shipped workflows of a task (a sprint's has no merge to gate: ``test_sprint_workflow.py``)."""

    roles = load_roles(default_roles_dir())
    loaded = load_workflows(
        default_workflows_dir(),
        available_role_ids=set(roles),
        role_outcomes={rid: role.completion.outcomes for rid, role in roles.items()},
    )
    return {wid: workflow for wid, workflow in loaded.items() if not workflow.is_sprint_workflow}


class ShippedWorkflowShapeTests(unittest.TestCase):
    def test_every_workflow_tests_before_it_reviews(self) -> None:
        for workflow_id, workflow in _shipped_workflows().items():
            order = [step.id for step in workflow.steps]
            review_steps = [s.id for s in workflow.steps if s.role.endswith("_reviewer")]
            self.assertTrue(review_steps, workflow_id)
            self.assertLess(order.index("test"), min(order.index(r) for r in review_steps), workflow_id)
            develop_to = [t.to_step for t in workflow.transitions if t.from_step == "develop" and t.trigger == "completion:done"]
            # The planned workflow sends a change to a frozen file back to plan first.
            self.assertEqual(develop_to, ["plan", "test"] if workflow_id == "development_planned" else ["test"], workflow_id)

    def test_every_workflow_gates_the_merge_behind_a_policy(self) -> None:
        for workflow_id, workflow in _shipped_workflows().items():
            gate = workflow.get_step("merge_approval")
            self.assertIsNotNone(gate, workflow_id)
            self.assertEqual(gate.role, "_builtin:human_gate", workflow_id)
            self.assertEqual(gate.policy, "merge_approval", workflow_id)
            into_merge = {t.from_step for t in workflow.transitions if t.to_step == "merge"}
            self.assertEqual(into_merge, {"merge_approval"}, workflow_id)
            approve = workflow.find_transition("merge_approval", "approve")
            self.assertEqual(approve.to_step, "merge", workflow_id)
            deny = workflow.find_transition("merge_approval", "deny")
            self.assertEqual((deny.to_step, deny.carry_output), ("develop", True), workflow_id)

    def test_a_gate_may_be_governed_by_plan_approval(self) -> None:
        roles = load_roles()
        architect = load_role(ARCHITECT_TOML)
        workflow = load_workflow(
            PLAN_WORKFLOW_TOML,
            available_role_ids={*roles, architect.id},
            role_outcomes={
                **{role_id: role.completion.outcomes for role_id, role in roles.items()},
                architect.id: architect.completion.outcomes,
            },
            roles={**roles, architect.id: architect},
        )
        self.assertEqual(workflow.get_step("human_approval").policy, "plan_approval")

    def test_policy_is_only_valid_on_human_gate_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.toml"
            path.write_text(
                """
[workflow]
id = "bad"
name = "Bad"
methodology = "development"

[[steps]]
id = "develop"
role = "developer"
policy = "merge_approval"

[[steps]]
id = "done"
role = "_builtin:mark_done"

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "done"
""",
                encoding="utf-8",
            )
            with self.assertRaises(WorkflowLoadError):
                load_workflow(path)


class GatePolicySettingsTests(unittest.TestCase):
    def test_defaults_and_validation(self) -> None:
        settings = ProjectSettings.from_raw({})
        self.assertEqual(settings.merge_approval, "auto")
        self.assertEqual(settings.plan_approval, "human")
        self.assertEqual(ProjectSettings.from_raw({"merge_approval": "human"}).merge_approval, "human")
        with self.assertRaises(SettingsError):
            ProjectSettings.from_raw({"merge_approval": "sometimes"})

    def test_per_task_gate_override_is_validated(self) -> None:
        self.assertEqual(
            validate_executor_overrides({"gates": {"merge_approval": "human"}}),
            {"gates": {"merge_approval": "human"}},
        )
        with self.assertRaises(ValueError):
            validate_executor_overrides({"gates": {"merge_approval": "maybe"}})
        with self.assertRaises(ValueError):
            validate_executor_overrides({"gates": {"deploy_approval": "human"}})


class _ScriptedRunner:
    def __init__(self, behaviours) -> None:
        self._behaviours = list(behaviours)

    def run(self, config: AgentRunConfig):
        behaviour = self._behaviours.pop(0)
        yield from behaviour(config)


def _reviewer_sees_tests_then_approves(config: AgentRunConfig):
    # The reviewer prompt now embeds engine evidence that includes the test run.
    assert "Completion Evidence" in config.prompt
    yield AgentEvent("agent.started", payload={"command": "fake"})
    yield ran_tests()
    yield AgentEvent("agent.message", payload={"text": reviewed("Tests passed and the diff is sound.\n\nAPPROVE"), "phase": "result"})
    yield AgentEvent("agent.completed", payload={"session_id": "s"})


class MergeGateFlowTests(unittest.TestCase):
    def _workspace(self) -> tuple[Path, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        repo = root / "repo"
        repo.mkdir()
        for args in (("init",), ("checkout", "-b", "main"), ("config", "user.email", "t@example.com"), ("config", "user.name", "T")):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        (repo / "README.md").write_text("# r\n", encoding="utf-8")
        (repo / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
        return repo, self.new_database()

    def _developer(self, repo: Path):
        del repo  # the agent works in the task worktree the engine hands it

        def developer_commits(config: AgentRunConfig):
            work_dir = Path(config.working_dir)
            (work_dir / "feature.py").write_text("def feature():\n    return 'implemented'\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=work_dir, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: implement the feature"], cwd=work_dir, check=True, capture_output=True)
            yield AgentEvent("agent.started", payload={"command": "fake"})
            yield AgentEvent("agent.message", payload={"text": "Implemented the feature with tests.\n" + DEV_REPORT + "\nTASK_COMPLETE", "phase": "result"})
            yield AgentEvent("agent.completed", payload={"session_id": "s"})

        return developer_commits

    def _seed(self, store: ForemanStore, repo: Path, *, settings: dict | None = None, overrides: dict | None = None) -> tuple[Project, Task]:
        project = Project(
            id="p1", name="Gates", repo_path=str(repo), workflow_id="development", default_branch="main",
            settings={"task_selection_mode": "directed", "test_command": "true", "default_model": "m", **(settings or {})},
        )
        store.save_project(project)
        store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
        task = Task(
            id="t1", sprint_id="s1", project_id="p1", title="Implement", status="todo",
            acceptance_criteria=SEEDED_CRITERIA,
            executor_overrides=dict(overrides or {}),
        )
        store.save_task(task)
        return project, task

    def _steps(self, store: ForemanStore, task_id: str) -> list[str]:
        return [r.workflow_step for r in store.list_runs(task_id=task_id) if r.role_id != "_builtin:orchestrator"]

    def test_auto_policy_records_a_decision_and_merges(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo)
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            result = orchestrator.run_project(project.id)
            self.assertEqual(result.stop_reason, "sprint_resolved", store.get_task(task.id).blocked_reason)
            self.assertEqual(store.get_task(task.id).status, "done")
            self.assertEqual(
                self._steps(store, task.id),
                ["develop", "test", "review", "merge_approval", "merge", "done"],
            )
            gate_run = next(r for r in store.list_runs(task_id=task.id) if r.workflow_step == "merge_approval")
            self.assertEqual(gate_run.outcome, "approve")
            decisions = store._connection.execute(
                "SELECT decided_by, decision, workflow_step FROM human_gate_decisions"
            ).fetchall()
            self.assertEqual([tuple(row) for row in decisions], [("policy:merge_approval", "approve", "merge_approval")])
            auto_events = [e for e in store.list_events(run_id=gate_run.id) if e.event_type == "workflow.gate_auto_approved"]
            self.assertEqual(len(auto_events), 1)
            # The engine's approval is recorded against the version at the
            # gate, as a person's is: the branch's head and the default's.
            decision = store.get_human_gate_decision(task.id, "merge_approval")
            self.assertIsNotNone(decision.branch_sha)
            self.assertEqual(decision.branch_sha, gate_run.commit_sha)
            self.assertIsNotNone(decision.base_sha)
            self.assertFalse(decision.version_named)
            version = auto_events[0].payload["version"]
            self.assertEqual((version["kind"], version["branch_sha"]), ("merge_approval", decision.branch_sha))

    def test_human_policy_pauses_before_merge_and_resumes_on_approval(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, settings={"merge_approval": "human"})
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            result = orchestrator.run_project(project.id)
            self.assertEqual(result.stop_reason, "waiting_for_decision")
            paused = store.get_task(task.id)
            self.assertEqual(paused.status, "blocked")
            self.assertEqual(paused.workflow_current_step, "merge_approval")
            self.assertEqual(paused.blocked_reason, "Awaiting human approval")
            self.assertEqual(self._steps(store, task.id), ["develop", "test", "review", "merge_approval"])

            resumed = orchestrator.resume_human_gate(task.id, outcome="approve", note="verified locally")
            self.assertFalse(resumed.deferred)
            self.assertEqual(store.get_task(task.id).status, "done")
            decisions = store._connection.execute(
                "SELECT decided_by, decision FROM human_gate_decisions"
            ).fetchall()
            self.assertEqual([tuple(row) for row in decisions], [("human", "approve")])

    def _commit_on_task_branch(self, repo: Path, branch: str) -> str:
        """Commit on a task's branch in the worktree that has it, and return the commit."""

        listed = subprocess.run(
            ["git", "worktree", "list", "--porcelain"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout
        path = None
        for block in listed.strip().split("\n\n"):
            lines = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
            if lines.get("branch") == f"refs/heads/{branch}":
                path = Path(lines["worktree"])
        self.assertIsNotNone(path, listed)
        (path / "later.py").write_text("LATER = True\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "feat: a later commit"], cwd=path, check=True, capture_output=True)
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=path, check=True, capture_output=True, text=True
        ).stdout.strip()

    def test_a_branch_that_moved_while_waiting_at_the_gate_is_tested_and_reviewed_again(self) -> None:
        # The person approves the new head (the page showed it), but the tests
        # and review ran on the commit before it: it goes back through them to
        # the gate, with no unblock, and the next approval merges it.
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, settings={"merge_approval": "human"})
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [
                            self._developer(repo),
                            _reviewer_sees_tests_then_approves,
                            _reviewer_sees_tests_then_approves,
                        ]
                    )
                },
            )
            self.assertEqual(orchestrator.run_project(project.id).stop_reason, "waiting_for_decision")
            branch = store.get_task(task.id).branch_name
            moved_to = self._commit_on_task_branch(repo, branch)

            orchestrator.resume_human_gate(task.id, outcome="approve", seen_version=moved_to)

            back = store.get_task(task.id)
            self.assertEqual(
                (back.status, back.workflow_current_step, back.blocked_reason),
                ("blocked", "merge_approval", "Awaiting human approval"),
            )
            self.assertEqual(self._steps(store, task.id)[-4:], ["merge", "test", "review", "merge_approval"])
            guard = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.completion_guard"]
            self.assertTrue(guard[-1].payload["retest"])

            orchestrator.resume_human_gate(task.id, outcome="approve", seen_version=moved_to)
            self.assertEqual(store.get_task(task.id).status, "done")
            on_main = subprocess.run(
                ["git", "merge-base", "--is-ancestor", moved_to, "main"], cwd=repo
            ).returncode
            self.assertEqual(on_main, 0, "the new head, tested and reviewed, was merged")

    def test_the_merge_lands_the_approved_commit_not_a_later_one(self) -> None:
        # A commit made on the branch while the merge runs is not merged with it.
        from unittest import mock

        import foreman.engine.builtins.merge as merge_module

        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, settings={"merge_approval": "human"})
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])
                },
            )
            orchestrator.run_project(project.id)
            branch = store.get_task(task.id).branch_name
            approved = orchestrator.resume_human_gate(task.id, outcome="approve", defer=True)
            real_merge = merge_module.merge_branch
            late: dict[str, str] = {}

            def racing(*args, **kwargs):
                late["sha"] = self._commit_on_task_branch(repo, branch)
                return real_merge(*args, **kwargs)

            with mock.patch.object(merge_module, "merge_branch", racing):
                orchestrator.run_project(project.id)

            def on_main(sha: str) -> bool:
                return subprocess.run(["git", "merge-base", "--is-ancestor", sha, "main"], cwd=repo).returncode == 0

            self.assertTrue(on_main(approved.version.branch_sha))
            self.assertFalse(on_main(late["sha"]))

    def test_a_branch_that_moved_after_its_approval_is_tested_and_reviewed_again(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, settings={"merge_approval": "human"})
            orchestrator = ForemanOrchestrator(
                store,
                agent_runners={
                    "claude_code": _ScriptedRunner(
                        [
                            self._developer(repo),
                            _reviewer_sees_tests_then_approves,
                            _reviewer_sees_tests_then_approves,
                        ]
                    )
                },
            )
            self.assertEqual(orchestrator.run_project(project.id).stop_reason, "waiting_for_decision")
            branch = store.get_task(task.id).branch_name
            main_before = subprocess.run(
                ["git", "rev-parse", "main"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()
            # Approved now, for an engine to carry out; the branch moves before it does.
            approved = orchestrator.resume_human_gate(task.id, outcome="approve", defer=True)
            moved_to = self._commit_on_task_branch(repo, branch)
            self.assertNotEqual(moved_to, approved.version.branch_sha)

            result = orchestrator.run_project(project.id)

            # Back through test and review, to the gate again: no second unblock.
            self.assertEqual(result.stop_reason, "waiting_for_decision")
            back = store.get_task(task.id)
            self.assertEqual(back.status, "blocked")
            self.assertEqual(back.workflow_current_step, "merge_approval")
            self.assertEqual(back.blocked_reason, "Awaiting human approval")
            steps = self._steps(store, task.id)
            self.assertEqual(steps[-3:], ["test", "review", "merge_approval"])
            main_after = subprocess.run(
                ["git", "rev-parse", "main"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()
            self.assertEqual(main_after, main_before, "nothing was merged")
            moved = [e for e in store.list_events(task_id=task.id) if e.event_type == "engine.merge_retest"]
            self.assertEqual(moved[-1].payload["reason"], "moved_after_approval")
            self.assertEqual(moved[-1].payload["retest_step"], "test")

            # The new head, tested and reviewed, is approved and merged.
            orchestrator.resume_human_gate(task.id, outcome="approve", seen_version=moved_to)
            self.assertEqual(store.get_task(task.id).status, "done")

    def _paused_at_merge_gate(self, store: ForemanStore, repo: Path, *, overrides: dict | None = None):
        project, task = self._seed(
            store, repo, settings={"merge_approval": "human"}, overrides=overrides
        )
        orchestrator = ForemanOrchestrator(
            store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
        )
        result = orchestrator.run_project(project.id)
        self.assertEqual(result.stop_reason, "waiting_for_decision")
        self.assertEqual(store.get_task(task.id).workflow_current_step, "merge_approval")
        return project, task, orchestrator

    def test_setting_merge_approval_auto_lets_a_task_waiting_at_the_gate_go(self) -> None:
        # FOR-F6: the task stayed blocked at the gate after the change, until
        # a person approved it by hand.
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task, orchestrator = self._paused_at_merge_gate(store, repo)
            visits = store.get_task(task.id).step_visit_counts["merge_approval"]

            Mutations(store, via="cli", actor="t", role="human").change_project(
                store.get_project(project.id), settings={"merge_approval": "auto"}, host_level=True
            )

            released = store.get_task(task.id)
            self.assertEqual(
                (released.status, released.workflow_current_step, released.blocked_reason),
                ("in_progress", "merge_approval", None),
            )
            self.assertEqual(released.step_visit_counts["merge_approval"], visits - 1)
            event = next(
                e for e in store.list_events(task_id=task.id) if e.event_type == "human.gate_released"
            )
            self.assertEqual(
                (event.payload["gate"], event.payload["policy"], event.payload["value"]),
                ("merge_approval", "merge_approval", "auto"),
            )

            result = orchestrator.run_project(project.id)
            self.assertEqual(result.stop_reason, "sprint_resolved", store.get_task(task.id).blocked_reason)
            self.assertEqual(store.get_task(task.id).status, "done")
            self.assertEqual(
                self._steps(store, task.id),
                ["develop", "test", "review", "merge_approval", "merge_approval", "merge", "done"],
            )
            decision = store.get_human_gate_decision(task.id, "merge_approval")
            self.assertEqual((decision.decided_by, decision.decision), ("policy:merge_approval", "approve"))
            self.assertIsNotNone(decision.branch_sha)

    def _change_while(self, store: ForemanStore, project, meanwhile) -> None:
        """Set merge_approval to auto, with ``meanwhile`` run after the waits were read."""

        from unittest import mock

        import foreman.mutations.projects as projects

        def read_then_changed(*args, **kwargs):
            waits = gate_waits(*args, **kwargs)
            meanwhile()
            return waits

        with mock.patch.object(projects, "gate_waits", read_then_changed):
            Mutations(store, via="cli", actor="t", role="human").change_project(
                store.get_project(project.id), settings={"merge_approval": "auto"}, host_level=True
            )

    def test_a_task_deleted_while_the_setting_changed_is_not_brought_back(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task, _ = self._paused_at_merge_gate(store, repo)

            self._change_while(store, project, lambda: store.delete_task(task.id))

            self.assertIsNone(store.get_task(task.id))

    def test_a_task_that_moved_while_the_setting_changed_keeps_what_it_moved_to(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task, _ = self._paused_at_merge_gate(store, repo)

            def decided() -> None:
                moved = store.get_task(task.id)
                moved.status = "in_progress"
                moved.blocked_reason = None
                move_task(moved, "merge", made_by="step", outcome="test", again=True)
                store.save_task(moved)

            self._change_while(store, project, decided)

            now = store.get_task(task.id)
            self.assertEqual((now.status, now.workflow_current_step), ("in_progress", "merge"))
            self.assertFalse(
                [e for e in store.list_events(task_id=task.id) if e.event_type == "human.gate_released"]
            )

    def test_a_task_whose_own_override_says_human_keeps_waiting_after_the_change(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task, _ = self._paused_at_merge_gate(
                store, repo, overrides={"gates": {"merge_approval": "human"}}
            )
            Mutations(store, via="cli", actor="t", role="human").change_project(
                store.get_project(project.id), settings={"merge_approval": "auto"}, host_level=True
            )
            waiting = store.get_task(task.id)
            self.assertEqual((waiting.status, waiting.workflow_current_step), ("blocked", "merge_approval"))
            [wait] = gate_waits(store, store.get_project(project.id))
            self.assertEqual(wait.task.id, task.id)
            self.assertFalse(wait.policy_allows)
            self.assertEqual((wait.decision.value, wait.decision.source), ("human", "task_override"))

    def test_per_task_override_requires_a_human_even_when_the_project_is_auto(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, overrides={"gates": {"merge_approval": "human"}})
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            result = orchestrator.run_project(project.id)
            self.assertEqual(result.stop_reason, "waiting_for_decision")
            self.assertEqual(store.get_task(task.id).workflow_current_step, "merge_approval")

    def test_a_task_type_rule_decides_the_merge_gate(self) -> None:
        # Nothing about the gate step changes: only the layer that answered it.
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(
                store, repo, settings={"policy_rules": {"feature": {"merge_approval": "human"}}}
            )
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            result = orchestrator.run_project(project.id)
            self.assertEqual(result.stop_reason, "waiting_for_decision")
            self.assertEqual(store.get_task(task.id).workflow_current_step, "merge_approval")

    def test_the_first_step_records_the_resolved_policy_matrix_once(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(
                store,
                repo,
                settings={"policy_rules": {"feature": {"notification": "all"}}},
                overrides={"gates": {"merge_approval": "human"}},
            )
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            orchestrator.run_project(project.id)

            resolved = [
                e for e in store.list_events(task_id=task.id) if e.event_type == "policy.resolved"
            ]
            self.assertEqual(len(resolved), 1)
            first_run = store.get_run(resolved[0].run_id)
            self.assertEqual(first_run.workflow_step, "develop")
            decisions = resolved[0].payload["decisions"]
            self.assertEqual(
                sorted(decisions), ["merge_approval", "notification", "plan_approval", "triage"]
            )
            self.assertEqual(
                decisions["merge_approval"], {"value": "human", "source": "task_override"}
            )
            self.assertEqual(
                decisions["notification"],
                {"value": "all", "source": "task_type_rule", "task_type": "feature"},
            )
            self.assertEqual(
                decisions["triage"], {"value": "human", "source": "built_in_default"}
            )

            # Resuming the gate must not re-record what a reader already saw.
            orchestrator.resume_human_gate(task.id, outcome="approve", note="ok")
            self.assertEqual(
                len([e for e in store.list_events(task_id=task.id) if e.event_type == "policy.resolved"]),
                1,
            )

    def test_a_paused_gate_carries_the_resolved_notification_policy(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(
                store,
                repo,
                settings={"merge_approval": "human", "notification": "none"},
            )
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            orchestrator.run_project(project.id)

            paused = [
                e for e in store.list_events(task_id=task.id) if e.event_type == "workflow.paused"
            ]
            self.assertEqual(len(paused), 1)
            self.assertEqual(paused[0].payload["notify"], "none")
            # The rest of the payload is untouched.
            self.assertEqual(paused[0].payload["step"], "merge_approval")
            self.assertEqual(paused[0].payload["policy"], "merge_approval")

    def test_the_test_steps_records_carry_the_time_they_happened(self) -> None:
        # Saved as they happen, not all at the end: the start is before the
        # output, and the output before the end.
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, settings={"test_command": "sleep 0.3; echo ran; sleep 0.3"})
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), _reviewer_sees_tests_then_approves])}
            )
            orchestrator.run_project(project.id)
            test_run = next(r for r in store.list_runs(task_id=task.id) if r.workflow_step == "test")
            at = {e.event_type: e.timestamp for e in store.list_events(run_id=test_run.id)}
            started, output, ended = (
                datetime.fromisoformat(at[kind].replace("Z", "+00:00"))
                for kind in ("engine.test_started", "engine.test_output", "engine.test_run")
            )
            self.assertGreaterEqual((output - started).total_seconds(), 0.25)
            self.assertGreaterEqual((ended - output).total_seconds(), 0.25)

    def test_failing_tests_return_to_develop_before_any_review(self) -> None:
        repo, db_path = self._workspace()
        with ForemanStore(db_path) as store:
            store.initialize()
            project, task = self._seed(store, repo, settings={"test_command": "false", "max_step_visits": 1})
            orchestrator = ForemanOrchestrator(
                store, agent_runners={"claude_code": _ScriptedRunner([self._developer(repo), self._developer(repo)])}
            )
            orchestrator.run_project(project.id)
            steps = self._steps(store, task.id)
            self.assertEqual(steps[:2], ["develop", "test"])
            self.assertNotIn("review", steps)
            self.assertEqual(store.get_task(task.id).status, "blocked")


class GateOverrideCliTests(unittest.TestCase):
    def test_task_override_gate_flag_sets_and_clears_the_policy(self) -> None:
        from foreman.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            db_path = self.new_database()
            with ForemanStore(db_path) as store:
                store.initialize()
                project = Project(id="p1", name="Gates", repo_path=tmp, workflow_id="development")
                store.save_project(project)
                store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
                store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T"))

            self.assertEqual(main(["task", "override", "t1", "--gate", "merge_approval=human", "--db", db_path]), 0)
            with ForemanStore(db_path) as store:
                self.assertEqual(store.get_task("t1").executor_overrides, {"gates": {"merge_approval": "human"}})

            self.assertEqual(main(["task", "override", "t1", "--gate", "merge_approval=sometimes", "--db", db_path]), 1)
            self.assertEqual(main(["task", "override", "t1", "--gate", "merge_approval=", "--db", db_path]), 0)
            with ForemanStore(db_path) as store:
                self.assertEqual(store.get_task("t1").executor_overrides, {})

    def test_task_override_takes_the_triage_and_notification_policies(self) -> None:
        from foreman.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            db_path = self.new_database()
            with ForemanStore(db_path) as store:
                store.initialize()
                store.save_project(Project(id="p1", name="Gates", repo_path=tmp, workflow_id="development"))
                store.save_sprint(Sprint(id="s1", project_id="p1", title="S", status="active"))
                store.save_task(Task(id="t1", sprint_id="s1", project_id="p1", title="T"))

            self.assertEqual(
                main(["task", "override", "t1", "--triage", "auto", "--notification", "all", "--db", db_path]),
                0,
            )
            with ForemanStore(db_path) as store:
                self.assertEqual(
                    store.get_task("t1").executor_overrides,
                    {"policy": {"triage": "auto", "notification": "all"}},
                )

            self.assertEqual(main(["task", "override", "t1", "--triage", "maybe", "--db", db_path]), 1)
            self.assertEqual(main(["task", "override", "t1", "--notification", "loud", "--db", db_path]), 1)

            # An empty value removes just that override; --gate keeps working
            # alongside the new flags.
            self.assertEqual(
                main(["task", "override", "t1", "--triage", "", "--gate", "plan_approval=auto", "--db", db_path]),
                0,
            )
            with ForemanStore(db_path) as store:
                self.assertEqual(
                    store.get_task("t1").executor_overrides,
                    {"gates": {"plan_approval": "auto"}, "policy": {"notification": "all"}},
                )

            self.assertEqual(main(["task", "override", "t1", "--clear", "--db", db_path]), 0)
            with ForemanStore(db_path) as store:
                self.assertEqual(store.get_task("t1").executor_overrides, {})


if __name__ == "__main__":
    unittest.main()
